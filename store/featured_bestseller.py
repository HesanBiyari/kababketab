from datetime import datetime, time, timedelta

from django.core.cache import cache
from django.db.models import Sum
from django.utils import timezone

from .models import Book, OrderItem


SALES_STATUSES = ("paid", "preparing", "ready", "shipped", "delivered")
SHELF_DISPLAY_LIMIT = 12
SHELF_POOL_LIMIT = 60
BOOKS_PER_GROUP = 5
MAX_BESTSELLERS = 20


def daily_window(candidates, size, day):
    if not candidates:
        return []
    step = min(size, max(1, len(candidates) - size))
    start = day * step % len(candidates)
    ordered = candidates[start:] + candidates[:start]
    return ordered[:size]


def featured_bestseller(store_settings, get_showcase, now):
    today = now.date()
    next_midnight = datetime.combine(today + timedelta(days=1), time.min, tzinfo=now.tzinfo)
    remaining = next_midnight.timestamp() - now.timestamp()
    available = Book.objects.public().filter(stock__gt=0).exclude(cover_url="")

    def ranked_ids():
        sales = list(
            OrderItem.objects.filter(book__in=available, order__status__in=SALES_STATUSES)
            .values("book_id")
            .annotate(sold=Sum("quantity"))
            .order_by("-sold", "book_id")
            .values_list("book_id", flat=True)[:MAX_BESTSELLERS]
        )
        return sales or list(
            available.filter(pk__in=store_settings.homepage_bestsellers.values("pk"))
            .order_by("pk")
            .values_list("pk", flat=True)[:MAX_BESTSELLERS]
        )

    book_ids = cache.get_or_set("store.featured-bestseller.ids.v2", ranked_ids, timeout=900)
    books = available.only("title", "title_latin", "slug", "public_slug", "code", "cover_url")
    ranked = books.in_bulk(book_ids) if book_ids else {}
    candidates = [ranked[pk] for pk in book_ids if pk in ranked]
    showcase = get_showcase() if not candidates else []
    candidates.extend(showcase)
    missing = 2 * BOOKS_PER_GROUP - len(candidates)
    if missing > 0:
        candidates.extend(books.exclude(pk__in=[book.pk for book in candidates])
                          .order_by("-is_featured", "-pk")[:missing])

    group = daily_window(candidates, BOOKS_PER_GROUP, today.toordinal())
    return {
        "featured_books": group,
        "featured_has_bestsellers": bool(group) and all(book.pk in ranked for book in group),
        "featured_refresh_ms": max(1000, int(remaining * 1000) + 100) if len(candidates) > 1 else 0,
        "showcase": showcase,
    }
