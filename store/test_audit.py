import json
import re
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from requests import RequestException

from scripts.catalog_bot.scraper import HttpClient
from .models import Book, Publisher, Review, StorePage


class AuditTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(username="private-login")
        cls.pub = Publisher.objects.create(name="كوير", slug="desert")
        cls.book = Book.objects.create(title="کتاب یاس", slug="yas", price=123456,
                                       publisher=cls.pub, cover_url="https://example.org/a.jpg")

    @override_settings(RATELIMIT_RULES={"tickets": {"POST": (1, 60)}})
    def test_support_quota(self):
        self.client.force_login(self.user)
        url = reverse("support_messages")
        data = {"subject": "پیگیری", "message": "سلام"}
        self.assertEqual(self.client.post(url, data).status_code, 201)
        self.assertEqual(self.client.post(url, data).status_code, 429)

    def test_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        for name in ("support_messages", "login", "return_request"):
            self.assertEqual(client.post(reverse(name)).status_code, 403)

    def test_review_schema_and_privacy(self):
        Review.objects.create(user=self.user, book=self.book, body="<script>text</script>", rating=5, approved=True)
        html = self.client.get(self.book.get_absolute_url()).content.decode()
        data = json.loads(re.search(r'application/ld\+json">(.*?)</script>', html, re.S)[1])
        self.assertEqual(data["aggregateRating"]["reviewCount"], 1)
        self.assertEqual(data["image"], self.book.cover_url)
        self.assertNotIn("offers", data)
        self.book.stock = 1
        self.book.save(update_fields=["stock"])
        available_html = self.client.get(self.book.get_absolute_url()).content.decode()
        available_data = json.loads(re.search(r'application/ld\+json">(.*?)</script>', available_html, re.S)[1])
        self.assertEqual(available_data["offers"]["price"], "1234560")
        self.assertNotIn(self.user.username, html)
        self.assertNotIn("<script>text</script>", html)

    def test_search(self):
        for q in ["كتاب ياس", "کویر"]:
            self.assertContains(self.client.get("/books/", {"q": q}), self.book.get_absolute_url())
        self.assertTrue(self.client.get("/books/suggestions/", {"q": "كتاب"}).json()["books"])
        self.assertContains(self.client.get("/publishers/", {"q": "کویر"}), "/publishers/desert/")

    def test_custom_page_query_budget(self):
        page = StorePage.objects.create(title="ویژه", slug="special")
        for i in range(12):
            page.books.add(Book.objects.create(title="عنوان", price=10, slug=f"b{i}", stock=1, publisher=self.pub))
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get("/page/special/")
        self.assertContains(response, Book.objects.get(slug="b1").get_absolute_url())
        self.assertLessEqual(len(queries), 10)

    def test_bad_image_rejected(self):
        self.assertIsNone(HttpClient().normalize_image_bytes(b"\xff\xd8\xffbroken"))

    def test_scraper_restricts_origin(self):
        client = HttpClient(delay=0, retries=1)
        with patch.object(client.session, "get") as fetch:
            with self.assertRaises(RequestException):
                client.get("https://example.org/book/1")
            fetch.assert_not_called()

    def test_filter_noindex(self):
        self.assertContains(self.client.get("/books/?q=abc"), 'name="robots" content="noindex,follow"')

    def test_isbn_checks_and_report(self):
        from io import StringIO
        from django.core.management import call_command
        from .isbn import checked_isbn
        self.assertEqual(checked_isbn("۹۷۸-۰-۳۰۶-۴۰۶۱۵-۷"), "9780306406157")
        self.assertEqual(checked_isbn("0-8044-2957-X"), "080442957X")
        self.assertIsNone(checked_isbn("9780306406158"))
        self.book.isbn = "9780306406157"
        self.book.save()
        Book.objects.create(title="چاپ دوم", isbn="978-0-306-40615-7", price=10, slug="second")
        report = StringIO()
        call_command("audit_catalog", stdout=report)
        self.assertIn("shared_isbn_groups=1", report.getvalue())
        self.assertEqual(Book.objects.count(), 2)

    def test_invoice_ownership_and_cache(self):
        from .models import Order
        order = Order.objects.create(user=self.user, tracking_code="AUDIT", customer_name="Buyer",
                                     phone="09120000000", shipping_method="pickup", subtotal=10000)
        url = reverse("order_invoice", args=[order.pk])
        self.client.force_login(get_user_model().objects.create_user(username="other"))
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertIn("no-store", self.client.get(reverse("account"))["Cache-Control"])

    def test_scraper_redirect_and_retry(self):
        from requests import Response
        client = HttpClient(delay=0, retries=2)

        def reply(status, body=b""):
            response = Response()
            response.status_code = status
            response._content = body
            response._content_consumed = True
            return response

        redirect = reply(302)
        redirect.headers["Location"] = "https://example.org/other"
        with patch.object(client.session, "get", return_value=redirect) as fetch:
            with self.assertRaises(RequestException):
                client.get(client.base_url)
            self.assertEqual(fetch.call_count, 1)
        with patch.object(client.session, "get", side_effect=[reply(503), reply(200, b"ok")]), patch("time.sleep"):
            self.assertEqual(client.get_html(client.base_url), "ok")

    def test_canonical_page_and_published_sitemap(self):
        public = StorePage.objects.create(title="باز", slug="open")
        StorePage.objects.create(title="بسته", slug="hidden", is_published=False)
        public.books.add(*Book.objects.bulk_create([
            Book(title="عنوان", price=10, slug=f"test{i}", stock=1) for i in range(25)
        ]))
        page = self.client.get("/page/open/?page=2")
        self.assertContains(page, 'rel="canonical" href="http://testserver/page/open/?page=2"')
        sitemap = self.client.get("/sitemap-pages.xml")
        self.assertContains(sitemap, "/page/open/")
        self.assertNotContains(sitemap, "/page/hidden/")

    def test_catalog_mode_does_not_expose_offer(self):
        from .models import StoreSetting
        url = reverse("book_list")
        query = {"q": self.book.title}
        self.assertNotContains(self.client.get(url, query), "data-cart-add")
        self.book.stock = 1
        self.book.save(update_fields=["stock"])
        self.assertContains(self.client.get(url, query), "data-cart-add")
        settings = StoreSetting.load()
        settings.catalog_mode = True
        settings.save()
        search = self.client.get(url, query)
        self.assertContains(search, "search-book")
        self.assertContains(search, "اطلاعات بیشتر")
        self.assertNotContains(search, "data-cart-add")
        html = self.client.get(self.book.get_absolute_url()).content.decode()
        data = json.loads(re.search(r'application/ld\+json">(.*?)</script>', html, re.S)[1])
        self.assertNotIn("offers", data)

    @override_settings(DEBUG=False)
    def test_missing_page(self):
        self.assertContains(self.client.get("/no-page/"), "صفحه پیدا نشد", status_code=404)

    def test_admin_queue_invalid_id_and_duplicate(self):
        from .models import CatalogBotJob
        self.client.force_login(get_user_model().objects.create_superuser("queue-admin"))
        url = reverse("admin:store-catalog-bot")
        self.assertEqual(self.client.post(url, {"resume": "9" * 25}).status_code, 302)
        for _ in range(2):
            self.client.post(url, {"mode": "live_stock", "preview": "on"})
        self.assertEqual(CatalogBotJob.objects.count(), 1)

    @override_settings(RATELIMIT_RULES={"book_suggestions": {"GET": (1, 60)}})
    def test_head_counts_towards_suggestion_quota(self):
        url = reverse("book_suggestions")
        self.assertEqual(self.client.head(url).status_code, 200)
        self.assertEqual(self.client.get(url).status_code, 429)
