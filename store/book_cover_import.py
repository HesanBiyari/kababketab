import hashlib
import io
import re
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from PIL import Image, ImageOps

from .book_csv_import import BookCSVImportError
from .models import Book
from .templatetags.book_media import generate_thumbnail


MAX_COVER_ZIP_BYTES = 100 * 1024 * 1024
MAX_IMAGE_BYTES = 5 * 1024 * 1024
# Entries larger than this are skipped (not converted) to bound zip-bomb risk;
# ordinary covers above 5 MB are downscaled instead of rejected.
MAX_IMAGE_ENTRY_BYTES = 25 * 1024 * 1024
ALLOWED_SUFFIXES = {".jpg", ".jpeg", ".webp", ".png"}


def normalize_cover_image(data):
    """Validate by content and return (bytes, extension).

    Accepts real JPEG, WebP and PNG (by magic/format, not file name).
    PNG and oversized images are converted/downscaled to JPEG <= 5 MB.
    Raises ValueError for anything that is not a usable cover image.
    """
    try:
        image_obj = Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP"])
        if image_obj.width * image_obj.height > 16_000_000 or min(image_obj.size) < 40:
            image_obj.close()
            raise ValueError("ابعاد نامعتبر عکس")
        image_obj.load()
    except Exception as exc:
        raise ValueError("عکس قابل خواندن نیست") from exc
    with image_obj as im:
        fmt = (im.format or "").upper()
        if fmt == "JPEG" and len(data) <= MAX_IMAGE_BYTES:
            return data, "jpg"
        if fmt == "WEBP" and len(data) <= MAX_IMAGE_BYTES:
            return data, "webp"
        image = ImageOps.exif_transpose(im).convert("RGB")
    for _ in range(8):
        out = io.BytesIO()
        image.save(out, "JPEG", quality=91)
        payload = out.getvalue()
        if len(payload) <= MAX_IMAGE_BYTES:
            return payload, "jpg"
        width, height = image.size
        if max(width, height) <= 80:
            break
        image = image.resize((max(1, width // 2), max(1, height // 2)))
    raise ValueError("عکس پس از کوچک‌سازی هم بزرگ‌تر از سقف مجاز است")


def import_book_covers(upload):
    """Link covers by book code; skip (and count) bad images individually."""
    if upload.size > MAX_COVER_ZIP_BYTES:
        raise BookCSVImportError(["سقف فایل ZIP جلدها ۱۰۰ مگابایت است."])

    try:
        with ZipFile(upload) as archive:
            entries = {}
            skipped = []
            members = archive.infolist()
            if len(members) > 10_000:
                raise BookCSVImportError(["هر ZIP حداکثر ۱۰٬۰۰۰ عضو می‌پذیرد."])
            for member in members:
                name = PurePosixPath(member.filename.replace("\\", "/"))
                if member.is_dir() or name.suffix.lower() not in ALLOWED_SUFFIXES:
                    continue
                if not re.fullmatch(r"[0-9]{1,40}", name.stem):
                    continue
                if name.stem in entries:
                    skipped.append(name.stem)
                    continue
                if member.file_size > MAX_IMAGE_ENTRY_BYTES:
                    skipped.append(name.stem)
                    continue
                entries[name.stem] = member
            if not entries:
                raise BookCSVImportError(["در ZIP عکسی با نام کد کتاب، مانند 219650.jpg، پیدا نشد."])
            if len(entries) > 5000:
                raise BookCSVImportError(["هر بسته حداکثر ۵۰۰۰ جلد می‌پذیرد."])

            if sum(entry.file_size for entry in entries.values()) > 512 * 1024 * 1024:
                raise BookCSVImportError(["حجم بازشدهٔ جلدها بیش از ۵۱۲ مگابایت است. بسته را تقسیم کنید."])
            books = {}
            duplicate_codes = set()
            codes = list(entries)
            for start in range(0, len(codes), 500):
                for book in Book.objects.filter(code__in=codes[start:start + 500]).only("code", "cover_url"):
                    if book.code in books:
                        duplicate_codes.add(book.code)
                        continue
                    books[book.code] = book
            for code in duplicate_codes:
                books.pop(code, None)
                skipped.append(code)
            skipped.extend(code for code in entries if code not in books and code not in duplicate_codes)

            prepared = []
            for code, book in books.items():
                try:
                    data, extension = normalize_cover_image(archive.read(entries[code]))
                except Exception:
                    skipped.append(code)
                    continue
                digest = hashlib.sha256(data).hexdigest()
                name = f"book-covers/{digest}.{extension}"
                if not default_storage.exists(name):
                    name = default_storage.save(name, ContentFile(data))
                book.cover_url = default_storage.url(name)
                generate_thumbnail(name)
                prepared.append(book)
            if prepared:
                Book.objects.bulk_update(prepared, ["cover_url"], batch_size=250)
    except (BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise BookCSVImportError(["فایل ZIP خراب است یا با رمز یا فشرده‌سازی پشتیبانی‌نشده ساخته شده است."]) from exc

    return len(prepared), len(skipped)
