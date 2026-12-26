from django.core.files.uploadedfile import SimpleUploadedFile
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from scripts.catalog_bot.scraper import BookRow, CsvStore, make_soup, parse_book_intro, SAVE_EVERY
from .book_csv_import import import_books_csv
from .catalog_bot import CatalogBotForm
from .iran_fast import run_fast
from .iran_live import Fetcher
from .iran_rebuild import run_rebuild, save_edition
from .models import Book, CatalogBotJob as Job, Publisher
from .test_sync_stock_price import FakeResponse


class CatalogDailyTests(TestCase):
    def setUp(self):
        self.book = Book.objects.create(code="123", title="عنوان", price=100, stock=5, slug="a")

    def test_out_of_stock_new_book_retains_list_price(self):
        row = BookRow(code="124", title="تازه", publisher="ققنوس", price="150", stock_status="ناموجود")
        job = Job.objects.create(mode="live_rebuild", preview=False)
        save_edition("124", row, None, job, allow_create=True)
        self.assertEqual(Book.objects.get(code="124").price, 150)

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

    def test_panel_skips_old_feed_and_keeps_iranketab_edition(self):
        data = SimpleUploadedFile("books.csv", (
            "code,title,publisher,price\nCH-123,قدیمی,نشر چشمه,500\n"
            "QQ-123,قدیمی,ققنوس,500\n456,دوم,نشر چشمه,600\n").encode())
        result = import_books_csv(data, approved_only=True, skip_invalid=True)
        self.assertEqual((result["skipped"], result["created"]), (2, 1))
        self.assertTrue(Book.objects.filter(code="456").exists())
