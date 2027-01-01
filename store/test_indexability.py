from django.test import TestCase, override_settings

from .models import Book, Category, Publisher, StorePage


@override_settings(DEBUG=False, BOOK_WORK_GROUPING_ENABLED=True)
class IndexabilityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.publisher = Publisher.objects.create(name="ناشر نمونه", slug="example")
        Publisher.objects.create(name="ناشر خالی", slug="empty")
        cls.topic = Category.objects.create(name="رمان", slug="fiction")
        cls.page = StorePage.objects.create(title="ویژه", slug="featured")
        for index in range(26):
            book = Book.objects.create(
                title=f"کتاب نمونه {index}", slug=f"sample-{index}", price=100,
                publisher=cls.publisher, stock=0 if index == 0 else 1, source_work_code="123",
            )
            book.categories.add(cls.topic)
            cls.page.books.add(book)
            if index == 0:
                cls.book = book
        Book.objects.create(title="امضاشده", slug="signed", price=100, is_signed=True)

    def assert_indexable(self, path, canonical):
        response = self.client.get(path)
        self.assertContains(response, f'rel="canonical" href="http://testserver{canonical}"')
        self.assertNotContains(response, 'name="robots"')

    def test_catalog_topics_pagination_and_tracking(self):
        self.assert_indexable("/books/?utm_source=campaign", "/books/")
        self.assert_indexable("/books/?category=fiction", "/books/?category=fiction")
        self.assert_indexable("/books/?category=topic-fiction", "/books/?category=topic-fiction")
        self.assert_indexable("/books/?page=2", "/books/?page=2")
        self.assert_indexable("/publishers/example/?page=2", "/publishers/example/?page=2")
        self.assert_indexable("/page/featured/?page=2", "/page/featured/?page=2")
        self.assert_indexable(self.book.get_absolute_url(), self.book.get_absolute_url())
        response = self.client.get("/books/?page=2&utm_source=campaign&unused=1")
        self.assertNotContains(response, "utm_source=campaign")
        self.assertNotContains(response, "unused=1")

    def test_search_and_facets_are_noindex_and_links_limit_discovery(self):
        for path in (
            "/books/?q=unmatched", "/books/?category=fiction&sort=cheap", "/books/?stock=1",
            "/publishers/?q=نمونه", "/publishers/example/?sort=cheap",
            "/publishers/empty/", self.book.get_absolute_url() + "?editions=2",
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertContains(response, 'name="robots" content="noindex,follow"')
                self.assertNotContains(response, 'rel="canonical"')
        self.assertContains(self.client.get("/books/"), 'sort=cheap" rel="nofollow"')
        self.assertContains(self.client.get("/books/?stock=1"), 'rel="next nofollow"')

    def test_invalid_or_empty_faceted_urls_return_real_404(self):
        for path in (
            "/books/?page=wrong", "/books/?page=0", "/books/?page=",
            "/books/?page=1&page=2", "/books/?page=99999", "/books/?category=missing",
            "/books/?min_price=101", "/publishers/?page=9", "/publishers/example/?page=3",
            "/page/featured/?page=-1", "/?publishers_page=2", "/books/absent/",
            "/product/signed/", "/unknown/", self.book.get_absolute_url() + "?editions=3",
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertContains(response, 'name="robots" content="noindex,follow"', status_code=404)
                self.assertNotContains(response, 'rel="canonical"', status_code=404)

    def test_exact_legacy_redirects_and_unknown_targets(self):
        for old, new in (
            ("/shop/?category=fiction", "/books/?category=fiction"),
            ("/product/sample-0/?utm_source=wp", self.book.get_absolute_url() + "?utm_source=wp"),
            ("/conditions-for-submitting-a-book/", "/shipping/"),
            ("/شماره-حسابها/", "/bank-accounts/"),
        ):
            with self.subTest(old=old):
                self.assertRedirects(self.client.get(old), new, status_code=301)
        self.assertEqual(self.client.get("/product/nonexistent/").status_code, 404)

    def test_sitemap_and_robots_keep_public_urls_discoverable(self):
        response = self.client.get("/sitemap-catalog.xml")
        self.assertContains(response, "category=topic-fiction")
        self.assertNotContains(response, "category=topic-psychology")
        publishers = self.client.get("/sitemap-publishers.xml")
        self.assertContains(publishers, "/publishers/example/")
        self.assertNotContains(publishers, "/publishers/empty/")
        robots = self.client.get("/robots.txt")
        self.assertContains(robots, "Disallow: /payment/")
        self.assertNotContains(robots, "Disallow: /books/")
