from django.db import connection
from django.db.models import Case, F, When, Window
from django.db.models.functions import RowNumber
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .models import Book, Category, Publisher, StoreSetting


class CatalogPaginationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.parent = Category.objects.create(name="Parent", slug="perf-parent")
        cls.child = Category.objects.create(
            name="Child", slug="perf-child", parent=cls.parent,
        )
        cls.available = Book.objects.create(
            title="Available", slug="perf-available", price=100, stock=1,
        )
        cls.available.categories.add(cls.parent, cls.child)
        cls.unavailable = Book.objects.create(
            title="Unavailable", slug="perf-unavailable", price=50, stock=0,
        )

    def test_unfiltered_count_does_not_deduplicate_the_catalog(self):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("book_list"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page_obj"].paginator.count, 2)
        self.assertEqual(
            [book.pk for book in response.context["books"]],
            [self.available.pk, self.unavailable.pk],
        )
        counts = [
            entry["sql"] for entry in queries
            if "COUNT(" in entry["sql"].upper() and '"store_book"' in entry["sql"]
        ]
        self.assertEqual(len(counts), 1)
        self.assertNotIn("DISTINCT", counts[0].upper())

    def test_parent_category_still_counts_and_renders_each_book_once(self):
        response = self.client.get(reverse("book_list"), {"category": self.parent.slug})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page_obj"].paginator.count, 1)
        self.assertEqual(
            [book.pk for book in response.context["books"]], [self.available.pk],
        )

    def test_default_catalog_ranks_ids_then_loads_current_books_in_page_order(self):
        publishers = [
            Publisher.objects.create(name=f"Publisher {index}", slug=f"ranked-{index}")
            for index in range(2)
        ]
        for index in range(32):
            Book.objects.create(
                title=f"Ranked book {index}", slug=f"ranked-book-{index}", price=100,
                publisher=publishers[index % 2], stock=int(index % 3 != 0), is_signed=index == 31,
            )
        availability = Case(When(stock__gt=0, then=0), default=1)
        original_order = Book.objects.public().alias(
            publisher_slot=Window(RowNumber(), partition_by=F("publisher_id"),
                                  order_by=[availability.asc(), F("created_at").desc(), F("pk").desc()]),
        ).order_by(availability, "publisher_slot", "-created_at", "-pk")
        expected = [book.pk for book in original_order]

        url = reverse("book_list")
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url, {"page": "2"})
            page = response.context["page_obj"]
            self.assertEqual(page.paginator.count, len(expected))
            self.assertEqual([book.pk for book in page.object_list], expected[24:])
        ranking_sql, = [query["sql"] for query in queries if "ROW_NUMBER()" in query["sql"].upper()]
        self.assertNotIn('"store_publisher"', ranking_sql)
        self.assertNotIn('"store_book"."title"', ranking_sql)

        Book.objects.filter(pk=self.available.pk).update(price=120)
        with CaptureQueriesContext(connection) as invalid_queries:
            self.assertEqual(self.client.get(url, {"page": "invalid"}).status_code, 404)
        self.assertFalse(any('"store_book"' in query["sql"] for query in invalid_queries))
        first_page = self.client.get(url)
        self.assertEqual(first_page.context["page_obj"].number, 1)
        self.assertEqual([book.pk for book in first_page.context["books"]], expected[:24])
        self.assertEqual(next(book.price for book in first_page.context["books"] if book == self.available), 120)

    def test_home_omits_automatic_shelves_and_their_queries(self):
        publisher = Publisher.objects.create(
            name="Homepage publisher", slug="perf-publisher", show_on_homepage=True,
        )
        self.available.publisher = publisher
        self.available.save(update_fields=["publisher"])
        StoreSetting.load().homepage_bestsellers.add(self.available)
        with CaptureQueriesContext(connection) as cold_queries:
            response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        for key in ("bestsellers", "discounted_books", "newest"):
            self.assertNotIn(key, response.context)
        self.assertNotContains(response, "home-discount-shelf")
        self.assertNotContains(response, "home-offer-title")
        self.assertContains(response, "Homepage publisher")
        # A cold request may rank candidates for the single rotating hero, but
        # repeated homepage requests must not recreate the old sales shelves.
        self.assertLessEqual(sum('"store_orderitem"' in entry["sql"] for entry in cold_queries), 1)
        with CaptureQueriesContext(connection) as warm_queries:
            self.client.get(reverse("home"))
        sql = " ".join(entry["sql"] for entry in warm_queries)
        self.assertNotIn('"store_orderitem"', sql)
        self.assertNotIn('"store_storesetting_homepage_bestsellers"', sql)

    def test_detail_skips_unrelated_category_cards_and_queries(self):
        newest = Book.objects.create(title="Newest", slug="perf-newest", price=100, stock=1)
        newest.categories.add(self.parent, self.child)
        other = Book.objects.create(title="Other", slug="perf-other", price=100, stock=1)
        other.categories.add(self.child)
        self.unavailable.categories.add(self.child)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(self.available.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, newest.get_absolute_url())
        self.assertNotContains(response, other.get_absolute_url())
        self.assertNotContains(response, self.unavailable.get_absolute_url())
        self.assertFalse(any(
            "EXISTS" in query["sql"].upper() and "store_book_categories" in query["sql"]
            for query in queries
        ))
