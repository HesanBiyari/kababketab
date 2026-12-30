from datetime import timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command, CommandError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from .models import Book, CatalogBotJob as Job
from .iran_engine import PendingBookChange, apply_current_book_changes
from .iran_live import Fetcher, _record_missed, save_change
from .catalog_bot import CatalogBotForm


def html(stock="no", code="2807", isbn="978-1", price="۱۲۳٬۰۰۰"):
    button = {
        "no": '<button data-product-reminder="2807">خبرم کن</button>',
        "yes": '<button class="update-cart" data-action="add">بخر</button>',
        "?": "",
    }[stock]
    return f'''<div id="p-{code}"><h2>کتاب خاطرات</h2>
    <div><span>شابک:</span><span>{isbn}</span></div>
    <a rel="product_pics_lg_{code}" href="/Images/a.jpg"></a>
    <div><s class="price">{price}</s><strong class="toman">99</strong></div>
    <div><div class="wrapper-product-acts" data-id="{code}">{button}</div></div></div>'''.encode()


def jpeg():
    out = BytesIO()
    Image.new("RGB", (100, 160)).save(out, "JPEG")
    return out.getvalue()


class IranTests(TestCase):
    def setUp(self):
        self.book = Book.objects.create(
            code="2807",
            title="خاطرات",
            isbn="9781",
            slug="a",
            price=100000,
            stock=5,
            sale_price=80000,
        )
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        ctx = self.settings(MEDIA_ROOT=self.root / "media")
        ctx.enable()
        self.addCleanup(ctx.disable)

    def perform(self, mode, page=None, preview=False, **summary):
        job = Job.objects.create(mode=mode, preview=preview, summary=summary)
        with patch.object(
            Fetcher,
            "get",
            side_effect=lambda url, limit, **kwargs: (
                jpeg() if "/Images/" in url else page or html()
            ),
        ):
            call_command("run_catalog_bot_job")
        self.book.refresh_from_db()
        job.refresh_from_db()
        self.assertEqual(job.status, "done", job.summary)
        return job.summary

    def test_preview_and_apply(self):
        s = self.perform("live_both", preview=True)
        self.assertEqual(
            (s["prices"], s["stocks"], self.book.stock, self.book.price),
            (0, 1, 5, 100000),
        )
        self.perform("live_both")
        self.assertEqual(
            (self.book.price, self.book.stock, self.book.sale_price), (100000, 0, 80000)
        )
        self.assertEqual(self.perform("live_both")["unchanged"], 1)

    def test_price_and_stock_isolation(self):
        self.perform("live_price", html("yes"))
        self.assertEqual((self.book.price, self.book.stock), (123000, 5))
        self.perform("live_stock", html("?", price="100"))
        self.assertEqual(self.book.stock, 0)
        self.perform("live_stock", html("yes"))
        self.assertEqual(self.book.stock, 1)
        self.perform("live_stock")
        self.perform("live_stock", html("yes", price="200000"))
        self.assertEqual((self.book.price, self.book.stock), (123000, 1))

    def test_locked_book_stays_unavailable_until_unlocked(self):
        self.book.stock = 0
        self.book.bot_sync_locked = True
        self.book.save(update_fields=["stock", "bot_sync_locked"])
        night = timezone.now()
        self.assertEqual(self.perform("live_both", html("yes"), nightly_started=night.isoformat())["checked"], 0)
        self.assertEqual((self.book.price, self.book.stock, self.book.sale_price), (100000, 0, 80000))

        self.book.bot_sync_locked = False
        self.book.save(update_fields=["bot_sync_locked"])
        next_night = night + timedelta(days=1)
        with patch.object(timezone, "now", return_value=next_night):
            self.perform("live_both", html("yes"), nightly_started=next_night.isoformat())
        self.assertEqual((self.book.price, self.book.stock), (123000, 1))

    def test_lock_saved_during_fetch_blocks_all_stock_write_paths(self):
        self.book.consecutive_missed_runs = 2
        self.book.save(update_fields=["consecutive_missed_runs"])
        Book.objects.filter(pk=self.book.pk).update(bot_sync_locked=True)
        self.assertFalse(save_change(self.book, {"price": 123000, "stock": 0}, None))
        self.assertEqual(apply_current_book_changes(Book, [PendingBookChange(self.book, {"stock": 0})]), set())
        self.assertFalse(_record_missed(self.book))
        self.book.refresh_from_db()
        self.assertEqual((self.book.price, self.book.stock, self.book.consecutive_missed_runs), (100000, 5, 2))

    def test_conflict(self):
        s = self.perform("live_both", html("yes", price="50000"))
        self.assertEqual(
            (self.book.price, self.book.stock, s["warnings"]), (100000, 5, 1)
        )

    def test_bad_match(self):
        for page in [html(code="300"), html(isbn="123456"), b"<html>oops</html>"]:
            with patch.object(Fetcher, "get", return_value=page):
                result = Fetcher(1).read(self.book, "live_stock")
                self.assertIsNone(result[0], result)

    def test_covers(self):
        self.perform("repair", preview=True)
        self.assertFalse(self.book.cover_url)
        self.perform("repair")
        self.assertIn("book-covers/", self.book.cover_url)
        self.assertEqual(self.perform("repair")["checked"], 0)
        self.assertEqual(self.book.stock, 5)

    def test_admin(self):
        self.client.force_login(
            get_user_model().objects.create_superuser("admin", password="x")
        )
        url = reverse("admin:store-catalog-bot")
        self.assertContains(
            self.client.get(url + "?mode=live_import"), 'value="live_import" selected'
        )
        self.client.post(
            url,
            {"mode": "live_stock", "codes": "۲۸۰۷، ۲", "preview": "on", "limit": "4"},
        )
        job = Job.objects.get()
        self.assertEqual(job.summary, {"codes": ["2807", "2"], "limit": 4, "edition_policy": "iranketab_only"})
        with patch.object(Fetcher, "get", return_value=html()):
            call_command("run_catalog_bot_job")
        self.assertContains(self.client.get(url), "گزارش اجراها")
        job.refresh_from_db()
        self.assertEqual(job.summary["checked"], 1)
        self.assertFalse(CatalogBotForm({"mode": "new", "codes": "3"}).is_valid())

    def test_queue(self):
        call_command("run_daily_sync", "--apply")
        call_command("run_daily_sync", "--apply")
        self.assertEqual(Job.objects.count(), 1)
        self.assertFalse(Job.objects.get().preview)
        with self.assertRaises(CommandError):
            call_command("sync_supplier_catalogs", "--apply")

    def test_new_with_image(self):
        (self.root / "csv").mkdir()
        (self.root / "images").mkdir()
        (self.root / "images/202.jpg").write_bytes(jpeg())
        f = self.root / "csv/books.csv"
        f.write_text(
            "code,title,publisher,price,source_availability\n202,تست,ققنوس,50000,موجود\n",
            encoding="utf-8",
        )
        job = Job.objects.create(mode="new", preview=False)
        call_command("run_catalog_bot_job", "--source", str(f))
        job.refresh_from_db()
        self.assertEqual(job.status, "done", job.summary)
        self.assertTrue(Book.objects.get(code="202").cover_url)

    def test_interleaved_batches(self):
        from .management.commands.run_catalog_bot_job import Command

        Book.objects.bulk_create(
            [
                Book(code=str(i), title="خاطرات", slug=f"t{i}", price=10000, stock=1)
                for i in range(100, 117)
            ]
        )
        job = Job.objects.create(mode="live_stock", preview=False)
        opts = dict(loop=True, workers=2, delay=1, resume=None)
        with patch.object(
            Fetcher, "get", side_effect=lambda url, limit: html(code=url.split("/")[-1])
        ):
            Command().process(opts, False)
            job.refresh_from_db()
            self.assertEqual((job.status, job.summary["checked"]), ("queued", 16))
            first = Job.objects.create(mode="live_stock", summary={"limit": 1})
            Command().process(opts, False)
            first.refresh_from_db()
            self.assertEqual(first.status, "done")
            Command().process(opts, False)
        job.refresh_from_db()
        self.assertEqual(
            (job.status, job.summary["checked"], job.summary["updated"]),
            ("done", 18, 18),
        )

    def test_duplicate_and_optimistic_lock(self):
        from .iran_live import save_change

        Book.objects.filter(pk=self.book.pk).update(stock=4)
        self.assertFalse(save_change(self.book, {"stock": 0}, None))
        Book.objects.create(code="2807", title="دیگری", price=100, slug="dup")
        job = Job.objects.create(mode="live_stock", preview=False)
        with patch.object(Fetcher, "get") as get:
            call_command("run_catalog_bot_job")
            get.assert_not_called()
        job.refresh_from_db()
        self.assertEqual(job.summary["errors"], 2)
        self.book.refresh_from_db()
        self.assertEqual(self.book.stock, 4)

