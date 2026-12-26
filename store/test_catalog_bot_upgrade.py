import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from scripts.catalog_bot.scraper import (
    BookRow,
    make_soup,
    parse_book_intro,
    parse_book_page,
    parse_publisher_api_items,
)
from .iran_bulk import fetch_publisher_prices
from .iran_engine import (
    AdaptiveConcurrencyController,
    AdaptiveRateLimiter,
    CircuitBreaker,
    PendingBookChange,
    ResourceProfile,
    bulk_apply_book_changes,
    compute_backoff_delay,
    validate_allowed_url,
)
from .iran_fast import listing_rows
from .iran_live import Mode, changes
from .models import Book, CatalogBotJob, Publisher, StoreSetting, is_work_grouping_enabled

FIXTURES = Path(__file__).parent / "test_fixtures"


class LiveFixtureExtractionTests(TestCase):
    def test_ivan_ilyich_extracts_all_25_editions_independently(self):
        html = (FIXTURES / "iranketab_book_1036.html").read_text(encoding="utf-8")
        rows = parse_book_page(html)
        self.assertEqual(len(rows), 25)
        codes = [r.code for r in rows]
        self.assertEqual(len(codes), len(set(codes)))
        self.assertIn("2525", codes)
        self.assertIn("1036", codes)
        self.assertTrue(all(r.source_work_code == "1036" for r in rows))
        self.assertTrue(all(r.description for r in rows))

        cheshmeh = next(r for r in rows if r.code == "2525")
        self.assertEqual(cheshmeh.publisher, "نشر چشمه")
        self.assertEqual(cheshmeh.translator, "سروش حبیبی")
        self.assertEqual(cheshmeh.price, "360000")  # back-cover list price, not discounted 288000
        self.assertEqual(cheshmeh.stock_status, "موجود")
        self.assertEqual(cheshmeh.isbn, "9789643625849")

        out_stock = next(r for r in rows if r.stock_status == "ناموجود")
        self.assertEqual(out_stock.stock_reason, "explicit")
        self.assertEqual(sum(r.stock_status not in {"موجود", "ناموجود"} for r in rows), 0)

    def test_collected_poems_intro_and_stock_are_accurate(self):
        html = (FIXTURES / "iranketab_book_8168.html").read_text(encoding="utf-8")
        rows = parse_book_page(html)
        self.assertEqual(len(rows), 2)
        by_code = {r.code: r for r in rows}
        self.assertEqual(by_code["8168"].stock_status, "ناموجود")
        self.assertEqual(by_code["8168"].price, "4800")
        self.assertEqual(by_code["174732"].stock_status, "موجود")
        self.assertEqual(by_code["174732"].price, "655000")
        self.assertIn("غم نامه ای برای یاسمن ها", by_code["8168"].description)
        self.assertNotIn("زادهٔ ۱۹۴۲ در دمشق", by_code["8168"].description)

    def test_intro_fallback_selector_excludes_author_bio(self):
        html = '''
        <div id="section_about">
          <div class="grid gap-4">
            <div class="section flex flex-col">
              <div class="card"><div class="text-sm">این یک متن معرفی کتاب مستقل است که بیش از بیست نویسه دارد و بدون تیتر استاندارد رندر شده است.</div></div>
            </div>
            <div class="section flex flex-col">
              <h6>درباره نویسنده</h6>
              <div class="card"><img src="https://img.iranketab.ir/Images/ProfileImages/a.jpg">بیوگرافی نویسنده</div>
            </div>
          </div>
        </div>'''
        intro = parse_book_intro(make_soup(html))
        self.assertIn("متن معرفی کتاب مستقل", intro)
        self.assertNotIn("بیوگرافی نویسنده", intro)

        bio_only = '''
        <div id="section_about">
          <div class="grid gap-4">
            <div class="section flex flex-col">
              <h6>درباره غاده السمان</h6>
              <div class="card"><img src="https://img.iranketab.ir/Images/ProfileImages/b.jpg">نویسنده اهل سوریه است.</div>
            </div>
          </div>
        </div>'''
        self.assertEqual(parse_book_intro(make_soup(bio_only)), "")

    def test_publisher_json_api_parser_uses_list_price_and_never_infers_stock(self):
        payload = json.loads((FIXTURES / "iranketab_pub_33_api_102.json").read_text(encoding="utf-8"))
        rows, cards, total, page_size = parse_publisher_api_items(payload)
        self.assertEqual(total, 1820)
        self.assertEqual(page_size, 18)
        self.assertEqual(len(cards), 2)
        self.assertEqual(rows["8168"].price, "4800")
        self.assertEqual(rows["224934"].price, "950000")
        self.assertEqual(rows["8168"].stock_status, "")  # never inferred!
        self.assertEqual(rows["224934"].stock_status, "")

    def test_publisher_json_api_pagination_covers_all_pages_with_pagesize_100(self):
        calls = []

        class FakeClient:
            blocked = MagicMock()
            blocked.is_set.return_value = False

            def get(self, url, limit, *, headers=None, ajax=False):
                calls.append(url)
                if "page=1&pageSize=100" in url:
                    return json.dumps({
                        "pageIndex": 1, "pageSize": 100, "totalItems": 102, "isSuccess": True,
                        "items": [{"id": i, "name": f"کتاب {i}", "price": 10000 + i, "link": f"/book/{i}"} for i in range(1, 101)],
                    }).encode("utf-8")
                return json.dumps({
                    "pageIndex": 2, "pageSize": 100, "totalItems": 102, "isSuccess": True,
                    "items": [{"id": i, "name": f"کتاب {i}", "price": 10000 + i, "link": f"/book/{i}"} for i in range(101, 103)],
                }).encode("utf-8")

        client = FakeClient()
        rows = listing_rows(client, {"number": "33", "slug": "33-نشر-چشمه"})
        self.assertEqual(len(rows), 102)
        self.assertEqual(len(calls), 2)
        self.assertIn("pageSize=100", calls[0])
        self.assertEqual(rows["102"].price, "10102")
        self.assertEqual(rows["1"].stock_status, "")

        calls.clear()
        bulk_prices = fetch_publisher_prices(client, ("33", "33-نشر-چشمه"), 200, prefer_api=True)
        self.assertEqual(len(bulk_prices), 102)
        self.assertEqual(len(calls), 2)


class ResilienceEngineTests(TestCase):
    def test_circuit_breaker_opens_and_recovers(self):
        now = [0.0]
        breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=30.0, clock=lambda: now[0])
        self.assertTrue(breaker.allow_request())
        breaker.record_failure("Timeout")
        self.assertEqual(breaker.state, CircuitBreaker.CLOSED)
        breaker.record_failure("Timeout")
        self.assertEqual(breaker.state, CircuitBreaker.OPEN)
        self.assertFalse(breaker.allow_request())
        now[0] = 31.0
        self.assertTrue(breaker.allow_request())
        self.assertEqual(breaker.state, CircuitBreaker.HALF_OPEN)
        breaker.record_success()
        self.assertEqual(breaker.state, CircuitBreaker.CLOSED)

    def test_adaptive_rate_limiter_and_concurrency_controller(self):
        limiter = AdaptiveRateLimiter(base_delay=0.5, max_delay=5.0)
        new_delay = limiter.record_throttle()
        self.assertEqual(new_delay, 1.0)
        new_delay = limiter.record_throttle(retry_after=3.0)
        self.assertGreaterEqual(new_delay, 3.0)

        ctrl = AdaptiveConcurrencyController(initial=4, min_workers=1, max_workers=4, increase_after_successes=3)
        self.assertEqual(ctrl.on_throttle(), 2)
        self.assertEqual(ctrl.on_error(), 1)
        ctrl.on_success(0.2)
        ctrl.on_success(0.2)
        self.assertEqual(ctrl.on_success(0.2), 2)

    def test_backoff_and_url_allowlist(self):
        self.assertEqual(compute_backoff_delay(0, base_seconds=1.0, jitter=False), 1.0)
        self.assertEqual(compute_backoff_delay(2, base_seconds=1.0, jitter=False), 4.0)
        self.assertEqual(compute_backoff_delay(0, retry_after="5", max_seconds=10.0), 5.0)
        self.assertEqual(validate_allowed_url("https://www.iranketab.ir/book/1036"), "https://www.iranketab.ir/book/1036")
        with self.assertRaises(ValueError):
            validate_allowed_url("https://evil.example.com/book/1036")
        with self.assertRaises(ValueError):
            validate_allowed_url("http://www.iranketab.ir/book/1036")

    def test_resource_profile_clamps_values_for_shared_server(self):
        prof = ResourceProfile.from_summary({"workers": 99, "request_delay": 0.01, "batch_size": 9999})
        self.assertEqual(prof.workers, 6)
        self.assertEqual(prof.request_delay, 0.25)
        self.assertEqual(prof.batch_size, 200)

    def test_bulk_apply_updates_only_changed_fields(self):
        b1 = Book.objects.create(code="5001", title="Book 1", slug="bulk-b1", price=100, stock=2)
        b2 = Book.objects.create(code="5002", title="Book 2", slug="bulk-b2", price=200, stock=0)
        updated = bulk_apply_book_changes(Book, [
            PendingBookChange(book=b1, fields={"price": 150}),
            PendingBookChange(book=b2, fields={"description": "معرفی جدید"}),
        ])
        self.assertEqual(updated, 2)
        b1.refresh_from_db()
        b2.refresh_from_db()
        self.assertEqual((b1.price, b1.stock), (150, 2))
        self.assertEqual((b2.price, b2.description), (200, "معرفی جدید"))


class WorkGroupingAndModesTests(TestCase):
    def setUp(self):
        self.pub = Publisher.objects.create(name="نشر چشمه", slug="cheshmeh-upg")
        self.book = Book.objects.create(
            code="2525",
            title="مرگ ایوان ایلیچ",
            slug="ivan-2525",
            publisher=self.pub,
            price=300000,
            stock=1,
            description="",
            source_work_code="",
        )

    def test_live_desc_and_live_group_modes_do_not_overwrite_existing_data(self):
        row = BookRow(
            code="2525",
            title="مرگ ایوان ایلیچ",
            price="999000",
            stock_status="ناموجود",
            description="معرفی کامل کتاب مرگ ایوان ایلیچ",
            source_work_code="1036",
        )
        desc_vals, _ = changes(self.book, row, None, Mode.LIVE_DESC)
        self.assertEqual(desc_vals, {"source_work_code": "1036", "description": "معرفی کامل کتاب مرگ ایوان ایلیچ"})
        self.assertNotIn("price", desc_vals)
        self.assertNotIn("stock", desc_vals)

        group_vals, _ = changes(self.book, row, None, Mode.LIVE_GROUP)
        self.assertEqual(group_vals, {"source_work_code": "1036"})

        # Existing valid description must NEVER be overwritten.
        self.book.description = "توضیح معتبر قبلی"
        desc_vals2, _ = changes(self.book, row, None, Mode.LIVE_DESC)
        self.assertNotIn("description", desc_vals2)

    @override_settings(BOOK_WORK_GROUPING_ENABLED=False)
    def test_admin_work_grouping_toggle_overrides_env_setting(self):
        user = get_user_model().objects.create_superuser("admin_bot", "a@example.com", "pw123456")
        self.client.force_login(user)
        self.book.source_work_code = "1036"
        self.book.save(update_fields=["source_work_code"])
        sibling = Book.objects.create(
            title="چاپ دیگر", slug="another-edition", price=100, source_work_code="1036",
        )

        # Default follows settings (False)
        self.assertFalse(is_work_grouping_enabled())
        resp = self.client.get(self.book.get_absolute_url())
        self.assertNotContains(resp, sibling.get_absolute_url())
        self.assertNotContains(self.client.get(reverse("admin:store-catalog-bot")), "id_preview")

        # Toggle ON via admin catalog-bot panel
        self.client.post(reverse("admin:store-catalog-bot"), {"toggle_grouping": "on"})
        self.assertTrue(StoreSetting.load().work_grouping_enabled)
        self.assertTrue(is_work_grouping_enabled())
        resp_on = self.client.get(self.book.get_absolute_url())
        self.assertContains(resp_on, sibling.get_absolute_url())

        # Toggle OFF via admin catalog-bot panel
        self.client.post(reverse("admin:store-catalog-bot"), {"toggle_grouping": "off"})
        self.assertFalse(is_work_grouping_enabled())

    def test_admin_pause_resume_and_status_json(self):
        user = get_user_model().objects.create_superuser("admin_bot2", "b@example.com", "pw123456")
        self.client.force_login(user)
        job = CatalogBotJob.objects.create(
            mode=CatalogBotJob.Mode.LIVE_DESC,
            status=CatalogBotJob.Status.RUNNING,
            preview=True,
            summary={"checked": 4, "total": 20, "changed": 2, "errors": 0},
        )
        # Pause preserves checkpoint
        self.client.post(reverse("admin:store-catalog-bot"), {"pause": str(job.pk)})
        job.refresh_from_db()
        self.assertEqual(job.status, CatalogBotJob.Status.PAUSED)
        self.assertEqual(job.summary["checked"], 4)

        # JSON status endpoint reports progress accurately
        status_resp = self.client.get(reverse("admin:store-catalog-bot-status"))
        self.assertEqual(status_resp.status_code, 200)
        payload = status_resp.json()
        self.assertEqual(payload["paused_jobs"], 1)
        self.assertEqual(payload["jobs"][0]["percent"], 20.0)

        # Resume re-queues paused job
        self.client.post(reverse("admin:store-catalog-bot"), {"resume": str(job.pk)})
        job.refresh_from_db()
        self.assertEqual(job.status, CatalogBotJob.Status.QUEUED)


class UpgradeRegressionTests(TestCase):
    def test_fetcher_open_circuit_denies_transport_and_allows_only_one_probe(self):
        from requests import Timeout
        from .iran_live import Fetcher

        now = [0.0]
        client = Fetcher(0)
        client.breaker = CircuitBreaker(1, 2, clock=lambda: now[0])
        url = "https://www.iranketab.ir/book/1036"
        with patch.object(Fetcher, "next_request", 0), patch(
            "requests.Session.get", side_effect=Timeout
        ) as transport:
            with self.assertRaises(Timeout):
                client.get(url, 100)
            with self.assertRaises(ValueError):
                client.get(url, 100)
            transport.assert_called_once()
            client.breaker.record_success()  # A late result from an earlier request.
            self.assertFalse(client.breaker.allow_request())
            now[0] = 3
            self.assertTrue(client.breaker.allow_request())
            self.assertFalse(client.breaker.allow_request())
        client.close()

    def test_batched_stale_price_and_stock_cannot_overwrite_current_values(self):
        book = Book.objects.create(code="31001", title="عنوان", price=100, stock=3)
        Book.objects.filter(pk=book.pk).update(price=200, stock=2)
        written = bulk_apply_book_changes(Book, [
            PendingBookChange(book, {"price": 150, "stock": 0}),
        ])
        self.assertEqual(written, 0)
        book.refresh_from_db()
        self.assertEqual((book.price, book.stock), (200, 2))

    def test_incomplete_publisher_metadata_does_not_end_the_scan(self):
        from urllib.parse import parse_qs, urlsplit

        client = MagicMock()
        client.blocked.is_set.return_value = False

        def response(url, *args, **kwargs):
            page = int(parse_qs(urlsplit(url).query)["page"][0])
            rows = {1: [1, 2], 2: [3], 3: [4], 4: []}
            return json.dumps({
                "pageIndex": page,
                "items": [{"id": code, "name": f"Book {code}", "price": 200} for code in rows.get(page, [])],
            }).encode()

        client.get.side_effect = response
        rows = listing_rows(client, {"number": "33", "slug": "33"})
        self.assertEqual(set(rows), {"1", "2", "3", "4"})
        self.assertEqual(client.get.call_count, 5)

    @override_settings(BOOK_WORK_GROUPING_ENABLED=True)
    def test_work_pagination_reaches_editions_beyond_sixty(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        books = Book.objects.bulk_create([
            Book(code=str(40000+i), title=f"نسخه {i}", slug=f"work-page-{i}",
                 source_work_code="40000", price=200, stock=1)
            for i in range(75)
        ])
        url = books[-1].get_absolute_url()
        seen = []
        for number in range(1, 5):
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(url, {"editions": number})
            self.assertEqual(response.status_code, 200)
            self.assertLessEqual(len(queries), 20)
            seen.extend(book.pk for book in response.context["editions"])
        self.assertEqual(seen, [book.pk for book in books[:-1]])

    def test_sibling_editions_share_one_work_request(self):
        from concurrent.futures import ThreadPoolExecutor
        from .iran_live import Fetcher

        html = (FIXTURES / "iranketab_book_1036.html").read_bytes()
        rows = {row.code: row for row in parse_book_page(html.decode())}
        books = [
            Book(code=code, title=rows[code].title, isbn=rows[code].isbn, source_work_code="1036")
            for code in ("2525", "1036")
        ]
        client = Fetcher(0)
        with patch.object(client, "get", return_value=html) as fetch, ThreadPoolExecutor(2) as pool:
            result = list(pool.map(lambda book: client.read(book, Mode.LIVE_STOCK), books))
        self.assertEqual([row.code for row, _image, _error in result], ["2525", "1036"])
        fetch.assert_called_once()

    def test_timeout_preserves_existing_stock(self):
        from django.core.management import call_command
        from requests import Timeout

        book = Book.objects.create(code="31002", title="عنوان دوم", price=100, stock=3)
        CatalogBotJob.objects.create(mode=Mode.LIVE_STOCK, preview=False, summary={"codes": [book.code]})
        with patch("store.iran_live.Fetcher.get", side_effect=Timeout):
            call_command("run_catalog_bot_job")
        book.refresh_from_db()
        self.assertEqual(book.stock, 3)
