"""Durable journal and conservative retention for files created by the online bot."""

import gzip
import hashlib
import logging
import os
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from html import unescape
from pathlib import Path
from time import monotonic
from urllib.parse import unquote
from uuid import uuid4

from django.apps import apps
from django.conf import settings
from django.core.files.storage import FileSystemStorage, default_storage
from django.db import DatabaseError, connection, models, transaction
from django.db.models import Q
from django.utils import timezone

from .book_cover_import import MAX_IMAGE_BYTES
from .models import CatalogCoverFile as Cover

log = logging.getLogger(__name__)
FOLDER = "book-covers/catalog"
NAME = re.compile(FOLDER + r"/[0-9a-f]{32}[.]jpg")
RETENTION = timedelta(days=7)
TEXT_FILES = {".html", ".htm", ".css", ".js", ".json", ".xml", ".txt", ".svg", ".md", ".csv", ".webmanifest", ".map", ".py"}
PASSIVE_FILES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".ico", ".avif", ".woff", ".woff2", ".ttf"}
PINNED_STORAGE = os.unlink in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW")


@dataclass(frozen=True)
class PreparedCover:
    previous_url: str
    name: str


def managed_name(url):
    prefix = default_storage.url("")
    name = url.removeprefix(prefix) if url.startswith(prefix) else ""
    return name if NAME.fullmatch(name) else None


def storage_root():
    if not isinstance(default_storage, FileSystemStorage):
        raise OSError("Catalog covers require local filesystem storage")
    root = Path(default_storage.location)
    if root != Path(settings.MEDIA_ROOT).absolute():
        raise OSError("Unexpected catalog media root")
    real = root.resolve()
    if real != root:
        # A release media symlink is valid only when operations pins its known target.
        approved = Path(settings.CATALOG_COVER_MEDIA_REAL_ROOT)
        if not approved.is_absolute() or approved != real:
            raise OSError("Unexpected catalog media symlink")
    return real


def verified_path(root, name):
    path = root / name
    if path.resolve() != path:
        raise OSError("Catalog media path contains a link")
    return path


@contextmanager
def pinned_directory(path):
    flags = os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def write_cover(root, name, image):
    path = verified_path(root, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    if PINNED_STORAGE:
        with pinned_directory(path.parent) as directory:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            fd = os.open(path.name, flags, 0o644, dir_fd=directory)
            with os.fdopen(fd, "wb") as target:
                permissions = default_storage.file_permissions_mode
                if permissions is not None:
                    os.fchmod(target.fileno(), permissions)
                target.write(image)
                target.flush()
                os.fsync(target.fileno())
            os.fsync(directory)
    else:
        with verified_path(root, name).open("xb") as target:
            target.write(image)
            target.flush()
            os.fsync(target.fileno())


def same_content(root, url, image):
    prefix = default_storage.url("")
    if not url.startswith(prefix):
        return False
    name = url.removeprefix(prefix)
    if not NAME.fullmatch(name) and not re.fullmatch(r"book-covers/[a-f0-9]{64}(?:_[A-Za-z0-9]{7})?[.](?:jpg|webp)", name):
        return False
    try:
        path = verified_path(root, name)
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size != len(image):
            return False
        with path.open("rb") as source:
            return hashlib.sha256(source.read(MAX_IMAGE_BYTES + 1)).digest() == hashlib.sha256(image).digest()
    except FileNotFoundError:
        return False


def prepare_cover(previous_url, image, *, preview=False):
    """Journal before writing. A crash or failed DB commit leaves a staged candidate."""
    root = storage_root()
    if same_content(root, previous_url, image):
        return None
    old = managed_name(previous_url)
    if previous_url and (not old or not Cover.objects.filter(pk=old).exists()):
        return None
    if preview:
        return True
    name = f"{FOLDER}/{uuid4().hex}.jpg"
    Cover.objects.create(name=name, state=Cover.State.STAGED, due_at=timezone.now() + RETENTION)
    write_cover(root, name, image)
    return PreparedCover(previous_url, name)


def attach_cover(book, cover):
    """Call in the same transaction that changes the book reference."""
    if book.cover_url != cover.previous_url:
        return None
    record = Cover.objects.select_for_update().filter(pk=cover.name, state=Cover.State.STAGED).first()
    if not record or not verified_path(storage_root(), cover.name).is_file():
        return None
    record.state = Cover.State.ACTIVE
    record.due_at = None
    record.save(update_fields=["state", "due_at"])
    old = managed_name(book.cover_url)
    if old:
        Cover.objects.filter(pk=old).update(state=Cover.State.RETIRED, due_at=timezone.now() + RETENTION, attempts=0)
    return default_storage.url(cover.name)


def reference_fields():
    kinds = (models.CharField, models.TextField, models.FileField, models.JSONField)
    return {
        model: [field.name for field in model._meta.local_concrete_fields if isinstance(field, kinds)]
        for model in apps.get_models(include_auto_created=True)
        if model is not Cover and model._meta.managed and not model._meta.proxy
    }


def files_reference(root, token):
    """Scan published text and source templates with hard time and byte limits."""
    deadline = monotonic() + 3
    checked_bytes = 0
    base = Path(settings.BASE_DIR)
    roots = {root, base / "templates", base / "static"}
    roots.update(Path(p) for template in settings.TEMPLATES for p in template.get("DIRS", []))
    # The interpreter may load installed apps through a release's venv symlink.
    # Resolve the configured package location, and still reject linked template entries.
    roots.update(Path(app.path).resolve() / "templates" for app in apps.get_app_configs())
    roots.update(Path(p[-1] if isinstance(p, (list, tuple)) else p) for p in settings.STATICFILES_DIRS)
    if getattr(settings, "STATIC_ROOT", None):
        roots.add(Path(settings.STATIC_ROOT))

    pending = list(roots)
    while pending:
        parent = pending.pop()
        if parent.resolve() != parent.absolute():
            return True
        if not parent.exists():
            continue
        with os.scandir(parent) as entries:
            for entry in entries:
                if monotonic() >= deadline or entry.is_symlink() or (os.name == "nt" and entry.is_junction()):
                    return True
                if entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    return True
                suffix = os.path.splitext(entry.name)[1].lower()
                compressed = suffix == ".gz"
                if compressed:
                    suffix = os.path.splitext(entry.name[:-3])[1].lower()
                if suffix in PASSIVE_FILES:
                    continue
                info = entry.stat(follow_symlinks=False)
                if suffix not in TEXT_FILES or info.st_size > 2_000_000:
                    return True
                if checked_bytes >= 32_000_000 or monotonic() >= deadline:
                    return True
                opener = gzip.open if compressed else open
                with opener(entry.path, "rb") as source:
                    data = source.read(2_000_001)
                checked_bytes += len(data)
                if len(data) > 2_000_000 or (not compressed and len(data) != info.st_size):
                    return True
                if token in unquote(unescape(data.decode("utf-8"))).lower():
                    return True
    return False


def unlink_managed(root, name):
    """Use pinned directories and no-follow traversal; unsupported platforms retain files."""
    if not NAME.fullmatch(name) or not PINNED_STORAGE:
        raise OSError("Safe unlink unavailable for catalog cover")
    with pinned_directory(root / FOLDER) as fd:
        leaf = Path(name).name
        info = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("Catalog cover is linked or not a regular file")
        os.unlink(leaf, dir_fd=fd)


def defer(name):
    with transaction.atomic():
        record = Cover.objects.select_for_update(nowait=True).filter(pk=name, due_at__lte=timezone.now()).first()
        if record:
            record.attempts = min(record.attempts + 1, 16)
            record.due_at = timezone.now() + timedelta(hours=min(2 ** record.attempts, 168))
            record.save(update_fields=["attempts", "due_at"])


def cleanup_due_cover():
    """Check one eligible entry per worker interval. Ambiguous entries stay recoverable."""
    if connection.vendor != "postgresql":
        return
    name = Cover.objects.filter(due_at__lte=timezone.now()).order_by("due_at", "pk").values_list("pk", flat=True).first()
    if not name:
        return
    try:
        if NAME.fullmatch(name) and delete_if_unused(name):
            log.info("Catalog cover cleanup completed")
            return
    except (OSError, EOFError, UnicodeError, DatabaseError):
        log.info("Catalog cover cleanup deferred")
    defer(name)


def delete_if_unused(name):
    if not NAME.fullmatch(name):
        return False
    root = storage_root()
    token = Path(name).stem
    fields = reference_fields()
    tables = sorted(connection.ops.quote_name(model._meta.db_table) for model, names in fields.items() if names)
    with transaction.atomic(durable=True):
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            cursor.execute("SET LOCAL statement_timeout = '3s'")
            cursor.execute("SELECT pg_current_snapshot()::text")
            before = cursor.fetchone()[0]
            known_tables = {model._meta.db_table for model in fields} | {Cover._meta.db_table, "django_migrations"}
            if set(connection.introspection.table_names(cursor, include_views=True)) - known_tables:
                return False
        deadline = monotonic() + 4
        patterns = (token, "book-covers/catalog/%", "book-covers%2fcatalog", "book-covers/catalog/&#")
        for model, names in fields.items():
            if monotonic() >= deadline:
                return False
            conditions = [(f"{field}__icontains", pattern) for field in names for pattern in patterns]
            if names and model._base_manager.filter(Q(*conditions, _connector=Q.OR)).exists():
                return False
        if files_reference(root, token):
            return False
        # A long read scan never holds a writer-blocking lock. If any transaction
        # finished during it, the negative lookup is stale and must be retried.
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = '350ms'")
            cursor.execute("LOCK TABLE " + ", ".join(tables) + " IN SHARE MODE NOWAIT")
            cursor.execute("SELECT pg_current_snapshot()::text")
            if cursor.fetchone()[0] != before:
                return False
        record = Cover.objects.select_for_update(nowait=True).filter(pk=name, due_at__lte=timezone.now()).first()
        if not record or record.state not in {Cover.State.RETIRED, Cover.State.STAGED}:
            return False
        # A concurrent publisher can only activate a staged row while holding its lock.
        try:
            unlink_managed(root, name)
        except FileNotFoundError:
            pass
        record.delete()
    return True
