"""Read one edition at a time. Network threads never hold DB connections or locks."""

from contextlib import nullcontext
from hashlib import sha256
import logging
import os
import re
import threading
import time
import zlib
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from io import BytesIO
from tempfile import TemporaryFile
from urllib.parse import urljoin, urlsplit

import requests
from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import Count, Exists, F, OuterRef, Q
from django.utils import timezone
from PIL import Image, ImageOps

from scripts.catalog_bot.scraper import BASE_URL, catalog_user_agent, parse_book_page, fa_to_en_digits
from scripts.catalog_bot.edition_filter import is_signed_edition
from .book_cover_import import MAX_IMAGE_BYTES
from .catalog_bot import publisher_key
from .iran_cover import FOLDER, attach_cover, prepare_cover
from .models import Book, CatalogBotJob, IranKetabPage, OrderItem, Publisher
from .iran_bulk import JobReadCache, MIN_PUBLISHER_BOOKS, fetch_publisher_prices, publisher_sources
from .iran_engine import (
    AdaptiveConcurrencyController,
    AdaptiveRateLimiter,
    CircuitBreaker,
    PendingBookChange,
    RETRYABLE_STATUS_CODES,
    apply_current_book_changes,
    validate_allowed_url,
    ResourceProfile,
    compute_backoff_delay,
    log_event,
)

log = logging.getLogger(__name__)
Mode = CatalogBotJob.Mode
LIVE = {
    Mode.REPAIR,
    Mode.LIVE_PRICE,
    Mode.LIVE_STOCK,
    Mode.LIVE_BOTH,
    Mode.LIVE_IMPORT,
    Mode.LIVE_DESC,
    Mode.LIVE_GROUP,
}
NETWORK_MODES = LIVE | {Mode.FAST, Mode.REBUILD, Mode.LIVE_META, Mode.LIVE_COVERS}
STOCK_WINDOW = 128
UNKNOWN_LIMIT = STOCK_WINDOW // 4
FIELDS = ("pk", "code", "title", "isbn", "price", "sale_price", "stock", "cover_url", "publisher_id", "source_work_code")
SALE_FIELDS = {"price", "stock", "last_stock_status_reason"}
_JOB_CACHES = OrderedDict()


def job_cache(job):
    key = (job.pk, job.created_at, job.mode)
    cache = _JOB_CACHES.setdefault(key, JobReadCache())
    _JOB_CACHES.move_to_end(key)
    while len(_JOB_CACHES) > 4:
        _JOB_CACHES.popitem(last=False)
    return cache


def source_code(value):
    return bool(re.fullmatch(r"[0-9]{1,40}", value or ""))


def validate_edition(book, row):
    if not source_code(row.code) or book.code != row.code or not row.title.strip() or is_signed_edition(row.title, row.code):
        raise ValueError("نسخه یکتا پیدا نشد")

    def isbn(value):
        return re.sub(r"[^0-9X]", "", fa_to_en_digits(value or "").upper())

    book_isbn, row_isbn = isbn(book.isbn), isbn(row.isbn)
    if book_isbn and row_isbn:
        if book_isbn != row_isbn:
            raise ValueError("اختلاف شابک")


def matches_edition(book, row):
    try:
        validate_edition(book, row)
    except ValueError:
        return False
    return True


def source_value_hash(value):
    return sha256(str(value).encode("utf-8")).hexdigest()


def owned_changes(book, proposed, *, new=False):
    owned = dict(book.iranketab_owned_values)
    values = {}
    for field, value in proposed.items():
        if isinstance(value, str):
            value = value.strip()
        current = getattr(book, field)
        empty = not (current.strip() if isinstance(current, str) else current)
        if value and (new or empty or source_value_hash(current) == owned.get(field)) and value != current:
            values[field] = value
            owned[field] = source_value_hash(value)
    if values:
        values["iranketab_owned_values"] = owned
    return values


def valid_book_path(code, path):
    return bool(
        re.fullmatch(r"[0-9]{1,40}", code)
        and len(path) <= 512
        and re.fullmatch(rf"/book/{code}-[^/?#\s\\]+/?", path)
    )


def save_book_paths(paths):
    pages = [
        IranKetabPage(code=code, path=path)
        for code, path in paths.items() if valid_book_path(code, path)
    ]
    if pages:
        IranKetabPage.objects.bulk_create(
            pages, update_conflicts=True, unique_fields=["code"], update_fields=["path"],
        )


class Fetcher:
    rate_lock = threading.Lock()
    next_request = 0

    def __init__(self, delay, *, failure_threshold=6, cooldown_seconds=60.0):
        self.delay = delay
        self.request_count = 0
        self.network = Counter()
        self.paths = {}
        self.learned = {}
        self.local = threading.local()
        self.sessions = []
        self.blocked = threading.Event()
        self.stop_statuses = []
        self.cache = JobReadCache()
        self.card_hits = 0
        self.detail_hits = 0
        self.counter_lock = threading.Lock()
        self.rate_limiter = AdaptiveRateLimiter(base_delay=delay)
        self.breaker = CircuitBreaker(failure_threshold=failure_threshold, cooldown_seconds=cooldown_seconds)
        self.concurrency = AdaptiveConcurrencyController(initial=3, min_workers=1, max_workers=4)
        self.include_description = True

    def close(self):
        for session in self.sessions:
            session.close()

    def prepare_paths(self, books):
        codes = {code for b in books for code in (b.code, b.source_work_code) if code}
        self.paths = dict(IranKetabPage.objects.filter(code__in=codes).values_list("code", "path"))
        self.learned.clear()

    def network_report(self):
        return {
            "requests": self.request_count,
            "work": self.network["work"], "edition": self.network["edition"],
            "redirects": self.network["redirects"], "retries": self.network["retries"],
            "other": self.network["other"], "cache_hits": self.detail_hits + self.card_hits,
        }

    def get(self, url, limit, *, headers=None, image=False, ajax=False):
        kind = getattr(self.local, "page_kind", "other")
        self.local.page_kind = "other"
        if not hasattr(self.local, "session"):
            self.local.session = requests.Session()
            self.local.session.headers["User-Agent"] = catalog_user_agent()
            self.sessions.append(self.local.session)
        if ajax and not headers:
            headers = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json, text/html"}
        retried = False
        original_path = urlsplit(url).path
        for _ in range(5):
            validate_allowed_url(url, image=image)
            with Fetcher.rate_lock:
                time.sleep(max(0, Fetcher.next_request - time.monotonic()))
                if self.blocked.is_set() or not self.breaker.allow_request():
                    raise ValueError("توقف منبع")
                Fetcher.next_request = time.monotonic() + self.rate_limiter.current_delay
                self.request_count += 1
                self.network[kind] += 1
            try:
                with self.local.session.get(
                    url, timeout=(6, 18), stream=True, allow_redirects=False, headers=headers,
                ) as response:
                    status = response.status_code
                    if status in {403, 429, 503}:
                        retry = response.headers.get("Retry-After", "")
                        if status == 503 and not retried and (not retry or (retry.isdigit() and int(retry) <= 60)):
                            retried = True
                            kind = "retries"
                            pause = self.rate_limiter.record_throttle()
                            self.concurrency.on_throttle()
                            with Fetcher.rate_lock:
                                Fetcher.next_request = max(Fetcher.next_request, time.monotonic() + max(pause, int(retry or 0)))
                            continue
                        self.stop_statuses.append(status)
                        self.blocked.set()
                        self.breaker.record_failure(f"HTTP {status}", force_open=True)
                        retry_after = response.headers.get("Retry-After", "")
                        self.rate_limiter.record_throttle(float(retry_after) if retry_after.isdigit() else None)
                        self.concurrency.on_throttle()
                        raise ValueError(f"HTTP {status}")
                    if status >= 500 or status == 408:
                        self.breaker.record_failure(f"HTTP {status}")
                        self.concurrency.on_error()
                        raise ValueError(f"HTTP {status}")
                    if response.is_redirect:
                        kind = "redirects"
                        self.breaker.record_success()
                        url = urljoin(url, response.headers["Location"])
                        continue
                    if status != 200:
                        self.breaker.record_success()
                        if status == 404 and re.fullmatch(r"/book/[0-9]+", original_path):
                            if not re.fullmatch(re.escape(original_path) + r"(?:-[^/]+)?/?", urlsplit(url).path):
                                raise ValueError("تغییر مسیر به صفحه‌ای دیگر با پاسخ 404")
                        raise ValueError(f"HTTP {status}")
                    with (TemporaryFile() if image else nullcontext(BytesIO())) as output:
                        deadline = time.monotonic() + 30
                        expected = response.headers.get("Content-Length", "")
                        if expected.isdigit() and int(expected) > limit:
                            raise ValueError("حجم بیش از حد")
                        for chunk in response.iter_content(65536):
                            if time.monotonic() >= deadline:
                                raise requests.Timeout("Response time limit")
                            if output.tell() + len(chunk) > limit:
                                self.breaker.record_failure("response too large")
                                raise ValueError("حجم بیش از حد")
                            output.write(chunk)
                        if image and expected.isdigit() and response.headers.get("Content-Encoding", "identity") == "identity" and int(expected) != output.tell():
                            raise ValueError("دانلود ناقص جلد")
                        output.seek(0)
                        data = output.read()
                    if b"Checking your browser before accessing" in data:
                        self.blocked.set()
                        self.breaker.record_failure("browser verification", force_open=True)
                        raise ValueError("ایران‌کتاب صفحهٔ بررسی مرورگر برگرداند.")
                    self.breaker.record_success()
                    self.rate_limiter.record_success()
                    self.concurrency.on_success()
                    self.local.final_path = urlsplit(url).path
                    return data
            except requests.RequestException as exc:
                self.breaker.record_failure(type(exc).__name__)
                self.concurrency.on_error()
                raise
        raise ValueError("تغییر مسیر بیش از حد")

    def book_page(self, code, kind):
        path = self.paths.get(code, "")
        direct = valid_book_path(code, path)
        self.local.final_path = ""
        self.local.page_kind = kind
        try:
            data = self.get(BASE_URL + (path if direct else "/book/" + code), 4_000_000)
        except ValueError as exc:
            if not direct or str(exc) != "HTTP 404":
                raise
            # A stale slug cannot establish that an edition disappeared.
            self.local.page_kind = "retries"
            data = self.get(BASE_URL + "/book/" + code, 4_000_000)
        rows = parse_book_page(data.decode("utf-8"), include_description=self.include_description)
        final = self.local.final_path
        if final != path and valid_book_path(code, final) and any(
            r.code == code or r.source_work_code == code for r in rows
        ):
            with self.counter_lock:
                self.learned[code] = final
        return rows

    def read_work(self, book, mode):
        work_code = book.source_work_code
        if not re.fullmatch(r"[0-9]{1,40}", work_code or ""):
            work_code = book.code
        with self.cache.work_lock(work_code):
            row = self.cache.detail(book.code) if mode != Mode.REPAIR else None
            if row is not None:
                with self.counter_lock:
                    self.detail_hits += 1
                return row
            # A known work is shared by its editions. An unverified mapping
            # falls back to the edition's own URL, where its identity is checked.
            if work_code != book.code and not self.cache.work_checked(work_code):
                try:
                    self.cache.remember_details(self.book_page(work_code, "work"))
                except ValueError as exc:
                    if str(exc) != "HTTP 404":
                        raise
                self.cache.mark_work_checked(work_code)
                row = self.cache.detail(book.code)
                if row is not None:
                    return row
            for attempt in range(2):
                try:
                    versions = self.book_page(book.code, "retries" if attempt else "edition")
                    break
                except (requests.Timeout, requests.ConnectionError):
                    if attempt or self.blocked.is_set():
                        raise
                    time.sleep(compute_backoff_delay(attempt, base_seconds=0.35, max_seconds=2.0))
            rows = [row for row in versions if row.code == book.code]
            if len(rows) != 1:
                raise ValueError("نسخه یکتا پیدا نشد")
            if mode != Mode.REPAIR:
                self.cache.remember_details(versions)
            return rows[0]

    def read(self, book, mode):
        try:
            if mode == Mode.LIVE_PRICE:
                card = self.cache.card(book.publisher_id, book.code)
                if card and card.stock_status == "موجود" and matches_edition(book, card):
                    with self.counter_lock:
                        self.card_hits += 1
                    return card, None, ""
            row = self.read_work(book, mode)
            validate_edition(book, row)
            if mode != Mode.REPAIR:
                return row, None, ""
            if not row.image_url:
                raise ValueError("جلد در منبع پیدا نشد")
            return row, self.read_cover(urljoin(BASE_URL, row.image_url)), ""
        except (
            ValueError,
            OSError,
            Image.DecompressionBombError,
            requests.RequestException,
        ) as exc:
            return (
                None,
                None,
                str(exc) if type(exc) is ValueError else type(exc).__name__,
            )

    def read_cover(self, url):
        for attempt in range(2):
            if attempt:
                self.local.page_kind = "retries"
            try:
                return clean_cover(self.get(url, MAX_IMAGE_BYTES, image=True))
            except (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError):
                if attempt or self.blocked.is_set():
                    raise
            except ValueError as exc:
                if attempt or self.blocked.is_set() or str(exc) not in {f"HTTP {status}" for status in RETRYABLE_STATUS_CODES}:
                    raise
            time.sleep(compute_backoff_delay(attempt, base_seconds=0.35, max_seconds=2.0))


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_TEXT_CHUNKS = {b"tEXt", b"zTXt", b"iTXt"}
PNG_TEXT_LIMIT_ERRORS = {
    "Decompressed data too large for PngImagePlugin.MAX_TEXT_CHUNK",
}


def _png_without_text(data):
    """Copy PNG chunks without inflating the text that exceeded Pillow's limit."""
    source = memoryview(data)
    output = BytesIO()
    output.write(PNG_SIGNATURE)
    offset = len(PNG_SIGNATURE)
    while offset + 12 <= len(source):
        payload_size = int.from_bytes(source[offset:offset + 4], "big")
        end = offset + 12 + payload_size
        if end > len(source):
            break
        kind = bytes(source[offset + 4:offset + 8])
        expected_crc = int.from_bytes(source[end - 4:end], "big")
        if zlib.crc32(source[offset + 4:end - 4]) != expected_crc:
            raise ValueError("Invalid PNG chunk checksum")
        if kind not in PNG_TEXT_CHUNKS:
            output.write(source[offset:end])
        if kind == b"IEND" and payload_size == 0:
            return output.getvalue()
        offset = end
    raise ValueError("Incomplete PNG")


def clean_cover(data):
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("حجم بیش از حد")
    try:
        try:
            return _encode_cover(data)
        except ValueError as exc:
            if not data.startswith(PNG_SIGNATURE) or str(exc) not in PNG_TEXT_LIMIT_ERRORS:
                raise
        return _encode_cover(_png_without_text(data))
    except SyntaxError as exc:
        raise ValueError("ساختار جلد نامعتبر است") from exc


def _encode_cover(data):
    formats = ["JPEG", "WEBP", "PNG"]
    with Image.open(BytesIO(data), formats=formats) as im:
        if im.width * im.height > 16_000_000 or min(im.size) < 40 or getattr(im, "n_frames", 1) != 1:
            raise ValueError("ابعاد نامعتبر جلد")
        if im.format == "JPEG" and not data.endswith(b"\xff\xd9"):
            raise ValueError("دانلود ناقص جلد")
        im.verify()
    with Image.open(BytesIO(data), formats=formats) as im:
        im.load()
        out = BytesIO()
        ImageOps.exif_transpose(im).convert("RGB").save(out, "JPEG", quality=91)
        if out.tell() > MAX_IMAGE_BYTES:
            raise ValueError("جلد بزرگ‌تر از سقف مجاز")
        return out.getvalue()


def changes(book, row, image, mode, *, nightly=False):
    values, warnings = {}, []
    if mode == Mode.REPAIR:
        return {"cover_url": ""} if image is not None else {}, warnings
    proposed = {}
    if not nightly and mode in {Mode.LIVE_BOTH, Mode.LIVE_GROUP} and source_code(row.source_work_code):
        proposed["source_work_code"] = row.source_work_code
    if not nightly and mode in {Mode.LIVE_BOTH, Mode.LIVE_DESC} and row.description.strip():
        proposed["description"] = row.description
    if proposed:
        values.update(owned_changes(book, proposed))
        values.pop("iranketab_owned_values", None)
    if mode == Mode.LIVE_DESC and not book.description.strip() and not row.description.strip():
        warnings.append("معرفی کتاب در صفحه اثر یافت نشد")
    if mode == Mode.LIVE_GROUP and not row.source_work_code:
        warnings.append("شناسه اثر معتبر در صفحه پیدا نشد")
    if mode in {Mode.LIVE_DESC, Mode.LIVE_GROUP}:
        return values, warnings
    if mode in {Mode.LIVE_PRICE, Mode.LIVE_BOTH} and row.stock_status == "موجود":
        price = int(row.price) if re.fullmatch(r"[0-9]{1,10}", str(row.price)) else 0
        if not 0 < price <= 2147483647:
            warnings.append("قیمت نامشخص")
        elif price < (book.sale_price or 0):
            warnings.append("قیمت کمتر از تخفیف دستی")
        elif book.price != price:
            values["price"] = price
    if warnings:
        # Do not relist an edition using a stale or conflicting price.
        return values, warnings
    if mode in {Mode.LIVE_STOCK, Mode.LIVE_BOTH}:
        if row.stock_status == "ناموجود":
            if book.stock:
                values["stock"] = 0
                values["last_stock_status_reason"] = "explicit"
        elif row.stock_status == "موجود" and values.get("price", book.price) > 0:
            if book.stock == 0:
                values["stock"] = 1
                values["last_stock_status_reason"] = "explicit"
        elif row.stock_status in {"", "نامشخص"}:
            # A successfully parsed and matched edition, not a network error.
            if book.stock and not nightly:
                values["stock"] = 0
                values["last_stock_status_reason"] = "unknown"
            warnings.append("موجودی پس از بررسی صفحه اثر نامشخص بود")
        else:
            warnings.append("موجودی نامشخص یا فاقد قیمت")
    return values, warnings


def save_change(book, values, image):
    # Re-check all relevant values after the HTTP request, including checkout stock.
    if {"description", "source_work_code"} & values.keys():
        owned = {key: source_value_hash(values[key]) for key in ("description", "source_work_code") if key in values}
        values = {**values, "iranketab_owned_values": {**book.iranketab_owned_values, **owned}}
    checked_fields = FIELDS + tuple(key for key in ("description", "iranketab_owned_values") if key in values)
    current = Book.objects.bot_candidates().filter(**{k: getattr(book, k) for k in checked_fields})
    if {"price", "sale_price", "stock"} & values.keys():
        current = current.filter(bot_sync_locked=False)
        values = {**values, "last_iranketab_check_at": timezone.now()}
    if image is not None:
        cover = prepare_cover(book.cover_url, image)
        if cover is None:
            values.pop("cover_url", None)
            return current.update(**values) == 1 if values else current.exists()
        with transaction.atomic():
            locked = current.select_for_update().first()
            if not locked:
                return False
            url = attach_cover(locked, cover)
            if url is None:
                return False
            values["cover_url"] = url
            return current.update(**values) == 1
    return current.update(**values) == 1


def selection(job, summary):
    qs = Book.objects.bot_candidates().filter(
        pk__gt=summary.get("cursor", 0), code__regex=r"^[0-9]{1,40}$"
    )
    if job.mode in {Mode.LIVE_PRICE, Mode.LIVE_STOCK, Mode.LIVE_BOTH, Mode.FAST}:
        qs = qs.filter(bot_sync_locked=False)
    if summary.get("codes"):
        qs = qs.filter(code__in=summary["codes"])
    if job.publisher:
        from .models import Publisher

        ids = [
            pk
            for pk, name in Publisher.objects.values_list("pk", "name")
            if publisher_key(name) == publisher_key(job.publisher)
        ]
        qs = qs.filter(publisher_id__in=ids)
    if job.mode == Mode.LIVE_COVERS:
        managed_prefix = default_storage.url(FOLDER + "/")
        qs = qs.filter(Q(cover_url="") | Q(cover_url__startswith=managed_prefix))
    elif job.mode == Mode.REPAIR:
        qs = qs.filter(cover_url="")
    elif job.mode == Mode.LIVE_DESC:
        qs = qs.filter(Q(description="") | Q(iranketab_owned_values__has_key="description"))
    elif job.mode == Mode.LIVE_GROUP:
        qs = qs.filter(source_work_code="")
    fields = (*FIELDS, "consecutive_missed_runs", "last_iranketab_404_on", "cover_download_attempts",
              "last_seen_on_iranketab_at", "last_stock_status_reason")
    if job.mode in {Mode.LIVE_BOTH, Mode.LIVE_DESC} and not summary.get("nightly_started"):
        fields += ("description", "iranketab_owned_values")
    elif job.mode == Mode.LIVE_GROUP:
        fields += ("iranketab_owned_values",)
    return qs.only(*fields).order_by("pk")


def _record_seen(book):
    Book.objects.filter(pk=book.pk, consecutive_missed_runs=book.consecutive_missed_runs).update(
        last_seen_on_iranketab_at=timezone.now(), consecutive_missed_runs=0
    )


def _record_missed(book, *, mark_checked=False):
    """Count at most one confirmed book-page 404 per local calendar date."""
    day = timezone.localdate()
    previous_day = book.last_iranketab_404_on
    if previous_day and previous_day >= day:
        return False
    missed = min(32767, book.consecutive_missed_runs + 1) if previous_day else 1
    values = {"consecutive_missed_runs": missed, "last_iranketab_404_on": day}
    if mark_checked:
        values["last_iranketab_check_at"] = timezone.now()
    if missed >= 3:
        values.update(stock=0, last_stock_status_reason="not_seen_3_days")
    updated = Book.objects.bot_candidates().filter(
        pk=book.pk, code=book.code, stock=book.stock, bot_sync_locked=False,
        consecutive_missed_runs=book.consecutive_missed_runs,
        last_iranketab_404_on=previous_day,
    ).update(**values)
    return bool(updated and missed >= 3 and book.stock)


def _record_cover_attempt(book, success):
    Book.objects.filter(pk=book.pk, code=book.code, cover_download_attempts=book.cover_download_attempts).update(
        cover_download_attempts=0 if success else min(32767, book.cover_download_attempts + 1),
        last_cover_attempt_at=timezone.now(),
    )


def nightly_selection(qs, started):
    recent = OrderItem.objects.filter(
        book_id=OuterRef("pk"), order__created_at__gte=started - timedelta(days=30)
    )
    return (
        qs.annotate(recently_ordered=Exists(recent))
        .filter(Q(last_iranketab_check_at__isnull=True) | Q(last_iranketab_check_at__lt=started))
        .alias(priority=Q(stock__gt=0) | Q(recently_ordered=True))
        .order_by(
            F("iranketab_quarantined_at").asc(nulls_first=True),
            "-priority", F("last_iranketab_check_at").asc(nulls_first=True), "pk",
        )
    )


def quarantine_live(job, summary, books, client, started):
    summary["requests"] += client.request_count
    summary["cursor"] = books[-1].pk
    if started:
        summary.setdefault("quarantined_ids", []).extend(b.pk for b in books)
        if not job.preview:
            # Record an attempt for queue ordering only. Leave last_seen and sale data intact.
            attempted = timezone.now()
            Book.objects.filter(pk__in=[b.pk for b in books]).update(
                last_iranketab_check_at=attempted, iranketab_quarantined_at=attempted,
            )
    quarantine_batch(job, summary, [b.code for b in books])


def quarantine_batch(job, summary, codes):
    summary["bad_streak"] = summary.get("bad_streak", 0) + 1
    summary["quarantined"] = summary.get("quarantined", 0) + len(codes)
    summary["skipped"] = summary.get("skipped", 0) + len(codes)
    summary["failed_codes"] = list(dict.fromkeys(summary.get("failed_codes", []) + codes))[:1000]
    message = "ترمز ایمنی منبع، دسته بدون تغییر کنار گذاشته شد"
    summary["issues"] = [f"{message} ({len(codes)})"] + summary.get("issues", [])[:29]
    CatalogBotJob.objects.filter(pk=job.pk, status="running").update(summary=summary)
    if summary["bad_streak"] >= 3 or summary.get("quarantined", 0) >= summary.get("total", float("inf")):
        raise ValueError(message)


def run_live(job, workers=3, delay=1, one_batch=False):
    from .publisher_reports import record_publisher_names

    if job.mode == Mode.LIVE_IMPORT:
        from .iran_import import run_live_import
        return run_live_import(job, delay, one_batch)
    s = dict(job.summary)
    for key in (
        "checked",
        "updated",
        "changed",
        "skipped",
        "errors",
        "warnings",
        "covers",
        "prices",
        "stocks",
        "failed_batches",
        "unchanged",
        "brakes",
        "unknown_stock",
        "missed_zeroed",
        "descriptions",
        "work_links",
        "card_price_hits",
        "detail_cache_hits",
        "requests",
    ):
        s.setdefault(key, 0)
    s.setdefault("examples", [])
    s.setdefault("issues", [])
    s.setdefault("failed_codes", [])
    s.setdefault("error_counts", {})
    started = datetime.fromisoformat(s["nightly_started"]) if s.get("nightly_started") else None
    scope_summary = {"codes": s.get("codes"), "nightly_started": s["nightly_started"]} if started else s
    qs = selection(job, scope_summary)
    if started:
        qs = nightly_selection(qs, started).exclude(pk__in=s.get("quarantined_ids", []))
    if "total" not in s:
        s["last_pk"] = qs.order_by("-pk").values_list("pk", flat=True).first() or 0
        s["total"] = min(qs.count(), s.get("limit") or 10**12)
        if s.get("codes"):
            s["missing_codes"] = sorted(
                set(s["codes"]) - set(qs.values_list("code", flat=True))
            )
    qs = qs.filter(pk__lte=s["last_pk"])
    window = s.get("stock_window", [])
    profile = ResourceProfile.from_summary(s, workers=workers, delay=delay)
    client = Fetcher(profile.request_delay, failure_threshold=profile.circuit_failure_threshold, cooldown_seconds=profile.circuit_cooldown_seconds)
    client.include_description = not started and job.mode in {Mode.LIVE_BOTH, Mode.LIVE_DESC}
    client.cache = job_cache(job)
    bulk_price = job.mode == Mode.LIVE_PRICE and not started and not s.get("codes") and not s.get("limit")
    try:
        with ThreadPoolExecutor(max_workers=profile.workers) as pool:
            while s["checked"] < s["total"]:
                if started and timezone.now() >= started + timedelta(hours=20):
                    s["budget_exhausted"] = True
                    s["error"] = "مهلت ۲۰ ساعته تمام شد و بررسی شبانه ناقص ماند."
                    break
                if not CatalogBotJob.objects.filter(
                    pk=job.pk, status="running"
                ).exists():
                    return s, False
                profile_batch = min(profile.batch_size, 16 if job.mode == Mode.REPAIR or "batch_size" not in s else 64)
                books = list(
                    (qs if started else qs.filter(pk__gt=s.get("cursor", 0)))[
                        : min(profile_batch, s["total"] - s["checked"])
                    ]
                )
                if not books:
                    break
                batch_start = time.monotonic()
                client.prepare_paths(books)
                duplicates = set(
                    Book.objects.filter(code__in=[b.code for b in books])
                    .order_by()
                    .values("code")
                    .annotate(n=Count("pk"))
                    .filter(n__gt=1)
                    .values_list("code", flat=True)
                )
                # At most one new source publisher per scheduler turn.
                # Small or sparse selections keep the existing detail path.
                if bulk_price and not client.blocked.is_set():
                    if client.cache.sources is None:
                        try:
                            client.cache.sources = publisher_sources(publisher_key)
                        except (OSError, ValueError):
                            client.cache.sources = {}
                            log.warning("Publisher mapping unavailable; use detail pages")
                    for publisher_id in dict.fromkeys(b.publisher_id for b in books if b.publisher_id):
                        if publisher_id in client.cache.attempted:
                            continue
                        client.cache.attempted.add(publisher_id)
                        count = qs.filter(publisher_id=publisher_id).count()
                        if count < MIN_PUBLISHER_BOOKS:
                            continue
                        publisher_name = Publisher.objects.filter(pk=publisher_id).values_list("name", flat=True).first()
                        source = client.cache.sources.get(publisher_key(publisher_name or ""))
                        if not source:
                            continue
                        try:
                            cards = fetch_publisher_prices(client, source, count, prefer_api=True)
                            client.cache.remember_cards(publisher_id, cards)
                        except (ValueError, OSError, requests.RequestException) as exc:
                            log.warning("Publisher price crawl failed; using details: %s", exc)
                        break
                candidates = [book for book in books if book.code not in duplicates]
                results = {}
                while candidates:
                    width = min(profile.workers, client.concurrency.current)
                    group, candidates = candidates[:width], candidates[width:]
                    futures = {book.pk: pool.submit(client.read, book, job.mode) for book in group}
                    results.update((pk, future.result()) for pk, future in futures.items())
                record_publisher_names(row for row, _, _ in results.values())
                metrics = client.network_report()
                if not job.preview:
                    save_book_paths(client.learned)
                metrics.update(books=len(books), seconds=round(time.monotonic() - batch_start, 3))
                s["last_network_batch"] = metrics
                log_event("live_network_batch", job_id=job.pk, **metrics)
                client.network.clear()
                s["card_price_hits"] += client.card_hits
                s["detail_cache_hits"] += client.detail_hits
                client.card_hits = client.detail_hits = 0
                timeouts = sum(
                    result[2] in {"Timeout", "ConnectTimeout", "ReadTimeout"}
                    for result in results.values()
                )
                if client.blocked.is_set() or timeouts >= 6:
                    s["requests"] += client.request_count
                    if getattr(client, "stop_statuses", []):
                        s["http_stop_counts"] = {
                            str(code): client.stop_statuses.count(code) for code in (403, 429, 503)
                        }
                    s["timeouts_in_stopped_batch"] = timeouts
                    s["backoff_on"] = timezone.localdate().isoformat()
                    s["rate_trial"] = os.getenv("KABAB_IRANKETAB_RATE_TRIAL", "")
                    s["next_delay"] = 1.0 if delay == 0.5 else 2.0
                    CatalogBotJob.objects.filter(pk=job.pk, status="running").update(summary=s)
                    raise ValueError("محدودیت یا تایم‌اوت ایران‌کتاب؛ توقف تا روز بعد و افزایش فاصله درخواست‌ها.")
                failed = [error for _row, _image, error in results.values() if error]
                unreliable = [e for e in failed if job.mode != Mode.REPAIR or e != "جلد در منبع پیدا نشد"]
                if len(results) >= 8 and len(unreliable) * 4 > len(results):
                    s["source_error_batch"] = dict(Counter(failed))
                    _JOB_CACHES.pop((job.pk, job.created_at, job.mode), None)
                    quarantine_live(job, s, books, client, started)
                    return s, False
                stock_brake = False
                if job.mode in {Mode.LIVE_STOCK, Mode.LIVE_BOTH}:
                    observations = [
                        int(row.stock_status not in {"موجود", "ناموجود"})
                        for row, _image, error in results.values() if not error
                    ]
                    s["unknown_stock"] += sum(observations)
                    for observation in observations:
                        window = (window + [observation])[-STOCK_WINDOW:]
                        stock_brake |= len(window) == STOCK_WINDOW and sum(window) > UNKNOWN_LIMIT
                    stock_brake |= len(observations) >= 8 and sum(observations) * 4 > len(observations)
                    if stock_brake:
                        s["brakes"] += 1
                        s["stock_window"] = []
                        s["unknown_stopped_batch"] = sum(observations)
                        _JOB_CACHES.pop((job.pk, job.created_at, job.mode), None)
                        quarantine_live(job, s, books, client, started)
                        return s, False
                    s["stock_window"] = window
                s["bad_streak"] = 0
                if started:
                    for key, status in (("available", "موجود"), ("unavailable", "ناموجود")):
                        s[key] = s.get(key, 0) + sum(
                            1 for row, _, error in results.values() if not error and row.stock_status == status
                        )
                evaluated = {}
                sales = {}
                observed_at = timezone.now()
                for book in books:
                    row, image, error = results.get(book.pk, (None, None, "کد تکراری"))
                    fields, notes = ({}, []) if error else changes(book, row, image, job.mode, nightly=bool(started))
                    evaluated[book.pk] = (image, error, fields, notes)
                    if fields and not job.preview and fields.keys() <= SALE_FIELDS:
                        sales[book.pk] = PendingBookChange(book, {
                            **fields, "last_seen_on_iranketab_at": observed_at, "consecutive_missed_runs": 0,
                        })
                applied_sales = apply_current_book_changes(Book, sales.values(), snapshot_fields=FIELDS)
                before_changed, before_errors = s["changed"], s["errors"]
                for book in books:
                    image, error, fields, notes = evaluated[book.pk]
                    s["cursor"] = book.pk
                    s["checked"] += 1
                    if not error:
                        if fields:
                            names = {"price": "قیمت", "stock": "موجودی"}
                            label = "، ".join(
                                f"{names[key]} از {getattr(book, key)} به {v}"
                                if key != "cover_url"
                                else "جلد جدید"
                                for key, v in fields.items()
                                if key in names or key == "cover_url"
                            )
                            if "source_work_code" in fields:
                                label = (label + "، " if label else "") + "نسخه به اثر مرتبط شد"
                            if "description" in fields:
                                label = (label + "، " if label else "") + "معرفی کتاب تکمیل شد"
                            if book.pk in sales:
                                if book.pk not in applied_sales:
                                    error = "تغییر هم‌زمان کتاب"
                            elif not job.preview:
                                try:
                                    if not save_change(book, fields, image):
                                        error = "تغییر هم‌زمان کتاب"
                                except OSError:
                                    error = "خطای ذخیره جلد"
                            if not error and fields:
                                s["changed"] += 1
                                s["updated"] += int(not job.preview)
                                for key, counter in (
                                    ("price", "prices"),
                                    ("stock", "stocks"),
                                    ("cover_url", "covers"),
                                    ("description", "descriptions"),
                                    ("source_work_code", "work_links"),
                                ):
                                    s[counter] += int(key in fields)
                                if len(s["examples"]) < 30:
                                    s["examples"].append(
                                        f"{book.code} · {book.title} · {label}"
                                    )
                        elif not notes:
                            s["unchanged"] += 1
                    if not error and not job.preview:
                        if job.mode != Mode.LIVE_DESC and book.pk not in applied_sales and (book.consecutive_missed_runs or fields):
                            _record_seen(book)
                        if job.mode == Mode.REPAIR and image is not None:
                            _record_cover_attempt(book, True)
                    elif error == "HTTP 404" and not job.preview and job.mode not in {Mode.REPAIR, Mode.LIVE_DESC}:
                        if _record_missed(book):
                            s["missed_zeroed"] += 1
                    if error and job.mode == Mode.REPAIR and not job.preview:
                        _record_cover_attempt(book, False)
                    if error or notes:
                        reason = error or "، ".join(notes)
                        s["errors" if error else "warnings"] += 1
                        if error:
                            s["error_counts"][error] = s["error_counts"].get(error, 0) + 1
                            if len(s["failed_codes"]) < 1000 and book.code not in s["failed_codes"]:
                                s["failed_codes"].append(book.code)
                        s["skipped"] += int(bool(error) or not fields)
                        if len(s["issues"]) < 30:
                            log.warning("IranKetab job=%s code=%s %s", job.pk, book.code, reason)
                            s["issues"].append(f"{book.code} · {reason}")
                s["requests"] += client.request_count
                client.request_count = 0
                s["circuit_state"] = client.breaker.state
                s["active_workers"] = client.concurrency.current
                if started and not job.preview:
                    Book.objects.filter(pk__in=[book.pk for book in books]).update(
                        last_iranketab_check_at=timezone.now(), iranketab_quarantined_at=None,
                    )
                CatalogBotJob.objects.filter(
                    pk=job.pk, status__in=["running", "failed", "paused"]
                ).update(summary=s)
                log_event(
                    "live_batch_done",
                    job_id=job.pk,
                    mode=job.mode,
                    checked=len(books),
                    changed=s["changed"] - before_changed,
                    failed=s["errors"] - before_errors,
                    prices_total=s["prices"],
                    stocks_total=s["stocks"],
                    warnings_total=s["warnings"],
                    cache_hits=s["detail_cache_hits"],
                    circuit=client.breaker.state,
                )
                if one_batch and s["checked"] < s["total"]:
                    return s, False
    finally:
        client.close()
    return s, True

