from django.core.cache import cache
from django.db.models import Sum
from django.utils import timezone

from .models import Book, OrderItem


SALES_STATUSES = ("paid", "preparing", "ready", "shipped", "delivered")
ROTATION_SECONDS = 4 * 60 * 60


def featured_bestseller(store_settings):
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
            .values_list("book_id", flat=True)[:8]
        )
        return sales or list(
            available.filter(pk__in=store_settings.homepage_bestsellers.values("pk"))
            .order_by("pk")
            .values_list("pk", flat=True)[:8]
        )

    book_ids = cache.get_or_set("store.featured-bestseller.ids.v1", ranked_ids, timeout=900)
    books = available.only("title", "title_latin", "slug", "public_slug", "code", "cover_url")
    ranked = books.in_bulk(book_ids) if book_ids else {}
    candidates = [ranked[pk] for pk in book_ids if pk in ranked]
    return {
        "featured_book": candidates[int(rotation) % len(candidates)] if candidates else None,
        "featured_refresh_ms": max(1000, int(remaining * 1000) + 100),
    }
