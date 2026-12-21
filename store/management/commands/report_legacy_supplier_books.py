import csv
import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Q

from store.models import Book


class Command(BaseCommand):
    help = "گزارش فقط‌خواندنی کتاب‌های با کد QQ- و CH-: شمارش، شابک ایران‌کتاب، موجودی و جلد خارجی"

    def add_arguments(self, parser):
        parser.add_argument("--output", type=Path, default=None, help="مسیر خروجی JSON گزارش")
        parser.add_argument("--csv", type=Path, default=None, help="مسیر خروجی CSV جزئیات")

    def handle(self, *args, **opts):
        media_url = settings.MEDIA_URL or ""
        books = (
            Book.objects.filter(Q(code__startswith="QQ-") | Q(code__startswith="CH-"))
            .order_by("code", "pk")
            .only("code", "title", "isbn", "stock", "cover_url")
        )
        rows = []
        summary = {}
        reference = Book.objects.filter(code__regex=r"^[0-9]{1,40}$").exclude(isbn="").order_by()
        for book in books.annotate(on_source=Q(isbn__in=reference.values("isbn"))).iterator(chunk_size=500):
            isbn_on_iranketab = book.on_source
            cover = book.cover_url or ""
            external_cover = cover.startswith(("http://", "https://")) and not (
                media_url and cover.startswith(media_url)
            )
            rows.append({
                "code": book.code,
                "title": book.title,
                "isbn": book.isbn,
                "stock": book.stock,
                "cover_url": cover,
                "isbn_on_iranketab": isbn_on_iranketab,
                "external_cover": external_cover,
            })
        for prefix in ("QQ-", "CH-"):
            subset = [row for row in rows if row["code"].startswith(prefix)]
            summary[prefix] = {
                "total": len(subset),
                "isbn_on_iranketab": sum(1 for r in subset if r["isbn_on_iranketab"]),
                "stock_positive": sum(1 for r in subset if r["stock"] > 0),
                "external_cover": sum(1 for r in subset if r["external_cover"]),
            }
        summary["total"] = {
            "total": len(rows),
            "isbn_on_iranketab": sum(1 for r in rows if r["isbn_on_iranketab"]),
            "stock_positive": sum(1 for r in rows if r["stock"] > 0),
            "external_cover": sum(1 for r in rows if r["external_cover"]),
        }
        payload = {"summary": summary, "books": rows}
        if opts["output"]:
            opts["output"].parent.mkdir(parents=True, exist_ok=True)
            opts["output"].write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        if opts["csv"]:
            opts["csv"].parent.mkdir(parents=True, exist_ok=True)
            with opts["csv"].open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(rows[0]) if rows else [
                    "code", "title", "isbn", "stock", "cover_url",
                    "isbn_on_iranketab", "external_cover",
                ])
                writer.writeheader()
                # This report is opened in spreadsheet programs. Keep raw values in JSON.
                for row in rows:
                    writer.writerow({
                        key: "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
                        for key, value in row.items()
                    })
        for prefix in ("QQ-", "CH-", "total"):
            s = summary[prefix]
            self.stdout.write(
                f"{prefix}: total={s['total']} isbn_on_iranketab={s['isbn_on_iranketab']} "
                f"stock_positive={s['stock_positive']} external_cover={s['external_cover']}"
            )
        self.stdout.write("گزارش فقط‌خواندنی است؛ هیچ کتاب یا موجودی تغییر نکرد.")
