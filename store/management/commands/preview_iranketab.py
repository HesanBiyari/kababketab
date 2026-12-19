import json
import re
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone

from store.iran_live import FIELDS, Fetcher, Mode, changes
from store.models import Book, OrderItem


class Command(BaseCommand):
    help = "بررسی زنده ایران‌کتاب و گزارش JSON بدون ثبت کار در صف یا تغییر کتاب و جلد"

    def add_arguments(self, parser):
        parser.add_argument("codes", nargs="*")

    def handle(self, *args, **options):
        codes = list(dict.fromkeys(options["codes"]))
        if len(codes) > 30 or any(not re.fullmatch(r"[0-9]{1,40}", code) for code in codes):
            raise CommandError("حداکثر ۳۰ کد عددی وارد کنید.")
        recent = OrderItem.objects.filter(
            book_id=OuterRef("pk"), order__created_at__gte=timezone.now() - timedelta(days=30)
        )
        catalog = Book.objects.filter(code__regex=r"^[0-9]{1,40}$")
        counts = catalog.annotate(recently_ordered=Exists(recent)).aggregate(
            numeric=Count("pk"), in_stock=Count("pk", filter=Q(stock__gt=0)),
            ordered_last_30_days=Count("pk", filter=Q(recently_ordered=True)),
        )
        counts["viewed_last_30_days"] = None
        report = {"counts": counts, "books": [], "stop": None}
        client = Fetcher(2)
        try:
            for code in codes:
                editions = list(catalog.filter(code=code).only(*FIELDS)[:2])
                if len(editions) != 1:
                    report["books"].append({"code": code, "reason": "کد یافت نشد یا تکراری است"})
                    continue
                book = editions[0]
                row, _, error = client.read(book, Mode.LIVE_BOTH)
                values, notes = changes(book, row, None, Mode.LIVE_BOTH) if row else ({}, [])
                cover = "جلد ثبت شده"
                if not book.cover_url:
                    cover = "جلد بررسی نشد"
                    if row and row.image_url:
                        _, image, failure = client.read(book, Mode.REPAIR)
                        cover = "بازبسته‌بندی JPEG موفق" if image else failure
                    elif row:
                        cover = "صفحه نشانی جلد ندارد"
                report["books"].append({
                    "code": code, "title": book.title,
                    "old_price": book.price, "new_price": values.get("price", book.price),
                    "old_stock": book.stock, "new_stock": values.get("stock", book.stock),
                    "source_stock": row.stock_status if row else None,
                    "reason": error or "، ".join([row.stock_status, *notes]).strip("، "),
                    "cover": cover,
                })
                if client.blocked.is_set():
                    report["stop"] = error or cover
                    break
        finally:
            client.close()
        self.stdout.write(json.dumps(report, ensure_ascii=False, indent=2))
