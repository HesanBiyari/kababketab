from decimal import Decimal
from io import StringIO
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from scripts.catalog_bot.publisher_catalog import PublisherNames
from scripts.catalog_bot.scraper import BookRow, parse_book_page

from .book_csv_import import _named_object
from .catalog_bot import configured_publishers
from .models import Publisher, PublisherNameReport
from .publisher_reports import record_publisher_names


class PublisherCatalogTests(TestCase):
    def test_discounts_for_current_and_new_publishers(self):
        publishers = configured_publishers()
        self.assertEqual(len([item for item in publishers if item["number"] == "3072"]), 1)
        existing = Publisher.objects.create(name="نشر علم", slug="elm")
        manual = Publisher.objects.create(name="ناشر خارج از فهرست", slug="manual", discount_percent=10)
        call_command("sync_catalog_publisher_discounts", stdout=StringIO())
        existing.refresh_from_db()
        manual.refresh_from_db()
        self.assertEqual(existing.discount_percent, Decimal("19.5"))
        self.assertEqual(manual.discount_percent, 10)
        self.assertEqual(_named_object(Publisher, "افراز").discount_percent, Decimal("24.5"))

    def test_edition_publisher_identity_from_source_link(self):
        fixture = Path(__file__).with_name("test_fixtures") / "iranketab_book_2807.html"
        rows = parse_book_page(fixture.read_text(encoding="utf-8"))
        self.assertTrue(any(("32", "جامی") in row.publisher_links for row in rows))

    def test_stationery_manufacturer_is_read_from_the_edition(self):
        fixture = Path(__file__).with_name("test_fixtures") / "iranketab_book_2807.html"
        html = fixture.read_text(encoding="utf-8").replace("انتشارات:", "تولید کننده:")
        rows = parse_book_page(html)
        self.assertTrue(any(row.publisher == "جامی" and row.publisher_links == (("32", "جامی"),) for row in rows))

    def test_rename_reports_use_verified_id_and_are_deduplicated(self):
        rows = [BookRow(code="1", publisher_links=(("9", "انتشارات نشر علم"),)),
                BookRow(code="2", publisher_links=(("9", "نام کاملاً جدید"), ("99999999", "علم")))]
        record_publisher_names(rows)
        record_publisher_names(rows)
        self.assertCountEqual(
            PublisherNameReport.objects.values_list("source_number", "configured_name", "observed_name"),
            [("9", "علم", "انتشارات نشر علم"), ("9", "علم", "نام کاملاً جدید")],
        )
        user = get_user_model().objects.create_superuser("publisher-reports", password="admin-for-tests")
        self.client.force_login(user)
        response = self.client.get(reverse("admin:store-catalog-bot"))
        self.assertContains(response, "گزارش تغییر نام ناشران")
        self.assertContains(response, "نام کاملاً جدید")

    def test_conflicting_configured_names_do_not_identify_a_rename(self):
        names = PublisherNames([{"number": 9, "slug": "9-علم", "name": "علم"},
                                {"number": 9, "slug": "9-اقبال", "name": "اقبال"}])
        self.assertIsNone(names.difference("9", "نام جدید"))

    def test_names_for_the_same_publisher_link_are_aliases(self):
        names = PublisherNames(configured_publishers())
        self.assertIsNone(names.difference("32", "جامی مصدق"))
        self.assertIsNone(names.difference("32", "جامی"))
        self.assertEqual(names.difference("32", "نام جدید"), ("جامی", "نام جدید"))
