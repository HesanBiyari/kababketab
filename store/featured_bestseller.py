from django.core.cache import cache
from django.db.models import Sum
from django.utils import timezone

from .models import Book, OrderItem


SALES_STATUSES = ("paid", "preparing", "ready", "shipped", "delivered")
ROTATION_SECONDS = 4 * 60 * 60
BOOKS_PER_GROUP = 5
MAX_BESTSELLERS = 20


def featured_bestseller(store_settings, get_showcase):
    timestamp = timezone.now().timestamp()
    rotation, elapsed = divmod(timestamp, ROTATION_SECONDS)
    remaining = ROTATION_SECONDS - elapsed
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

    group_size = min(BOOKS_PER_GROUP, len(candidates))
    step = BOOKS_PER_GROUP if len(candidates) > BOOKS_PER_GROUP else 1
    start = int(rotation) * step
    group = [candidates[(start + index) % len(candidates)] for index in range(group_size)]
    return {
        "featured_books": group,
        "featured_has_bestsellers": bool(group) and all(book.pk in ranked for book in group),
        "featured_refresh_ms": max(1000, int(remaining * 1000) + 100) if len(candidates) > 1 else 0,
        "showcase": showcase,
    }
