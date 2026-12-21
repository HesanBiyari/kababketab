"""Read price and availability from publisher listings without opening book pages."""

import json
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
    BASE_URL, BookRow, detect_stock, make_soup, parse_last_page, to_int,
)
from .catalog_bot import publisher_key
from .iran_live import FIELDS, Fetcher, Mode, changes, save_change, selection
from .models import CatalogBotJob, Publisher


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
            code=code, title=title.get_text(" ", strip=True),
            price=str(price) if price else "", stock_status=detect_stock(card, actions),
        )


def listing_rows(client, source):
    def fetch(url, *, ajax=False):
        headers = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"} if ajax else None
        html = client.get(url, PAGE_BYTES, headers=headers).decode("utf-8")
        if "Checking your browser before accessing" in html:
            client.blocked.set()
            raise ValueError("ایران‌کتاب صفحهٔ بررسی مرورگر برگرداند.")
        if ajax and html.lstrip().startswith("{"):
            payload = json.loads(html)
            html = payload.get("html") if payload.get("isSuccess") is not False else None
            if not isinstance(html, str):
                raise ValueError("پاسخ صفحه‌بندی ایران‌کتاب ناقص بود.")
        return make_soup(html)

    number = str(source["number"])
    slug = str(source["slug"] or number)
    if not slug.startswith(number + "-") and slug != number:
        slug = f"{number}-{slug}"
    soup = fetch(f"{BASE_URL}/publisher/{quote(slug, safe='')}")
    last_page = parse_last_page(soup)
    rows = {}
    for page in range(1, last_page + 1):
        if page > 1:
            query = urlencode({"Id": number, "page": page})
            soup = fetch(f"{BASE_URL}/brand/filter?{query}", ajax=True)
        cards = list(parse_cards(soup))
        if not cards or all(code in rows for code, _ in cards):
            raise ValueError(f"صفحهٔ {page} ناشر خالی یا تکراری بود.")
        for code, row in cards:
            if code in rows and rows[code] != row:
                rows[code] = None
            else:
                rows[code] = row
    return rows


def review_book(book, row, summary, preview):
    fields = {}
    if row and not is_signed_edition(row.title) and publisher_key(row.title) == publisher_key(book.title):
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
    for name in (
        "checked", "changed", "updated", "unchanged", "prices", "stocks",
        "unknown_stock", "ambiguous", "skipped", "errors", "warnings",
        "failed_batches", "requests", "seconds",
    ):
        summary.setdefault(name, 0)
    summary.setdefault("issues", [])
    source_by_name = {}
    for source in json.loads(PUBLISHERS.read_text(encoding="utf-8-sig")):
        key = publisher_key(source["name"])
        if key and key in source_by_name:
            source_by_name[key] = None
        elif key:
            source_by_name[key] = source

    books = selection(job, summary).only(*FIELDS, "publisher_id")
    limit = summary.get("limit")
    if "total" not in summary:
        total = books.count()
        summary["total"] = min(total, limit) if limit else total
    publisher_ids = list(books.order_by("publisher_id").values_list("publisher_id", flat=True).distinct())
    names = dict(Publisher.objects.filter(pk__in=[pk for pk in publisher_ids if pk]).values_list("pk", "name"))
    remaining = [pk for pk in sorted(publisher_ids, key=lambda pk: pk or 0) if (pk or 0) > summary.get("fast_after", -1)]
    client = Fetcher(delay)
    request_base = summary["requests"]
    elapsed_base = summary["seconds"]
    try:
        for index, publisher_id in enumerate(remaining):
            if index == publisher_budget:
                return summary, False
            if not CatalogBotJob.objects.filter(pk=job.pk, status="running").exists():
                return summary, True
            publisher_books = books.filter(publisher_id=publisher_id)
            batch = publisher_books
            if limit:
                batch = batch[:limit - summary["checked"]]
            batch = list(batch)
            if not batch:
                break
            source = source_by_name.get(publisher_key(names.get(publisher_id, "")))
            rows = listing_rows(client, source) if source else {}
            with transaction.atomic():
                active = CatalogBotJob.objects.select_for_update().filter(pk=job.pk, status="running")
                if not active.first():
                    return summary, True
                duplicates = set(
                    publisher_books.order_by().values("code").annotate(copies=Count("pk"))
                    .filter(copies__gt=1).values_list("code", flat=True)
                )
                checkpoint = {**summary, "issues": list(summary["issues"])}
                for book in batch:
                    row = rows.get(book.code) if book.code not in duplicates else None
                    review_book(book, row, checkpoint, job.preview)
                checkpoint["fast_after"] = publisher_id or 0
                checkpoint["requests"] = request_base + client.request_count
                checkpoint["seconds"] = round(elapsed_base + time.monotonic() - started, 2)
                active.update(summary=checkpoint)
            summary = checkpoint
            if limit and summary["checked"] >= limit:
                break
    except Exception:
        summary["requests"] = request_base + client.request_count
        summary["seconds"] = round(elapsed_base + time.monotonic() - started, 2)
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
                stock_job = CatalogBotJob.objects.create(
                    mode=Mode.LIVE_STOCK, publisher=job.publisher, preview=job.preview,
                    summary={key: summary[key] for key in ("codes", "limit") if summary.get(key)},
                )
                summary["stock_job_id"] = stock_job.pk
                active.update(summary=summary)
    return summary, True
