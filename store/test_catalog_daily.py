from django.core.files.uploadedfile import SimpleUploadedFile
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from datetime import timedelta
from django.utils import timezone

from django.core.management import call_command
from django.test import TestCase

from scripts.catalog_bot.scraper import BookRow, CsvStore, make_soup, parse_book_intro, SAVE_EVERY
from .book_csv_import import import_books_csv
from .catalog_bot import CatalogBotForm
from .iran_fast import run_fast
from .iran_live import Fetcher, run_live, save_book_paths
from .iran_rebuild import run_rebuild, save_edition
from .models import Book, CatalogBotJob as Job, Publisher
from .test_sync_stock_price import FakeResponse


class CatalogDailyTests(TestCase):
    def test_only_damaged_cover_is_replaced_and_original_remains(self):
        import hashlib
        from io import BytesIO
        from PIL import Image
        from django.core.files.storage import default_storage

        with TemporaryDirectory() as folder, self.settings(MEDIA_ROOT=folder):
            buf = BytesIO()
            image = Image.new("RGB", (72, 90), "blue")
            image.paste("red", (0, 0, 35, 40))
            image.save(buf, "JPEG")
            good = buf.getvalue()
            name = "book-covers/" + hashlib.sha256(good).hexdigest() + ".jpg"
            path = Path(folder, name)
            path.parent.mkdir()
            path.write_bytes(good[:80])
            self.book.cover_url = default_storage.url(name)
            self.book.save()
            healthy = "book-covers/" + "a" * 64 + ".jpg"
            Path(folder, healthy).write_bytes(good)
            Book.objects.create(code="234", title="B", slug="b", price=45, cover_url=default_storage.url(healthy))
            with patch.object(Fetcher, "read", return_value=(None, good, "")) as read:
                call_command("audit_catalog_covers", "--apply")
                call_command("audit_catalog_covers", "--apply")
            read.assert_called_once()
            self.book.refresh_from_db()
            self.assertNotEqual(self.book.cover_url, default_storage.url(name))
            self.assertEqual(path.read_bytes(), good[:80])

    def setUp(self):
        self.book = Book.objects.create(code="123", title="عنوان", price=100, stock=5, slug="a")

    def test_out_of_stock_new_book_retains_list_price(self):
        row = BookRow(code="124", title="تازه", publisher="ققنوس", price="150", stock_status="ناموجود")
        job = Job.objects.create(mode="live_rebuild", preview=False)
        save_edition("124", row, None, job, allow_create=True)
        self.assertEqual(Book.objects.get(code="124").price, 150)

    def test_locked_book_is_ignored_by_rebuild_and_bot_csv(self):
        self.book.bot_sync_locked = True
        self.book.save(update_fields=["bot_sync_locked"])
        row = BookRow(code="123", title=self.book.title, price="150", stock_status="موجود")
        job = Job.objects.create(mode=Job.Mode.REBUILD, preview=False)
        self.assertEqual(save_edition("123", row, None, job, allow_create=True), (False, (), ""))

        csv_data = SimpleUploadedFile("books.csv", b"code,price,stock\n123,150,0\n")
        result = import_books_csv(csv_data, price_stock_only=True, automated=True)
        self.assertEqual((result["updated"], result["skipped"]), (0, 1))
        self.book.refresh_from_db()
        self.assertEqual((self.book.price, self.book.stock), (100, 5))

        csv_data.seek(0)
        import_books_csv(csv_data, price_stock_only=True)
        self.book.refresh_from_db()
        self.assertEqual((self.book.price, self.book.stock), (150, 0))

    def test_bad_front_does_not_starve_next_nights(self):
        codes = [str(10000 + n) for n in range(450)]
        Book.objects.bulk_create([
            Book(code=c, title=c, slug=c, stock=1, price=200) for c in codes
        ])
        start = timezone.now()
        visited = []

        def read(book, mode):
            visited.append(book.code)
            if int(book.code) < 10150:
                return None, None, "invalid page"
            return BookRow(code=book.code, title=book.title, price="200", stock_status="موجود"), None, ""

        for day in range(3):
            visited.clear()
            now = start + timedelta(days=day)
            job = Job.objects.create(mode="live_both", preview=False, status="running", summary={
                "nightly_started": now.isoformat(), "batch_size": 50, "codes": codes,
            })
            with patch("store.iran_live.timezone.now", return_value=now), patch.object(
                Fetcher, "read", side_effect=read
            ), self.assertRaisesRegex(ValueError, "ترمز"):
                for _ in range(10):
                    job.summary, _ = run_live(job, workers=1, one_batch=True)
            job.refresh_from_db()
            self.assertEqual(job.summary["quarantined"], 150)
            self.assertTrue(job.summary["issues"])
            self.assertEqual(job.summary["checked"], 300 if day else 0)
            if day:
                self.assertEqual(set(visited[:300]), set(codes[150:]))
        self.assertEqual(Book.objects.filter(iranketab_quarantined_at__isnull=False, stock=1, price=200).count(), 150)

    def test_nightly_precedes_new_background_work(self):
        other = Job.objects.create(mode="live_group", preview=True)
        nightly = Job.objects.create(mode="live_both", preview=False, summary={
            "nightly_started": timezone.now().isoformat(), "turn": 10,
        })
        with patch("store.management.commands.run_catalog_bot_job.run_live", return_value=({"failed_batches": 0}, True)) as run:
            call_command("run_catalog_bot_job")
        self.assertEqual(run.call_args.args[0], nightly)
        other.refresh_from_db()
        self.assertEqual(other.status, "queued")

    def test_canonical_path_survives_worker_restart_and_stale_slug(self):
        from .test_iran_live import html
        from .models import IranKetabPage
        save_book_paths({"123": "/book/123-old", "999": "/book/123-wrong"})
        self.assertFalse(IranKetabPage.objects.filter(pk="999").exists())
        client = Fetcher(0.25)
        self.addCleanup(client.close)
        client.prepare_paths([self.book])
        redirect = FakeResponse(301, "")
        redirect.is_redirect = True
        redirect.headers = {"Location": "/book/123-new"}
        page = FakeResponse(200, html(code="123").decode())
        with patch("requests.Session.get", side_effect=[FakeResponse(404, ""), redirect, page]):
            client.read_work(self.book, "live_both")
        self.assertEqual(client.network_report()["retries"], 1)
        save_book_paths(client.learned)
        fresh = Fetcher(0.25)
        self.addCleanup(fresh.close)
        fresh.prepare_paths([self.book])
        with patch("requests.Session.get", return_value=page) as get:
            fresh.read_work(self.book, "live_both")
        self.assertEqual(get.call_args.args[0], "https://www.iranketab.ir/book/123-new")
        self.assertEqual(fresh.request_count, 1)

    def test_no_second_catalog_refresh(self):
        stock = Job.objects.create(mode="live_stock", preview=False)
        job = Job.objects.create(mode="live_fast", preview=False, status="running")
        summary, done = run_fast(job, 1)
        self.assertTrue(done)
        self.assertEqual(summary["stock_job_id"], stock.pk)
        self.assertEqual(Job.objects.count(), 2)

    def test_failed_publisher_can_be_retried(self):
        self.book.publisher = Publisher.objects.create(name="نشر چشمه", slug="cheshmeh")
        self.book.save()
        job = Job.objects.create(mode="live_fast", preview=False, status="running")
        with patch("store.iran_fast.listing_rows", side_effect=ValueError("test")):
            summary, done = run_fast(job, 1)
        self.assertTrue(done)
        self.assertTrue(summary["skipped_publishers"])
        self.assertTrue(summary["stock_job_id"])

    def test_missing_listing_still_uses_book_page(self):
        job = Job.objects.create(mode="live_stock", preview=False, status="running")
        with patch("store.iran_rebuild.fetch_editions", return_value=[]) as fetch:
            run_rebuild(job, 1, 0.5)
        self.assertEqual(fetch.call_args.args[2], [("123", "/book/123")])

    def test_existing_cover_not_requested(self):
        self.book.cover_url = "/media/book-covers/a.jpg"
        self.book.save()
        job = Job.objects.create(mode="live_covers", preview=False, status="running")
        with patch("store.iran_rebuild.fetch_editions") as fetch:
            run_rebuild(job, 1, 0.5)
        fetch.assert_not_called()
        self.assertIn("repair", CatalogBotForm.AVAILABLE_MODES)

    def test_panel_delay_reaches_worker(self):
        Job.objects.create(mode="live_both", preview=True, summary={"request_delay": 0.5})
        with patch("store.management.commands.run_catalog_bot_job.run_live", return_value=({"failed_batches": 0}, True)) as run:
            call_command("run_catalog_bot_job", "--delay=2")
        self.assertEqual(run.call_args.args[2], 0.5)

    def test_single_503_recovers(self):
        client = Fetcher(0.25)
        self.addCleanup(client.close)
        with patch("requests.Session.get", side_effect=[FakeResponse(503, ""), FakeResponse(200, "ok")]):
            self.assertEqual(client.get("https://www.iranketab.ir/book/123", 200), b"ok")
        self.assertFalse(client.blocked.is_set())
        self.assertEqual(client.network_report()["retries"], 1)

    def test_redirect_is_counted_separately(self):
        client = Fetcher(0.25)
        self.addCleanup(client.close)
        redirect = FakeResponse(301, "")
        redirect.is_redirect = True
        redirect.headers = {"Location": "/book/123-slug"}
        with patch("requests.Session.get", side_effect=[redirect, FakeResponse(200, "ok")]):
            client.get("https://www.iranketab.ir/book/123", 200)
        self.assertEqual(client.network_report()["redirects"], 1)
        self.assertEqual(client.network_report()["requests"], 2)

    def test_intro_preserves_inline_and_paragraphs(self):
        soup = make_soup('<div id="section_about"><div class="section"><h2>معرفی کتاب</h2>'
                         '<p>این <strong>کتاب</strong> خوب است.</p><p>پایان</p></div></div>')
        self.assertEqual(parse_book_intro(soup), "این کتاب خوب است.\nپایان")

    def test_resume_from_journal_and_snapshot(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "books.csv"
            store = CsvStore(path, logging.getLogger())
            for i in range(SAVE_EVERY):
                store.upsert({"کد کتاب": str(i), "معرفی کتاب": "الف\nب"})
            store.save()
            self.assertFalse(path.exists())
            for _ in range(2):
                store = CsvStore(path, logging.getLogger())
                store.load()
                self.assertEqual(store.get("0")["معرفی کتاب"], "الف\nب")
                store.save(force=True)

    def test_partial_panel_import_keeps_manual_description(self):
        self.book.description = "دستی"
        self.book.save()
        data = SimpleUploadedFile("books.csv", "code,title,description,price\n123,عنوان,دیگر,500\n456,دوم,متن,bad\n".encode())
        result = import_books_csv(data, preserve_existing_description=True, skip_invalid=True)
        self.book.refresh_from_db()
        self.assertEqual((self.book.description, self.book.price), ("دستی", 500))
        self.assertEqual((result["skipped"], len(result["errors"])), (1, 1))
        self.assertFalse(Book.objects.filter(code="456").exists())

    def test_allowed_publishers_do_not_authorize_legacy_codes(self):
        from .catalog_bot import approved_edition
        for publisher in ["نشر چشمه", "ققنوس"]:
            self.assertTrue(approved_edition("123", publisher))
            for code in ["CH-123", "QQ-123", ""]:
                self.assertFalse(approved_edition(code, publisher))
        self.assertFalse(approved_edition("123", "ناشر خارج از فهرست آزمایشی"))

    def test_rebuild_refuses_unapproved_sibling_edition(self):
        job = Job.objects.create(mode="live_rebuild", preview=False)
        row = BookRow(code="124", title="تازه", publisher="ناشر خارج از فهرست آزمایشی", price="150")
        self.assertIsNone(save_edition("124", row, None, job, allow_create=True)[0])
        self.assertFalse(Book.objects.filter(code="124").exists())

    def test_discovery_uses_edition_publisher_identity_without_widening_scope(self):
        rows = [
            BookRow(code="124", title="ناشر تغییر نام داده", publisher="نام جدید علم",
                    publisher_links=(("9", "نام جدید علم"),), price="150", stock_status="موجود"),
            BookRow(code="125", title="برند دیگر با نام مشابه", publisher="علم",
                    publisher_links=(("5590", "علم"),), price="150", stock_status="موجود"),
        ]
        job = Job.objects.create(mode="live_rebuild", preview=False, status="running",
                                 summary={"phase": "discovery", "discovery_only": True}, publisher="علم")
        cards = [{"code": row.code, "url": "/book/" + row.code} for row in rows]
        with (
            patch("store.iran_rebuild.listing_page", return_value=(cards, {}, 1)),
            patch("store.iran_rebuild.fetch_editions", return_value=[
                (rows[0].code, (rows[0], "", None, "")),
                (rows[1].code, (rows[1], "", None, "جلد پیدا نشد")),
            ]),
            patch("store.iran_rebuild.save_book_paths"),
        ):
            summary, _ = run_rebuild(job, 1, 0.5)

        self.assertEqual(summary["error_counts"], {"اختلاف ناشر نسخه": 1})
        self.assertEqual(summary["created"], 1)
        self.assertEqual(Book.objects.get(code="124").publisher.name, "علم")
        self.assertFalse(Book.objects.filter(code="125").exists())

    def test_panel_skips_old_feed_and_keeps_iranketab_edition(self):
        data = SimpleUploadedFile("books.csv", (
            "code,title,publisher,price\nCH-123,قدیمی,نشر چشمه,500\n"
            "QQ-123,قدیمی,ققنوس,500\n456,دوم,نشر چشمه,600\n").encode())
        result = import_books_csv(data, approved_only=True, skip_invalid=True)
        self.assertEqual((result["skipped"], result["created"]), (2, 1))
        self.assertTrue(Book.objects.filter(code="456").exists())
