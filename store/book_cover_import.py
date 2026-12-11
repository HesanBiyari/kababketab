import hashlib
import re
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage

from .book_csv_import import BookCSVImportError
from .models import Book
from .templatetags.book_media import generate_thumbnail


MAX_COVER_ZIP_BYTES = 100 * 1024 * 1024
MAX_IMAGE_BYTES = 5 * 1024 * 1024


def import_book_covers(upload):
    if upload.size > MAX_COVER_ZIP_BYTES:
        raise BookCSVImportError(["سقف فایل ZIP جلدها ۱۰۰ مگابایت است."])

    try:
        with ZipFile(upload) as archive:
            entries = {}
            members = archive.infolist()
            if len(members) > 10_000:
                raise BookCSVImportError(["هر ZIP حداکثر ۱۰٬۰۰۰ عضو می‌پذیرد."])
            for member in members:
                name = PurePosixPath(member.filename.replace("\\", "/"))
                if member.is_dir() or name.suffix.lower() not in {".jpg", ".jpeg", ".webp"}:
                    continue
                if not re.fullmatch(r"[0-9]{1,40}", name.stem):
                    continue
                if name.stem in entries:
                    raise BookCSVImportError([f"برای کد {name.stem} بیش از یک عکس در ZIP وجود دارد."])
                if member.file_size > MAX_IMAGE_BYTES:
                    raise BookCSVImportError([f"سقف هر عکس ۵ مگابایت است. کد کتاب {name.stem}"])
                entries[name.stem] = member
            if not entries:
                raise BookCSVImportError(["در ZIP عکسی با نام کد کتاب، مانند 219650.jpg، پیدا نشد."])
            if len(entries) > 5000 or sum(member.file_size for member in entries.values()) > MAX_COVER_ZIP_BYTES:
                raise BookCSVImportError(["هر بسته حداکثر ۵۰۰۰ جلد و ۱۰۰ مگابایت عکس بازشده می‌پذیرد."])

            books = {}
            codes = list(entries)
            for start in range(0, len(codes), 500):
                for book in Book.objects.filter(code__in=codes[start:start + 500]).only("code", "cover_url"):
                    if book.code in books:
                        raise BookCSVImportError([f"کد {book.code} به چند کتاب اشاره می‌کند."])
                    books[book.code] = book

            covers = []
            for code, book in books.items():
                data = archive.read(entries[code])
                if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                    extension = "webp"
                elif data.startswith(b"\xff\xd8\xff"):
                    extension = "jpg"
                else:
                    raise BookCSVImportError([f"عکس کد {code} باید JPEG یا WebP باشد."])
                digest = hashlib.sha256(data).hexdigest()
                covers.append((book, f"book-covers/{digest}.{extension}"))

            for book, name in covers:
                if not default_storage.exists(name):
                    name = default_storage.save(name, ContentFile(archive.read(entries[book.code])))
                book.cover_url = default_storage.url(name)
                generate_thumbnail(name)
            Book.objects.bulk_update(books.values(), ["cover_url"])
    except (BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise BookCSVImportError(["فایل ZIP خراب است یا با رمز یا فشرده‌سازی پشتیبانی‌نشده ساخته شده است."]) from exc

    return len(books), len(entries) - len(books)
