from html import unescape
import json
import re
from xml.etree import ElementTree

from django.test import TestCase
from django.urls import reverse
from django.utils.html import strip_tags

from .models import Book, Publisher, StoreNavLink, StoreSetting
from .return_policy import RETURN_WINDOW_DAYS
from .templatetags.fa import fa_num
from .templatetags.seo import PUBLIC_PAGES


def schema(response):
    return [json.loads(data) for data in re.findall(
        r'<script type="application/ld\+json">(.*?)</script>', response.content.decode(), re.S,
    )]


class StorefrontPolishTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        StoreSetting.objects.create(catalog_mode=True)
        cls.publisher = Publisher.objects.create(name="ناشر تست", slug="test-publisher", show_on_homepage=True)
        cls.available = Book.objects.create(
            title="کتاب تست", slug="available", publisher=cls.publisher,
            code="1234", pages=50, publication_year=1399, isbn="9780306406157",
            cover_url="/cover.jpg", stock=1, price=15000,
        )
        cls.unavailable = Book.objects.create(title="نسخه دیگر", slug="unavailable", publisher=cls.publisher, price=20)
        StoreNavLink.objects.create(label="پیوند تماس", url="/contactus/")

    def test_stock_detail_and_cards_are_consistent(self):
        detail = self.client.get(self.available.get_absolute_url())
        self.assertContains(detail, "کد کتاب", count=1)
        self.assertContains(detail, "شابک</dt>", count=1)
        self.assertContains(detail, "۵۰</dd>")
        self.assertContains(detail, "۱۳۹۹</dd>")
        self.assertNotContains(detail, "<summary>توضیحات کتاب</summary>")
        self.assertContains(detail, 'class="book-stock is-available">موجود')
        self.assertContains(detail, 'width="160" height="240"')
        self.assertContains(self.client.get(self.unavailable.get_absolute_url()), "برای استعلام موجودی")
        for route in ("/", "/books/", "/publishers/test-publisher/"):
            with self.subTest(route=route):
                page = self.client.get(route)
                self.assertContains(page, 'class="book-stock">ناموجود')
                self.assertContains(page, "اطلاعات بیشتر<span")
        available = self.client.get("/books/?stock=1")
        self.assertContains(available, 'class="book-stock is-available">موجود')
        self.assertNotContains(available, 'class="book-stock">ناموجود')
        product, crumb = schema(detail)
        self.assertNotIn("offers", product)
        self.assertEqual(product["additionalProperty"]["value"], "https://schema.org/InStock")
        self.assertEqual(crumb["@type"], "BreadcrumbList")

    def test_return_window_is_consistent_across_visible_pages(self):
        days = fa_num(RETURN_WINDOW_DAYS)
        for route in ("/returns/", "/returns/request/", "/faq/", "/pledge/", "/terms-and-conditions/"):
            with self.subTest(route=route):
                response = self.client.get(route)
                self.assertContains(response, f"{days} روز")
                self.assertNotContains(response, "سیاست نهایی باید توسط فروشگاه تأیید")
        self.assertNotContains(self.client.get(self.available.get_absolute_url()), "<b>گارانتی</b>")

    def test_static_metadata_and_canonical_contact(self):
        self.assertRedirects(self.client.get("/contactus/?source=menu"), "/contact/?source=menu", status_code=301)
        descriptions = set()
        for name in (*PUBLIC_PAGES, "publisher_list", "order_lookup"):
            response = self.client.get(reverse(name))
            html = response.content.decode()
            description = re.search(r'<meta name="description" content="([^"]+)"', html)[1]
            self.assertGreaterEqual(len(description), 120, name)
            self.assertLessEqual(len(description), 160, name)
            descriptions.add(description)
            self.assertNotContains(response, 'href="/contactus/')
            for property_name in ("og:title", "og:description", "og:url", "og:type", "og:image"):
                self.assertContains(response, f'property="{property_name}"', count=1)
            for meta_name in ("twitter:card", "twitter:title", "twitter:description", "twitter:image"):
                self.assertContains(response, f'name="{meta_name}"', count=1)
        self.assertEqual(len(descriptions), len(PUBLIC_PAGES) + 2)

    def test_sitemap_routes_and_structured_data(self):
        for route in ("pages", "catalog"):
            root = ElementTree.fromstring(self.client.get(f"/sitemap-{route}.xml").content)
            for location in root.findall(".//{*}loc"):
                self.assertEqual(self.client.get(location.text).status_code, 200, location.text)
                self.assertNotIn("/contactus/", location.text)
                self.assertNotIn("/returns/request/", location.text)
        self.assertEqual([entry["@type"] for entry in schema(self.client.get("/"))], ["WebSite", "Organization"])
        self.assertEqual(schema(self.client.get("/contact/"))[0]["@type"], "BookStore")
        faq = self.client.get("/faq/")
        questions = schema(faq)[0]["mainEntity"]
        body = faq.content.decode().split('<div class="faq-list">', 1)[1].split("</div>", 1)[0]
        entries = re.findall(r"<summary>(.*?)</summary><p>(.*?)</p>", body)
        self.assertEqual(
            [(question["name"], question["acceptedAnswer"]["text"]) for question in questions],
            [(unescape(title), unescape(strip_tags(answer))) for title, answer in entries],
        )
        self.assertEqual(schema(self.client.get("/publishers/test-publisher/"))[0]["@type"], "BreadcrumbList")

    def test_assets_security_headers_tracking_and_form_directions(self):
        response = self.client.get("/")
        for header in ("Content-Security-Policy", "Content-Security-Policy-Report-Only", "Permissions-Policy"):
            self.assertIn(header, response.headers)
        for url in ("/favicon.ico", "/apple-touch-icon.png", "/manifest.json"):
            self.assertEqual(self.client.get(url).status_code, 200)
        manifest = self.client.get("/manifest.json").json()
        self.assertEqual(manifest["dir"], "rtl")
        self.assertContains(self.client.get("/tracking/"), 'href="/orders/track/"')
        self.assertContains(self.client.post("/orders/track/", {}), "کد سفارش و شماره موبایل را وارد کنید.")
        self.assertContains(self.client.get("/returns/request/"), 'inputmode="numeric"')
