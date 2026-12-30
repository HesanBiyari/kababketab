import errno
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import skipUnless
from unittest.mock import patch

import requests
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.db import IntegrityError, OperationalError, connection, connections, transaction
from django.test import SimpleTestCase, TransactionTestCase
from django.utils import timezone
from PIL import Image, UnidentifiedImageError

from .catalog_bot import catalog_worker_lock
from .iran_cover import RETENTION, cleanup_due_cover, managed_name, prepare_cover, unlink_managed
from .iran_live import Fetcher, clean_cover, save_change
from .models import Book, CatalogBotJob, CatalogCoverFile as Cover, Category, Order, OrderItem
from .test_iran_live import html
from .test_sync_stock_price import FakeResponse


def picture(color="red", size=(88, 132), format="JPEG"):
    buffer = BytesIO()
    Image.new("RGB", size, color).save(buffer, format)
    return buffer.getvalue()


class ImageTransportTests(SimpleTestCase):
    def test_bad_image_content(self):
        for data in (b"<html>not an image</html>", picture()[:100], picture()[:-2],
                     picture(size=(5000, 3300), format="PNG"), picture(size=(39, 90))):
            with self.subTest(length=len(data)), self.assertRaises((ValueError, OSError, Image.DecompressionBombError)):
                clean_cover(data)
        with patch.object(Image, "MAX_IMAGE_PIXELS", 100):
            with self.assertRaises(Image.DecompressionBombError):
                clean_cover(picture())

    def test_http_length_and_limits_close_temporary_file(self):
        fetcher = Fetcher(0)
        self.addCleanup(fetcher.close)
        url = "https://img.iranketab.ir/cover.jpg"
        for expected, limit in (("100", 1000), ("10001", 1000), ("", 5)):
            reply = FakeResponse(200, "a fake truncated image")
            reply.headers = {"Content-Length": expected}
            target = BytesIO()
            with self.subTest(expected=expected), patch("requests.Session.get", return_value=reply), patch(
                "store.iran_live.TemporaryFile", return_value=target
            ), self.assertRaises(ValueError):
                fetcher.get(url, limit, image=True)
            self.assertTrue(target.closed)

    def test_retry_transport_and_stop_on_429_or_invalid_image(self):
        url = "https://img.iranketab.ir/cover.jpg"
        for error in (requests.Timeout(), requests.ConnectionError(), requests.exceptions.ChunkedEncodingError()):
            fetcher = Fetcher(0)
            with self.subTest(error=type(error)), patch.object(fetcher, "get", side_effect=[error, picture()]) as get, patch("store.iran_live.time.sleep"):
                self.assertEqual(fetcher.read_cover(url), clean_cover(picture()))
                self.assertEqual(get.call_count, 2)
        fetcher = Fetcher(0)
        self.addCleanup(fetcher.close)
        with patch("requests.Session.get", return_value=FakeResponse(429, "")) as get, self.assertRaisesRegex(ValueError, "429"):
            fetcher.read_cover(url)
        self.assertEqual(get.call_count, 1)
        for status in (500, 503):
            fetcher = Fetcher(0)
            self.addCleanup(fetcher.close)
            image = FakeResponse(200, "")
            image.body = picture()
            with self.subTest(status=status), patch("requests.Session.get", side_effect=[FakeResponse(status, ""), image]) as get, patch("store.iran_live.time.sleep"):
                self.assertEqual(fetcher.read_cover(url), clean_cover(image.body))
                self.assertEqual(get.call_count, 2)
        fetcher = Fetcher(0)
        with patch.object(fetcher, "get", return_value=b"<html/>") as get, self.assertRaises(UnidentifiedImageError):
            fetcher.read_cover(url)
        self.assertEqual(get.call_count, 1)


class CoverLifecycleTests(TransactionTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.enterContext(self.settings(MEDIA_ROOT=self.root))
        self.book = Book.objects.create(code="2807", isbn="9781", title="عنوان محلی", slug="manual-seo", price=100_000, stock=5)

    def write(self, book, color):
        result = save_change(book, {"cover_url": ""}, clean_cover(picture(color)))
        book.refresh_from_db()
        return result

    def use_job(self, mode, page=None, image=None, **options):
        job = CatalogBotJob.objects.create(
            mode=mode, preview=False, summary={"codes": [self.book.code], "edition_policy": "iranketab_only", **options},
        )
        def fake_get(url, limit, *, image=False, **kwargs):
            if image:
                if isinstance(image_bytes, Exception):
                    raise image_bytes
                return image_bytes
            return page or html("yes")
        image_bytes = image
        with patch.object(Fetcher, "get", side_effect=fake_get) as get, patch("store.iran_live.time.sleep"):
            call_command("run_catalog_bot_job", stdout=StringIO())
        self.book.refresh_from_db()
        job.refresh_from_db()
        return job, get

    def mark_due(self, name):
        Cover.objects.filter(pk=name).update(due_at=timezone.now() - timedelta(seconds=1))

    def test_cover_mode_replaces_once_and_retries_without_new_files(self):
        for color, changes in (("red", 1), ("red", 0), ("blue", 1), ("blue", 0)):
            job, _ = self.use_job(CatalogBotJob.Mode.LIVE_COVERS, image=picture(color))
            self.assertEqual(job.status, "queued", job.summary)
            self.assertEqual(job.summary["covers"], changes, job.summary)
            call_command("run_catalog_bot_job", stdout=StringIO())
        self.assertEqual(Cover.objects.count(), 2)
        self.assertEqual(len(list(self.root.rglob("*.jpg"))), 2)
        retired = Cover.objects.get(state=Cover.State.RETIRED)
        self.assertGreater(retired.due_at, timezone.now() + RETENTION - timedelta(seconds=30))
        self.assertEqual(self.book.cover_url, default_storage.url(Cover.objects.get(state=Cover.State.ACTIVE).name))

    def test_media_or_commit_error_preserves_current_cover(self):
        self.assertTrue(self.write(self.book, "red"))
        original = self.book.cover_url
        with patch.object(os, "fsync", side_effect=OSError(errno.ENOSPC, "disk full")), self.assertRaises(OSError):
            self.write(self.book, "blue")
        with patch.object(connection, "commit", side_effect=OperationalError("injected commit failure")), self.assertRaises(OperationalError):
            self.write(self.book, "green")
        self.book.refresh_from_db()
        self.assertEqual(self.book.cover_url, original)
        self.assertEqual(Cover.objects.filter(state=Cover.State.STAGED).count(), 2)
        self.assertEqual(Cover.objects.filter(state=Cover.State.RETIRED).count(), 0)
        self.assertTrue((self.root / managed_name(original)).exists())
        self.assertTrue(self.write(self.book, "green"))
        self.assertEqual(Cover.objects.filter(state=Cover.State.RETIRED).count(), 1)

    def test_abandoned_staging_and_failed_download(self):
        self.write(self.book, "red")
        original = self.book.cover_url
        prepared = prepare_cover(original, clean_cover(picture("blue")))
        job, get = self.use_job(CatalogBotJob.Mode.LIVE_COVERS, image=requests.ConnectionError())
        self.assertEqual(job.summary["covers"], 0)
        self.assertEqual(sum(call.kwargs.get("image", False) for call in get.call_args_list), 2)
        self.assertEqual(self.book.cover_url, original)
        staged = Cover.objects.get(pk=prepared.name)
        self.assertEqual(staged.state, Cover.State.STAGED)
        self.assertTrue((self.root / staged.name).is_file())

    @skipUnless(connection.vendor == "postgresql", "requires PostgreSQL locks")
    def test_shared_refs_templates_and_database_guard(self):
        self.write(self.book, "red")
        original = self.book.cover_url
        sibling = Book.objects.create(code="123", title="نسخه دیگر", slug="sibling", price=1, cover_url=original)
        self.write(self.book, "blue")
        name = managed_name(original)
        data = (self.root / name).read_bytes()
        with patch("store.iran_cover.unlink_managed", side_effect=lambda root, name: (root / name).unlink()) as remove:
            self.mark_due(name)
            cleanup_due_cover()
            remove.assert_not_called()
            self.assertEqual(Cover.objects.get(pk=name).attempts, 1)
            sibling.cover_url = ""
            sibling.save(update_fields=["cover_url"])
            reference = self.root / "front.html"
            reference.write_text(f'<img src="{original}">', encoding="utf-8")
            self.mark_due(name)
            cleanup_due_cover()
            remove.assert_not_called()
            reference.unlink()
            self.assertEqual((self.root / name).read_bytes(), data)
            self.mark_due(name)
            cleanup_due_cover()
            cleanup_due_cover()
            remove.assert_called_once_with(self.root, name)
        self.assertFalse(Cover.objects.filter(pk=name).exists())
        self.assertFalse((self.root / name).exists())
        with self.assertRaises(IntegrityError):
            Book.objects.filter(pk=sibling.pk).update(cover_url=original)
        self.assertTrue((self.root / managed_name(self.book.cover_url)).exists())

    @skipUnless(connection.vendor == "postgresql", "requires PostgreSQL locks")
    def test_concurrent_worker_and_reference_transaction_defer_cleanup(self):
        self.write(self.book, "red")
        original = self.book.cover_url
        sibling = Book.objects.create(title="کتاب دیگر", slug="sibling", price=1)
        self.write(self.book, "blue")
        name = managed_name(original)
        self.mark_due(name)
        ready = Event()
        finished = Event()

        def writer():
            try:
                with catalog_worker_lock() as locked, transaction.atomic():
                    if not locked:
                        raise AssertionError("worker did not acquire the lock")
                    Book.objects.filter(pk=sibling.pk).update(description=original)
                    ready.set()
                    if not finished.wait(5):
                        raise AssertionError("cleanup timed out")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(1) as pool, patch("store.iran_cover.unlink_managed") as remove:
            future = pool.submit(writer)
            try:
                self.assertTrue(ready.wait(5))
                with catalog_worker_lock() as locked:
                    self.assertFalse(locked)
                cleanup_due_cover()
                remove.assert_not_called()
            finally:
                finished.set()
            future.result(timeout=5)
            self.mark_due(name)
            cleanup_due_cover()
            remove.assert_not_called()
        self.assertTrue((self.root / name).exists())

    @skipUnless(os.unlink in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"), "requires POSIX no-follow directory handles")
    def test_unlink_does_not_follow_links(self):
        self.write(self.book, "red")
        name = managed_name(self.book.cover_url)
        self.assertTrue((self.root / name).exists())
        unlink_managed(self.root, name)
        outside = self.root / "outside.jpg"
        outside.write_bytes(picture())
        (self.root / name).symlink_to(outside)
        with self.assertRaises(OSError):
            unlink_managed(self.root, name)
        self.assertTrue(outside.exists())

    def test_updates_existing_identity_without_altering_order_and_manual_fields(self):
        item = OrderItem.objects.create(
            order=Order.objects.create(tracking_code="sample", customer_name="نمونه", subtotal=55),
            book=self.book, title_snapshot="عنوان هنگام خرید", quantity=1, unit_price=55,
        )
        self.book.sale_price = 90_000
        self.book.save(update_fields=["sale_price"])
        self.book.categories.add(Category.objects.create(name="دسته دستی", slug="manual"))
        intro = '<div id="section_about"><div class="section"><h6>معرفی کتاب خاطرات</h6><div class="card">{}</div></div></div>'
        for description in ("متن اول", "متن دوم"):
            page = html("yes", price="150000") + intro.format(description).encode()
            job, get = self.use_job(CatalogBotJob.Mode.LIVE_BOTH, page)
            self.assertEqual(job.status, "done", job.summary)
            self.assertEqual(self.book.description, description)
            self.assertFalse(any(call.kwargs.get("image") for call in get.call_args_list))
        Book.objects.filter(pk=self.book.pk).update(description="معرفی دستی")
        self.use_job(CatalogBotJob.Mode.LIVE_BOTH, html("yes", price="150000") + intro.format("تغییر منبع").encode())
        item.refresh_from_db()
        self.assertEqual((Book.objects.count(), self.book.price, self.book.stock, self.book.sale_price), (1, 150_000, 5, 90_000))
        self.assertEqual((self.book.slug, self.book.description, self.book.categories.count()), ("manual-seo", "معرفی دستی", 1))
        self.assertEqual((item.book_id, item.title_snapshot, item.unit_price), (self.book.pk, "عنوان هنگام خرید", 55))

    def test_concurrent_cover_update_leaves_stale_stage_recoverable(self):
        old_snapshot = Book.objects.get(pk=self.book.pk)
        self.assertTrue(self.write(self.book, "red"))
        self.assertFalse(self.write(old_snapshot, "green"))
        self.book.refresh_from_db()
        self.assertEqual(Cover.objects.filter(state=Cover.State.STAGED).count(), 1)
        self.assertEqual(Cover.objects.filter(state=Cover.State.ACTIVE).count(), 1)
        self.assertEqual(self.book.cover_url, default_storage.url(Cover.objects.get(state=Cover.State.ACTIVE).name))

    def test_metadata_and_rebuild_modes_preserve_manual_details(self):
        manual = Category.objects.create(name="دسته دستی", slug="manual")
        self.book.categories.add(manual)
        self.book.translator = "مترجم دستی"
        self.book.save(update_fields=["translator"])
        intro = '<div id="section_about"><div class="section"><h6>معرفی کتاب خاطرات</h6><div class="card">معرفی منبع</div></div></div>'
        page = html("yes", price="160000") + intro.encode()
        job, get = self.use_job(CatalogBotJob.Mode.LIVE_META, page)
        self.assertEqual(job.summary["descriptions"], 1)
        self.assertFalse(any(call.kwargs.get("image") for call in get.call_args_list))
        self.assertEqual(self.book.price, 100000)
        call_command("run_catalog_bot_job", stdout=StringIO())
        job, get = self.use_job(CatalogBotJob.Mode.REBUILD, page, picture())
        self.assertEqual(job.summary["covers"], 1)
        self.assertEqual(self.book.price, 160000)
        self.assertEqual(self.book.stock, 5)
        self.assertEqual(self.book.translator, "مترجم دستی")
        self.assertEqual(list(self.book.categories.all()), [manual])
        self.assertEqual(Book.objects.count(), 1)
        call_command("run_catalog_bot_job", stdout=StringIO())
        manual_cover = "/media/book-covers/manual.jpg"
        Book.objects.filter(pk=self.book.pk).update(cover_url=manual_cover)
        job, get = self.use_job(CatalogBotJob.Mode.REBUILD, page, picture("green"))
        self.assertEqual(job.summary["covers"], 0)
        self.assertEqual(self.book.cover_url, manual_cover)
        self.assertFalse(any(call.kwargs.get("image") for call in get.call_args_list))

    @skipUnless(connection.vendor == "postgresql", "requires PostgreSQL locks")
    def test_interruption_after_unlink_can_retry(self):
        self.write(self.book, "red")
        name = managed_name(self.book.cover_url)
        self.write(self.book, "blue")
        self.mark_due(name)

        def delete_file(root, name):
            (root / name).unlink()
            raise SystemExit("interrupted after unlink")

        with patch("store.iran_cover.unlink_managed", side_effect=delete_file), self.assertRaises(SystemExit):
            cleanup_due_cover()
        self.assertTrue(Cover.objects.filter(pk=name).exists())
        self.assertFalse((self.root / name).exists())
        with patch("store.iran_cover.unlink_managed", side_effect=FileNotFoundError):
            cleanup_due_cover()
        self.assertFalse(Cover.objects.filter(pk=name).exists())
        self.assertTrue((self.root / managed_name(self.book.cover_url)).exists())

    @skipUnless(connection.vendor == "postgresql", "requires PostgreSQL snapshots")
    def test_reference_committed_after_scan_is_not_removed(self):
        self.write(self.book, "red")
        original = self.book.cover_url
        name = managed_name(original)
        self.write(self.book, "blue")
        self.mark_due(name)

        def writer():
            try:
                Book.objects.filter(pk=self.book.pk).update(description=original)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(1) as pool:
            def commit_reference(*_):
                pool.submit(writer).result(timeout=5)
                return False

            with patch("store.iran_cover.files_reference", side_effect=commit_reference), patch(
                "store.iran_cover.unlink_managed"
            ) as remove:
                cleanup_due_cover()
                remove.assert_not_called()
        self.assertTrue((self.root / name).exists())
        self.assertEqual(Cover.objects.get(pk=name).attempts, 1)
