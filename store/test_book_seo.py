from html import unescape
import re
from xml.etree import ElementTree

from django.test import TestCase

from .models import Author, Book, Publisher, StoreSetting
from .sitemaps import BookSitemap
from .test_storefront_polish import schema


class BookSEOTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.publisher = Publisher.objects.create(name="نشر نمونه", slug="sample")
        cls.author = Author.objects.create(name="نویسنده نمونه", slug="sample")
        cls.book = Book.objects.create(
            title="کتاب باغ شیشه‌ای", slug="glass-garden", code="1234",
            publisher=cls.publisher, author=cls.author, price=10000, sale_price=9000,
            stock=1, cover_url="/cover.jpg", isbn="9780306406157", edition_number=2,
            description="<p>روایتی از زندگی در باغ شیشه‌ای.</p>",
        )
        cls.pending = Book.objects.bulk_create([
            Book(title="نسخهٔ دیگر", slug="pending", price=5000),
        ])[0]
        cls.hidden = Book.objects.create(title="نسخهٔ امضاشده", slug="signed", price=5000, is_signed=True)

    def test_metadata_and_schema_describe_same_edition(self):
        path = self.book.get_absolute_url()
        response = self.client.get(path, {"utm_source": "test"}, secure=True)
        canonical = "https://testserver" + path
        self.assertContains(response, "<title>خرید کتاب باغ شیشه‌ای | نویسنده نمونه | نشر نمونه</title>")
        self.assertContains(response, 'rel="canonical" href="' + canonical + '"', count=1)
        self.assertContains(response, 'property="og:url" content="' + canonical + '"')
        description = unescape(re.search(
            r'<meta name="description" content="([^"]*)"', response.content.decode(),
        )[1])
        self.assertIn("روایتی از زندگی در باغ شیشه‌ای", description)
        self.assertNotIn("<p>", description)
        self.assertLessEqual(len(description), 165)

        book, crumbs = schema(response)
        self.assertEqual(book["@type"], ["Product", "Book"])
        self.assertEqual(book["name"], self.book.title)
        self.assertEqual(book["url"], canonical)
        self.assertEqual(book["description"], description)
        self.assertEqual(book["isbn"], "9780306406157")
        self.assertEqual(book["gtin13"], "9780306406157")
        self.assertEqual(book["bookEdition"], "2")
        self.assertEqual(book["author"]["name"], self.author.name)
        self.assertEqual(book["publisher"]["name"], self.publisher.name)
        self.assertEqual(book["offers"]["url"], canonical)
        self.assertEqual(book["offers"]["price"], "90000")
        self.assertEqual(crumbs["itemListElement"][-1]["item"], canonical)

    def test_fallback_url_missing_fields_and_new_sitemap_entry(self):
        path = self.pending.get_absolute_url()
        response = self.client.get(path)
        self.assertContains(response, "<title>خرید کتاب نسخهٔ دیگر | کباب و کتاب</title>")
        self.assertContains(response, 'rel="canonical" href="http://testserver' + path + '"')
        product, _ = schema(response)
        self.assertNotIn("offers", product)
        self.assertNotIn("isbn", product)
        self.assertNotIn("publisher", product)
        self.assertEqual(product["additionalProperty"]["value"], "https://schema.org/OutOfStock")

        future = Book.objects.create(title="کتاب آینده", slug="future", price=5000)
        with self.assertNumQueries(2):
            rows = BookSitemap().get_urls(site=type("Site", (), {"domain": "testserver"})())
        self.assertTrue(any(row["location"].endswith(future.get_absolute_url()) for row in rows))
        root = ElementTree.fromstring(self.client.get("/sitemap-books.xml", secure=True).content)
        self.assertEqual({node.text for node in root.findall("{*}url/{*}loc")}, {
            "https://testserver" + book.get_absolute_url() for book in (self.book, self.pending, future)
        })

    def test_catalog_mode_schema_hides_price_for_public(self):
        StoreSetting.objects.create(catalog_mode=True)
        product, _ = schema(self.client.get(self.book.get_absolute_url()))
        self.assertNotIn("offers", product)
        self.assertEqual(product["additionalProperty"]["value"], "https://schema.org/InStock")
