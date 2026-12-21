"""Read one edition at a time. Network threads never hold DB connections or locks."""

import hashlib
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
from urllib.parse import urljoin, urlsplit

import requests
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db.models import Count, Exists, F, OuterRef, Q
from django.utils import timezone
from PIL import Image, ImageOps

from scripts.catalog_bot.scraper import BASE_URL, catalog_user_agent, parse_book_page, fa_to_en_digits
from scripts.catalog_bot.edition_filter import is_signed_edition
from .book_cover_import import MAX_IMAGE_BYTES
from .catalog_bot import publisher_key
from .models import Book, CatalogBotJob, OrderItem, Publisher
from .iran_bulk import JobReadCache, MIN_PUBLISHER_BOOKS, fetch_publisher_prices, publisher_sources
from .templatetags.book_media import generate_thumbnail

log = logging.getLogger(__name__)
Mode = CatalogBotJob.Mode
LIVE = {Mode.REPAIR, Mode.LIVE_PRICE, Mode.LIVE_STOCK, Mode.LIVE_BOTH, Mode.LIVE_IMPORT}
NETWORK_MODES = LIVE | {Mode.FAST, Mode.REBUILD, Mode.LIVE_META, Mode.LIVE_COVERS}
STOCK_WINDOW = 128
UNKNOWN_LIMIT = STOCK_WINDOW // 4
FIELDS = ("pk", "code", "title", "isbn", "price", "sale_price", "stock", "cover_url", "publisher_id", "source_work_code")
_JOB_CACHES = OrderedDict()


def job_cache(job):
    key = (job.pk, job.created_at, job.mode)
    cache = _JOB_CACHES.setdefault(key, JobReadCache())
    _JOB_CACHES.move_to_end(key)
    while len(_JOB_CACHES) > 4:
        _JOB_CACHES.popitem(last=False)
    return cache


class Fetcher:
    rate_lock = threading.Lock()
    next_request = 0

    def __init__(self, delay):
        self.delay = delay
        self.request_count = 0
        self.local = threading.local()
        self.sessions = []
        self.blocked = threading.Event()
        self.stop_statuses = []
        self.cache = JobReadCache()
        self.card_hits = 0
        self.detail_hits = 0
        self.counter_lock = threading.Lock()

    def close(self):
        for session in self.sessions:
            session.close()

    def get(self, url, limit, *, headers=None, image=False, ajax=False):
        if not hasattr(self.local, "session"):
            self.local.session = requests.Session()
            self.local.session.headers["User-Agent"] = catalog_user_agent()
            self.sessions.append(self.local.session)
        original_path = urlsplit(url).path
        allowed_hosts = {"www.iranketab.ir", "iranketab.ir"}
        if image:
            allowed_hosts.add("img.iranketab.ir")
        for _ in range(5):
            parts = urlsplit(url)
            if parts.scheme != "https" or parts.netloc not in allowed_hosts:
                raise ValueError("نشانی خارج از ایران‌کتاب")
            with Fetcher.rate_lock:
                time.sleep(max(0, Fetcher.next_request - time.monotonic()))
                if self.blocked.is_set():
                    raise ValueError("توقف منبع")
                Fetcher.next_request = time.monotonic() + self.delay
            self.request_count += 1
            if ajax and not headers:
                headers = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json, text/html"}
            options = {"headers": headers} if headers else {}
            with self.local.session.get(
                url, timeout=(6, 18), stream=True, allow_redirects=False, **options
            ) as r:
                if r.is_redirect:
                    url = urljoin(url, r.headers["Location"])
                    continue
                if r.status_code in {403, 429, 503}:
                    self.stop_statuses.append(r.status_code)
                    self.blocked.set()
                if r.status_code == 404 and re.fullmatch(r"/book/[0-9]+", original_path):
                    if not re.fullmatch(re.escape(original_path) + r"(?:-[^/]+)?/?", parts.path):
                        raise ValueError("تغییر مسیر به صفحه‌ای دیگر با پاسخ 404")
                if r.status_code != 200:
                    raise ValueError(f"HTTP {r.status_code}")
                data = bytearray()
                for chunk in r.iter_content(65536):
                    data.extend(chunk)
                    if len(data) > limit:
                        raise ValueError("حجم بیش از حد")
                return bytes(data)
        raise ValueError("تغییر مسیر بیش از حد")

    def read(self, book, mode):
        try:
            if mode == Mode.LIVE_PRICE:
                card = self.cache.card(book.publisher_id, book.code)
                if card and publisher_key(book.title) == publisher_key(card.title):
                    with self.counter_lock:
                        self.card_hits += 1
                    return card, None, ""
            row = self.cache.detail(book.code) if mode != Mode.REPAIR else None
            if row is not None:
                with self.counter_lock:
                    self.detail_hits += 1
            else:
                for attempt in range(2):
                    try:
                        page = self.get(BASE_URL + "/book/" + book.code, 4_000_000).decode("utf-8")
                        break
                    except (requests.Timeout, requests.ConnectionError):
                        if attempt or self.blocked.is_set():
                            raise
                versions = parse_book_page(page)
                rows = [r for r in versions if r.code == book.code]
                if len(rows) != 1:
                    raise ValueError("نسخه یکتا پیدا نشد")
                row = rows[0]
                if mode != Mode.REPAIR:
                    self.cache.remember_details(versions)
            if not row.title or is_signed_edition(row.title):
                raise ValueError("نسخه یکتا پیدا نشد")

            def isbn(s):
                return re.sub(r"[^0-9X]", "", fa_to_en_digits(s).upper())

            if isbn(book.isbn) and isbn(row.isbn):
                if isbn(book.isbn) != isbn(row.isbn):
                    raise ValueError("اختلاف شابک")
            elif publisher_key(book.title) != publisher_key(row.title):
                raise ValueError("اختلاف عنوان")
            if mode != Mode.REPAIR:
                return row, None, ""
            if not row.image_url:
                raise ValueError("جلد در منبع پیدا نشد")
            raw = self.get(urljoin(BASE_URL, row.image_url), MAX_IMAGE_BYTES)
            return row, clean_cover(raw), ""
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
        return _encode_cover(data)
    except ValueError as exc:
        if not data.startswith(PNG_SIGNATURE) or str(exc) not in PNG_TEXT_LIMIT_ERRORS:
            raise
    return _encode_cover(_png_without_text(data))


def _encode_cover(data):
    with Image.open(BytesIO(data), formats=["JPEG", "WEBP", "PNG"]) as im:
        if im.width * im.height > 16_000_000 or min(im.size) < 40:
            raise ValueError("ابعاد نامعتبر جلد")
        out = BytesIO()
        ImageOps.exif_transpose(im).convert("RGB").save(out, "JPEG", quality=91)
        if out.tell() > MAX_IMAGE_BYTES:
            raise ValueError("جلد بزرگ‌تر از سقف مجاز")
        return out.getvalue()


def changes(book, row, image, mode):
    values, warnings = {}, []
    if mode == Mode.REPAIR:
        name = "book-covers/" + hashlib.sha256(image).hexdigest() + ".jpg"
        return {"cover_url": default_storage.url(name)}, warnings
    if mode == Mode.LIVE_BOTH and row.source_work_code and book.source_work_code != row.source_work_code:
        values["source_work_code"] = row.source_work_code
    if mode == Mode.LIVE_BOTH and not book.description.strip() and row.description.strip():
        values["description"] = row.description
    if mode in {Mode.LIVE_PRICE, Mode.LIVE_BOTH}:
        price = int(row.price) if re.fullmatch(r"[0-9]{1,10}", row.price) else 0
        if not 0 < price <= 2147483647:
            warnings.append("قیمت نامشخص")
        elif price < (book.sale_price or 0):
            warnings.append("قیمت کمتر از تخفیف دستی")
        elif book.price != price:
            values["price"] = price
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
            if book.stock:
                values["stock"] = 0
                values["last_stock_status_reason"] = "unknown"
            warnings.append("موجودی پس از بررسی صفحه اثر نامشخص بود")
        else:
            warnings.append("موجودی نامشخص یا فاقد قیمت")
    return values, warnings


def save_change(book, values, image):
    # Re-check all relevant values after the HTTP request, including checkout stock.
    checked_fields = FIELDS + (("description",) if "description" in values else ())
    current = Book.objects.filter(**{k: getattr(book, k) for k in checked_fields})
    if image is not None:
        name = "book-covers/" + hashlib.sha256(image).hexdigest() + ".jpg"
        if not default_storage.exists(name):
            name = default_storage.save(name, ContentFile(image))
        values["cover_url"] = default_storage.url(name)
        generate_thumbnail(name)
    return current.update(**values) == 1


def selection(job, summary):
    qs = Book.objects.filter(
        pk__gt=summary.get("cursor", 0), code__regex=r"^[0-9]{1,40}$"
    )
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
    if job.mode == Mode.REPAIR:
        qs = qs.filter(cover_url="")
    return qs.only(*FIELDS, "description").order_by("pk")


def _record_seen(book):
    Book.objects.filter(pk=book.pk, consecutive_missed_runs=book.consecutive_missed_runs).update(
        last_seen_on_iranketab_at=timezone.now(), consecutive_missed_runs=0
    )


def _record_missed(book):
    """Count at most one confirmed book-page 404 per local calendar date."""
    day = timezone.localdate()
    previous_day = book.last_iranketab_404_on
    if previous_day and previous_day >= day:
        return False
    missed = min(32767, book.consecutive_missed_runs + 1) if previous_day else 1
    values = {"consecutive_missed_runs": missed, "last_iranketab_404_on": day}
    if missed >= 3:
        values.update(stock=0, last_stock_status_reason="not_seen_3_days")
    updated = Book.objects.filter(
        pk=book.pk, code=book.code, stock=book.stock,
        consecutive_missed_runs=book.consecutive_missed_runs,
        last_iranketab_404_on=previous_day,
    ).update(**values)
    return bool(updated and missed >= 3 and book.stock)


def _record_cover_attempt(book, success):
    Book.objects.filter(pk=book.pk).update(
        cover_download_attempts=0 if success else book.cover_download_attempts + 1,
        last_cover_attempt_at=timezone.now(),
    )


def nightly_selection(qs, started):
    recent = OrderItem.objects.filter(
        book_id=OuterRef("pk"), order__created_at__gte=started - timedelta(days=30)
    )
    return (
        qs.annotate(recently_ordered=Exists(recent))
        .filter(Q(last_iranketab_check_at__isnull=True) | Q(last_iranketab_check_at__lt=started))
        .filter(
            Q(stock__gt=0) | Q(recently_ordered=True)
            | Q(last_iranketab_check_at__isnull=True)
            | Q(last_iranketab_check_at__lte=started - timedelta(days=7))
        )
        .alias(priority=Q(stock__gt=0) | Q(recently_ordered=True))
        .order_by("-priority", F("last_iranketab_check_at").asc(nulls_first=True), "pk")
    )


def run_live(job, workers=3, delay=1, one_batch=False):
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
    ):
        s.setdefault(key, 0)
    s.setdefault("examples", [])
    s.setdefault("issues", [])
    s.setdefault("failed_codes", [])
    s.setdefault("error_counts", {})
    started = datetime.fromisoformat(s["nightly_started"]) if s.get("nightly_started") else None
    qs = selection(job, {} if started else s)
    if started:
        qs = nightly_selection(qs, started)
    if "total" not in s:
        s["last_pk"] = qs.order_by("-pk").values_list("pk", flat=True).first() or 0
        s["total"] = min(qs.count(), s.get("limit") or 10**12)
        if s.get("codes"):
            s["missing_codes"] = sorted(
                set(s["codes"]) - set(qs.values_list("code", flat=True))
            )
    qs = qs.filter(pk__lte=s["last_pk"])
    window = s.get("stock_window", [])
    client = Fetcher(delay)
    client.cache = job_cache(job)
    bulk_price = job.mode == Mode.LIVE_PRICE and not started and not s.get("codes") and not s.get("limit")
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            while s["checked"] < s["total"]:
                if started and timezone.now() >= started + timedelta(hours=20):
                    s["budget_exhausted"] = True
                    break
                if not CatalogBotJob.objects.filter(
                    pk=job.pk, status="running"
                ).exists():
                    break
                books = list(
                    (qs if started else qs.filter(pk__gt=s.get("cursor", 0)))[
                        : min(16, s["total"] - s["checked"])
                    ]
                )
                if not books:
                    break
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
                            cards = fetch_publisher_prices(client, source, count)
                            client.cache.remember_cards(publisher_id, cards)
                        except (ValueError, OSError, requests.RequestException) as exc:
                            log.warning("Publisher price crawl failed; using details: %s", exc)
                        break
                futures = {
                    b.pk: pool.submit(client.read, b, job.mode)
                    for b in books
                    if b.code not in duplicates
                }
                results = {pk: future.result() for pk, future in futures.items()}
                s["card_price_hits"] += client.card_hits
                s["detail_cache_hits"] += client.detail_hits
                client.card_hits = client.detail_hits = 0
                timeouts = sum(
                    result[2] in {"Timeout", "ConnectTimeout", "ReadTimeout"}
                    for result in results.values()
                )
                if client.blocked.is_set() or timeouts >= 6:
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
                if len(results) >= 8 and len(failed) * 4 > len(results) and any(error != "HTTP 404" for error in failed):
                    s["source_error_batch"] = dict(Counter(failed))
                    _JOB_CACHES.pop((job.pk, job.created_at, job.mode), None)
                    CatalogBotJob.objects.filter(pk=job.pk, status="running").update(summary=s)
                    raise ValueError("خطای فراگیر منبع یا تغییر ساختار؛ دسته بدون تغییر متوقف شد و قابل ادامه است.")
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
                        CatalogBotJob.objects.filter(pk=job.pk, status="running").update(summary=s)
                        raise ValueError("ترمز ایمنی: موجودی بیش از ۲۵٪ نتایج اخیر نامشخص است؛ این دسته بدون تغییر متوقف شد.")
                    s["stock_window"] = window
                before_changed, before_errors = s["changed"], s["errors"]
                for book in books:
                    row, image, error = (
                        results[book.pk]
                        if book.pk in results
                        else (None, None, "کد تکراری")
                    )
                    s["cursor"] = book.pk
                    s["checked"] += 1
                    fields, notes = {}, []
                    if not error:
                        fields, notes = changes(book, row, image, job.mode)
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
                            if not job.preview:
                                try:
                                    if not save_change(book, fields, image):
                                        error = "تغییر هم‌زمان کتاب"
                                except OSError:
                                    error = "خطای ذخیره جلد"
                            if not error:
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
                        _record_seen(book)
                        if job.mode == Mode.REPAIR and image is not None:
                            _record_cover_attempt(book, True)
                    elif error == "HTTP 404" and not job.preview and job.mode != Mode.REPAIR:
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
                        log.warning(
                            "IranKetab job=%s code=%s %s", job.pk, book.code, reason
                        )
                        if len(s["issues"]) < 30:
                            s["issues"].append(f"{book.code} · {reason}")
                if started and not job.preview:
                    Book.objects.filter(pk__in=[book.pk for book in books]).update(
                        last_iranketab_check_at=timezone.now()
                    )
                CatalogBotJob.objects.filter(
                    pk=job.pk, status__in=["running", "failed"]
                ).update(summary=s)
                log.info(
                    "IranKetab job=%s checked=%s changed=%s failed=%s",
                    job.pk, len(books), s["changed"] - before_changed, s["errors"] - before_errors,
                )
                if one_batch and s["checked"] < s["total"]:
                    return s, False
    finally:
        client.close()
    return s, True

