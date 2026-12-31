"""Refresh existing IranKetab editions without changing the catalog queue."""

import json
import os
import re
import time
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from itertools import islice
from urllib.parse import urlencode

import requests
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, Exists, F, OuterRef, Q
from django.utils import timezone

from scripts.catalog_bot.scraper import BASE_URL, parse_book_page, parse_publisher_api_items
from store.catalog_bot import catalog_worker_lock, publisher_key
from store.catalog_source_state import record_source_block, source_blocked_today
from store.iran_bulk import MAX_CARD_PAGES, PUBLISHER_API_PAGE_SIZE, publisher_sources
from store.iran_engine import DEFAULT_PAGE_BYTES, PendingBookChange, apply_current_book_changes
from store.iran_live import NETWORK_MODES, Fetcher, Mode, _record_missed, changes, validate_edition
from store.models import Book, CatalogBotJob, OrderItem

PAGES_PER_BATCH = 24
BOOK_FIELDS = (
    "pk", "code", "title", "isbn", "price", "sale_price", "stock", "publisher_id",
    "last_iranketab_check_at", "last_seen_on_iranketab_at", "last_stock_status_reason",
    "consecutive_missed_runs", "last_iranketab_404_on",
)


def due_books(books, options):
    if options["codes"]:
        return books.order_by("pk")
    now = timezone.now()
    recent = OrderItem.objects.filter(book_id=OuterRef("pk"), order__created_at__gte=now - timedelta(days=30))
    important = Q(stock__gt=0) | Q(recently_ordered=True)
    unchecked = Q(last_iranketab_check_at__isnull=True)
    due = important & (unchecked | Q(last_iranketab_check_at__lt=now - timedelta(hours=options["fresh_hours"])))
    if options["all"]:
        due |= ~important & (unchecked | Q(last_iranketab_check_at__lt=now - timedelta(days=options["rest_days"])))
    return (
        books.alias(recently_ordered=Exists(recent), important=important)
        .filter(due)
        .order_by("-important", F("last_iranketab_check_at").asc(nulls_first=True), "pk")
    )


def work_key(code, work_code):
    return work_code if re.fullmatch(r"[0-9]{1,40}", work_code or "") else code


def parse_listing(text, page):
    payload = json.loads(text)
    if (
        not isinstance(payload, dict) or payload.get("isSuccess") is False
        or not isinstance(payload.get("items"), list) or payload.get("pageIndex") not in (None, page)
    ):
        raise ValueError("پاسخ فهرست ناشر معتبر نیست")
    prices, cards, total, size = parse_publisher_api_items(payload)
    if total is None or not size:
        raise ValueError("صفحه‌بندی فهرست ناشر معتبر نیست")
    last = (total + size - 1) // size
    if last > MAX_CARD_PAGES or (last >= page and not payload["items"]):
        raise ValueError("تعداد صفحه‌های فهرست ناشر معتبر نیست")
    works = {
        card["code"]: match[1]
        for card in cards if (match := re.match(r"/book/([0-9]{1,40})(?:[-/#?]|$)", card["url"]))
    }
    return prices, works, last


class Command(BaseCommand):
    help = "به‌روزرسانی سریع قیمت و موجودی ایران‌کتاب. حالت پیش‌فرض پیش‌نمایش است."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--all", action="store_true", help="بررسی نوبتی کتاب‌های ناموجود")
        parser.add_argument("--prices-only", action="store_true", help="فقط قیمت نسخه‌های موجود")
        parser.add_argument("--codes", nargs="+")
        parser.add_argument("--limit", type=int, help="سقف تعداد کتاب‌های انتخاب‌شده")
        parser.add_argument("--max-hours", type=float)
        parser.add_argument("--delay", type=float, default=os.getenv("KABAB_IRANKETAB_DELAY", "1"))
        parser.add_argument("--workers", type=int, default=3)
        parser.add_argument("--fresh-hours", type=float, default=12)
        parser.add_argument("--rest-days", type=float, default=7)

    def handle(self, *args, **options):
        if options["all"] and options["prices_only"]:
            raise CommandError("--all و --prices-only را جداگانه اجرا کنید.")
        if (
            not 1 <= options["workers"] <= 4 or not 0.25 <= options["delay"] <= 5
            or options["limit"] is not None and options["limit"] < 1
            or options["max_hours"] is not None and not 0 < options["max_hours"] <= 24
            or not 0 < options["fresh_hours"] <= 8760 or not 0 < options["rest_days"] <= 365
            or any(not re.fullmatch(r"[0-9]{1,40}", code) for code in options["codes"] or [])
        ):
            raise CommandError("سقف، زمان، فاصله، کد یا تعداد پردازشگر خارج از محدودهٔ مجاز است.")

        with catalog_worker_lock() as locked:
            if not locked:
                raise CommandError("پردازشگر کاتالوگ در حال کار است.")
            try:
                blocked = source_blocked_today()
            except ValueError as exc:
                raise CommandError(str(exc)) from exc
            if blocked or CatalogBotJob.objects.filter(summary__backoff_on=timezone.localdate().isoformat()).exists():
                raise CommandError("درخواست‌های ایران‌کتاب تا فردا متوقف هستند.")
            if CatalogBotJob.objects.filter(status__in=["queued", "running"], mode__in=NETWORK_MODES).exists():
                raise CommandError("اجرای ربات قبلی در صف یا در حال کار است.")
            self.run_sync(options)

    def run_sync(self, options):
        self.apply = options["apply"]
        self.prices_only = options["prices_only"]
        self.deadline = time.monotonic() + options["max_hours"] * 3600 if options["max_hours"] else None
        self.total = Counter()
        self.quarantine_error = None
        self.bad_streak = 0
        self.examples = []
        self.client = Fetcher(options["delay"])
        books = Book.objects.bot_candidates().filter(code__regex=r"^[0-9]{1,40}$", bot_sync_locked=False)
        if options["codes"]:
            books = books.filter(code__in=options["codes"])
        try:
            with ThreadPoolExecutor(max_workers=options["workers"]) as pool:
                self.pool = pool
                if self.prices_only:
                    for rows in self.price_candidates(books, options["limit"]):
                        self.check_books(rows)
                else:
                    rows = due_books(books, options).values_list("pk", "code", "source_work_code")
                    self.check_books(rows[:options["limit"]])
                if self.quarantine_error:
                    raise CommandError(self.quarantine_error)
        finally:
            self.client.close()
            self.report()

    def timed_out(self):
        return self.deadline is not None and time.monotonic() >= self.deadline

    def fetch(self, url, parse, **options):
        if self.timed_out():
            return None, "مهلت اجرا تمام شد"
        try:
            return parse(self.client.get(url, DEFAULT_PAGE_BYTES, **options).decode("utf-8")), ""
        except ValueError as exc:
            return None, str(exc)
        except (OSError, requests.RequestException) as exc:
            return None, type(exc).__name__

    def stop_if_blocked(self):
        if self.client.blocked.is_set():
            record_source_block()
            raise CommandError("ایران‌کتاب درخواست‌ها را محدود کرد؛ ادامهٔ اجرا متوقف شد.")

    def listing(self, task):
        brand, page = task
        query = urlencode({"Id": brand, "page": page, "pageSize": PUBLISHER_API_PAGE_SIZE})
        return self.fetch(f"{BASE_URL}/brand/filter?{query}", lambda text: parse_listing(text, page), ajax=True)

    def price_candidates(self, books, limit):
        sources = publisher_sources(publisher_key)
        wanted = defaultdict(lambda: defaultdict(list))
        rows = books.filter(stock__gt=0).order_by("pk").values_list(
            "pk", "code", "source_work_code", "price", "publisher__name"
        )
        for pk, code, work, price, publisher in rows[:limit].iterator(chunk_size=512):
            source = sources.get(publisher_key(publisher or ""))
            if source:
                wanted[source[0]][code].append((pk, work, price))
                self.total["wanted"] += 1
            else:
                self.total["unmapped"] += 1
        queue = deque((brand, 1) for brand in wanted)
        pending = []
        while queue and not self.timed_out():
            batch = [queue.popleft() for _ in range(min(len(queue), PAGES_PER_BATCH))]
            results = list(self.pool.map(self.listing, batch))
            self.stop_if_blocked()
            failures = sum(bool(error) for _, error in results)
            self.total["failed"] += failures
            if len(batch) >= 8 and failures * 4 > len(batch):
                raise CommandError("بیش از ۲۵٪ صفحه‌های فهرست ناشر خطا داشتند.")
            for (brand, page), (result, error) in zip(batch, results):
                if error:
                    continue
                prices, works, last = result
                for code in prices.keys() & wanted[brand].keys():
                    if not prices[code].price:
                        continue
                    for pk, work, price in wanted[brand].pop(code):
                        self.total["found"] += 1
                        if int(prices[code].price) != price:
                            pending.append((pk, code, works.get(code) or work))
                            self.total["differs"] += 1
                if wanted[brand] and page < last:
                    queue.append((brand, page + 1))
            if len(pending) >= PAGES_PER_BATCH:
                yield pending
                pending = []
        if pending:
            yield pending

    def check_books(self, rows):
        groups = {}
        for pk, code, work in rows:
            groups.setdefault(work_key(code, work), []).append((pk, code))
        tasks = iter(groups.items())
        while not self.timed_out():
            batch = dict(islice(tasks, PAGES_PER_BATCH))
            if not batch:
                break
            self.check_pages(batch)

    def quarantine(self, batch, reason):
        self.bad_streak += 1
        self.quarantine_error = reason
        self.stderr.write(f"{reason} | {list(batch)}")
        if self.bad_streak >= 3:
            raise CommandError(reason)

    def read_page(self, code):
        return self.fetch(
            f"{BASE_URL}/book/{code}", lambda text: parse_book_page(text, include_description=False)
        )

    def check_pages(self, batch):
        pks = [pk for selected in batch.values() for pk, _ in selected]
        # Snapshot before HTTP so a checkout or editor update wins over stale observations.
        books = Book.objects.filter(bot_sync_locked=False).only(*BOOK_FIELDS).in_bulk(pks)
        duplicates = set(
            Book.objects.filter(code__in={book.code for book in books.values()}).order_by()
            .values("code").annotate(copies=Count("pk")).filter(copies__gt=1).values_list("code", flat=True)
        )
        pages = dict(zip(batch, self.pool.map(self.read_page, batch)))
        self.stop_if_blocked()
        broken = sum(error != "HTTP 404" and (bool(error) or not rows) for rows, error in pages.values())
        gone = sum(error == "HTTP 404" for _, error in pages.values())
        if len(pages) >= 8 and (broken * 4 > len(pages) or gone * 2 > len(pages)):
            return self.quarantine(batch, "خطای گسترده در صفحه‌های کتاب؛ تغییرهای این دسته ثبت نشد.")

        pending, missing = [], []
        unknown = checked = 0
        observed_at = timezone.now()
        for work, (rows, error) in pages.items():
            editions = defaultdict(list)
            for row in rows or ():
                editions[row.code].append(row)
            for pk, code in batch[work]:
                book = books.get(pk)
                if book is None or book.code != code or self.prices_only and not book.stock:
                    continue
                self.total["checked"] += 1
                if code in duplicates:
                    self.total["mismatch"] += 1
                elif error == "HTTP 404" and work == code:
                    self.total["missing"] += 1
                    missing.append(book)
                elif error:
                    self.total["network"] += 1
                else:
                    matched = editions.get(code, ())
                    if len(matched) != 1:
                        self.total["mismatch"] += 1
                        continue
                    row = matched[0]
                    try:
                        validate_edition(book, row)
                    except ValueError:
                        self.total["mismatch"] += 1
                        continue
                    checked += 1
                    if row.stock_status not in {"موجود", "ناموجود"}:
                        unknown += 1
                        self.total["unknown"] += 1
                    fields = self.book_changes(book, row, observed_at)
                    if fields:
                        pending.append(PendingBookChange(book, fields))
        if checked >= 8 and unknown * 4 > checked:
            return self.quarantine(batch, "موجودی بیش از ۲۵٪ نسخه‌ها نامشخص بود؛ این دسته ذخیره نشد.")
        self.bad_streak = 0

        if self.apply:
            applied = apply_current_book_changes(Book, pending, touch_checked_at=False)
            pending = [item for item in pending if item.book.pk in applied]
            if not self.prices_only:
                for book in missing:
                    if _record_missed(book, mark_checked=True):
                        self.total["off"] += 1
        for item in pending:
            self.count_change(item)

    def book_changes(self, book, row, observed_at):
        if self.prices_only:
            return changes(book, row, None, Mode.LIVE_PRICE)[0] if row.stock_status == "موجود" else {}
        fields = changes(book, row, None, Mode.LIVE_PRICE)[0] if row.stock_status == "موجود" else {}
        if row.stock_status == "موجود" and not book.stock and fields.get("price", book.price) > 0:
            fields.update(stock=1, last_stock_status_reason="explicit")
        elif row.stock_status == "ناموجود" and book.stock:
            fields.update(stock=0, last_stock_status_reason="explicit")
        elif row.stock_status not in {"موجود", "ناموجود"} and book.stock:
            fields.update(stock=0, last_stock_status_reason="unknown")
        fields.update(
            last_iranketab_check_at=observed_at, last_seen_on_iranketab_at=observed_at, consecutive_missed_runs=0
        )
        return fields

    def count_change(self, item):
        book, fields = item.book, item.fields
        parts = []
        if "stock" in fields:
            self.total["on" if fields["stock"] else "off"] += 1
            parts.append(f"موجودی از {book.stock} به {fields['stock']}")
        if "price" in fields:
            self.total["price"] += 1
            parts.append(f"قیمت از {book.price} به {fields['price']}")
        if parts and len(self.examples) < 20:
            self.examples.append(f"{book.code} · {book.title} · " + " · ".join(parts))

    def report(self):
        total = self.total
        for example in self.examples:
            self.stdout.write(example)
        if self.prices_only:
            self.stdout.write(
                f"فهرست ناشرها: پیدا شد {total['found']} از {total['wanted']} · قیمت متفاوت {total['differs']} · "
                f"صفحهٔ ناموفق {total['failed']} · {total['unmapped']} کتاب ناشرِ شناخته‌شده ندارند"
            )
        self.stdout.write(
            f"بررسی‌شده {total['checked']} · درخواست {self.client.request_count} · ناموجود شد {total['off']} · "
            f"موجود شد {total['on']} · قیمت عوض شد {total['price']} · پیدا نشد (404) {total['missing']} · "
            f"نامنطبق {total['mismatch']} · خطای شبکه {total['network']} · موجودی نامشخص {total['unknown']}"
        )
        if self.timed_out():
            self.stdout.write("زمان تعیین‌شده تمام شد.")
        if not self.apply:
            self.stdout.write("پیش‌نمایش بود؛ قیمت و موجودی ذخیره نشد.")
