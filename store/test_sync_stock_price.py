"""آزمون دستور sync_stock_price با پاسخ ساختگی؛ هیچ درخواستی به ایران‌کتاب فرستاده نمی‌شود."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

import requests
from django.core.management import CommandError, call_command
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from .catalog_bot import catalog_worker_lock, publisher_key
from .iran_bulk import publisher_sources
from .iran_engine import apply_current_book_changes
from .models import Book, CatalogBotJob as Job, Publisher, StoreSetting


def edition(code, stock="yes", price=200000):
    button = {
        "yes": '<button class="update-cart" data-action="add">بخر</button>',
        "no": '<button data-product-reminder="1">خبرم کن</button>',
        "?": "",
    }[stock]
    return (
        f'<div id="p-{code}"><h2>عنوان {code}</h2>'
        f'<div><span>شابک:</span><span>978{code}</span></div>'
        f'<div><s class="price">{price}</s><strong class="toman">99</strong></div>'
        f'<div><div class="wrapper-product-acts" data-id="{code}">{button}</div></div></div>'
    )


class FakeResponse:
    is_redirect = False
    headers = {}

    def __init__(self, status, body):
        self.status_code, self.body = status, body.encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_content(self, size):
        yield self.body


class FakeSite(TestCase):
    """ایران‌کتاب ساختگی: صفحهٔ کتاب با کدش و صفحهٔ فهرست با list:<ناشر>:<صفحه>."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state.json"
        self.pages = {}
        self.requested = []

        def fake_get(session, url, **kwargs):
            parts = urlsplit(url)
            if parts.path == "/brand/filter":
                query = dict(parse_qsl(parts.query))
                key = f"list:{query['Id']}:{query['page']}"
            else:
                key = parts.path.rsplit("/", 1)[-1]
            self.requested.append(key)
            status, body = self.pages.get(key, (404, ""))
            return FakeResponse(status, body)

        for patcher in (
            patch.object(requests.Session, "get", fake_get), patch("time.sleep"),
            patch.dict(os.environ, {"KABAB_IRANKETAB_STATE_FILE": str(self.state)}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def book(self, code, stock=1, price=100000, **extra):
        return Book.objects.create(code=str(code), title=f"عنوان {code}", slug=f"b{code}",
                                   isbn=f"978{code}", stock=stock, price=price, **extra)

    def serve(self, code, *editions, status=200):
        self.pages[str(code)] = (status, "".join(editions) if editions else edition(code))

    def sync(self, *args):
        out = StringIO()
        call_command("sync_stock_price", *args, stdout=out)
        return out.getvalue()

    def values(self, book):
        book.refresh_from_db()
        return book.stock, book.price


class SyncStockPriceTests(FakeSite):
    def test_dry_run_saves_nothing(self):
        book = self.book(1)
        self.serve(1)
        output = self.sync()
        self.assertIn("قیمت از 100000 به 200000", output)
        self.assertEqual(self.values(book), (1, 100000))
        self.assertIsNone(book.last_iranketab_check_at)

    def test_price_changes_only_for_available_books(self):
        available, gone, unclear = self.book(1), self.book(2), self.book(3)
        self.serve(1, edition(1, "yes"))
        self.serve(2, edition(2, "no"))
        self.serve(3, edition(3, "?"))
        self.sync("--apply")
        self.assertEqual(self.values(available), (1, 200000))
        self.assertEqual(self.values(gone), (0, 100000))
        self.assertEqual(self.values(unclear), (1, 100000))

    def test_book_back_in_stock_gets_new_price(self):
        book = self.book(1, stock=0)
        self.serve(1)
        self.sync("--apply", "--all")
        self.assertEqual(self.values(book), (1, 200000))

    def test_storefront_reads_updated_values_after_apply(self):
        StoreSetting.objects.update_or_create(pk=1, defaults={"catalog_mode": False})
        book = self.book(1, stock=0)
        url = book.get_absolute_url()
        self.assertEqual(self.client.get(url).context["book"].stock, 0)
        self.serve(1)
        self.sync("--apply", "--codes", "1")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.context["book"].stock, response.context["book"].price), (1, 200000))

    def test_concurrent_checkout_stock_and_price_changes_are_preserved(self):
        book = self.book(1)
        self.serve(1)

        def finish_checkout_and_save(model, pending, **kwargs):
            Book.objects.filter(pk=book.pk).update(stock=0, price=350000)
            return apply_current_book_changes(model, pending, **kwargs)

        with patch(
            "store.management.commands.sync_stock_price.apply_current_book_changes",
            side_effect=finish_checkout_and_save,
        ):
            self.assertIn("قیمت عوض شد 0", self.sync("--apply"))
        self.assertEqual(self.values(book), (0, 350000))

    def test_fast_mode_skips_unavailable_and_recently_checked(self):
        self.book(1)
        self.book(2, stock=0)
        self.serve(1)
        self.serve(2)
        self.sync("--apply")
        self.assertEqual(self.requested, ["1"])
        self.sync("--apply")
        self.assertEqual(self.requested, ["1"])

    def test_one_request_serves_all_editions_of_a_work(self):
        first = self.book(11, source_work_code="10")
        second = self.book(12, source_work_code="10")
        excluded = self.book(13, stock=0)  # نسخهٔ سوم در محدودهٔ انتخابی نیست
        self.serve(10, edition(11), edition(12), edition(13))
        self.sync("--apply", "--codes", "11", "12")
        self.assertEqual(self.requested, ["10"])
        self.assertEqual([self.values(b) for b in (first, second)], [(1, 200000)] * 2)
        self.assertEqual(self.values(excluded), (0, 100000))

    def test_limit_applies_to_every_edition_even_on_shared_page(self):
        first = self.book(11, source_work_code="10")
        second = self.book(12, source_work_code="10")
        self.serve(10, edition(11), edition(12))
        self.sync("--apply", "--limit", "1")
        self.assertEqual(self.requested, ["10"])
        self.assertEqual(self.values(first), (1, 200000))
        self.assertEqual(self.values(second), (1, 100000))

    def test_block_stops_without_changes_until_tomorrow(self):
        book = self.book(1)
        self.serve(1, status=429)
        with self.assertRaisesMessage(CommandError, "محدود کرد"):
            self.sync("--apply")
        self.assertEqual(self.values(book), (1, 100000))
        with self.assertRaisesMessage(CommandError, "فردا"):
            self.sync("--apply")
        self.assertEqual(len(self.requested), 1)

    def test_refuses_while_old_bot_has_work(self):
        Job.objects.create(mode="live_stock", preview=False)
        with self.assertRaisesMessage(CommandError, "ربات قبلی"):
            self.sync("--apply")

    def test_queued_worker_honors_the_manual_commands_source_block(self):
        self.book(1)
        self.serve(1, status=429)
        with self.assertRaisesMessage(CommandError, "محدود کرد"):
            self.sync()
        job = Job.objects.create(mode="live_stock", preview=True)
        call_command("run_catalog_bot_job", stdout=StringIO())
        job.refresh_from_db()
        self.assertEqual(job.status, "failed")
        self.assertIn("پس از محدودیت", job.summary["error"])
        self.assertEqual(self.requested, ["1"])

    def test_old_workers_source_block_prevents_new_network_calls(self):
        self.book(1)
        Job.objects.create(status="failed", summary={"backoff_on": timezone.localdate().isoformat()})
        with self.assertRaisesMessage(CommandError, "فردا"):
            self.sync()
        self.assertEqual(self.requested, [])

    def test_changed_page_structure_saves_nothing(self):
        books = [self.book(code) for code in range(1, 11)]
        for code in range(1, 11):
            self.serve(code, "<html>new design</html>")
        with self.assertRaises(CommandError):
            self.sync("--apply")
        self.assertEqual({self.values(book) for book in books}, {(1, 100000)})

    def test_batch_can_be_retried_after_the_source_recovers(self):
        books = [self.book(code) for code in range(1, 11)]
        for code in range(1, 11):
            self.serve(code, edition(code) if code > 8 else "<html>broken</html>")
        with self.assertRaises(CommandError):
            self.sync("--apply")
        self.assertEqual({self.values(book) for book in books}, {(1, 100000)})
        for code in range(1, 9):
            self.serve(code)
        self.sync("--apply")
        self.assertEqual([self.values(book)[1] for book in books], [200000] * 10)

    def test_many_unknown_results_save_nothing(self):
        books = [self.book(code) for code in range(1, 11)]
        for code in range(1, 11):
            self.serve(code, edition(code, "?" if code <= 4 else "yes"))
        with self.assertRaisesMessage(CommandError, "نامشخص"):
            self.sync("--apply")
        self.assertEqual({self.values(book) for book in books}, {(1, 100000)})

    def test_missing_page_goes_out_of_stock_on_third_day(self):
        book = self.book(1)
        for day in range(3):
            self.sync("--apply", "--codes", "1")
            self.assertEqual(self.values(book)[0], 1 if day < 2 else 0)
            Book.objects.filter(pk=book.pk).update(
                last_iranketab_404_on=timezone.localdate() - timedelta(days=1)
            )

    def test_identity_mismatch_changes_nothing(self):
        book = self.book(1)
        Book.objects.filter(pk=book.pk).update(isbn="111")
        self.serve(1)
        self.assertIn("نامنطبق 1", self.sync("--apply"))
        self.assertEqual(self.values(book), (1, 100000))


class PricesOnlyTests(FakeSite):
    def setUp(self):
        super().setUp()
        self.elm = Publisher.objects.create(name="علم", slug="elm")  # در فهرست ربات: شناسهٔ ۹
        self.ofogh = Publisher.objects.create(name="افق", slug="ofogh")  # شناسهٔ ۱۱

    def listing(self, brand, prices, *, page=1, total=None, works=None, status=200):
        works = works or {}
        items = [
            {"id": code, "name": f"عنوان {code}", "price": price,
             "link": f"/book/{works[code]}-x#pts={code}" if code in works else f"/book/{code}-x"}
            for code, price in prices.items()
        ]
        body = {"items": items, "totalItems": total or len(items), "pageSize": 100,
                "pageIndex": page, "isSuccess": True}
        self.pages[f"list:{brand}:{page}"] = (status, json.dumps(body))

    def prices_only(self, *args):
        return self.sync("--prices-only", *args)

    def test_opens_only_books_whose_listed_price_changed(self):
        changed = self.book(1, publisher=self.elm)
        same = self.book(2, price=200000, publisher=self.elm)
        unavailable = self.book(3, stock=0, publisher=self.elm)
        self.listing(9, {1: 200000, 2: 200000, 3: 200000})
        self.serve(1)
        self.prices_only("--apply")
        self.assertEqual(self.requested, ["list:9:1", "1"])
        self.assertEqual([self.values(b) for b in (changed, same, unavailable)],
                         [(1, 200000), (1, 200000), (0, 100000)])
        same.refresh_from_db()
        self.assertIsNone(same.last_iranketab_check_at)  # موجودی‌اش بررسی نشده است

    def test_price_is_not_saved_when_book_page_says_unavailable(self):
        book = self.book(1, publisher=self.elm)
        self.listing(9, {1: 200000})
        self.serve(1, edition(1, "no"))
        self.prices_only("--apply")
        self.assertEqual(self.values(book), (1, 100000))
        self.assertIsNone(book.last_iranketab_check_at)

    def test_stops_reading_listing_pages_once_books_are_found(self):
        self.book(1, publisher=self.elm)
        self.book(2, publisher=self.ofogh)
        self.listing(9, {1: 100000}, total=150)
        self.listing(11, {50: 1000}, total=150)
        self.listing(11, {2: 100000}, page=2, total=150)
        self.prices_only("--apply")
        self.assertEqual(sorted(self.requested), ["list:11:1", "list:11:2", "list:9:1"])

    def test_one_failing_publisher_does_not_stop_the_others(self):
        first = self.book(1, publisher=self.elm)
        second = self.book(2, publisher=self.ofogh)
        self.listing(9, {1: 200000}, status=500)
        self.listing(11, {2: 200000})
        self.serve(2)
        self.assertIn("صفحهٔ ناموفق 1", self.prices_only("--apply"))
        self.assertEqual([self.values(first)[1], self.values(second)[1]], [100000, 200000])

    def test_work_code_from_listing_saves_requests(self):
        first = self.book(11, publisher=self.elm)
        second = self.book(12, publisher=self.elm)
        self.listing(9, {11: 200000, 12: 200000}, works={11: 10, 12: 10})
        self.serve(10, edition(11), edition(12))
        self.prices_only("--apply")
        self.assertEqual(self.requested, ["list:9:1", "10"])
        first.refresh_from_db()
        self.assertEqual(first.source_work_code, "")
        self.assertIsNone(first.last_iranketab_check_at)
        self.assertEqual(self.values(second), (1, 200000))

    def test_price_limit_does_not_change_other_editions_on_the_same_page(self):
        first = self.book(11, publisher=self.elm)
        second = self.book(12, publisher=self.elm)
        self.listing(9, {11: 200000, 12: 200000}, works={11: 10, 12: 10})
        self.serve(10, edition(11), edition(12))
        self.prices_only("--apply", "--limit", "1")
        self.assertEqual(self.requested, ["list:9:1", "10"])
        self.assertEqual(self.values(first), (1, 200000))
        self.assertEqual(self.values(second), (1, 100000))

    def test_dry_run_saves_nothing(self):
        book = self.book(11, publisher=self.elm)
        self.listing(9, {11: 200000}, works={11: 10})
        self.serve(10, edition(11))
        self.assertIn("قیمت از 100000 به 200000", self.prices_only())
        self.assertEqual(self.requested, ["list:9:1", "10"])
        book.refresh_from_db()
        self.assertEqual((book.price, book.source_work_code), (100000, ""))

    def test_block_stops_and_waits_until_tomorrow(self):
        self.book(1, publisher=self.elm)
        self.listing(9, {1: 200000}, status=429)
        with self.assertRaisesMessage(CommandError, "محدود کرد"):
            self.prices_only("--apply")
        with self.assertRaisesMessage(CommandError, "فردا"):
            self.prices_only("--apply")
        self.assertEqual(self.requested, ["list:9:1"])

    def test_many_failed_listing_pages_stop_the_run(self):
        for index, name in enumerate(list(publisher_sources(publisher_key))[:10], start=1):
            self.book(index, publisher=Publisher.objects.create(name=name, slug=f"p{index}"))
        with self.assertRaisesMessage(CommandError, "صفحه‌های فهرست"):
            self.prices_only("--apply")

    def test_prices_saved_before_a_block_are_kept_and_reported(self):
        # دستهٔ یک‌صفحه‌ای: قیمت افق در صفحهٔ دوم فهرست است و آنجا محدود می‌شویم.
        first = self.book(1, publisher=self.elm)
        self.book(2, publisher=self.ofogh)
        self.listing(9, {1: 200000})
        self.listing(11, {50: 1000}, total=150)
        self.listing(11, {2: 200000}, page=2, total=150, status=429)
        self.serve(1)
        out = StringIO()
        with patch("store.management.commands.sync_stock_price.PAGES_PER_BATCH", 1), \
                self.assertRaisesMessage(CommandError, "محدود کرد"):
            call_command("sync_stock_price", "--apply", "--prices-only", stdout=out)
        self.assertEqual(self.values(first), (1, 200000))
        self.assertIn("قیمت عوض شد 1", out.getvalue())

    def test_brakes_work_when_changes_are_spread_over_listing_pages(self):
        books = [self.book(code, publisher=self.elm) for code in range(1, 11)]
        self.listing(9, {code: 200000 for code in range(1, 6)}, total=200)
        self.listing(9, {code: 200000 for code in range(6, 11)}, page=2, total=200)
        for code in range(1, 11):
            self.serve(code, edition(code, "?"))
        with self.assertRaisesMessage(CommandError, "نامشخص"):
            self.prices_only("--apply")
        self.assertEqual({self.values(book) for book in books}, {(1, 100000)})

    def test_unknown_publisher_is_reported_not_requested(self):
        self.book(1)
        self.assertIn("1 کتاب ناشرِ شناخته‌شده ندارند", self.prices_only("--apply"))
        self.assertEqual(self.requested, [])


@skipUnless(connection.vendor == "postgresql", "Production locking uses PostgreSQL advisory locks")
class CatalogWorkerLockTests(TransactionTestCase):
    def test_worker_and_manual_command_cannot_overlap_on_separate_sessions(self):
        def run_manual_command():
            try:
                with self.assertRaisesMessage(CommandError, "پردازشگر کاتالوگ در حال کار است"):
                    call_command("sync_stock_price", "--limit", "1", stdout=StringIO())
            finally:
                connections.close_all()

        with catalog_worker_lock() as locked, ThreadPoolExecutor(max_workers=1) as pool:
            self.assertTrue(locked)
            pool.submit(run_manual_command).result(timeout=10)
        with catalog_worker_lock() as locked:
            self.assertTrue(locked)
