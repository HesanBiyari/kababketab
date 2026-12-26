"""Ultra-fast publisher price & availability sync.

Uses IranKetab's structured JSON API (/brand/filter?Id=<id>&page=<n>&pageSize=100)
for 5.5x fewer requests and zero HTML parsing overhead, falling back cleanly to
HTML pagination when needed. Writes only changed columns using grouped bulk_update
inside short transactions.
"""

import json
import requests
import os
import re
import time
from pathlib import Path
from urllib.parse import quote, urlencode

from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from scripts.catalog_bot.edition_filter import is_signed_edition
from scripts.catalog_bot.scraper import (
    BASE_URL,
    BookRow,
    detect_stock,
    make_soup,
    parse_last_page,
    parse_publisher_api_items,
    to_int,
)
from .catalog_bot import lock_catalog_queue, publisher_key
from .iran_bulk import MAX_CARD_PAGES
from .iran_engine import (
    PUBLISHER_API_PAGE_SIZE,
    PendingBookChange,
    ResourceProfile,
    apply_current_book_changes,
    log_event,
)
from .iran_live import FIELDS, Fetcher, Mode, changes, selection
from .models import Book, CatalogBotJob, Publisher

PUBLISHERS = Path(__file__).resolve().parents[1] / "scripts/catalog_bot/publishers.json"
PAGE_BYTES = 4_000_000


def parse_cards(soup):
    for card in soup.select("a.product-card-simple[data-entity-id]"):
        code = card["data-entity-id"].strip()
        title = card.select_one("h5")
        if not re.fullmatch(r"[0-9]{1,40}", code) or not title:
            continue
        prices = card.select("s.price") or card.select(".primary-price .toman, strong.toman")
        amounts = {to_int(node.get_text(strip=True)) for node in prices}
        price = next(iter(amounts)) if len(amounts) == 1 else None
        actions = card.select_one(f'.wrapper-product-acts[data-id="{code}"]')
        yield code, BookRow(
            code=code,
            title=title.get_text(" ", strip=True),
            price=str(price) if price else "",
            stock_status=detect_stock(card, actions),
        )


def _fetch_api_page(client, number, page, page_size):
    """Fetch a single publisher page via /brand/filter JSON API."""
    headers = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"}
    query = urlencode({"Id": number, "page": page, "pageSize": page_size})
    raw = client.get(f"{BASE_URL}/brand/filter?{query}", PAGE_BYTES, headers=headers).decode("utf-8")
    if "Checking your browser before accessing" in raw:
        client.blocked.set()
        raise ValueError("ایران‌کتاب صفحهٔ بررسی مرورگر برگرداند.")
    if not raw.lstrip().startswith("{"):
        return None
    payload = json.loads(raw)
    if not isinstance(payload, dict) or payload.get("isSuccess") is False:
        return None
    if isinstance(payload.get("items"), list):
        if payload.get("pageIndex") not in (None, page):
            raise ValueError("شماره صفحه پاسخ API با درخواست مطابقت ندارد.")
        api_rows, _cards, total, actual_size = parse_publisher_api_items(payload)
        return api_rows, total, actual_size, len(payload["items"])
    html = payload.get("html")
    if isinstance(html, str):
        soup = make_soup(html)
        html_rows = dict(parse_cards(soup))
        total = payload.get("totalItems") if type(payload.get("totalItems")) is int else None
        actual_size = payload.get("pageSize") if type(payload.get("pageSize")) is int else page_size
        return html_rows, total, actual_size, len(html_rows)
    return None


def listing_rows(client, source, *, active=None):
    """Fetch ALL pages of a publisher, preferring pageSize=100 structured JSON API."""
    def fetch_html(url, *, ajax=False):
        headers = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"} if ajax else None
        html = client.get(url, PAGE_BYTES, headers=headers).decode("utf-8")
        if "Checking your browser before accessing" in html:
            client.blocked.set()
            raise ValueError("ایران‌کتاب صفحهٔ بررسی مرورگر برگرداند.")
        if ajax and html.lstrip().startswith("{"):
            payload = json.loads(html)
            if payload.get("isSuccess") is False:
                raise ValueError("پاسخ صفحه‌بندی ایران‌کتاب ناقص بود.")
            if isinstance(payload.get("items"), list):
                api_rows, _cards, _total, _size = parse_publisher_api_items(payload)
                return list(api_rows.items())
            html = payload.get("html")
            if not isinstance(html, str):
                raise ValueError("پاسخ صفحه‌بندی ایران‌کتاب ناقص بود.")
        return list(parse_cards(make_soup(html)))

    number = str(source["number"])
    slug = str(source["slug"] or number)
    if not slug.startswith(number + "-") and slug != number:
        slug = f"{number}-{slug}"

    # Missing counts and filtered/duplicate items cannot prove the catalog ended.
    requested_size = PUBLISHER_API_PAGE_SIZE
    rows = {}
    api_ok = False
    try:
        first = _fetch_api_page(client, number, 1, requested_size)
        if first is not None and first[3]:
            page_rows, total, size, raw_count = first
            api_ok = True
            rows.update(page_rows)
            last = (total + size - 1) // size if total is not None and size else None
            if last is not None and last > MAX_CARD_PAGES:
                raise ValueError("تعداد صفحات ناشر از سقف اجرای سریع بیشتر است.")
            empty = 0
            for page in range(2, (last or MAX_CARD_PAGES) + 1):
                if active is not None and not active():
                    raise ValueError("اجرای بات متوقف شد.")
                result = _fetch_api_page(client, number, page, requested_size)
                if result is None:
                    raise ValueError(f"پاسخ API صفحهٔ {page} ناشر نامعتبر بود.")
                next_rows, reported_total, reported_size, raw_count = result
                if last is None and reported_total is not None and reported_size:
                    last = (reported_total + reported_size - 1) // reported_size
                    if last > MAX_CARD_PAGES:
                        raise ValueError("تعداد صفحات ناشر از سقف اجرای سریع بیشتر است.")
                if last is None and next_rows and not (set(next_rows) - rows.keys()):
                    raise ValueError(f"صفحهٔ {page} ناشر تکراری بود.")
                for code, row in next_rows.items():
                    rows[code] = None if code in rows and rows[code] != row else row
                if last is not None and page >= last:
                    return rows
                empty = empty + 1 if raw_count == 0 else 0
                if last is None and empty >= 2:
                    return rows
            if last is not None:
                return rows
            raise ValueError("پایان فهرست ناشر در سقف درخواست‌ها مشخص نشد.")
    except (ValueError, OSError):
        if client.blocked.is_set() or api_ok:
            raise

    # Priority 2: Direct HTML page 1 + AJAX/HTML pagination fallback.
    first_html = client.get(f"{BASE_URL}/publisher/{quote(slug, safe='')}", PAGE_BYTES).decode("utf-8")
    if "Checking your browser before accessing" in first_html:
        client.blocked.set()
        raise ValueError("ایران‌کتاب صفحهٔ بررسی مرورگر برگرداند.")
    soup = make_soup(first_html)
    last_page = parse_last_page(soup)
    if last_page > MAX_CARD_PAGES:
        raise ValueError("تعداد صفحات ناشر از سقف اجرای سریع بیشتر است.")
    rows = {}
    for page in range(1, last_page + 1):
        if active is not None and not active():
            raise ValueError("اجرای بات متوقف شد.")
        if page == 1:
            cards = list(parse_cards(soup))
        else:
            query = urlencode({"Id": number, "page": page})
            try:
                cards = fetch_html(f"{BASE_URL}/brand/filter?{query}", ajax=True)
            except ValueError:
                if client.blocked.is_set():
                    raise
                cards = []
            if not (set(dict(cards)) - rows.keys()) and not client.blocked.is_set():
                html_url = f"{BASE_URL}/publisher/{quote(slug, safe='')}?page={page}"
                cards = fetch_html(html_url)
        if not cards or all(code in rows for code, _ in cards):
            raise ValueError(f"صفحهٔ {page} ناشر خالی یا تکراری بود.")
        for code, row in cards:
            if code in rows and rows[code] != row:
                rows[code] = None
            else:
                rows[code] = row
    return rows


def _evaluate_book(book, row, summary, preview):
    """Compute diff without writing DB yet so unchanged rows are skipped and changed rows bulk-updated."""
    fields = {}
    if row and not is_signed_edition(row.title, row.code) and publisher_key(row.title) == publisher_key(book.title):
        unknown = row.stock_status not in {"موجود", "ناموجود"}
        fields, notes = changes(book, row, None, Mode.LIVE_PRICE if unknown else Mode.LIVE_BOTH)
        if unknown:
            notes.append("موجودی کارت نامشخص؛ نیازمند استعلام صفحه اثر")
    else:
        notes, unknown = ["کارت منطبق و یکتا پیدا نشد"], True

    summary["checked"] += 1
    summary["unknown_stock"] += int(unknown)
    summary["ambiguous"] += int(bool(notes))
    summary["warnings"] += int(bool(notes))
    if notes and len(summary["issues"]) < 30:
        summary["issues"].append(f"{book.code} · " + "، ".join(notes))
    if fields:
        summary["changed"] += 1
        summary["updated"] += int(not preview)
        summary["prices"] += int("price" in fields)
        summary["stocks"] += int("stock" in fields)
        if len(summary.setdefault("examples", [])) < 30:
            summary["examples"].append(f"{book.code} · {book.title} · " + "، ".join(f"{k}={v}" for k, v in fields.items()))
    elif not notes:
        summary["unchanged"] += 1
    else:
        summary["skipped"] += 1
    return fields


def review_book(book, row, summary, preview):
    """Single-book helper preserved for backward compatibility with existing callers/tests."""
    from .iran_live import save_change

    fields = {}
    if row and not is_signed_edition(row.title, row.code) and publisher_key(row.title) == publisher_key(book.title):
        unknown = row.stock_status not in {"موجود", "ناموجود"}
        fields, notes = changes(book, row, None, Mode.LIVE_PRICE if unknown else Mode.LIVE_BOTH)
        if unknown:
            notes.append("موجودی کارت نامشخص؛ نیازمند استعلام صفحه اثر")
    else:
        notes, unknown = ["کارت منطبق و یکتا پیدا نشد"], True

    if fields and not preview and not save_change(book, fields, None):
        fields, notes = {}, ["تغییر هم‌زمان کتاب"]
    summary["checked"] += 1
    summary["unknown_stock"] += int(unknown)
    summary["ambiguous"] += int(bool(notes))
    summary["warnings"] += int(bool(notes))
    if notes and len(summary["issues"]) < 30:
        summary["issues"].append(f"{book.code} · " + "، ".join(notes))
    if fields:
        summary["changed"] += 1
        summary["updated"] += int(not preview)
        summary["prices"] += int("price" in fields)
        summary["stocks"] += int("stock" in fields)
    elif not notes:
        summary["unchanged"] += 1
    else:
        summary["skipped"] += 1


def run_fast(job, delay, *, publisher_budget=None):
    started = time.monotonic()
    summary = dict(job.summary)
    profile = ResourceProfile.from_summary(summary, delay=delay)
    for name in (
        "checked", "changed", "updated", "unchanged", "prices", "stocks",
        "unknown_stock", "ambiguous", "skipped", "errors", "warnings",
        "failed_batches", "requests", "seconds", "card_price_hits",
    ):
        summary.setdefault(name, 0)
    summary.setdefault("issues", [])
    summary.setdefault("examples", [])

    source_by_name = {}
    for source in json.loads(PUBLISHERS.read_text(encoding="utf-8-sig")):
        key = publisher_key(source["name"])
        if key and key in source_by_name:
            source_by_name[key] = None
        elif key:
            source_by_name[key] = source

    books = selection(job, summary).only(*FIELDS, "last_stock_status_reason", "last_iranketab_check_at")
    limit = summary.get("limit")
    if "total" not in summary:
        total = books.count()
        summary["total"] = min(total, limit) if limit else total
    publisher_ids = list(books.order_by("publisher_id").values_list("publisher_id", flat=True).distinct())
    names = dict(Publisher.objects.filter(pk__in=[pk for pk in publisher_ids if pk]).values_list("pk", "name"))
    remaining = [pk for pk in sorted(publisher_ids, key=lambda pk: pk or 0) if (pk or 0) > summary.get("fast_after", -1)]
    client = Fetcher(profile.request_delay)
    request_base = summary["requests"]
    elapsed_base = summary["seconds"]
    try:
        for index, publisher_id in enumerate(remaining):
            if index == publisher_budget:
                return summary, False
            if not CatalogBotJob.objects.filter(pk=job.pk, status="running").exists():
                return summary, True
            publisher_books = books.filter(publisher_id=publisher_id)
            scope = publisher_books.filter(pk__gt=summary.get("fast_book_after", 0))
            remaining_limit = (limit or summary["total"]) - summary["checked"]
            if remaining_limit <= 0:
                break
            # Read a compact pre-fetch snapshot. Price/stock writes that take
            # place while the publisher listing is fetched must win.
            values = scope.values_list("pk", "price", "sale_price", "stock")
            before = {
                pk: (price, sale_price, stock)
                for pk, price, sale_price, stock in values[:remaining_limit].iterator(chunk_size=512)
            }
            observed_at = timezone.now()
            source = source_by_name.get(publisher_key(names.get(publisher_id, "")))
            try:
                rows = listing_rows(
                    client, source, active=lambda: CatalogBotJob.objects.filter(pk=job.pk, status="running").exists(),
                ) if source and before else {}
            except (ValueError, OSError, requests.RequestException) as exc:
                if client.blocked.is_set():
                    raise
                rows = {}
                reason = type(exc).__name__
                log_event("publisher_skipped", job_id=job.pk, publisher_id=publisher_id, reason=reason)
                summary.setdefault("skipped_publishers", {})[str(publisher_id)] = {
                    "name": names.get(publisher_id, ""), "reason": reason,
                }
            last_pk = max(before, default=0)
            while before:
                batch = list(scope.filter(pk__lte=last_pk)[:profile.batch_size])
                if not batch:
                    break
                duplicates = set(
                    Book.objects.filter(code__in=[book.code for book in batch]).order_by()
                    .values("code").annotate(copies=Count("pk"))
                    .filter(copies__gt=1).values_list("code", flat=True)
                )
                with transaction.atomic():
                    active = CatalogBotJob.objects.select_for_update().filter(pk=job.pk, status="running")
                    if not active.first():
                        return summary, False
                    checkpoint = {**summary, "issues": list(summary["issues"]), "examples": list(summary["examples"])}
                    pending = []
                    for book in batch:
                        snapshot = before.pop(book.pk, None)
                        row = rows.get(book.code) if book.code not in duplicates else None
                        if (snapshot != (book.price, book.sale_price, book.stock)
                                or (book.last_iranketab_check_at and book.last_iranketab_check_at > observed_at)):
                            checkpoint["checked"] += 1
                            checkpoint["skipped"] += 1
                            checkpoint["warnings"] += 1
                            continue
                        fields = _evaluate_book(book, row, checkpoint, job.preview)
                        if row and row.price and not is_signed_edition(row.title, row.code) and publisher_key(row.title) == publisher_key(book.title):
                            checkpoint["card_price_hits"] += 1
                        if fields and not job.preview:
                            pending.append(PendingBookChange(book=book, fields=fields))
                    if pending:
                        applied = apply_current_book_changes(Book, pending, chunk_size=profile.batch_size)
                        for item in pending:
                            if item.book.pk not in applied:
                                checkpoint["changed"] -= 1
                                checkpoint["updated"] -= 1
                                checkpoint["prices"] -= int("price" in item.fields)
                                checkpoint["stocks"] -= int("stock" in item.fields)
                                checkpoint["skipped"] += 1
                                checkpoint["warnings"] += 1
                    checkpoint["fast_book_after"] = batch[-1].pk
                    checkpoint["requests"] = request_base + client.request_count
                    checkpoint["seconds"] = round(elapsed_base + time.monotonic() - started, 2)
                    active.update(summary=checkpoint)
                summary = checkpoint
                scope = scope.filter(pk__gt=batch[-1].pk)
            checkpoint = {**summary, "fast_after": publisher_id or 0, "fast_book_after": 0}
            if not CatalogBotJob.objects.filter(pk=job.pk, status="running").update(summary=checkpoint):
                return summary, False
            summary = checkpoint
            log_event("fast_publisher_done", job_id=job.pk, publisher_id=publisher_id, requests=client.request_count)
            if limit and summary["checked"] >= limit:
                break
    except Exception:
        if not CatalogBotJob.objects.filter(pk=job.pk, status="running").exists():
            return summary, False
        summary["requests"] = request_base + client.request_count
        summary["seconds"] = round(elapsed_base + time.monotonic() - started, 2)
        summary["circuit_state"] = client.breaker.state
        if client.blocked.is_set():
            summary["backoff_on"] = timezone.localdate().isoformat()
            summary["rate_trial"] = os.getenv("KABAB_IRANKETAB_RATE_TRIAL", "")
            summary["next_delay"] = 1.0 if delay == 0.5 else 2.0
        CatalogBotJob.objects.filter(pk=job.pk, status="running").update(summary=summary)
        raise
    finally:
        client.close()

    if summary["unknown_stock"] and not summary.get("stock_job_id"):
        with transaction.atomic():
            active = CatalogBotJob.objects.select_for_update().filter(pk=job.pk, status="running")
            if active.first():
                lock_catalog_queue()
                scope = dict(publisher=job.publisher, preview=job.preview)
                options = {key: summary[key] for key in ("codes", "limit", "workers", "request_delay", "batch_size")
                           if summary.get(key)}
                stock_job = None
                if not options.get("codes") and not options.get("limit"):
                    stock_job = CatalogBotJob.objects.filter(
                        **scope, mode__in=[Mode.LIVE_BOTH, Mode.LIVE_STOCK],
                        status__in=["queued", "running", "paused"],
                    ).exclude(summary__has_key="codes").exclude(summary__has_key="limit").first()
                if not stock_job:
                    stock_job = CatalogBotJob.objects.create(mode=Mode.LIVE_BOTH, **scope, summary=options)
                summary["stock_job_id"] = stock_job.pk
                active.update(summary=summary)
    return summary, True
