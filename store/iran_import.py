"""Online, previewable import of all editions of a selected source work."""
import csv
import io
import logging
import os
import re
import time
from collections import Counter
from dataclasses import replace
from urllib.parse import urljoin

import requests
from PIL import Image
from django.core.files.base import ContentFile
from django.utils import timezone

from scripts.catalog_bot.edition_filter import is_signed_edition
from scripts.catalog_bot.scraper import BASE_URL, parse_book_page
from .book_csv_import import BookCSVImportError, import_books_csv
from .catalog_bot import valid_list_price
from .iran_engine import compute_backoff_delay
from .iran_live import Fetcher, Mode, changes, matches_edition, save_change, source_code, source_value_hash
from .models import Book, CatalogBotJob
from .publisher_reports import approved_edition_publisher, record_publisher_names

log = logging.getLogger(__name__)


def csv_file(row):
    data = io.StringIO(newline="")
    values = row.to_csv_row()
    writer = csv.DictWriter(data, fieldnames=list(values))
    writer.writeheader()
    writer.writerow(values)
    return ContentFile(data.getvalue().encode("utf-8"))


def run_live_import(job, delay=1, one_batch=False):
    s = dict(job.summary)
    codes = list(dict.fromkeys(s.get("codes") or []))
    if not codes or len(codes) > 100 or any(not re.fullmatch(r"[0-9]{1,40}", code) for code in codes):
        raise ValueError("کد معتبر اثر وارد نشده است.")
    s.setdefault("examples", [])
    s.setdefault("issues", [])
    s.setdefault("seen_codes", [])
    for key in ("checked", "changed", "updated", "unchanged", "created", "new_candidates",
                "errors", "warnings", "skipped", "failed_batches", "covers", "descriptions",
                "work_links", "prices", "stocks", "work_errors"):
        s.setdefault(key, 0)
    s["total"] = len(codes)
    seen = set(s["seen_codes"])
    client = Fetcher(delay)

    def issue(code, message, error=False):
        s["errors" if error else "warnings"] += 1
        if len(s["issues"]) < 30:
            s["issues"].append(f"{code} · {message}")
            log.warning("IranKetab import job=%s code=%s %s", job.pk, code, message)

    def save_summary():
        s["seen_codes"] = sorted(seen)
        CatalogBotJob.objects.filter(pk=job.pk, status="running").update(summary=s)

    try:
        for code in codes[s["checked"]:]:
            if not CatalogBotJob.objects.filter(pk=job.pk, status="running").exists():
                break
            if code in seen:
                s["checked"] += 1
                save_summary()
                if one_batch:
                    break
                continue
            try:
                for attempt in range(2):
                    try:
                        data = client.get(BASE_URL + "/book/" + code, 4_000_000)
                        break
                    except (requests.Timeout, requests.ConnectionError):
                        if attempt or client.blocked.is_set():
                            raise
                        time.sleep(compute_backoff_delay(attempt, base_seconds=0.35, max_seconds=2.0))
                rows = parse_book_page(data.decode("utf-8"))
                counts = Counter(row.code for row in rows)
                if counts[code] != 1:
                    raise ValueError("نسخهٔ درخواستی در صفحه یافت نشد")
            except (ValueError, OSError, requests.RequestException) as exc:
                if client.blocked.is_set():
                    s["backoff_on"] = timezone.localdate().isoformat()
                    s["rate_trial"] = os.getenv("KABAB_IRANKETAB_RATE_TRIAL", "")
                    s["next_delay"] = 2.0
                    save_summary()
                    raise ValueError("محدودیت منبع؛ ادامه در روز بعد.")
                issue(code, str(exc) if type(exc) is ValueError else type(exc).__name__, True)
                s["work_errors"] += 1
                s["checked"] += 1
                save_summary()
                if one_batch:
                    break
                continue
            record_publisher_names(row for row in rows if counts[row.code] == 1)
            for row in rows:
                if row.code in seen or not source_code(row.code) or counts[row.code] != 1 or not row.title or not row.publisher or is_signed_edition(row.title, row.code):
                    s["skipped"] += 1
                    continue
                seen.add(row.code)
                existing = list(Book.objects.filter(code=row.code)[:2])
                if len(existing) > 1:
                    issue(row.code, "کد تکراری در فروشگاه", True)
                    continue
                if existing:
                    book = existing[0]
                    if not matches_edition(book, row):
                        issue(row.code, "نسخهٔ موجود تطبیق نداشت", True)
                        continue
                    values, _ = changes(book, row, None, Mode.LIVE_DESC)
                    links, _ = changes(book, row, None, Mode.LIVE_GROUP)
                    values.update(links)
                    if not values:
                        s["unchanged"] += 1
                    elif job.preview or save_change(book, values, None):
                        s["changed"] += 1
                        s["updated"] += int(not job.preview)
                        s["descriptions"] += int("description" in values)
                        s["work_links"] += int("source_work_code" in values)
                    else:
                        issue(row.code, "تغییر هم‌زمان کتاب", True)
                    continue
                publisher = approved_edition_publisher(row)
                if not publisher:
                    issue(row.code, "ناشر نسخه خارج از فهرست مجاز است")
                    s["skipped"] += 1
                    continue
                if not valid_list_price(row.price):
                    issue(row.code, "قیمت پشت جلد معتبر نیست؛ ثبت نشد")
                    continue
                if row.isbn and Book.objects.filter(isbn=row.isbn).exists():
                    issue(row.code, "شابک از قبل ثبت شده؛ نیازمند تطبیق")
                    continue
                row = replace(row, publisher=publisher)
                s["new_candidates"] += 1
                s["changed"] += 1
                if len(s["examples"]) < 30:
                    s["examples"].append(f"{row.code} · {row.title} · {row.publisher}")
                if job.preview:
                    continue
                try:
                    result = import_books_csv(csv_file(row), create_only=True, unknown_as_unavailable=True, preserve_existing_description=True)
                except BookCSVImportError as exc:
                    issue(row.code, "ردیف نامعتبر: " + "; ".join(map(str, exc.errors))[:300], True)
                    continue
                if not result["created"]:
                    s["skipped"] += 1
                    continue
                s["created"] += 1
                s["updated"] += 1
                s["descriptions"] += bool(row.description)
                s["work_links"] += bool(row.source_work_code)
                book = Book.objects.get(code=row.code)
                owned = {
                    field: source_value_hash(value)
                    for field in ("description", "source_work_code")
                    if (value := getattr(row, field)) and value == getattr(book, field)
                }
                if owned:
                    Book.objects.filter(pk=book.pk, description=book.description, source_work_code=book.source_work_code).update(iranketab_owned_values=owned)
                if row.image_url and not client.blocked.is_set():
                    try:
                        image = client.read_cover(urljoin(BASE_URL, row.image_url))
                        if not book.cover_url and save_change(book, {}, image):
                            s["covers"] += 1
                    except (ValueError, OSError, Image.DecompressionBombError, requests.RequestException):
                        issue(row.code, "جلد دریافت نشد؛ حالت ترمیم جلد آن را دوباره بررسی می‌کند")
            s["checked"] += 1
            if client.blocked.is_set():
                s["backoff_on"] = timezone.localdate().isoformat()
                s["rate_trial"] = os.getenv("KABAB_IRANKETAB_RATE_TRIAL", "")
                s["next_delay"] = 2.0
            save_summary()
            if client.blocked.is_set() and s["checked"] < s["total"]:
                raise ValueError("محدودیت منبع؛ نسخه‌های ثبت‌شده حفظ شدند.")
            if one_batch:
                break
    finally:
        client.close()
    return s, s["checked"] >= s["total"]

