"""Verify local originals and replace only confirmed defects with validated new files."""

import hashlib
import re
from collections import Counter
from io import BytesIO

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from PIL import Image

from store.book_cover_import import MAX_IMAGE_BYTES
from store.catalog_source_state import source_blocked_today
from store.iran_live import Fetcher, Mode
from store.models import Book
from store.templatetags.book_media import generate_thumbnail, local_cover_name


def defect(data, placeholders):
    if hashlib.sha256(data).hexdigest() in placeholders:
        return "placeholder"
    try:
        with Image.open(BytesIO(data)) as image:
            if image.width * image.height > 16_000_000 or min(image.size) < 40:
                return "size"
            image.load()
            if image.format == "JPEG" and not data.rstrip().endswith(b"\xff\xd9"):
                return "incomplete"
            if all(low == high for low, high in image.getextrema()):
                return "blank"
    except (OSError, ValueError, Image.DecompressionBombError):
        return "corrupt"
    return ""


def inspect_cover(name, placeholders):
    try:
        with default_storage.open(name, "rb") as source:
            data = source.read(MAX_IMAGE_BYTES + 1)
            if len(data) > MAX_IMAGE_BYTES:
                return "oversize-review"
    except FileNotFoundError:
        return "missing"
    return defect(data, placeholders)


class Command(BaseCommand):
    help = "Check existing local cover references. Use --apply to repair verified defects."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--book-id", action="append", type=int)
        parser.add_argument("--placeholder-sha256", action="append", default=[])

    def handle(self, *args, **opts):
        placeholders = set(opts["placeholder_sha256"])
        if any(not re.fullmatch("[a-f0-9]{64}", digest) for digest in placeholders):
            raise CommandError("Invalid placeholder digest")
        books = Book.objects.exclude(cover_url="").order_by("pk")
        if opts["book_id"]:
            books = books.filter(pk__in=opts["book_id"])
        counts = Counter()
        client = Fetcher(0.5)
        try:
            for book in books.iterator(chunk_size=500):
                name = local_cover_name(book.cover_url)
                if not name:
                    counts["unrecognized"] += 1
                    continue
                reason = inspect_cover(name, placeholders)
                counts[reason or "healthy"] += 1
                if not reason:
                    continue
                self.stdout.write(f"book={book.pk} reason={reason}")
                if not opts["apply"] or reason == "oversize-review":
                    continue
                if client.blocked.is_set() or source_blocked_today():
                    raise CommandError("Source unavailable. Stopping repairs.")
                if not re.fullmatch("[0-9]{1,40}", book.code):
                    counts["invalid_code"] += 1
                    continue
                client.prepare_paths([book])
                row, image, error = client.read(book, Mode.REPAIR)
                if error or not image or defect(image, placeholders):
                    counts["unresolved"] += 1
                    self.stdout.write(f"book={book.pk} rejected={error or 'image'}")
                    continue
                # Storage allocates a fresh name on collision, retaining the old file.
                digest = hashlib.sha256(image).hexdigest()
                fresh = default_storage.save(f"book-covers/{digest}.jpg", ContentFile(image))
                if inspect_cover(fresh, placeholders) or not generate_thumbnail(fresh):
                    counts["storage_error"] += 1
                    continue
                changed = Book.objects.filter(
                    pk=book.pk, code=book.code, isbn=book.isbn, title=book.title, cover_url=book.cover_url,
                ).update(cover_url=default_storage.url(fresh))
                counts["repaired" if changed else "conflict"] += 1
        finally:
            client.close()
            self.stdout.write(f"requests={client.request_count} counts={dict(counts)}")
