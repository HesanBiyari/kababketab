import csv
import io
import json
import sys
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command, CommandError
from django.test import TestCase
from django.utils import timezone
from PIL import Image, PngImagePlugin

from scripts.catalog_bot.scraper import (
    BookRow,
    CsvStore,
    Scraper,
    detect_stock_with_reason,
    make_soup,
    parse_book_page,
)
from .book_cover_import import import_book_covers, normalize_cover_image
from .catalog_bot import run_job
from .iran_live import Fetcher, clean_cover
from .models import Book, CatalogBotJob as Job, Publisher

FIXTURES = Path(__file__).parent / "test_fixtures"


def html_for(code, kind="no", isbn="9781"):
    button = {
        "no": f'<button data-product-reminder="{code}">خبرم کن</button>',
        "yes": '<button class="update-cart" data-action="add">بخر</button>',
        "?": "",
    }[kind]
    return f'''<div id="p-{code}"><h2>کتاب تست</h2>
    <div><span>شابک:</span><span>{isbn}</span></div>
    <a rel="product_pics_lg_{code}" href="/Images/a.jpg"></a>
    <div><s class="price">۱۲۳٬۰۰۰</s><strong class="toman">99</strong></div>
    <div><div class="wrapper-product-acts" data-id="{code}">{button}</div></div></div>'''.encode()


def jpeg_bytes(size=(100, 160)):
    out = io.BytesIO()
    Image.new("RGB", size).save(out, "JPEG")
    return out.getvalue()


class StockDetectionTests(TestCase):
    def test_real_saved_samples(self):
        rows = parse_book_page((FIXTURES / "iranketab_book_2807.html").read_text(encoding="utf-8"))
        self.assertEqual([(r.code, r.stock_status, r.stock_reason) for r in rows],
                         [("2807", "ناموجود", "explicit")])
        rows = parse_book_page((FIXTURES / "iranketab_book_204109.html").read_text(encoding="utf-8"))
        self.assertEqual([(r.code, r.stock_status, r.stock_reason) for r in rows],
                         [("204109", "موجود", "explicit")])

    def test_unknown_when_no_button_and_no_phrase(self):
        soup = make_soup((FIXTURES / "iranketab_book_204109.html").read_text(encoding="utf-8"))
        for button in soup.select("button"):
            button.decompose()
        rows = parse_book_page(str(soup))
        self.assertEqual([(r.stock_status, r.stock_reason) for r in rows], [("", "unknown")])

    def test_unavailable_phrase_containment(self):
        soup = make_soup('<div id="p-9"><h2>کتاب</h2><p>این کتاب ناموجود است</p></div>')
        block = soup.find("div", id="p-9")
        self.assertEqual(detect_stock_with_reason(block, None), ("ناموجود", "explicit"))


class LiveRulesTests(TestCase):
    def make_book(self, code, **kw):
        return Book.objects.create(
            code=str(code), title="کتاب تست", isbn=kw.pop("isbn", "9781"),
            slug=f"s{code}", price=100000, stock=5, **kw,
        )

    def perform(self, mode, page_for_code, preview=False):
        job = Job.objects.create(mode=mode, preview=preview, summary={})

        def fake_get(url, limit):
            return page_for_code(url.rstrip("/").split("/")[-1])

        with patch.object(Fetcher, "get", side_effect=fake_get):
            call_command("run_catalog_bot_job")
        job.refresh_from_db()
        return job

    def test_small_unknown_batch_marks_verified_unknown_unavailable(self):
        books = [self.make_book(100 + i) for i in range(16)]
        job = self.perform("live_stock", lambda code: html_for(code, "?" if code in {"100", "101"} else "no"))
        self.assertEqual(job.summary["brakes"], 0)
        self.assertEqual(job.summary["unknown_stock"], 2)
        for index, book in enumerate(books):
            book.refresh_from_db()
            self.assertEqual(book.stock, 0, book.code)

    def test_large_unknown_batch_stops_before_writing(self):
        books = [self.make_book(100 + i) for i in range(129)]
        job = self.perform("live_stock", lambda code: html_for(code, "?" if int(code) < 140 else "no"))
        self.assertEqual(job.status, "queued")
        self.assertEqual(job.summary["quarantined"], 16)
        with patch.object(Fetcher, "get", side_effect=lambda url, limit: html_for(url.split("/")[-1], "?")):
            call_command("run_catalog_bot_job")
            call_command("run_catalog_bot_job")
        job.refresh_from_db()
        self.assertEqual(job.status, "failed")
        self.assertEqual(job.summary["brakes"], 3)
        self.assertEqual(job.summary["quarantined"], 48)
        self.assertEqual(len(set(job.summary["failed_codes"])), 48)
        self.assertEqual(job.summary["checked"], 0)
        for index in (0, 127, 128):
            books[index].refresh_from_db()
            self.assertEqual(books[index].stock, 5)

    def test_nightly_missing_price_does_not_relist(self):
        from .iran_live import changes
        book = self.make_book(810)
        book.stock = 0
        for price in (None, "", "0", "99999999999"):
            row = SimpleNamespace(source_work_code="", description="", stock_status="موجود", price=price)
            fields, notes = changes(book, row, None, "live_both", nightly=True)
            self.assertEqual(fields, {})
            self.assertTrue(notes)

    def test_expired_nightly_is_logged_once_and_fails(self):
        self.make_book(811)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "worker.log"
            for _ in range(2):
                job = Job.objects.create(mode="live_both", preview=False, summary={
                    "nightly_started": (timezone.now() - timedelta(hours=21)).isoformat(),
                })
                with patch.object(Fetcher, "get") as fetch:
                    call_command("run_catalog_bot_job", log_file=str(path))
                fetch.assert_not_called()
                job.refresh_from_db()
                self.assertEqual(job.status, "failed")
            lines = [line for line in path.read_text(encoding="utf-8").splitlines() if "nightly_finished" in line]
            self.assertEqual(len(lines), 2)
            for line in lines:
                report = json.loads(line[line.index("{"):])
                self.assertEqual(report["remaining"], 1)
                self.assertTrue(report["budget_exhausted"])

    def test_two_nights_price_and_stock(self):
        for code in range(901, 905):
            self.make_book(code)
        first_night = timezone.now()
        for day, (available, expected) in enumerate([
            ({"901", "902"}, [(5, 123000), (5, 123000), (0, 100000), (5, 100000)]),
            ({"902", "903"}, [(0, 123000), (5, 123000), (1, 123000), (5, 100000)]),
        ]):
            night = first_night + timedelta(days=day)

            def page(url, limit):
                code = url.rsplit("/", 1)[1]
                return html_for(code, "?" if code == "904" else "yes" if code in available else "no")

            with (
                patch.object(timezone, "now", return_value=night),
                patch.object(Fetcher, "get", side_effect=page),
            ):
                job = Job.objects.create(mode="live_both", preview=False,
                                         summary={"nightly_started": night.isoformat()})
                call_command("run_catalog_bot_job")
            job.refresh_from_db()
            self.assertEqual(job.status, "done")
            self.assertEqual(list(Book.objects.order_by("code").values_list("stock", "price")), expected)
            self.assertEqual(job.summary["checked"], 4)

    def test_nightly_checks_even_recently_unavailable_books(self):
        available = self.make_book(801)
        cold = self.make_book(802)
        recent = self.make_book(803)
        recent.stock = 0
        recent.last_iranketab_check_at = timezone.now() - timedelta(days=1)
        recent.save()
        cold.stock = 0
        cold.save()
        call_command("run_daily_sync", "--nightly", "--apply")
        call_command("run_daily_sync", "--nightly", "--apply")
        # Production scheduler now deduplicates discovery and nightly refresh separately.
        self.assertEqual(Job.objects.count(), 2)
        self.assertEqual(set(Job.objects.values_list("mode", flat=True)), {"live_rebuild", "live_both"})
        self.assertEqual(Job.objects.filter(summary__discovery_only=True).count(), 1)
        # Exercise the retained per-edition nightly policy without hitting external listings.
        Job.objects.all().delete()
        Job.objects.create(mode="live_both", preview=False, summary={"nightly_started": timezone.now().isoformat()})
        with patch.object(Fetcher, "get", side_effect=lambda url, limit: html_for(url.rsplit("/", 1)[1], "yes")) as fetch:
            call_command("run_catalog_bot_job")
        self.assertEqual(Job.objects.count(), 1)
        self.assertEqual(Job.objects.get().status, "done")
        self.assertCountEqual([call.args[0].rsplit("/", 1)[1] for call in fetch.call_args_list], ["801", "802", "803"])
        available.refresh_from_db()
        cold.refresh_from_db()
        self.assertIsNotNone(available.last_iranketab_check_at)
        self.assertEqual(cold.stock, 1)

    def test_preview_command_leaves_catalog_and_queue_untouched(self):
        book = self.make_book(800)
        output = io.StringIO()
        with patch.object(Fetcher, "get", return_value=html_for("800", "no")):
            call_command("preview_iranketab", "800", stdout=output)
        result = json.loads(output.getvalue())
        self.assertEqual(result["books"][0]["new_stock"], 0)
        book.refresh_from_db()
        self.assertEqual(book.stock, 5)
        self.assertFalse(Job.objects.exists())

    def test_three_distinct_404_dates_zero_stock(self):
        book = self.make_book(100)
        first = date(2026, 12, 18)

        def missing(code):
            raise ValueError("HTTP 404")

        for day, count in ((0, 1), (0, 1), (1, 2), (2, 3)):
            with patch("store.iran_live.timezone.localdate", return_value=first + timedelta(days=day)):
                self.perform("live_stock", missing)
            book.refresh_from_db()
            self.assertEqual((book.consecutive_missed_runs, book.stock), (count, 0 if count == 3 else 5))
        self.assertEqual(book.last_stock_status_reason, "not_seen_3_days")
        self.perform("live_stock", lambda code: html_for(code, "yes"))
        book.refresh_from_db()
        self.assertEqual(book.consecutive_missed_runs, 0)
        self.assertIsNotNone(book.last_seen_on_iranketab_at)


class FileModeRulesTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "csv").mkdir()
        (self.root / "images").mkdir()

    def write_source(self, rows, report=None):
        path = self.root / "csv" / "books.csv"
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=["code", "title", "publisher", "price", "source_availability"])
            writer.writeheader()
            writer.writerows(rows)
        if report is not None:
            (self.root / "crawl-report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        return path

    def make_books(self, codes):
        return [Book.objects.create(code=str(c), title=f"کتاب {c}", slug=f"s{c}", price=100000, stock=5) for c in codes]

    def test_small_file_preserves_unknown_only(self):
        books = self.make_books(range(200, 210))
        rows = [{
            "code": str(c), "title": f"کتاب {c}", "publisher": "ناشر", "price": "120000",
            "source_availability": "نامشخص" if c in (208, 209) else "ناموجود",
        } for c in range(200, 210)]
        job = Job.objects.create(mode="price", preview=False)
        summary = run_job(job, self.write_source(rows))
        self.assertFalse(summary["stock_brake"])
        for book in books:
            book.refresh_from_db()
            self.assertEqual(book.stock, 5 if book.code in {"208", "209"} else 0, book.code)

    def test_file_unknown_preserves_stock(self):
        books = self.make_books(range(200, 210))
        rows = [{
            "code": str(c), "title": f"کتاب {c}", "publisher": "ناشر", "price": "120000",
            "source_availability": "نامشخص" if c == 205 else "موجود",
        } for c in range(200, 210)]
        job = Job.objects.create(mode="price", preview=False)
        run_job(job, self.write_source(rows))
        books[5].refresh_from_db()
        self.assertEqual((books[5].stock, books[5].last_stock_status_reason), (5, ""))

    def test_publisher_list_absence_is_not_a_404(self):
        publisher = Publisher.objects.create(name="ناشر کامل", slug="full-pub")
        seen = Book.objects.create(code="300", title="کتاب ۳۰۰", slug="s300", price=100000, stock=5, publisher=publisher)
        missed = Book.objects.create(code="301", title="کتاب ۳۰۱", slug="s301", price=100000, stock=5, publisher=publisher)
        rows = [{"code": "300", "title": "کتاب ۳۰۰", "publisher": "ناشر کامل", "price": "100000", "source_availability": "موجود"}]
        report = {"publishers": {"ناشر کامل": {"complete": True, "seen_codes": ["300"]}}}
        source = self.write_source(rows, report)
        for _ in range(3):
            run_job(Job.objects.create(mode="price", preview=False), source)
        missed.refresh_from_db()
        seen.refresh_from_db()
        self.assertEqual((missed.consecutive_missed_runs, missed.stock), (0, 5))
        self.assertEqual(seen.consecutive_missed_runs, 0)


class LiveCoverMetadataTests(TestCase):
    def test_excessive_png_text_is_dropped_without_disabling_pillow_limits(self):
        metadata = PngImagePlugin.PngInfo()
        limit = PngImagePlugin.MAX_TEXT_CHUNK
        metadata.add_text("Description", "x" * (limit + 1), zip=True)
        png = io.BytesIO()
        Image.new("RGB", (64, 64), "red").save(png, "PNG", pnginfo=metadata)
        original = png.getvalue()

        with self.assertRaisesRegex(ValueError, "PngImagePlugin.MAX_TEXT_CHUNK"):
            Image.open(io.BytesIO(original)).load()
        jpeg = clean_cover(original)
        with Image.open(io.BytesIO(jpeg)) as repaired:
            self.assertEqual((repaired.format, repaired.size), ("JPEG", (64, 64)))
            self.assertNotIn("Description", repaired.info)
        self.assertEqual(PngImagePlugin.MAX_TEXT_CHUNK, limit)

    def test_excessive_png_text_does_not_bypass_cover_dimensions(self):
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text("Description", "x" * (PngImagePlugin.MAX_TEXT_CHUNK + 1), zip=True)
        png = io.BytesIO()
        Image.new("RGB", (20, 20)).save(png, "PNG", pnginfo=metadata)
        with self.assertRaisesRegex(ValueError, "ابعاد نامعتبر جلد"):
            clean_cover(png.getvalue())


class CoverImportTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        ctx = self.settings(MEDIA_ROOT=Path(self.tmp.name) / "media")
        ctx.enable()
        self.addCleanup(ctx.disable)

    def test_bad_image_skips_only_that_image_and_png_converts(self):
        Book.objects.create(code="401", title="الف", slug="s401", price=1000, stock=1)
        Book.objects.create(code="402", title="ب", slug="s402", price=1000, stock=1)
        png = io.BytesIO()
        Image.new("RGB", (120, 180), color=(10, 20, 30)).save(png, "PNG")
        buffer = io.BytesIO()
        with ZipFile(buffer, "w") as archive:
            archive.writestr("401.png", png.getvalue())
            archive.writestr("402.jpg", b"not an image at all")
        linked, skipped = import_book_covers(SimpleUploadedFile("c.zip", buffer.getvalue()))
        self.assertEqual((linked, skipped), (1, 1))
        book = Book.objects.get(code="401")
        self.assertTrue(book.cover_url.endswith(".jpg"), book.cover_url)
        self.assertFalse(Book.objects.get(code="402").cover_url)

    def test_normalize_rejects_fake_and_downscales_large(self):
        with self.assertRaises(ValueError):
            normalize_cover_image(b"plain text")
        out = io.BytesIO()
        image = Image.new("RGB", (2200, 2200))
        pixels = image.load()
        for y in range(0, 2200, 7):
            for x in range(0, 2200, 7):
                pixels[x, y] = ((x * 37) % 256, (y * 53) % 256, ((x + y) * 29) % 256)
        image.save(out, "JPEG", quality=98)
        converted, ext = normalize_cover_image(out.getvalue())
        self.assertEqual(ext, "jpg")
        self.assertLessEqual(len(converted), 5 * 1024 * 1024)


class SupplierGuardTests(TestCase):
    def test_supplier_commands_refuse(self):
        with self.assertRaises(CommandError):
            call_command("sync_supplier_catalogs", "--apply")
        with self.assertRaises(CommandError):
            call_command("sync_supplier_catalogs", "--allow-legacy-suppliers")
        with self.assertRaises(CommandError):
            call_command("run_daily_sync", "--sources", "qoqnoos")
        call_command("run_daily_sync")
        self.assertTrue(Job.objects.get().preview)

    def test_legacy_report_counts(self):
        Book.objects.create(code="999", title="مرجع", isbn="978999", slug="ref", price=1000, stock=1)
        Book.objects.create(code="QQ-1", title="ققنوس", isbn="978999", slug="qq1", price=1000, stock=3,
                            cover_url="https://qoqnoosp.com/Images/x.jpg")
        Book.objects.create(code="CH-1", title="چشمه", isbn="111", slug="ch1", price=1000, stock=0)
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            call_command("report_legacy_supplier_books", "--output", str(out))
            payload = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(payload["summary"]["QQ-"], {"total": 1, "isbn_on_iranketab": 1, "stock_positive": 1, "external_cover": 1})
        self.assertEqual(payload["summary"]["CH-"]["total"], 1)


class ScraperRefreshTests(TestCase):
    def test_existing_csv_row_status_refreshed(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        store = CsvStore(root / "csv" / "books.csv", __import__("logging").getLogger("t"))
        store.rows["601"] = {col: "" for col in store.rows.get("601", {})}
        from scripts.catalog_bot.scraper import CSV_COLUMNS

        store.rows["601"] = {col: "موجود" for col in CSV_COLUMNS}
        store.rows["601"]["کد کتاب"] = "601"
        scraper = Scraper.__new__(Scraper)
        scraper.args = SimpleNamespace(force=False, no_images=True)
        scraper.csv_store = store
        scraper.processed_codes = set()
        scraper._current_seen_codes = set()
        scraper.stats = {"new": 0, "updated": 0, "skipped": 0, "errors": 0, "images": 0}
        scraper.discounts = None
        scraper.images_dir = root / "images"
        scraper.image_attempts = {}
        scraper.crawl_publishers = {}
        scraper.approved_publishers = {"ققنوس"}
        row = BookRow(code="601", publisher="ققنوس", title="کتاب", stock_status="ناموجود", stock_reason="explicit")
        scraper.handle_row(row)
        self.assertEqual(store.get("601")["وضعیت موجودی"], "ناموجود")
        self.assertEqual(store.get("601")["دلیل وضعیت موجودی"], "explicit")

    def test_ensure_image_retry_limit(self):
        scraper = Scraper.__new__(Scraper)
        scraper.args = SimpleNamespace(no_images=False)
        scraper.stats = {"images": 0}
        scraper.image_attempts = {}
        calls = []

        class FakeClient:
            delay = 0
            base_url = "https://www.iranketab.ir"

            def download_image(self, url, destination):
                calls.append(url)
                return False

        scraper.client = FakeClient()
        scraper.images_dir = Path(self.id().replace(".", "_"))
        row = BookRow(code="602", image_url="/Images/x.jpg")
        with patch("time.sleep", lambda *_a, **_k: None):
            self.assertFalse(scraper.ensure_image(row))
        self.assertEqual(len(calls), 3)


class BaselinePackageTests(TestCase):
    def test_package_includes_baseline_book_cover(self):
        sys.path.insert(0, str(Path(__file__).parent.parent / "scripts" / "catalog_bot"))
        import kababketab_bot

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run = Path(tmp.name) / "run"
        (run / "csv").mkdir(parents=True)
        (run / "images").mkdir()
        (run / "images" / "501.jpg").write_bytes(jpeg_bytes())
        with (run / "csv" / "books.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=[
                "کد کتاب", "نام کتاب", "ناشر", "شابک", "قیمت پشت جلد (تومان)", "وضعیت موجودی",
            ])
            writer.writeheader()
            writer.writerow({
                "کد کتاب": "501", "نام کتاب": "کتاب baseline", "ناشر": "ناشر",
                "شابک": "9781", "قیمت پشت جلد (تومان)": "10000", "وضعیت موجودی": "موجود",
            })
        dest = Path(tmp.name) / "upload"
        kababketab_bot.package(run, dest, baseline=Path(tmp.name) / "old.csv")
        covers = list(dest.glob("*-covers.zip"))
        self.assertTrue(covers)
        with ZipFile(covers[0]) as archive:
            self.assertIn("501.jpg", archive.namelist())
