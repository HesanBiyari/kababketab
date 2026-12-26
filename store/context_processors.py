from urllib.parse import urlsplit

from django.conf import settings

from .models import Book, Category, StoreNavLink, StorePage, StoreSetting
from .public_topics import TOPIC_GROUPS
from .sms import configured


def cart_summary(request):
    if getattr(request, "catalog_mode", False):
        return {"cart_count": 0, "cart_total": 0}
    cart=request.session.get("cart",{}); ids=[int(k) for k in cart if str(k).isdigit()]
    books={b.id:b for b in Book.objects.public().select_related("publisher").filter(id__in=ids)} if ids else {}; count=total=0
    for key,amount in cart.items():
        book=books.get(int(key)) if str(key).isdigit() else None
        if book and book.stock:
            quantity=max(1,min(int(amount),book.stock)); count+=quantity; total+=quantity*book.current_price
    return {"cart_count":count,"cart_total":total}


def site_context(request):
    """داده‌های مشترک هدر/فوتر و تنظیمات فروشگاه."""
    settings_obj = getattr(request, "maintenance_settings", None) or StoreSetting.load()
    retired_paths = ("/blog/", "/book-summary/", "/b/", "/kebab/", "/diamond/", "/diamond-membership/", "/my-account/diamond/", "/support/tickets/", "/my-account/tickets/")
    nav_links = [
        link for link in StoreNavLink.objects.filter(is_active=True)
        if not (urlsplit(link.url).path.rstrip("/") + "/").startswith(retired_paths)
    ]
    return {
        "footer_categories": Category.objects.filter(parent__isnull=True).order_by("name")[:8],
        "catalog_menu_groups": TOPIC_GROUPS,
        "main_nav_links": nav_links,
        "main_nav_pages": StorePage.objects.filter(is_published=True, show_in_nav=True),
        "store_settings": settings_obj,
        "sms_login_enabled": configured(settings.IPPANEL_LOGIN_PATTERN),
    }

