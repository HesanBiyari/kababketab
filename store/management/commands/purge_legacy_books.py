"""Explicit, preview-first cleanup of retired imports or an approved catalog scope."""
import hashlib
import json

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from store.catalog_bot import approved_publisher_keys, publisher_key
from store.models import Book, BookShelfItem, OrderItem, Publisher, Review


class Command(BaseCommand):
    help = "پیش‌نمایش حذف کتاب‌های CH- و QQ- بدون تغییر سفارش‌ها"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--outside-list", action="store_true",
                            help="فقط ناشرهای خارج از فهرست و کتاب‌های بدون ناشر، با حفظ GB-")
        parser.add_argument("--expected-digest")
        parser.add_argument("--keep-ordered", action="store_true", help="حفظ کتاب‌های متصل به سفارش")
        parser.add_argument("--expected-count", type=int)
        parser.add_argument("--restore-verified", action="store_true",
                            help="تأیید اپراتور پس از بازیابی موفق بکاپ در دیتابیس موقت")

    @transaction.atomic
    def handle(self, *args, **opts):
        books = Book.objects.order_by("pk")
        if opts["outside_list"]:
            names = approved_publisher_keys()
            if not {publisher_key("نشر چشمه"), publisher_key("ققنوس")} <= names:
                raise CommandError("فهرست ناشران ناقص است.")
            publishers = Publisher.objects.order_by("pk")
            if opts["apply"]:
                publishers = publishers.select_for_update()
            keep = [pk for pk, name in publishers.values_list("pk", "name") if publisher_key(name) in names]
            books = books.exclude(publisher_id__in=keep).exclude(code__startswith="GB-")
        else:
            books = books.filter(code__regex=r"^(CH|QQ)-")
        if opts["keep_ordered"]:
            linked = OrderItem.objects.filter(book_id__isnull=False).values("book_id")
            books = books.exclude(pk__in=linked)
        if opts["apply"]:
            if not opts["restore_verified"] or opts["expected_count"] is None:
                raise CommandError("بازیابی بکاپ و تعداد مورد انتظار باید تأیید شوند.")
            books = books.select_for_update()
        rows = list(books.values_list("pk", "code", "publisher_id"))
        digest = hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()
        if opts["outside_list"] and opts["apply"] and opts["expected_digest"] != digest:
            raise CommandError("فهرست کتاب‌ها از زمان پیش‌نمایش تغییر کرده است.")
        books = Book.objects.filter(pk__in=[pk for pk, _, _ in rows])
        report = {"books": books.count(), "CH": books.filter(code__startswith="CH-").count(),
                  "QQ": books.filter(code__startswith="QQ-").count()}
        report.update(digest=digest, no_publisher=books.filter(publisher__isnull=True).count())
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
