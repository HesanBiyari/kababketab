import csv
from decimal import Decimal
from functools import lru_cache
import io
import re
import subprocess
from contextlib import contextmanager
from urllib.parse import urlsplit
from zipfile import ZipFile

from django import forms
from django.core.files.base import ContentFile
from django.db import connection, transaction
from django.utils import timezone
from scripts.catalog_bot.publisher_catalog import DEFAULT_PUBLISHERS, read_publishers
from scripts.catalog_bot.scraper import fa_to_en_digits

from .book_cover_import import MAX_IMAGE_BYTES, import_book_covers
from .book_csv_import import BookCSVImportError, HEADER_MAP, _number, import_books_csv
from .models import Book, CatalogBotJob, Publisher


@contextmanager
def catalog_worker_lock():
    """Share the production worker's session lock across catalog entry points."""
    if connection.vendor != "postgresql":
        yield True
        return
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(2815539301)")
        acquired = cursor.fetchone()[0]
    try:
        yield acquired
    finally:
        if acquired:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(2815539301)")


def lock_catalog_queue():
    """Serialize duplicate checks across admin and scheduled inserts in atomic blocks."""
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(2815539302)")


def catalog_services():
    """Only fixed, read-only systemd queries. Local development may not use systemd."""
    try:
        worker = subprocess.run(
            ["systemctl", "is-active", "kababoketab-catalog.service"],
            capture_output=True, text=True, timeout=1,
        ).stdout.strip()
        timer = subprocess.run(
            ["systemctl", "show", "kababoketab-refresh.timer", "-p", "NextElapseUSecRealtime", "--value"],
            capture_output=True, text=True, timeout=1,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "نامشخص", ""
    status = {"active": "فعال", "failed": "خطا", "inactive": "متوقف", "activating": "در حال شروع"}
    return status.get(worker, "نامشخص"), timer


class CatalogBotForm(forms.ModelForm):
    AVAILABLE_MODES = {
        CatalogBotJob.Mode.FAST, CatalogBotJob.Mode.LIVE_PRICE, CatalogBotJob.Mode.LIVE_STOCK,
        CatalogBotJob.Mode.LIVE_IMPORT, CatalogBotJob.Mode.LIVE_BOTH, CatalogBotJob.Mode.LIVE_DESC,
        CatalogBotJob.Mode.LIVE_GROUP, CatalogBotJob.Mode.LIVE_META, CatalogBotJob.Mode.LIVE_COVERS,
        CatalogBotJob.Mode.REBUILD, CatalogBotJob.Mode.REPAIR,
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["mode"].choices = [
            (value, label) for value, label in CatalogBotJob.Mode.choices
            if value in self.AVAILABLE_MODES
        ]

    codes = forms.CharField(required=False, max_length=4000, label="لینک یا کد کتاب در ایران‌کتاب",
                            help_text="تا ۱۰۰ لینک یا کد با فاصله یا ویرگول." , widget=forms.Textarea(attrs={"rows": 3, "placeholder": "https://www.iranketab.ir/book/1036"}))
    limit = forms.IntegerField(required=False, min_value=1, label="حداکثر کتاب در اجرای زنده",
                               help_text="خالی برای همه. برای آزمایش ابتدا ۱۰ کتاب انتخاب کنید.")

    confirm_full = forms.BooleanField(required=False, label="تأیید آگاهانه بازسازی سراسری")
    workers = forms.IntegerField(
        required=False, min_value=1, max_value=6, initial=3,
        label="درخواست هم‌زمان",
        help_text="بین ۱ تا ۶ (پیش‌فرض امن برای سرور مشترک: ۳).",
    )
    request_delay = forms.FloatField(
        required=False, min_value=0.25, max_value=5.0, initial=0.5,
        label="فاصله درخواست‌ها (ثانیه)",
        help_text="بین ۰٫۲۵ تا ۵ ثانیه (پیش‌فرض: ۰٫۵).",
    )
    batch_size = forms.IntegerField(
        required=False, min_value=16, max_value=200, initial=48,
        label="اندازه بسته پردازش",
        help_text="تعداد کتاب در هر بسته تراکنش کوتاه (۱۶ تا ۲۰۰).",
    )

    def clean_codes(self):
        value = self.cleaned_data["codes"]
        codes = []
        for token in re.split(r"[,،\s]+", value):
            if not token:
                continue
            if token.startswith(("https://", "http://")):
                address = urlsplit(token)
                match = re.fullmatch(r"/book/([0-9]{1,40})(?:-[^/]+)?/?", address.path)
                if address.hostname not in {"iranketab.ir", "www.iranketab.ir"} or not match:
                    raise forms.ValidationError("نشانی باید صفحهٔ کتاب در ایران‌کتاب باشد.")
                token = match.group(1)
            codes.append(token)
        codes = list(dict.fromkeys(codes))
        if len(codes) > 100 or any(not re.fullmatch(r"\d{1,40}", c) for c in codes):
            raise forms.ValidationError("حداکثر ۱۰۰ کد عددی مجاز است.")
        return ["".join(str(int(ch)) for ch in c) for c in codes]

    def clean(self):
        data = super().clean()
        from .iran_live import NETWORK_MODES
        if data.get("mode") == CatalogBotJob.Mode.LIVE_IMPORT:
            if not data.get("codes") or data.get("limit") or data.get("publisher"):
                raise forms.ValidationError("برای ثبت تمام نسخه‌های اثر، لینک یا کد کتاب را وارد کنید؛ سقف تعداد لازم نیست.")
        if data.get("mode") not in NETWORK_MODES and (data.get("codes") or data.get("limit")):
            raise forms.ValidationError("محدودیت تعداد و کدها فقط برای حالت زنده است.")
        if data.get("mode") == CatalogBotJob.Mode.REBUILD and not data.get("preview") and not (data.get("codes") or data.get("limit") or data.get("publisher") or data.get("confirm_full")):
            raise forms.ValidationError("برای بازسازی سراسری ابتدا پیش‌نمایش بگیرید و برای اجرای واقعی تأیید صریح لازم است.")
        return data

    def save(self, commit=True):
        self.instance.summary = {"edition_policy": "iranketab_only"}
        for field in ("limit", "codes", "workers", "request_delay", "batch_size"):
            if self.cleaned_data.get(field) not in (None, "", []):
                self.instance.summary[field] = self.cleaned_data[field]
        return super().save(commit=commit)

    class Meta:
        model = CatalogBotJob
        fields = ("mode", "publisher", "preview")
        labels = {"mode": "نوع اجرا", "publisher": "نام ناشر (خالی برای همه)", "preview": "فقط پیش‌نمایش"}
        widgets = {"publisher": forms.TextInput(attrs={"list": "catalog-publishers"})}


def publisher_key(name):
    name = name.translate(str.maketrans("يك", "یک"))
    name = normalize_title(name)
    return re.sub(r"^(?:انتشارات|نشر) ", "", name).strip()


@lru_cache(maxsize=1)
def approved_publisher_keys():
    return frozenset(publisher_key(item["name"]) for item in configured_publishers()) - {""}


@lru_cache(maxsize=1)
def configured_publishers():
    return read_publishers(DEFAULT_PUBLISHERS)


@lru_cache(maxsize=1)
def publisher_discounts():
    exact, normalized = {}, {}
    for item in configured_publishers():
        name = normalize_title(item["name"])
        rate = Decimal(str(item["discount"]))
        exact.setdefault(name, set()).add(rate)
        normalized.setdefault(publisher_key(name), set()).add(rate)
    return exact, normalized


def configured_publisher_discount(name):
    exact, normalized = publisher_discounts()
    rates = exact.get(normalize_title(name), normalized.get(publisher_key(name), ()))
    return next(iter(rates)) if len(rates) == 1 else None


def approved_edition(code, publisher):
    return bool(re.fullmatch(r"[0-9]{1,40}", code or "") and publisher_key(publisher or "") in approved_publisher_keys())


def normalize_title(value):
    return re.sub(r"[\s‌]+", " ", value.translate(str.maketrans("يك", "یک"))).strip()


def valid_list_price(value):
    try:
        return bool(_number(value, "price", 0))
    except ValueError:
        return False


def source_rows(source, publisher):
    with source.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames:
            raise ValueError("خروجی بات عنوان ستون ندارد.")
        columns = {field: HEADER_MAP[field.strip().casefold()] for field in reader.fieldnames
                   if field and field.strip().casefold() in HEADER_MAP}
        # This specific crawler writes the back-cover price under its legacy heading.
        if "price" not in columns.values() and "قیمت تخفیفی (تومان)" in reader.fieldnames:
            columns["قیمت تخفیفی (تومان)"] = "price"
        if not {"code", "title", "publisher"}.issubset(columns.values()):
            raise ValueError("ستون‌های لازم در خروجی بات نیست.")
        for raw in reader:
            if None in raw or any(raw.get(field) is None for field in columns):
                continue
            row = {key: raw[field].strip() for field, key in columns.items()
                   if key not in {"sale_price", "stock", "slug", "cover_url", "is_featured"}}
            if not row.get("title") or not re.fullmatch(r"[0-9]{1,40}", row.get("code", "")):
                continue
            if publisher and publisher_key(row.get("publisher", "")) != publisher_key(publisher):
                continue
            row.setdefault("source_availability", "نامشخص")
            if row["source_availability"].replace("‌", "") not in {"موجود", "ناموجود"}:
                row["source_availability"] = "نامشخص"
            raw_reason = row.get("source_availability_reason", "").strip().casefold()
            if raw_reason in {"explicit", "صریح", "صريح"}:
                row["source_availability_reason"] = "explicit"
            elif raw_reason in {"unknown", "نامشخص"}:
                row["source_availability_reason"] = "unknown"
            elif row["source_availability"] in {"موجود", "ناموجود"}:
                row["source_availability_reason"] = "explicit"
            else:
                row["source_availability_reason"] = "unknown"
            yield row


LEGACY_COVER_HOSTS = ("qoqnoosp.com", "cheshmehdis.com")


def _is_legacy_external_cover(value):
    parts = urlsplit(value or "")
    return parts.scheme in {"http", "https"} and any(
        parts.netloc.endswith(host) for host in LEGACY_COVER_HOSTS
    )


def apply_covers(rows, existing, images, preview):
    selected = []
    for row in rows:
        code = row["code"]
        books = existing.get(code, [])
        if len(books) != 1:
            continue
        book = books[0]
        if book.cover_url and not _is_legacy_external_cover(book.cover_url):
            continue
        if normalize_title(book.title) != normalize_title(row["title"]):
            continue
        image = images / f"{code}.jpg"
        if image.is_file() and 0 < image.stat().st_size <= MAX_IMAGE_BYTES:
            selected.append(image)
        elif not preview:
            Book.objects.filter(pk=book.pk).update(
                cover_download_attempts=book.cover_download_attempts + 1,
                last_cover_attempt_at=timezone.now(),
            )
    if preview or not selected:
        return len(selected), 0
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        for image in selected:
            archive.write(image, image.name)
    linked, _ = import_book_covers(ContentFile(data.getvalue()))
    if linked:
        Book.objects.filter(code__in=[image.stem for image in selected]).update(
            cover_download_attempts=0, last_cover_attempt_at=timezone.now()
        )
    return len(selected), linked


def run_job(job, source):
    rows = {}
    repeats = set()
    for row in source_rows(source, job.publisher):
        code = row["code"]
        if code in rows:
            repeats.add(code)
        rows[code] = row
    for code in repeats:
        rows.pop(code)
    if not rows:
        raise ValueError("برای محدودهٔ انتخابی ردیفی در خروجی بات پیدا نشد.")

    unknown_stock = sum(1 for row in rows.values() if row.get("source_availability") == "نامشخص")
    stock_brake = len(rows) >= 128 and unknown_stock * 4 > len(rows)
    summary = dict(matched=0, new_candidates=0, created=0, updated=0,
                   cover_candidates=0, covers=0, skipped=len(repeats), failed_batches=0,
                   missing_price=0, isbn_review=0, ready_new=0,
                   total_rows=len(rows), unknown_stock=unknown_stock,
                   stock_brake=stock_brake,
                   brake_reason="unknown_over_25_percent" if stock_brake else "")
    items = list(rows.values())
    for start in range(0, len(items), 16):
        batch = items[start:start + 16]
        codes = [row["code"] for row in batch]
        with transaction.atomic():
            matches = {}
            books = Book.objects.filter(code__in=codes).only("code", "title", "cover_url", "cover_download_attempts")
            if not job.preview:
                books = books.select_for_update()
            for book in books:
                matches.setdefault(book.code, []).append(book)
            batch = [row for row in batch if len(matches.get(row["code"], [])) < 2]
            summary["matched"] += sum(row["code"] in matches for row in batch)
            summary["new_candidates"] += sum(row["code"] not in matches for row in batch)
            summary["skipped"] += len(codes) - len(batch)
            if job.mode in {job.Mode.FULL, job.Mode.NEW, job.Mode.PRICE, job.Mode.DETAILS}:
                records = []
                unlinked_isbns = set(Book.objects.filter(
                    code="", isbn__in={row["isbn"] for row in batch if row.get("isbn")},
                ).values_list("isbn", flat=True))
                for row in batch:
                    if job.mode == job.Mode.NEW and row["code"] in matches:
                        continue
                    if job.mode in {job.Mode.PRICE, job.Mode.DETAILS} and row["code"] not in matches:
                        continue
                    if job.mode == job.Mode.DETAILS:
                        row = {key: value for key, value in row.items()
                               if key not in {"price", "source_availability"}}
                        row["source_availability"] = "نامشخص"
                    if job.mode in {job.Mode.FULL, job.Mode.NEW} and row["code"] not in matches:
                        if not approved_edition(row["code"], row.get("publisher")):
                            summary["skipped"] += 1
                            continue
                        if job.mode == job.Mode.NEW and row.get("isbn") in unlinked_isbns:
                            summary["isbn_review"] += 1
                            continue
                        if not valid_list_price(row.get("price", "")):
                            summary["missing_price"] += 1
                            continue
                        summary["ready_new"] += 1
                    if job.mode in {job.Mode.FULL, job.Mode.NEW} and row["code"] not in matches and row["source_availability"] == "نامشخص":
                        # List a new title with unknown availability without offering it for purchase.
                        row = {**row, "stock": "0"}
                    if row.get("source_availability") in {"نامشخص", ""} and row["code"] in matches:
                        row = {**row, "stock": "", "source_availability": "", "source_availability_reason": ""}
                    records.append(row)
                if records and not job.preview:
                    output = io.StringIO(newline="")
                    columns = sorted(set().union(*(row.keys() for row in records)))
                    writer = csv.DictWriter(output, fieldnames=columns)
                    writer.writeheader()
                    writer.writerows(records)
                    try:
                        result = import_books_csv(ContentFile(output.getvalue().encode("utf-8")),
                                                  price_stock_only=job.mode == job.Mode.PRICE,
                                                  existing_only=job.mode in {job.Mode.PRICE, job.Mode.DETAILS},
                                                  create_only=job.mode == job.Mode.NEW,
                                                  unknown_as_unavailable=False, preserve_existing_description=True,
                                                  automated=True)
                    except BookCSVImportError:
                        summary["failed_batches"] += 1
                        summary["skipped"] += len(records)
                    else:
                        for field in ("created", "updated", "skipped"):
                            summary[field] += result[field]

            if job.mode in {job.Mode.COVERS, job.Mode.FULL, job.Mode.NEW}:
                if job.mode == job.Mode.NEW:
                    batch = [row for row in batch if row["code"] not in matches]
                if job.mode in {job.Mode.FULL, job.Mode.NEW} and not job.preview:
                    for book in Book.objects.select_for_update().filter(code__in=codes).only("code", "title", "cover_url", "cover_download_attempts"):
                        if book.code not in matches:
                            matches.setdefault(book.code, []).append(book)
                try:
                    candidates, linked = apply_covers(batch, matches, source.parent.parent / "images", job.preview)
                except BookCSVImportError:
                    summary["failed_batches"] += 1
                else:
                    summary["cover_candidates"] += candidates
                    summary["covers"] += linked
        CatalogBotJob.objects.filter(pk=job.pk).update(summary=summary)
    if stock_brake:
        raise ValueError("ترمز ایمنی: بیش از ۲۵٪ از ردیف‌های فایل موجودی نامشخص دارند.")
    return summary

