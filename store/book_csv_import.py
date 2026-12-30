"""Import book catalog rows from a UTF-8 CSV upload in the admin."""

import csv
import io
import re

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.text import slugify
from django.core.validators import URLValidator
from scripts.catalog_bot.edition_filter import is_signed_edition

from .models import Author, Book, Category, Publisher


MAX_CSV_BYTES = 20 * 1024 * 1024
ALIASES = {
    "title": ("title", "عنوان", "عنوان کتاب", "نام کتاب"),
    "title_latin": ("title_latin", "عنوان لاتین", "اسم لاتین", "نام لاتین", "عنوان انگلیسی", "نام انگلیسی"),
    "slug": ("slug", "شناسه url"),
    "code": ("code", "کد کتاب", "شناسه کتاب"),
    "source_work_code": ("source_work_code", "کد اثر ایران‌کتاب"),
    "isbn": ("isbn", "شابک"),
    "author": ("author", "نویسنده"),
    "translator": ("translator", "مترجم"),
    "publisher": ("publisher", "ناشر"),
    "categories": ("categories", "موضوع ها", "موضوع‌ها", "دسته بندی", "دسته‌بندی", "ژانر / دسته‌بندی"),
    "description": ("description", "معرفی", "توضیحات", "معرفی کتاب"),
    "price": ("price", "قیمت", "قیمت اصلی", "قیمت تومان", "قیمت پشت جلد (تومان)"),
    "sale_price": ("sale_price", "قیمت با تخفیف", "قیمت تخفیف خورده"),
    "stock": ("stock", "موجودی"),
    "weight_grams": ("weight_grams", "وزن", "وزن گرم", "وزن (گرم)"),
    "pages": ("pages", "تعداد صفحه", "صفحات", "تعداد صفحات"),
    "volume_count": ("volume_count", "تعداد جلد", "تعداد مجلد"),
    "publication_year": ("publication_year", "سال انتشار شمسی", "سال شمسی"),
    "publication_year_gregorian": ("publication_year_gregorian", "سال انتشار میلادی", "سال میلادی"),
    "format_size": ("format_size", "قطع"),
    "cover_type": ("cover_type", "نوع جلد"),
    "edition_number": ("edition_number", "نوبت چاپ", "سری چاپ"),
    "cover_url": ("cover_url", "نشانی جلد", "تصویر جلد", "آدرس تصویر جلد"),
    "is_featured": ("is_featured", "پیشنهاد ویژه"),
    "source_availability": ("source_availability", "وضعیت موجودی",),
    "source_availability_reason": ("source_availability_reason", "دلیل وضعیت موجودی", "علت وضعیت موجودی"),
}
HEADER_MAP = {alias.strip().casefold(): key for key, aliases in ALIASES.items() for alias in aliases}
INTEGER_FIELDS = {
    "price", "sale_price", "stock", "weight_grams", "pages", "volume_count", "publication_year",
    "publication_year_gregorian", "edition_number",
}
TEXT_FIELDS = {"title", "title_latin", "slug", "code", "source_work_code", "isbn", "translator", "description", "format_size", "cover_type", "cover_url"}
CLEAR = {"پاک شود", "حذف", "clear"}
PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


class BookCSVImportError(Exception):
    def __init__(self, errors):
        self.errors = errors
        super().__init__("فایل وارد نشد؛ ردیف‌های دارای خطا را اصلاح کنید و دوباره بارگذاری کنید.")


def _read_csv(uploaded_file):
    if uploaded_file.size > MAX_CSV_BYTES:
        raise BookCSVImportError([f"سقف فایل CSV برابر {MAX_CSV_BYTES // (1024 * 1024)} مگابایت است."])
    raw = uploaded_file.read()
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            content = raw.decode("cp1256")
        except UnicodeDecodeError as exc:
            raise BookCSVImportError(["رمزگذاری CSV باید UTF-8 یا Windows-1256 باشد."]) from exc
    sample = content[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(content), dialect=dialect)
    if not reader.fieldnames:
        raise BookCSVImportError(["ردیف عنوان ستون‌ها در فایل پیدا نشد."])
    normalized_fields = {}
    for field in reader.fieldnames:
        if field:
            key = HEADER_MAP.get(field.strip().lstrip("\ufeff").casefold())
            if key:
                normalized_fields[field] = key
    if not normalized_fields:
        raise BookCSVImportError(["نام ستون‌ها شناخته نشد. از فایل نمونهٔ پنل استفاده کنید."])
    rows = []
    for line_number, raw_row in enumerate(reader, start=2):
        row = {normalized_fields[key]: (value or "").strip() for key, value in raw_row.items() if key in normalized_fields}
        if any(row.values()):
            rows.append((line_number, row))
    if not rows:
        raise BookCSVImportError(["فایل CSV هیچ ردیف کتابی ندارد."])
    return rows


def _number(value, field, line_number, nullable=False):
    value = value.translate(PERSIAN_DIGITS).strip().replace("تومان", "").replace("٬", "").replace(",", "").replace(" ", "")
    if value.casefold() in CLEAR and nullable:
        return None
    if not re.fullmatch(r"\d+", value):
        if field == "stock":
            raise ValueError(
                "موجودی باید تعداد نسخه‌های قابل فروش در انبار خودتان به‌شکل عدد صحیح باشد؛ "
                "عبارت‌هایی مثل «موجود» تعداد را مشخص نمی‌کنند. اگر تعداد را نمی‌دانید، "
                "خانه را خالی بگذارید تا موجودی قبلی حفظ شود؛ برای کتاب تازه موجودی صفر می‌ماند."
            )
        raise ValueError(f"ستون {ALIASES[field][1]} باید عدد صحیح نامنفی باشد.")
    return int(value)


def _unique_slug(model, value):
    base = slugify(value, allow_unicode=True) or "book"
    max_length = model._meta.get_field("slug").max_length
    candidate, suffix = base[:max_length], 2
    while model.objects.filter(slug=candidate).exists():
        ending = f"-{suffix}"
        candidate = base[:max_length - len(ending)] + ending
        suffix += 1
    return candidate


def _named_object(model, name):
    name = name.strip()
    existing = model.objects.filter(name__iexact=name).first()
    if existing:
        return existing
    obj = model(name=name, slug=_unique_slug(model, name))
    if model is Publisher:
        from .catalog_bot import configured_publisher_discount

        rate = configured_publisher_discount(name)
        if rate is not None:
            obj.discount_percent = rate
    obj.save()
    return obj


def _find_book(row):
    books = Book.objects.select_for_update()
    if "source_availability" in row and row.get("code"):
        # A source code identifies one edition. Different source codes can share an ISBN.
        matches = list(books.filter(code=row["code"])[:2])
        if not matches and row.get("isbn"):
            matches = list(books.filter(code="", isbn=row["isbn"])[:2])
        if len(matches) > 1:
            raise ValueError("کد کتاب یا شابک به چند کتاب اشاره می‌کند؛ تطبیق دستی لازم است.")
        return matches[0] if matches else None

    matches = []
    for field in ("isbn", "code", "slug"):
        value = row.get(field, "").strip()
        if value:
            found = list(books.filter(**{field: value})[:2])
            if len(found) > 1:
                raise ValueError(f"مقدار {field} در چند کتاب تکراری است؛ تطبیق دستی لازم است.")
            if found and found[0] not in matches:
                matches.append(found[0])
    if len(matches) > 1:
        raise ValueError("شابک، کد یا شناسهٔ این ردیف به کتاب‌های متفاوتی اشاره می‌کند.")
    return matches[0] if matches else None


def import_books_csv(uploaded_file, *, price_stock_only=False, existing_only=False, create_only=False, unknown_as_unavailable=False, preserve_existing_description=False, skip_invalid=False, approved_only=False, automated=False):
    """Upsert books by ISBN/code/slug. Strict by default. Panel imports isolate invalid rows."""
    rows = _read_csv(uploaded_file)
    created = updated = skipped = 0
    errors = []
    url_validator = URLValidator(schemes=("http", "https"))

    with transaction.atomic():
        for line_number, row in rows:
            try:
                with transaction.atomic():
                    if is_signed_edition(row.get("title", ""), row.get("code", "")):
                        skipped += 1
                        continue
                    if price_stock_only:
                        if not any(row.get(field) for field in ("isbn", "code", "slug")):
                            raise ValueError("برای به‌روزرسانی قیمت و موجودی، شابک یا کد کتاب لازم است.")
                        row = {field: row[field] for field in (
                            "isbn", "code", "slug", "price", "sale_price", "stock", "source_availability",
                            "source_availability_reason",
                        ) if field in row}
                    book = _find_book(row)
                    if book and (book.is_signed or (automated and book.bot_sync_locked)):
                        skipped += 1
                        continue
                    is_new = book is None
                    if (is_new and (price_stock_only or existing_only)) or (not is_new and create_only):
                        skipped += 1
                        continue
                    before = None if is_new else (book.price, book.sale_price, book.stock, book.last_stock_status_reason)
                    price_missing = not row.get("price")
                    source_availability = row.get("source_availability", "").replace("‌", "").replace("ي", "ی")
                    if approved_only:
                        from .catalog_bot import approved_edition
                        if is_new and not approved_edition(row.get("code"), row.get("publisher")):
                            raise ValueError("کتاب تازه باید کد عددی ایران‌کتاب و ناشر مجاز داشته باشد.")
                        if not is_new and row.get("code") and book.code != row["code"]:
                            raise ValueError("کد نسخه با کتاب موجود یکسان نیست.")
                    if is_new:
                        title = row.get("title", "").strip()
                        if not title:
                            raise ValueError("برای کتاب تازه، عنوان لازم است.")
                        if not any(row.get(field, "").strip() for field in ("isbn", "code", "slug")):
                            raise ValueError("برای تطبیق یا ساخت کتاب، شابک یا کد کتاب لازم است.")
                        if price_missing:
                            if source_availability in {"موجود", "ناموجود", "نامشخص"}:
                                skipped += 1
                                continue
                            raise ValueError("برای کتاب تازه، قیمت پشت جلد لازم است.")
                        if source_availability == "نامشخص" and not row.get("stock") and not unknown_as_unavailable:
                            skipped += 1
                            continue
                        book = Book(title=title, slug=row.get("slug", "").strip() or _unique_slug(Book, title))

                    for field in (() if price_stock_only else TEXT_FIELDS):
                        if field == "description" and preserve_existing_description and not is_new and book.description.strip():
                            continue
                        value = row.get(field, "").strip()
                        if not value:
                            continue
                        if value.casefold() in CLEAR:
                            if field in {"title", "slug", "code", "isbn"}:
                                raise ValueError(f"ستون {field} قابل خالی‌کردن نیست.")
                            value = ""
                        if field == "cover_url" and value:
                            url_validator(value)
                        setattr(book, field, value)

                    for field in INTEGER_FIELDS:
                        if (skip_invalid and not is_new and field in {"price", "sale_price"}
                                and source_availability in {"نامشخص", "ناموجود"}):
                            continue
                        value = row.get(field, "").strip()
                        if not value:
                            continue
                        parsed = _number(value, field, line_number, nullable=field in {"sale_price", "pages", "publication_year", "publication_year_gregorian", "edition_number"})
                        setattr(book, field, parsed)

                    # The standard CSV price is the publisher's undiscounted list price.
                    # A non-empty legacy sale_price column remains an explicit per-book override.
                    if "source_availability" not in row and row.get("price", "").strip() and not row.get("sale_price", "").strip():
                        book.sale_price = None

                    raw_reason = row.get("source_availability_reason", "").strip().casefold()
                    if raw_reason in {"explicit", "صریح", "صريح"}:
                        status_reason = "explicit"
                    elif raw_reason in {"unknown", "نامشخص"}:
                        status_reason = "unknown"
                    elif source_availability in {"موجود", "ناموجود"}:
                        status_reason = "explicit"
                    elif source_availability == "نامشخص":
                        status_reason = "unknown"
                    else:
                        status_reason = ""
                    if status_reason:
                        book.last_stock_status_reason = status_reason

                    if source_availability == "ناموجود" or (unknown_as_unavailable and source_availability == "نامشخص"):
                        book.stock = 0
                    elif source_availability == "موجود" and book.price > 0:
                        book.stock = max(1, book.stock)

                    featured = row.get("is_featured", "").strip().casefold()
                    if featured:
                        if featured in {"بله", "آری", "yes", "true", "1"}:
                            book.is_featured = True
                        elif featured in {"خیر", "نه", "no", "false", "0"}:
                            book.is_featured = False
                        else:
                            raise ValueError("ستون پیشنهاد ویژه باید بله یا خیر باشد.")

                    author = row.get("author", "").strip()
                    if author:
                        book.author = None if author.casefold() in CLEAR else _named_object(Author, author)
                    publisher = row.get("publisher", "").strip()
                    if publisher:
                        book.publisher = None if publisher.casefold() in CLEAR else _named_object(Publisher, publisher)
                    category_value = row.get("categories", "").strip()
                    if category_value:
                        if category_value.casefold() in CLEAR:
                            if book.pk:
                                book.categories.clear()
                        else:
                            category_names = [name.strip() for name in re.split(r"[,،|]", category_value) if name.strip()]
                            categories = [_named_object(Category, name) for name in category_names]
                            if book.pk:
                                book.categories.set(categories)
                            else:
                                book._csv_categories = categories

                    if book.sale_price is not None and book.sale_price > book.price:
                        raise ValueError("قیمت با تخفیف نمی‌تواند از قیمت اصلی بیشتر باشد.")
                    if price_stock_only and before == (book.price, book.sale_price, book.stock, book.last_stock_status_reason):
                        skipped += 1
                        continue
                    book.full_clean(exclude=["categories"])
                    if price_stock_only:
                        book.save(update_fields=["price", "sale_price", "stock", "last_stock_status_reason"])
                    else:
                        book.save()
                    if getattr(book, "_csv_categories", None):
                        book.categories.set(book._csv_categories)
                    if is_new:
                        created += 1
                    else:
                        updated += 1
            except (ValueError, ValidationError) as exc:
                detail = "; ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
                errors.append(f"ردیف {line_number}: {detail}")

        if errors and not skip_invalid:
            transaction.set_rollback(True)
            raise BookCSVImportError(errors[:30])

    result = {"created": created, "updated": updated, "skipped": skipped + len(errors), "total": created + updated}
    if errors:
        result["errors"] = errors[:30]
    return result

