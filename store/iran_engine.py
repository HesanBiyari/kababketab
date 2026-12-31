"""Resilience, async I/O, adaptive concurrency, and bulk DB primitives for IranKetab bot.

Designed for an 8-core / 7.5 GB RAM shared host running PostgreSQL + 3 sites:
- Network I/O never holds DB connections or locks.
- HTTP Keep-Alive and bounded connection pools reuse TLS sockets.
- Adaptive concurrency (AIMD) and circuit breaker protect both the source and host.
- Bulk updates only write fields whose values actually changed, inside short transactions.
"""

from __future__ import annotations

import json
import logging
import random
import threading
import time
from collections import defaultdict
from itertools import islice
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

from django.db import transaction
from django.utils import timezone


log = logging.getLogger(__name__)

ALLOWED_SOURCE_HOSTS = frozenset({"www.iranketab.ir", "iranketab.ir"})
ALLOWED_IMAGE_HOSTS = ALLOWED_SOURCE_HOSTS | frozenset({"img.iranketab.ir"})
PUBLISHER_API_PAGE_SIZE = 100
DEFAULT_CONNECT_TIMEOUT = 6.0
DEFAULT_READ_TIMEOUT = 18.0
DEFAULT_PAGE_BYTES = 4_000_000
BLOCK_STATUS_CODES = frozenset({403, 429, 503})
RETRYABLE_STATUS_CODES = frozenset({408, 425, 500, 502, 504})


@dataclass(frozen=True)
class ResourceProfile:
    """Clamped resource limits safe for the shared 8-core / 7.5 GB RAM server."""

    workers: int = 3
    min_workers: int = 1
    max_workers: int = 4
    request_delay: float = 1.0
    batch_size: int = 48
    max_connections: int = 8
    max_keepalive_connections: int = 6
    page_size: int = PUBLISHER_API_PAGE_SIZE
    circuit_failure_threshold: int = 6
    circuit_cooldown_seconds: float = 60.0
    max_retries: int = 3
    retry_base_seconds: float = 0.75
    retry_max_seconds: float = 12.0

    @classmethod
    def from_summary(cls, summary: dict[str, Any] | None, *, workers: int = 3, delay: float = 1.0) -> "ResourceProfile":
        cfg = summary or {}
        raw_workers = cfg.get("workers", workers)
        raw_delay = cfg.get("request_delay", delay)
        raw_batch = cfg.get("batch_size", 48)
        raw_page_size = cfg.get("api_page_size", PUBLISHER_API_PAGE_SIZE)
        try:
            clamped_workers = max(1, min(6, int(raw_workers)))
        except (TypeError, ValueError):
            clamped_workers = max(1, min(4, int(workers)))
        try:
            clamped_delay = max(0.25, min(5.0, float(raw_delay)))
        except (TypeError, ValueError):
            clamped_delay = max(0.5, min(5.0, float(delay)))
        try:
            clamped_batch = max(16, min(200, int(raw_batch)))
        except (TypeError, ValueError):
            clamped_batch = 48
        try:
            clamped_page_size = max(18, min(PUBLISHER_API_PAGE_SIZE, int(raw_page_size)))
        except (TypeError, ValueError):
            clamped_page_size = PUBLISHER_API_PAGE_SIZE
        return cls(
            workers=clamped_workers,
            min_workers=1,
            max_workers=clamped_workers,
            request_delay=clamped_delay,
            batch_size=clamped_batch,
            max_connections=max(4, clamped_workers * 2 + 2),
            max_keepalive_connections=max(2, clamped_workers * 2),
            page_size=clamped_page_size,
        )


def log_event(event: str, **fields: Any) -> None:
    """Emit structured single-line JSON log entry without secrets."""
    payload = {"event": event, "ts": timezone.now().isoformat(), **fields}
    log.info(json.dumps(payload, ensure_ascii=False, default=str))


class CircuitBreakerOpen(RuntimeError):
    """Raised when the circuit breaker prevents further calls to the source."""


class CircuitBreaker:
    """Three-state circuit breaker (closed -> open -> half_open)."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"

    def __init__(
        self,
        failure_threshold: int = 6,
        cooldown_seconds: float = 60.0,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = max(1, failure_threshold)
        self.cooldown_seconds = max(1.0, cooldown_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self.state = self.CLOSED
        self.consecutive_failures = 0
        self.total_trips = 0
        self.opened_at: float | None = None
        self.last_error: str = ""

    def allow_request(self) -> bool:
        with self._lock:
            if self.state == self.CLOSED:
                return True
            if self.state == self.OPEN:
                if self.opened_at is not None and (self._clock() - self.opened_at) >= self.cooldown_seconds:
                    self.state = self.HALF_OPEN
                    return True
                return False
            return False

    def record_success(self) -> None:
        with self._lock:
            if self.state == self.OPEN:
                return
            self.consecutive_failures = 0
            self.state = self.CLOSED
            self.opened_at = None
            self.last_error = ""

    def record_failure(self, reason: str = "", *, force_open: bool = False) -> None:
        with self._lock:
            self.consecutive_failures += 1
            self.last_error = reason[:200]
            if force_open or self.state == self.HALF_OPEN or self.consecutive_failures >= self.failure_threshold:
                if self.state != self.OPEN:
                    self.total_trips += 1
                self.state = self.OPEN
                self.opened_at = self._clock()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self.state,
                "consecutive_failures": self.consecutive_failures,
                "total_trips": self.total_trips,
                "last_error": self.last_error,
            }


class AdaptiveConcurrencyController:
    """AIMD concurrency controller protecting source site and shared server."""

    def __init__(
        self,
        initial: int = 3,
        *,
        min_workers: int = 1,
        max_workers: int = 4,
        increase_after_successes: int = 12,
        slow_latency_seconds: float = 4.0,
    ) -> None:
        self.min_workers = max(1, min_workers)
        self.max_workers = max(self.min_workers, max_workers)
        self.current = max(self.min_workers, min(self.max_workers, initial))
        self.increase_after_successes = max(3, increase_after_successes)
        self.slow_latency_seconds = slow_latency_seconds
        self._success_streak = 0
        self._lock = threading.Lock()

    def on_success(self, latency_seconds: float = 0.0) -> int:
        with self._lock:
            if latency_seconds >= self.slow_latency_seconds:
                self._success_streak = 0
                self.current = max(self.min_workers, self.current - 1)
                return self.current
            self._success_streak += 1
            if self._success_streak >= self.increase_after_successes:
                self._success_streak = 0
                self.current = min(self.max_workers, self.current + 1)
            return self.current

    def on_throttle(self) -> int:
        with self._lock:
            self._success_streak = 0
            self.current = max(self.min_workers, max(1, self.current // 2))
            return self.current

    def on_error(self) -> int:
        with self._lock:
            self._success_streak = 0
            self.current = max(self.min_workers, self.current - 1)
            return self.current


class AdaptiveRateLimiter:
    """Thread-safe and asyncio-friendly monotonic pacing with adaptive backoff."""

    def __init__(
        self,
        base_delay: float = 1.0,
        *,
        max_delay: float = 10.0,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base_delay = max(0.1, float(base_delay))
        self.current_delay = self.base_delay
        self.max_delay = max(self.base_delay, float(max_delay))
        self._clock = clock
        self._sleeper = sleeper
        self._lock = threading.Lock()
        self._next_at = 0.0
        self._ok_streak = 0

    def wait_time(self) -> float:
        with self._lock:
            now = self._clock()
            wait = max(0.0, self._next_at - now)
            self._next_at = max(now, self._next_at) + self.current_delay
            return wait

    def acquire(self) -> float:
        wait = self.wait_time()
        if wait > 0:
            self._sleeper(wait)
        return wait

    def record_success(self) -> None:
        with self._lock:
            self._ok_streak += 1
            if self._ok_streak >= 16 and self.current_delay > self.base_delay:
                self._ok_streak = 0
                self.current_delay = max(self.base_delay, round(self.current_delay * 0.85, 3))

    def record_throttle(self, retry_after: float | None = None) -> float:
        with self._lock:
            self._ok_streak = 0
            if retry_after and retry_after > 0:
                self.current_delay = min(self.max_delay, max(self.current_delay * 1.5, retry_after))
                self._next_at = max(self._next_at, self._clock() + min(self.max_delay, retry_after))
            else:
                self.current_delay = min(self.max_delay, round(self.current_delay * 2.0, 3))
            return self.current_delay


def compute_backoff_delay(
    attempt: int,
    *,
    base_seconds: float = 0.75,
    max_seconds: float = 12.0,
    retry_after: str | None = None,
    jitter: bool = True,
) -> float:
    """Exponential backoff with full jitter, honoring Retry-After if numeric."""
    if retry_after:
        try:
            header_delay = float(retry_after.strip())
            if header_delay > 0:
                return min(max_seconds, header_delay)
        except ValueError:
            pass
    exp = min(max_seconds, base_seconds * (2 ** max(0, attempt)))
    if not jitter:
        return exp
    return round(random.uniform(exp * 0.4, exp), 3)


def validate_allowed_url(url: str, *, image: bool = False) -> str:
    """Strictly allow HTTPS URLs on iranketab.ir (and img.iranketab.ir for images)."""
    parts = urlsplit(url)
    allowed = ALLOWED_IMAGE_HOSTS if image else ALLOWED_SOURCE_HOSTS
    if parts.scheme != "https" or parts.netloc not in allowed:
        raise ValueError("نشانی خارج از ایران‌کتاب")
    return url


@dataclass
class PendingBookChange:
    book: Any
    fields: dict[str, Any] = field(default_factory=dict)


BOOK_WRITE_SNAPSHOT_FIELDS = frozenset({"code", "title", "isbn", "price", "sale_price", "stock", "publisher_id"})


def bulk_apply_book_changes(model_cls, pending, *, chunk_size=200):
    """Lock a bounded batch, compare the pre-fetch values, and write only fresh rows."""
    return len(apply_current_book_changes(model_cls, pending, chunk_size=chunk_size))


def apply_current_book_changes(model_cls, pending, *, chunk_size=200, touch_checked_at=True, snapshot_fields=BOOK_WRITE_SNAPSHOT_FIELDS):
    pending = iter(pending)
    applied = set()
    snapshot_fields = set(snapshot_fields)
    while chunk := list(islice(pending, max(1, chunk_size))):
        watched = snapshot_fields | {"bot_sync_locked"}
        watched.update(field for item in chunk for field in item.fields)
        items = {item.book.pk: item for item in chunk if item.fields}
        with transaction.atomic():
            current = model_cls.objects.bot_candidates().select_for_update().filter(pk__in=items)
            current = current.order_by("pk").only(*watched)
            grouped = defaultdict(list)
            for book in current:
                item = items[book.pk]
                if book.bot_sync_locked and {"price", "sale_price", "stock"} & item.fields.keys():
                    continue
                checks = snapshot_fields | item.fields.keys()
                if any(getattr(book, field) != getattr(item.book, field) for field in checks):
                    continue
                for field, value in item.fields.items():
                    setattr(book, field, value)
                fields = set(item.fields)
                if touch_checked_at and fields & {"price", "stock"}:
                    fields.add("last_iranketab_check_at")
                    book.last_iranketab_check_at = timezone.now()
                grouped[tuple(sorted(fields))].append(book)
            for fields, books in grouped.items():
                model_cls.objects.bulk_update(books, fields, batch_size=len(books))
                applied.update(book.pk for book in books)
    return applied
