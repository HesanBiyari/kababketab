from collections import Counter

from django.core.management.base import BaseCommand

from store.isbn import checked_isbn
from store.models import Book


class Command(BaseCommand):
    help = "Read-only catalog counts. Shared ISBNs may identify distinct editions."

    def handle(self, *args, **options):
        counts = Counter(dict.fromkeys(("total", "missing_isbn", "invalid_isbn", "blank_title"), 0))
        numbers, codes = Counter(), Counter()
        rows = Book.objects.order_by().values_list("title", "isbn", "code")
        for title, isbn, code in rows.iterator(chunk_size=1000):
            counts["total"] += 1
            if not title.strip():
                counts["blank_title"] += 1
            if code.strip():
                codes[code.strip()] += 1
            if not isbn.strip():
                counts["missing_isbn"] += 1
            elif number := checked_isbn(isbn):
                numbers[number] += 1
            else:
                counts["invalid_isbn"] += 1
        counts["shared_isbn_groups"] = sum(n > 1 for n in numbers.values())
        counts["shared_code_groups"] = sum(n > 1 for n in codes.values())
        for key, value in counts.items():
            self.stdout.write(f"{key}={value}")
