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
from django.db import transaction
from django.utils import timezone
from PIL import Image

from scripts.catalog_bot.edition_filter import is_signed_edition
from scripts.catalog_bot.publisher_catalog import read_publishers
from scripts.catalog_bot.scraper import (
    BASE_URL, make_soup, parse_book_page, parse_publisher_api_items, parse_publisher_cards, parse_last_page, to_int,
)
from .book_csv_import import _named_object, _unique_slug
from .catalog_bot import publisher_key
from .iran_cover import attach_cover, managed_name, prepare_cover
from .iran_fast import PUBLISHERS, parse_cards
from .iran_live import (
    Fetcher, Mode, job_cache, matches_edition, owned_changes, quarantine_batch,
    save_book_paths, selection, source_code,
)
from .iran_engine import ResourceProfile
from .models import Author, Book, BotExcludedEdition, CatalogBotJob, Category, Publisher
from .publisher_reports import approved_edition_publisher, record_publisher_names


log = logging.getLogger(__name__)
BATCH_SIZE = 16
PAGE_BYTES = 4_000_000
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


def read_edition(client, code, path, mode, listing_price="", include_cover=True):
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
            rows = parse_book_page(page, include_description=mode in {Mode.REBUILD, Mode.LIVE_META})
            matches = [row for row in rows if row.code == code]
            if len(matches) == 1:
                client.cache.remember_details(rows)
        if len(matches) != 1 or not matches[0].title or is_signed_edition(matches[0].title, matches[0].code):
            return None, "", None, "نسخهٔ یکتا پیدا نشد"
    except FETCH_ERRORS as exc:
        return None, "", None, str(exc) if type(exc) is ValueError else type(exc).__name__

    row = matches[0]
    if mode in QUICK_MODES or mode == Mode.LIVE_META:
        if listing_price and row.stock_status == "موجود" and not row.price:
            row.price = listing_price
        return row, "", None, ""
    if not include_cover:
        return row, "", None, ""
    if not row.image_url:
        return row, "", None, "جلد پیدا نشد"
    cover_source = urljoin(BASE_URL + "/", row.image_url)
    if len(cover_source) > 800:
        return row, "", None, "نشانی جلد بیش از اندازه بلند است"
    try:
        image = client.read_cover(cover_source)
    except FETCH_ERRORS as exc:
        reason = str(exc)[:120] if type(exc) is ValueError else type(exc).__name__
        return row, cover_source, None, f"خطای جلد ({reason})"
    return row, cover_source, image, ""


def positive(value, maximum):
    parsed = to_int(value)
    return parsed if parsed is not None and 0 < parsed <= maximum else None


def save_edition(code, row, cover, job, *, allow_create, listing=None, before=None, observed_at=None):
    if not source_code(code) or row.code != code:
        return None, (), "اختلاف کد نسخه"
    matches = list(Book.objects.select_for_update().filter(code=code).order_by("pk")[:2])
    if BotExcludedEdition.objects.filter(pk=code).exists():
        return False, (), ""
    if len(matches) > 1 or (matches and not matches_edition(matches[0], row)):
        return None, (), "کد تکراری یا اختلاف نسخه"
    if matches and listing:
        return False, (), ""
    new = not matches
    publisher_name = row.publisher
    if new:
        if not allow_create:
            return None, (), "کتاب از کاتالوگ فروشگاه حذف شده یا منطبق نیست"
        if row.isbn and Book.objects.filter(code="", isbn=row.isbn).exists():
            return None, (), "شابک بدون کد نسخه از قبل ثبت شده است"
        publisher_name = approved_edition_publisher(row, listing=listing)
        if not publisher_name:
            reason = "اختلاف ناشر نسخه" if listing else "نسخه یا ناشر خارج از فهرست مجاز است"
            return None, (), reason
    preview = job.preview
    mode = job.mode
    metadata = mode in {Mode.REBUILD, Mode.LIVE_META}
    sync_stock = mode in {Mode.REBUILD, Mode.FAST, Mode.LIVE_STOCK}
    sync_price = mode in {Mode.REBUILD, Mode.FAST, Mode.LIVE_PRICE}
    book = matches[0] if matches else Book(code=code, price=0, stock=0)

    if not new and book.bot_sync_locked and (sync_stock or sync_price):
        return False, (), ""
    if not new and (sync_stock or sync_price):
        current = (book.price, book.sale_price, book.stock)
        if ((before is not None and current != before)
                or (observed_at and book.last_iranketab_check_at
                    and book.last_iranketab_check_at > observed_at)):
            return None, (), "تغییر هم‌زمان کتاب"

    proposed = {}
    for model_field, (source_field, maximum) in (TEXT_FIELDS.items() if metadata else ()):
        text = getattr(row, source_field)
        if text:
            proposed[model_field] = text[:maximum]
    for model_field, (source_field, maximum) in (NUMBER_FIELDS.items() if metadata else ()):
        value = positive(getattr(row, source_field), maximum)
        if value is not None:
            proposed[model_field] = value

    if metadata and source_code(row.source_work_code):
        proposed["source_work_code"] = row.source_work_code
    values = owned_changes(book, proposed, new=new)
    price = positive(row.price, 2_147_483_647) if new or row.stock_status == "موجود" else None
    price_conflict = price is not None and price < (book.sale_price or 0)
    if sync_price and price is not None and not price_conflict:
        values["price"] = price
    if sync_stock and row.stock_status == "ناموجود":
        values.update(stock=0, last_stock_status_reason="explicit")
    elif sync_stock and row.stock_status not in STOCKS:
        values.update(stock=0, last_stock_status_reason="unknown")
    elif sync_stock and row.stock_status == "موجود" and (values.get("price", book.price) > 0) and not (sync_price and (price_conflict or price is None)):
        values.update(stock=max(1, book.stock), last_stock_status_reason="explicit")
    values = {key: value for key, value in values.items() if getattr(book, key) != value}
    diffs = set(values) - {"last_stock_status_reason", "iranketab_owned_values"}
    if metadata and new:
        for model_field, model, name in (("author", Author, row.author), ("publisher", Publisher, publisher_name)):
            if name.strip():
                diffs.add(model_field)
                if not preview:
                    values[model_field] = _named_object(model, name.strip()[:160])

    categories = {name.strip()[:120] for name in re.split(r"[,،]", row.genres) if name.strip()} if metadata else set()
    if categories and new:
        diffs.add("categories")
    if cover:
        cover_url = "preview" if preview and cover is True else attach_cover(book, cover)
        if cover_url:
            diffs.add("cover_url")
            values["cover_url"] = cover_url

    notice = ""
    if sync_stock and row.stock_status not in STOCKS:
        notice = "موجودی نامشخص"
    elif sync_price and price_conflict:
        notice = "قیمت کمتر از تخفیف دستی"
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


def process_editions(results, summary, job, *, allow_create=False, listing=None, snapshots=None, observed_at=None):
    record_publisher_names(row for _, (row, _, _, _) in results)
    summary.setdefault("failed_codes", [])
    summary.setdefault("error_counts", {})
    def failure(code, reason):
        summary["errors"] += 1
        if code not in summary["failed_codes"] and len(summary["failed_codes"]) < 1000:
            summary["failed_codes"].append(code)
        summary["error_counts"][reason] = summary["error_counts"].get(reason, 0) + 1
        maybe_log_issue(summary, code, reason)
    for code, (row, _cover_source, cover, warning) in results:
        summary["checked"] += 1
        if not row:
            failure(code, warning or "نسخهٔ یکتا پیدا نشد")
            continue
        new, diffs, notice = save_edition(
            code, row, cover, job, allow_create=allow_create, listing=listing,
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


def prepare_editions(results, job, *, allow_create=False, listing=None, cover_snapshots=None):
    codes = [code for code, (row, _, image, _) in results if row and image]
    if not codes:
        return results
    existing = {}
    for book in Book.objects.filter(code__in=codes).only("code", "title", "isbn", "cover_url"):
        existing[book.code] = book if book.code not in existing else None
    prepared = []
    for code, (row, source, image, warning) in results:
        book = existing.get(code)
        snapshot = (cover_snapshots or {}).get(code)
        if row and image and snapshot and (not book or snapshot != (book.pk, book.cover_url)):
            prepared.append((code, (row, source, None, "جلد کتاب هم‌زمان تغییر کرد")))
            continue
        eligible = row and image and (
            (code not in existing and allow_create and approved_edition_publisher(row, listing=listing)) or
            (not listing and book and matches_edition(book, row) and (not book.cover_url or managed_name(book.cover_url)))
        )
        cover = None
        if eligible:
            try:
                cover = prepare_cover(book.cover_url if book else "", image, preview=job.preview)
            except OSError:
                warning = "خطای ذخیرهٔ جلد"
        prepared.append((code, (row, source, cover, warning)))
    return prepared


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
    quick = job.mode in QUICK_MODES
    if "phase" not in summary:
        summary["discovery_first"] = bool(job.mode == Mode.REBUILD and job.publisher and not limit and not summary.get("codes"))
        summary["phase"] = "discovery" if summary["discovery_first"] else "existing"
    if quick and summary["phase"] == "discovery":
        summary["phase"] = "existing"
    phase = summary["phase"]
    profile = ResourceProfile.from_summary(summary, workers=workers, delay=delay)
    workers = min(profile.workers, 4)
    client = Fetcher(profile.request_delay)
    client.cache = job_cache(job)
    try:
        results = []
        snapshots = {}
        cover_snapshots = {}
        observed_at = timezone.now()
        publisher = None
        done = False
        if phase == "existing":
            fields = ["pk", "code", "price", "sale_price", "stock"]
            updates_covers = job.mode in {Mode.REBUILD, Mode.LIVE_COVERS}
            if updates_covers:
                fields.append("cover_url")
            scope = selection(job, summary).only(*fields)
            if "upper_pk" not in summary:
                summary["upper_pk"] = scope.order_by("-pk").values_list("pk", flat=True).first() or 0
            remaining = BATCH_SIZE if not limit else min(BATCH_SIZE, limit - summary["checked"])
            batch = list(scope.filter(pk__lte=summary["upper_pk"])[:remaining])
            if batch:
                snapshots = {b.code: (b.price, b.sale_price, b.stock) for b in batch}
                targets = []
                for book in batch:
                    target = (book.code, "/book/" + book.code)
                    if updates_covers and book.cover_url and not managed_name(book.cover_url):
                        target = (*target, "", False)
                    elif updates_covers:
                        cover_snapshots[book.code] = (book.pk, book.cover_url)
                    targets.append(target)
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
            known = read_publishers(PUBLISHERS)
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
                    summary["phase"] = "complete"
            else:
                page = summary.get("publisher_page", 1)
                publisher = known[position]
                try:
                    cards, _, last_page = listing_page(client, publisher, page)
                    fingerprint = hashlib.sha256(",".join(card["code"] for card in cards).encode()).hexdigest()
                    if page > 1 and fingerprint == summary.get("page_fingerprint"):
                        raise ValueError("ایران‌کتاب صفحهٔ تکراری برگرداند.")
                except FETCH_ERRORS as exc:
                    if client.blocked.is_set():
                        raise
                    reason = str(exc)[:120] if type(exc) is ValueError else type(exc).__name__
                    summary.setdefault("skipped_publishers", {})[str(position)] = {
                        "name": publisher["name"], "reason": reason,
                    }
                    log.warning("Skipped publisher %s page %s: %s", position, page, reason)
                    summary.update(publisher_pos=position + 1, publisher_page=1,
                                   requests=summary["requests"] + client.request_count)
                    summary["publisher_failures"] = summary.get("publisher_failures", 0) + 1
                    active.update(summary=summary)
                    if summary["publisher_failures"] >= 3:
                        saved = summary
                        raise ValueError("سه ناشر متوالی خوانده نشدند. ساختار فهرست را بررسی کنید.")
                    return summary, False
                summary["publisher_failures"] = 0
                if not job.preview:
                    save_book_paths({card["code"]: card["url"] for card in cards})
                existing = {
                    b.code: b for b in Book.objects.filter(code__in=[card["code"] for card in cards])
                    .only("code", "title", "isbn", "price", "sale_price", "stock")
                }
                snapshots = {code: (b.price, b.sale_price, b.stock) for code, b in existing.items()}
                excluded_codes = set(BotExcludedEdition.objects.filter(
                    pk__in=[card["code"] for card in cards],
                ).values_list("pk", flat=True))
                targets = []
                for card in cards:
                    if limit and summary["checked"] + len(targets) + len(results) >= limit:
                        break
                    code = card["code"]
                    if code not in existing and code not in excluded_codes:
                        targets.append((code, card["url"]))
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

        # Persist only the cursor and diagnostics when a batch is unreliable.
        if len(results) >= 8:
            errors = sum(row is None for _code, (row, _, _, _) in results)
            unknown = sum(row is not None and row.stock_status not in STOCKS for _code, (row, _, _, _) in results)
            if errors * 4 > len(results) or (job.mode in {Mode.REBUILD, Mode.FAST, Mode.LIVE_STOCK} and unknown * 4 > len(results)):
                summary["source_error_batch"] = {"errors": errors, "unknown": unknown}
                summary["requests"] += client.request_count
                saved = summary
                quarantine_batch(job, summary, [code for code, _ in results])
                return summary, False
        if results:
            summary["bad_streak"] = 0
        allow_create = phase == "discovery" and not quick
        results = prepare_editions(
            results, job, allow_create=allow_create, listing=publisher, cover_snapshots=cover_snapshots,
        )
        with transaction.atomic():
            if not active.select_for_update().first():
                return saved, True
            process_editions(
                results, summary, job, allow_create=allow_create,
                listing=publisher if not quick else None,
                snapshots=snapshots, observed_at=observed_at,
            )
            summary["requests"] += client.request_count
            summary["seconds"] = round(summary["seconds"] + time.monotonic() - started, 2)
            active.update(summary=summary)
        log.info("IranKetab rebuild job=%s phase=%s checked=%s verified=%s", job.pk, phase, summary["checked"], summary["verified"])
        return summary, done
    except Exception:
        if saved is not summary:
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
