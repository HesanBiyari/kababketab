from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .iran_engine import PendingBookChange, bulk_apply_book_changes
from .models import Author, Book, Publisher, StoreSetting


class PerformanceRegressionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.publisher = Publisher.objects.create(name="نشر عملکرد", slug="perf-pub")
        cls.author = Author.objects.create(name="نویسنده آزمون", slug="perf-author")
        cls.setting = StoreSetting.load()
        cls.setting.work_grouping_enabled = True
        cls.setting.save(update_fields=["work_grouping_enabled"])
        cls.books = Book.objects.bulk_create([
            Book(
                code=str(1000 + i),
                title=f"کتاب شماره {i}",
                slug=f"perf-book-{i}",
                source_work_code="9001",
                publisher=cls.publisher,
                author=cls.author,
                price=100000 + i * 1000,
                stock=1 if i % 2 == 0 else 0,
                description="توضیحات آزمایشی " * 10,
            )
            for i in range(25)
        ])

    def test_book_detail_with_24_editions_has_bounded_queries_no_n_plus_1(self):
        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.get(self.books[0].get_absolute_url())
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context["editions"]), 24)
        self.assertNotIn(self.books[0], resp.context["editions"])
        # Constant small query count, never proportional to 24 editions!
        self.assertLessEqual(len(ctx.captured_queries), 18)
        # Ensure editions query does NOT select full descriptions.
        edition_sql = [
            q["sql"] for q in ctx.captured_queries
            if "WHERE" in q["sql"] and '"store_book"."source_work_code" =' in q["sql"].split("WHERE", 1)[1]
        ]
        self.assertTrue(edition_sql)
        self.assertTrue(all('"store_book"."description"' not in sql for sql in edition_sql))

    def test_book_list_has_zero_n_plus_1_storesetting_queries(self):
        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.get(reverse("book_list"))
        self.assertEqual(resp.status_code, 200)
        setting_queries = [q["sql"] for q in ctx.captured_queries if '"store_storesetting"' in q["sql"]]
        self.assertLessEqual(len(setting_queries), 1)

    def test_bulk_update_uses_single_query_for_uniform_field_changes(self):
        pending = [PendingBookChange(book=b, fields={"price": b.price + 5000}) for b in self.books]
        with CaptureQueriesContext(connection) as ctx:
            updated = bulk_apply_book_changes(Book, pending, chunk_size=200)
        self.assertEqual(updated, len(pending))
        update_queries = [q["sql"] for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("UPDATE")]
        self.assertEqual(len(update_queries), 1)
