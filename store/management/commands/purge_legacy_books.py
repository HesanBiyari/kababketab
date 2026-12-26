"""Explicit, fail-closed removal of the two retired catalog prefixes."""
import json

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from store.models import Book, BookShelfItem, OrderItem, Review


class Command(BaseCommand):
    help = "پیش‌نمایش حذف کتاب‌های CH- و QQ- بدون تغییر سفارش‌ها"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--expected-count", type=int)
        parser.add_argument("--restore-verified", action="store_true",
                            help="تأیید اپراتور پس از بازیابی موفق بکاپ در دیتابیس موقت")

    @transaction.atomic
    def handle(self, *args, **opts):
        books = Book.objects.filter(code__regex=r"^(CH|QQ)-").order_by("pk")
        if opts["apply"]:
            if not opts["restore_verified"] or opts["expected_count"] is None:
                raise CommandError("بازیابی بکاپ و تعداد مورد انتظار باید تأیید شوند.")
            ids = list(books.select_for_update().values_list("pk", flat=True))
            books = books.filter(pk__in=ids)
        report = {"books": books.count(), "CH": books.filter(code__startswith="CH-").count(),
                  "QQ": books.filter(code__startswith="QQ-").count()}
        for name, model in (("reviews", Review), ("shelf_items", BookShelfItem), ("order_items", OrderItem)):
            report[name] = model.objects.filter(book__in=books).count()
        self.stdout.write(json.dumps(report, sort_keys=True))
        if not opts["apply"]:
            return
        if report["books"] != opts["expected_count"] or report["order_items"]:
            raise CommandError("تعداد تغییر کرده یا کتاب به سفارش متصل است. عملیات لغو شد.")
        _, deleted = books.delete()
        if deleted.get(Book._meta.label, 0) != report["books"]:
            raise CommandError("تعداد حذف‌شده با پیش‌نمایش مطابقت ندارد.")
        self.stdout.write(json.dumps(deleted, sort_keys=True))
