from io import StringIO
from unittest.mock import patch

from django.core.management import call_command, CommandError
from django.test import TestCase

from .iran_rebuild import run_rebuild
from .models import Book, CatalogBotJob as Job


class RetiredBooksTests(TestCase):
    def setUp(self):
        for i, code in enumerate(("CH-1", "QQ-a", "GB-1", "123", "XCH-1", "qq-1")):
            Book.objects.create(code=code, title=code, slug=f"b{i}", stock=4, price=100)

    def purge(self, *args):
        out = StringIO()
        call_command("purge_legacy_books", *args, stdout=out)
        return out.getvalue()

    def test_preview_and_apply_exact_prefixes(self):
        self.assertIn('"books": 2', self.purge())
        self.assertEqual(Book.objects.count(), 6)
        self.purge("--apply", "--restore-verified", "--expected-count=2")
        self.assertCountEqual(Book.objects.values_list("code", flat=True), ["123", "GB-1", "XCH-1", "qq-1"])

    def test_refuse_unverified_or_drifted(self):
        for args in [[], ["--restore-verified", "--expected-count=1"]]:
            with self.assertRaises(CommandError):
                self.purge("--apply", *args)
        self.assertEqual(Book.objects.count(), 6)

    def test_order_links_abort(self):
        with patch("store.management.commands.purge_legacy_books.OrderItem.objects.filter") as query:
            query.return_value.count.return_value = 1
            with self.assertRaises(CommandError):
                self.purge("--apply", "--restore-verified", "--expected-count=2")
        self.assertEqual(Book.objects.count(), 6)

    def test_resuming_cleanup_cannot_mutate_legacy_books(self):
        job = Job.objects.create(mode=Job.Mode.REBUILD, status="running", preview=False,
                                summary={"phase": "cleanup", "verified": 1})
        self.assertTrue(run_rebuild(job, 1, 1, backup_verified=True)[1])
        self.assertEqual(Book.objects.filter(stock=4).count(), 6)
