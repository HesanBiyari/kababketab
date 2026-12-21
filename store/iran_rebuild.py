"""Resume a full IranKetab crawl at edition, listing, and cleanup boundaries."""

import hashlib
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode, urljoin, quote

import requests
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import connection, transaction
from django.utils import timezone
from PIL import Image

from scripts.catalog_bot.edition_filter import is_signed_edition
from scripts.catalog_bot.scraper import (
    BASE_URL, fa_to_en_digits, make_soup, parse_book_page, parse_publisher_api_items, parse_publisher_cards, parse_last_page, to_int,
)
from .book_cover_import import MAX_IMAGE_BYTES
from .book_csv_import import _named_object, _unique_slug
from .catalog_bot import publisher_key
from .iran_fast import PUBLISHERS, parse_cards
from .iran_live import Fetcher, Mode, clean_cover, job_cache, selection
from .iran_engine import ResourceProfile
from .models import Author, Book, CatalogBotJob, Category, Publisher
from .templatetags.book_media import generate_thumbnail


log = logging.getLogger(__name__)
BATCH_SIZE = 16
PAGE_BYTES = 4_000_000
LEGACY_CODES = r"^(QQ|CH|GB)-[0-9]+$"
STOCKS = {"موجود", "ناموجود"}
QUICK_MODES = {Mode.FAST, Mode.LIVE_PRICE, Mode.LIVE_STOCK}
REBUILD_MODES = QUICK_MODES | {Mode.REBUILD, Mode.LIVE_META, Mode.LIVE_COVERS}
TEXT_FIELDS = {
    "title": ("title", 240), "title_latin": ("latin_title", 240),
    "translator": ("translator", 160), "isbn": ("isbn", 32),
    "format_size": ("cut", 60), "cover_type": ("cover_type", 60),
    "description": ("description", None),
}
NUMBER_FIELDS = {
    "pages": ("pages", 2_147_483_647),
    "publication_year": ("publish_year", 32767),
    "publication_year_gregorian": ("publish_year_gregorian", 32767),
    "edition_number": ("print_series", 32767), "volume_count": ("volumes", 32767),
}
COUNTERS = (
    "checked", "verified", "new_candidates", "created", "changed", "updated", "unchanged", "prices", "stocks",
    "covers", "descriptions", "work_links", "unknown_stock", "errors", "warnings", "failed_batches", "requests",
    "seconds", "legacy_candidates", "legacy_disabled", "legacy_deleted",
)
FETCH_ERRORS = (ValueError, OSError, requests.RequestException, Image.DecompressionBombError)


def source_text(client, url, *, ajax=False):
    headers = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"} if ajax else None
    content = client.get(url, PAGE_BYTES, headers=headers).decode("utf-8")
    if "Checking your browser before accessing" in content:
        client.blocked.set()
        raise ValueError("ایران‌کتاب صفحهٔ بررسی مرورگر برگرداند.")
    return content


def listing_page(client, publisher, page):
    query = urlencode({"Id": publisher["number"], "page": page, "pageSize": 100})
    try:
        payload = json.loads(source_text(client, f"{BASE_URL}/brand/filter?{query}", ajax=True))
        if not isinstance(payload, dict) or payload.get("isSuccess") is False:
            raise ValueError("پاسخ فهرست ایران‌کتاب ناموفق بود.")
        size, total = payload.get("pageSize"), payload.get("totalItems")
        if payload.get("pageIndex") not in (None, page):
            raise ValueError("صفحه‌بندی فهرست ایران‌کتاب قابل تأیید نبود.")
        # Priority 1: Structured JSON items (pageSize=100, zero HTML parsing overhead).
        if isinstance(payload.get("items"), list) and (payload.get("items") or total == 0):
            api_rows, api_cards, api_total, api_size = parse_publisher_api_items(payload)
            if not api_cards and api_total:
                raise ValueError("فهرست ایران‌کتاب برای ناشر کارت قابل خواندن نداشت.")
            if api_total is not None and api_size is not None:
                last = max(1, (api_total + api_size - 1) // api_size)
            elif api_cards:
                last = page + 1
            else:
                raise ValueError("پایان فهرست ایران‌کتاب قابل تأیید نبود.")
            return api_cards, api_rows, last
        # Priority 2: Legacy HTML fragment inside payload["html"].
        fragment = payload.get("html")
        if (payload.get("isSuccess") is not True or type(size) is not int or size <= 0
                or type(total) is not int or total < 0 or (total and not isinstance(fragment, str))):
            raise ValueError("صفحه‌بندی فهرست ایران‌کتاب قابل تأیید نبود.")
        soup = make_soup(fragment or "")
        cards = [c for c in parse_publisher_cards(soup) if re.fullmatch(r"[0-9]{1,40}", c["code"])]
        if not cards and total:
            raise ValueError("فهرست ایران‌کتاب برای ناشر کارت قابل خواندن نداشت.")
        return cards, dict(parse_cards(soup)), max(1, (total + size - 1) // size)
    except FETCH_ERRORS:
        if client.blocked.is_set():
            raise
    number = str(publisher["number"])
    slug = str(publisher.get("slug") or number)
    if slug != number and not slug.startswith(number + "-"):
        slug = number + "-" + slug
    soup = make_soup(source_text(client, f"{BASE_URL}/publisher/{quote(slug, safe='')}?page={page}"))
    grid = soup.select_one("#lv_brand_products")
    active = soup.select_one(".paging-item.active[data-page-index]")
    if grid is None or (page > 1 and (active is None or active.get("data-page-index") != str(page))):
        raise ValueError("صفحه جایگزین ناشر قابل تأیید نبود.")
    cards = [c for c in parse_publisher_cards(grid) if re.fullmatch(r"[0-9]{1,40}", c["code"])]
    if not cards:
        raise ValueError("صفحه ناشر فاقد کارت خوانا است.")
    return cards, dict(parse_cards(grid)), max(page, parse_last_page(soup))


def read_edition(client, code, path, mode, listing_price=""):
    try:
        cached = client.cache.detail(code)
        if cached is not None:
            matches = [cached]
        else:
            for attempt in range(2):
                try:
                    page = source_text(client, BASE_URL + path)
                    break
                except (requests.Timeout, requests.ConnectionError):
                    if attempt or client.blocked.is_set():
                        raise
            rows = parse_book_page(page, include_description=True)
            matches = [row for row in rows if row.code == code]
            if len(matches) == 1:
                client.cache.remember_details(rows)
        if len(matches) != 1 or not matches[0].title or is_signed_edition(matches[0].title):
            return None, "", None, "نسخهٔ یکتا پیدا نشد"
    except FETCH_ERRORS as exc:
        return None, "", None, str(exc) if type(exc) is ValueError else type(exc).__name__

    row = matches[0]
    if mode in QUICK_MODES or mode == Mode.LIVE_META:
        if listing_price and row.stock_status == "موجود" and not row.price:
            row.price = listing_price
        return row, "", None, ""
    if not row.image_url:
        return row, "", None, "جلد پیدا نشد"
    cover_source = urljoin(BASE_URL + "/", row.image_url)
    if len(cover_source) > 800:
        return row, "", None, "نشانی جلد بیش از اندازه بلند است"
    try:
        image = clean_cover(client.get(cover_source, MAX_IMAGE_BYTES, image=True))
    except FETCH_ERRORS:
        return row, cover_source, None, "جلد خوانده نشد"
    return row, cover_source, image, ""


def same_edition(book, row):
    def isbn(value):
        return re.sub(r"[^0-9X]", "", fa_to_en_digits(value).upper())

    left, right = isbn(book.isbn), isbn(row.isbn)
    if left and right:
        return left == right
    return publisher_key(book.title) == publisher_key(row.title)


def positive(value, maximum):
    parsed = to_int(value)
    return parsed if parsed is not None and 0 < parsed <= maximum else None


def store_cover(image):
    name = f"book-covers/{hashlib.sha256(image).hexdigest()}.jpg"
    if not default_storage.exists(name):
        name = default_storage.save(name, ContentFile(image))
        generate_thumbnail(name)
    return default_storage.url(name)


def save_edition(code, row, image, job, *, allow_create, before=None, observed_at=None):
    matches = list(Book.objects.select_for_update().filter(code=code).order_by("pk")[:2])
    if len(matches) > 1 or (matches and not same_edition(matches[0], row)):
        return None, (), "کد تکراری یا اختلاف شابک/عنوان"
    new = not matches
    if new and not allow_create:
        return None, (), "کتاب از کاتالوگ فروشگاه حذف شده یا منطبق نیست"
    preview = job.preview
    mode = job.mode
    metadata = mode in {Mode.REBUILD, Mode.LIVE_META}
    sync_stock = mode in {Mode.REBUILD, Mode.FAST, Mode.LIVE_STOCK}
    sync_price = mode in {Mode.REBUILD, Mode.FAST, Mode.LIVE_PRICE}
    book = matches[0] if matches else Book(code=code, price=0, stock=0)

    if not new and (sync_stock or sync_price):
        current = (book.price, book.sale_price, book.stock)
        if ((before is not None and current != before)
                or (observed_at and book.last_iranketab_check_at
                    and book.last_iranketab_check_at > observed_at)):
            return None, (), "تغییر هم‌زمان کتاب"

    values = {}
    for model_field, (source_field, maximum) in (TEXT_FIELDS.items() if metadata else ()):
        text = getattr(row, source_field)
        if text and not (model_field == "description" and not new and book.description.strip()):
            values[model_field] = text[:maximum]
    for model_field, (source_field, maximum) in (NUMBER_FIELDS.items() if metadata else ()):
        value = positive(getattr(row, source_field), maximum)
        if value is not None:
            values[model_field] = value

    if row.source_work_code:
        values["source_work_code"] = row.source_work_code
    if row.description and not book.description.strip() and mode != Mode.LIVE_COVERS:
        values["description"] = row.description
    price = positive(row.price, 2_147_483_647) if row.stock_status == "موجود" or mode == Mode.LIVE_PRICE else None
    if sync_price and price is not None:
        values["price"] = price
        if book.sale_price is not None and book.sale_price > price:
            values["sale_price"] = None
    if sync_stock and row.stock_status == "ناموجود":
        values.update(stock=0, last_stock_status_reason="explicit")
    elif sync_stock and row.stock_status not in STOCKS:
        values.update(stock=0, last_stock_status_reason="unknown")
    elif sync_stock and row.stock_status == "موجود" and (values.get("price", book.price) > 0):
        values.update(stock=max(1, book.stock), last_stock_status_reason="explicit")
    values = {key: value for key, value in values.items() if getattr(book, key) != value}
    diffs = set(values) - {"last_stock_status_reason"}
    for model_field, model, name in (("author", Author, row.author), ("publisher", Publisher, row.publisher)):
        if metadata and name:
            name = name[:160]
            current = getattr(book, model_field)
            if not current or current.name != name:
                diffs.add(model_field)
                if not preview:
                    values[model_field] = _named_object(model, name)

    categories = {name.strip()[:120] for name in re.split(r"[,،]", row.genres) if name.strip()} if metadata else set()
    if categories and (new or set(book.categories.values_list("name", flat=True)) != categories):
        diffs.add("categories")
    if image is not None:
        digest = hashlib.sha256(image).hexdigest()
        cover_url = default_storage.url(f"book-covers/{digest}.jpg")
        if book.cover_url != cover_url:
            diffs.add("cover_url")
            if not preview:
                values["cover_url"] = store_cover(image)

    notice = ""
    if sync_stock and row.stock_status not in STOCKS:
        notice = "موجودی نامشخص"
    elif mode == Mode.LIVE_PRICE and price is None:
        notice = "قیمت پشت جلد نامشخص"
    elif row.stock_status == "موجود" and (
        (sync_price and price is None) or (sync_stock and values.get("price", book.price) <= 0)
    ):
        notice = "موجودی صریح با قیمت نامعتبر"

    if not preview and (new or diffs):
        if new:
            book.slug = _unique_slug(Book, row.title)
        for key, value in values.items():
            setattr(book, key, value)
        book.last_seen_on_iranketab_at = timezone.now()
        tracking = {"last_seen_on_iranketab_at", "last_iranketab_404_on", "consecutive_missed_runs"}
        book.last_iranketab_404_on = None
        book.consecutive_missed_runs = 0
        if sync_stock or sync_price:
            book.last_iranketab_check_at = book.last_seen_on_iranketab_at
            tracking.add("last_iranketab_check_at")
        if new:
            book.save()
        else:
            book.save(update_fields=set(values) | tracking)
        if "categories" in diffs:
            book.categories.set([_named_object(Category, name) for name in sorted(categories)])

    return new, diffs, notice


def maybe_log_issue(summary, code, message):
    if message and len(summary["issues"]) < 30:
        summary["issues"].append(f"{code} · {message}")


def process_editions(results, summary, job, *, allow_create=False, publisher_name="", snapshots=None, observed_at=None):
    summary.setdefault("failed_codes", [])
    summary.setdefault("error_counts", {})
    def failure(code, reason):
        summary["errors"] += 1
        if code not in summary["failed_codes"] and len(summary["failed_codes"]) < 1000:
            summary["failed_codes"].append(code)
        summary["error_counts"][reason] = summary["error_counts"].get(reason, 0) + 1
        maybe_log_issue(summary, code, reason)
    for code, (row, _cover_source, image, warning) in results:
        summary["checked"] += 1
        if not row or (publisher_name and publisher_key(row.publisher) != publisher_key(publisher_name)):
            failure(code, warning or "اختلاف ناشر نسخه")
            continue
        new, diffs, notice = save_edition(
            code, row, image, job, allow_create=allow_create,
            before=(snapshots or {}).get(code), observed_at=observed_at,
        )
        if new is None:
            failure(code, notice)
            continue
        summary["unknown_stock"] += int(job.mode in {Mode.REBUILD, Mode.FAST, Mode.LIVE_STOCK} and row.stock_status not in STOCKS)
        summary["verified"] += int(not notice and (job.mode != Mode.LIVE_COVERS or not warning))
        summary["new_candidates"] += int(new)
        summary["created"] += int(new and not job.preview)
        summary["changed"] += int(not new and bool(diffs))
        summary["updated"] += int(not job.preview and not new and bool(diffs))
        summary["unchanged"] += int(not new and not diffs)
        summary["prices"] += int("price" in diffs)
        summary["stocks"] += int("stock" in diffs)
        summary["covers"] += int("cover_url" in diffs)
        summary["descriptions"] += int("description" in diffs)
        summary["work_links"] += int("source_work_code" in diffs)
        if warning or notice:
            summary["warnings"] += 1
            maybe_log_issue(summary, code, "، ".join(filter(None, (notice, warning))))


def fetch_editions(client, workers, targets, mode):
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda target: read_edition(client, *target[:2], mode, *target[2:]), targets))
    if client.blocked.is_set():
        raise ValueError("دریافت از ایران‌کتاب به دلیل محدودیت متوقف شد.")
    return list(zip((target[0] for target in targets), results))


def run_rebuild(job, workers, delay, *, backup_verified=False):
    started = time.monotonic()
    summary = dict(job.summary)
    for name in COUNTERS:
        summary.setdefault(name, 0)
    summary["issues"] = list(summary.get("issues", []))
    saved = {**summary, "issues": list(summary["issues"])}
    active = CatalogBotJob.objects.filter(pk=job.pk, status="running")
    limit = summary.get("limit")
    discovery_only = summary.get("discovery_only", False)
    unfiltered = not (job.publisher or limit or summary.get("codes") or discovery_only)
    legacy = Book.objects.filter(code__regex=LEGACY_CODES)

    if job.mode == Mode.REBUILD and unfiltered and not summary.get("legacy_prepared"):
        if not job.preview and connection.vendor == "postgresql" and not backup_verified:
            raise ValueError("پاک‌سازی سراسری به بکاپ تأییدشدهٔ پایگاه داده نیاز دارد.")
        with transaction.atomic():
            if not active.select_for_update().first():
                return summary, True
            summary["legacy_candidates"] = legacy.count()
            if not job.preview:
                summary["legacy_disabled"] = legacy.filter(stock__gt=0).update(
                    stock=0, last_stock_status_reason="legacy_source",
                )
            summary["legacy_prepared"] = True
            active.update(summary=summary)
        saved = {**summary, "issues": list(summary["issues"])}

    quick = job.mode in QUICK_MODES
    via_cards = quick and not summary.get("codes") and (job.publisher or not limit)
    if "phase" not in summary:
        summary["discovery_first"] = bool(job.mode == Mode.REBUILD and job.publisher and not limit and not summary.get("codes"))
        summary["phase"] = "discovery" if via_cards or summary["discovery_first"] else "existing"
    phase = summary["phase"]
    profile = ResourceProfile.from_summary(summary, workers=workers, delay=delay)
    workers = min(profile.workers, 4)
    client = Fetcher(profile.request_delay)
    client.cache = job_cache(job)
    try:
        results = []
        snapshots = {}
        observed_at = timezone.now()
        publisher_name = ""
        done = False
        if phase == "existing":
            scope = selection(job, summary).only("pk", "code", "price", "sale_price", "stock")
            if "upper_pk" not in summary:
                summary["upper_pk"] = scope.order_by("-pk").values_list("pk", flat=True).first() or 0
            remaining = BATCH_SIZE if not limit else min(BATCH_SIZE, limit - summary["checked"])
            batch = list(scope.filter(pk__lte=summary["upper_pk"])[:remaining])
            if batch:
                snapshots = {b.code: (b.price, b.sale_price, b.stock) for b in batch}
                targets = [(b.code, "/book/" + b.code) for b in batch]
                results = fetch_editions(client, workers, targets, job.mode)
                summary["cursor"] = batch[-1].pk
            elif limit or summary.get("codes") or job.mode != Mode.REBUILD or summary.get("discovery_first"):
                done = True
            else:
                summary["phase"] = "discovery"
        elif phase == "discovery":
            raw_catalog = PUBLISHERS.read_bytes()
            digest = hashlib.sha256(raw_catalog).hexdigest()
            if summary.setdefault("publisher_digest", digest) != digest:
                raise ValueError("فهرست ناشران از شروع اجرا عوض شده است. اجرای تازه ثبت کنید.")
            known = json.loads(raw_catalog)
            if job.publisher:
                known = [p for p in known if publisher_key(p["name"]) == publisher_key(job.publisher)]
                if len(known) != 1:
                    raise ValueError("ناشر درخواست‌شده در فهرست ایران‌کتاب یکتا نیست.")
            position = summary.get("publisher_pos", 0)
            if position >= len(known):
                if quick or discovery_only:
                    summary["phase"] = "complete"
                elif summary.get("discovery_first"):
                    summary["phase"] = "existing"
                else:
                    summary["phase"] = "cleanup"
            else:
                page = summary.get("publisher_page", 1)
                publisher = known[position]
                publisher_name = publisher["name"]
                cards, market_rows, last_page = listing_page(client, publisher, page)
                fingerprint = hashlib.sha256(",".join(card["code"] for card in cards).encode()).hexdigest()
                if page > 1 and fingerprint == summary.get("page_fingerprint"):
                    raise ValueError("ایران‌کتاب صفحهٔ تکراری برگرداند.")
                existing = {
                    b.code: b for b in Book.objects.filter(code__in=[card["code"] for card in cards])
                    .only("code", "title", "isbn", "price", "sale_price", "stock")
                }
                snapshots = {code: (b.price, b.sale_price, b.stock) for code, b in existing.items()}
                targets = []
                for card in cards:
                    if limit and summary["checked"] + len(targets) + len(results) >= limit:
                        break
                    code = card["code"]
                    if not quick and code not in existing:
                        targets.append((code, card["url"]))
                    elif quick and code in existing:
                        market = market_rows.get(code)
                        listed_price = market.price if market and same_edition(existing[code], market) else ""
                        if market and same_edition(existing[code], market) and (
                            (job.mode == Mode.LIVE_PRICE and bool(positive(market.price, 2_147_483_647))) or (job.mode != Mode.LIVE_PRICE and (market.stock_status == "ناموجود" or market.stock_status == "موجود"
                            and (job.mode == Mode.LIVE_STOCK or bool(positive(market.price, 2_147_483_647)))))
                        ):
                            results.append((code, (market, "", None, "")))
                        else:
                            targets.append((code, card["url"], listed_price))
                results.extend(fetch_editions(client, workers, targets, job.mode))
                summary["page_fingerprint"] = fingerprint
                if limit and summary["checked"] + len(results) >= limit:
                    summary["phase"] = "complete"
                elif page >= last_page:
                    summary["publisher_pos"] = position + 1
                    summary["publisher_page"] = 1
                else:
                    summary["publisher_page"] = page + 1
        elif phase in {"cleanup", "complete"}:
            done = True
        else:
            raise ValueError("مرحلهٔ بازسازی نامعتبر است.")

        # Brake before writing a batch whose source is unreliable. Preserve cursor.
        if len(results) >= 8:
            errors = sum(row is None for _code, (row, _, _, _) in results)
            unknown = sum(row is not None and row.stock_status not in STOCKS for _code, (row, _, _, _) in results)
            if errors * 4 > len(results) or (job.mode in {Mode.REBUILD, Mode.FAST, Mode.LIVE_STOCK} and unknown * 4 > len(results)):
                saved["source_error_batch"] = {"errors": errors, "unknown": unknown}
                raise ValueError("ترمز ایمنی: بیش از ۲۵٪ دسته نامطمئن است؛ هیچ محصولی از این دسته تغییر نکرد.")
        with transaction.atomic():
            if not active.select_for_update().first():
                return saved, True
            process_editions(
                results, summary, job, allow_create=phase == "discovery" and not quick,
                publisher_name=publisher_name if not quick else "",
                snapshots=snapshots, observed_at=observed_at,
            )
            if phase == "cleanup" and unfiltered and not job.preview:
                if not backup_verified and connection.vendor == "postgresql":
                    raise ValueError("حذف منابع قدیمی به بکاپ تأییدشده نیاز دارد.")
                if not summary["verified"]:
                    raise ValueError("پیش از حذف منابع قدیمی هیچ نسخه‌ای در ایران‌کتاب تأیید نشد.")
                ids = list(legacy.order_by("pk").values_list("pk", flat=True)[:500])
                if ids:
                    _, deleted = legacy.filter(pk__in=ids).delete()
                    summary["legacy_deleted"] += deleted.get(Book._meta.label, 0)
                    done = False
            summary["requests"] += client.request_count
            summary["seconds"] = round(summary["seconds"] + time.monotonic() - started, 2)
            active.update(summary=summary)
        log.info("IranKetab rebuild job=%s phase=%s checked=%s verified=%s", job.pk, phase, summary["checked"], summary["verified"])
        return summary, done
    except Exception:
        saved["requests"] += client.request_count
        saved["seconds"] = round(saved["seconds"] + time.monotonic() - started, 2)
        if client.blocked.is_set():
            saved["backoff_on"] = timezone.localdate().isoformat()
            saved["rate_trial"] = os.getenv("KABAB_IRANKETAB_RATE_TRIAL", "")
            saved["next_delay"] = 1.0 if delay == 0.5 else 2.0
        active.update(summary=saved)
        raise
    finally:
        client.close()
