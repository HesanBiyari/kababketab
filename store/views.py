import re
from datetime import timedelta
from django.http import Http404, QueryDict
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Case, Exists, OuterRef, F, Prefetch, Q, Subquery, Sum, Value, When, Window
from django.db.models.functions import RowNumber
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.contrib import messages
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.paginator import InvalidPage, Paginator
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe
from .book_titles import catalog_title
from .catalog_search import persian_field, ranked_books, search_text
from .faq_content import faq_content
from .admin_auth import ADMIN_PANEL_SESSION_KEY
from .featured_bestseller import SALES_STATUSES, SHELF_DISPLAY_LIMIT, SHELF_POOL_LIMIT, daily_window, featured_bestseller
from .forms import AccountProfileForm, DeliveryAddressForm, CheckoutExtrasForm, CheckoutForm, ReturnRequestForm, ReviewForm, TicketForm, WalletTopUpForm
from .models import Book, BookShelf, BookShelfItem, Category, DeliveryAddress, Order, OrderItem, Publisher, Review, StorePage, StoreSetting, SupportTicket, ReturnRequest, ShippingRate, SummaryTopic, WalletAccount, WalletTransaction, VerifiedMobile, current_book_price_expression
from .utils import normalize_phone
from .invoices import invoice_response
from .public_topics import PUBLIC_TOPICS, TOPIC_GROUPS, topic_category_ids
from .return_policy import RETURN_WINDOW_DAYS
from .templatetags.fa import fa_num
from .shipping import DESCRIPTIONS, METHODS, POSTAL, shipping_available, shipping_cost
from .sms import notify_order_status
import secrets
from django.http import HttpResponse, JsonResponse
from .models import PostalDispatchMonth, PostalDispatchPage
from .local_dates import display_jalali_month, jalali_month_start, next_jalali_month

MAX_CART_LINES = 40
BESTSELLER_LIMIT = 2_000
CATALOG_FILTERS = (
    "q", "category", "publisher", "publisher_name", "author_name", "translator_name",
    "min_price", "max_price", "stock", "sort",
)

SORT_OPTIONS = {
    "newest": ("-created_at", "-pk"),
    "cheap": ("_current_price", "pk"),
    "expensive": ("-_current_price", "-pk"),
    "popular": (F("sold_count").desc(nulls_last=True), "-created_at", "-pk"),
}

def available_first(books):
    return books.order_by(Case(When(stock__gt=0, then=0), default=1), "-created_at", "-pk")


def catalog_page(objects, size, requested):
    paginator = Paginator(objects, size)
    if len(requested) > 1 or (requested and not re.fullmatch(r"[0-9]{1,9}", requested[0])):
        raise Http404
    try:
        return paginator.page(requested[0] if requested else 1)
    except InvalidPage as exc:
        raise Http404 from exc


def publisher_list(request):
    query = search_text(request.GET.get("q", ""))
    publishers = Publisher.objects.all()
    if query:
        publishers = publishers.alias(_name=persian_field("name")).filter(_name__icontains=query)
    page = catalog_page(publishers, 48, request.GET.getlist("page"))
    return render(request, "store/publisher_list.html", {"page_obj": page, "query": query})


def publisher_detail(request, slug):
    publisher = get_object_or_404(Publisher, slug=slug)
    books = publisher.books.public().select_related("author", "publisher")
    sort = request.GET.get("sort", "")
    if sort in ("cheap", "expensive"):
        books = books.annotate(_current_price=current_book_price_expression())
    elif sort == "popular":
        books = books.annotate(sold_count=Sum(
            "orderitem__quantity", filter=Q(orderitem__order__status__in=SALES_STATUSES),
        ))
    elif sort != "newest":
        sort = ""
    books = books.order_by(*SORT_OPTIONS[sort]) if sort else available_first(books)
    page = catalog_page(books, 24, request.GET.getlist("page"))
    return render(request, "store/publisher_detail.html", {
        "publisher": publisher, "page_obj": page, "selected_sort": sort,
        "sort_choices": (("", "پیش‌فرض"), ("cheap", "ارزان‌ترین"), ("expensive", "گران‌ترین"),
                         ("popular", "پرفروش‌ترین"), ("newest", "جدیدترین")),
    })


def homepage_showcase(store_settings, publishers):
    covers = (
        Book.objects.public().select_related("publisher").defer("description")
        .filter(stock__gt=0).exclude(cover_url="").order_by("-is_featured", "-pk")
    )
    showcase = []
    publisher_ids = set()
    shelves = list(publishers.values_list("pk", flat=True))
    for book in (store_settings.hero_book_1, store_settings.hero_book_2, store_settings.hero_book_3):
        if (book and not book.is_signed and book.stock > 0 and book.cover_url
                and book.publisher_id in shelves and book.publisher_id not in publisher_ids):
            showcase.append(book)
            publisher_ids.add(book.publisher_id)
    for publisher_id in shelves:
        if len(showcase) == 3:
            return showcase
        if publisher_id not in publisher_ids:
            book = covers.filter(publisher_id=publisher_id).first()
            if book:
                showcase.append(book)
                publisher_ids.add(publisher_id)

    remaining = covers.exclude(publisher_id__in=publisher_ids)
    while len(showcase) < 3 and (book := remaining.first()):
        showcase.append(book)
        remaining = remaining.exclude(publisher_id=book.publisher_id)
    if len(showcase) < 3:
        showcase.extend(covers.exclude(pk__in=[book.pk for book in showcase])[:3 - len(showcase)])
    return showcase


def home(request):
    store_settings = getattr(request, "maintenance_settings", None) or StoreSetting.load()
    request.maintenance_settings = store_settings
    publishers = Publisher.objects.filter(show_on_homepage=True).filter(
        Exists(Book.objects.public().filter(publisher_id=OuterRef("pk")))
    ).order_by(F("homepage_position").asc(nulls_last=True), "name", "pk")
    now = timezone.localtime()
    day = now.date().toordinal()
    featured = featured_bestseller(store_settings, lambda: homepage_showcase(store_settings, publishers), now)
    if request.GET.get("featured_bestseller") == "1":
        response = render(request, "store/_featured_bestseller.html", featured)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Robots-Tag"] = "noindex"
        return response

    publisher_rows = catalog_page(publishers, 6, request.GET.getlist("publishers_page"))
    # A bounded index lookup for each visible publisher avoids a wide window
    # sort across every book owned by those publishers.
    publisher_rows.object_list = list(publisher_rows.object_list)
    ids_by_publisher = {
        publisher.pk: daily_window(
            list(available_first(publisher.books.public()).values_list("pk", flat=True)[:SHELF_POOL_LIMIT]),
            SHELF_DISPLAY_LIMIT, day,
        )
        for publisher in publisher_rows.object_list
    }
    # Fetch all visible cards together, preserving the per-publisher ranking.
    ids = [pk for group in ids_by_publisher.values() for pk in group]
    cards = Book.objects.public().select_related("publisher", "author").defer("description").in_bulk(ids)
    for publisher in publisher_rows.object_list:
        publisher.homepage_books = [cards[pk] for pk in ids_by_publisher[publisher.pk] if pk in cards]
    custom_shelves = BookShelf.objects.filter(is_active=True).prefetch_related(
        Prefetch("items", queryset=BookShelfItem.objects.filter(book__is_signed=False).select_related("book", "book__author", "book__publisher").order_by(Case(When(book__stock__gt=0, then=0), default=1), "position", "pk"))
    )
    for shelf in custom_shelves:
        shelf.daily_items = daily_window(list(shelf.items.all()), SHELF_DISPLAY_LIMIT, day)
    promo_pool = list(Book.objects.public().only("cover_url").filter(
        stock__gt=0,
    ).exclude(cover_url="").order_by("-pk")[:SHELF_POOL_LIMIT])
    return render(request, "store/home.html", {
        "page_title": "کتاب فروشی کباب و کتاب | کتاب خوشمزه عین کباب",
        **featured,
        "promo_books": daily_window(promo_pool, 2, day),
        "custom_shelves": custom_shelves,
        "publisher_rows": publisher_rows,
        "ticker_items": [
            item.strip() for item in store_settings.homepage_ticker_text.split("|") if item.strip()
        ] if store_settings.homepage_ticker_enabled else [],
        "settings": store_settings,
    })

def store_page_detail(request, slug):
    page = get_object_or_404(StorePage, slug=slug, is_published=True)
    books = page.books.public().select_related("author", "publisher").filter(stock__gt=0).order_by("-created_at", "-pk")
    results = catalog_page(books, 24, request.GET.getlist("page"))
    return render(request, "store/custom_page.html", {
        "store_page": page, "page_books": results.object_list, "page_obj": results,
    })

def _filter_number(value, max_digits=18):
    if len(value) <= max_digits and value.isdecimal():
        return int(value)
    return None


@require_safe
def book_suggestions(request):
    query = search_text(request.GET.get("q", ""))
    if len(query) < 2:
        return JsonResponse({"books": []}, headers={"X-Robots-Tag": "noindex"})
    books = Book.objects.public().select_related("publisher").only(
        "title", "slug", "public_slug", "code", "title_latin", "publisher__name",
    )
    books = ranked_books(books, query).order_by("search_rank", "-created_at", "-pk")[:8]
    return JsonResponse({"books": [
        {"title": catalog_title(book), "url": book.get_absolute_url()} for book in books
    ]}, headers={"X-Robots-Tag": "noindex"})


def book_list(request):
    books = Book.objects.public().select_related("author", "publisher").defer("description")
    query = search_text(request.GET.get("q", ""))
    category = request.GET.get("category", "").replace("\x00", "")
    publisher = request.GET.get("publisher", "").replace("\x00", "")
    if query:
        books = ranked_books(books, query)
    selected_obj = None
    age_categories = {"0", "6", "9", "12", "15", "18"}
    if category in age_categories:
        age_category = Category.objects.filter(slug=category).first()
        if age_category:
            parameters = request.GET.copy()
            parameters.pop("category", None)
            return redirect(request.path + ("?" + parameters.urlencode() if parameters else ""))
    if category in PUBLIC_TOPICS:
        selected_obj = PUBLIC_TOPICS[category]
        books = books.filter(pk__in=Book.categories.through.objects.filter(category_id__in=topic_category_ids(selected_obj)).values("book_id"))
    elif category:
        category_id = _filter_number(category)
        selected_obj = Category.objects.filter(pk=category_id).first() if category_id is not None else Category.objects.filter(slug=category).first()
        if selected_obj is None:
            raise Http404
        category_ids = [selected_obj.pk] + list(selected_obj.children.values_list("pk", flat=True))
        books = books.filter(pk__in=Book.categories.through.objects.filter(category_id__in=category_ids).values("book_id"))
    if publisher and not request.GET.get("publisher_name", "").strip():
        publisher_id = _filter_number(publisher)
        books = books.filter(publisher_id=publisher_id) if publisher_id is not None else books.filter(publisher__slug=publisher)
    people_filters = {
        parameter: " ".join(request.GET.get(parameter, "")[:160].replace("\x00", "").split())
        for parameter in ("publisher_name", "author_name", "translator_name")
    }
    for parameter, field in (
        ("publisher_name", "publisher__name"),
        ("author_name", "author__name"),
        ("translator_name", "translator"),
    ):
        value = people_filters[parameter].translate(str.maketrans("يك", "یک"))
        if parameter == "publisher_name":
            value = value.removeprefix("انتشارات ").removeprefix("نشر ")
        if value:
            normalized_field = persian_field(field)
            books = books.alias(_filter_name=normalized_field)
            for word in value.split():
                books = books.filter(_filter_name__icontains=word)
    price_min = request.GET.get("min_price", "")
    price_max = request.GET.get("max_price", "")
    min_amount = _filter_number(price_min)
    max_amount = _filter_number(price_max)
    needs_current_price = (
        min_amount is not None or max_amount is not None
        or request.GET.get("sort") in ("cheap", "expensive")
    )
    if needs_current_price:
        books = books.annotate(_current_price=current_book_price_expression())
    if min_amount is not None:
        books = books.filter(_current_price__gte=min_amount)
    if max_amount is not None:
        books = books.filter(_current_price__lte=max_amount)
    in_stock = request.GET.get("stock", "")
    if in_stock == "1": books = books.filter(stock__gt=0)
    sort = request.GET.get("sort", "")
    if sort not in SORT_OPTIONS:
        sort = ""
    if sort == "popular":
        sales = (
            OrderItem.objects.filter(order__status__in=SALES_STATUSES)
            .values("book_id")
            .annotate(quantity_sold=Sum("quantity"))
        )
        leaders = (
            sales.filter(book_id__in=books.order_by().values("pk"))
            .order_by("-quantity_sold", "-book_id")
            .values("book_id")[:BESTSELLER_LIMIT]
        )
        quantity_for_book = sales.filter(book_id=OuterRef("pk")).order_by().values("quantity_sold")
        curated = StoreSetting.load().homepage_bestsellers.order_by().values("pk")
        books = books.annotate(sold_count=Case(
            When(pk__in=Subquery(leaders), then=Subquery(quantity_for_book)),
            When(pk__in=Subquery(curated), then=Value(0)),
        ))
    order_by = SORT_OPTIONS.get(sort)
    requested_page = request.GET.getlist("page")
    if not (query or order_by or category or publisher or any(people_filters.values()) or in_stock or needs_current_price):
        availability = Case(When(stock__gt=0, then=0), default=1)
        ranked_ids = books.alias(
            publisher_slot=Window(
                RowNumber(), partition_by=F("publisher_id"),
                order_by=[availability.asc(), F("created_at").desc(), F("pk").desc()],
            )
        ).order_by(availability, "publisher_slot", "-created_at", "-pk").values_list("pk", flat=True)
        # Rank a narrow set of columns before loading this page's books and related data.
        page_obj = catalog_page(ranked_ids, 24, requested_page)
        page_ids = list(page_obj.object_list)
        page_books = books.order_by().in_bulk(page_ids)
        page_obj.object_list = [page_books[pk] for pk in page_ids if pk in page_books]
    else:
        if order_by:
            books = books.order_by(*order_by)
        elif query:
            books = books.order_by("search_rank", "-created_at", "-pk")
        else:
            books = available_first(books)
        page_obj = catalog_page(books, 24, requested_page)
    query_params = QueryDict(mutable=True)
    query_params.update({key: value for key, value in request.GET.items() if key in CATALOG_FILTERS and value})
    if not sort:
        query_params.pop("sort", None)
    stock_params = query_params.copy()
    if in_stock == "1":
        stock_params.pop("stock", None)
    else:
        stock_params["stock"] = "1"
    clear_params = query_params.copy()
    for parameter in ("category", "publisher", "publisher_name", "author_name", "translator_name", "min_price", "max_price", "stock"):
        clear_params.pop(parameter, None)
    sort_params = query_params.copy()
    sort_params.pop("sort", None)
    category_params = query_params.copy()
    category_params.pop("category", None)
    search_filters = {
        key: query_params[key]
        for key in ("category", "publisher", "publisher_name", "author_name", "translator_name", "min_price", "max_price", "stock", "sort")
        if query_params.get(key)
    }
    empty_facet = not query and not page_obj.paginator.count and bool(
        category or publisher or any(people_filters.values()) or in_stock == "1"
        or min_amount is not None or max_amount is not None
    )
    return render(request, "store/book_list.html", {
        "books": page_obj.object_list, "page_obj": page_obj,
        "query_string": query_params.urlencode(), "sort_query": sort_params.urlencode(),
        "category_query": category_params.urlencode(), "topic_groups": TOPIC_GROUPS, "search_filters": search_filters,
        "query": query, "selected_category": category, "selected_category_obj": selected_obj,
        "selected_category_is_public": category in PUBLIC_TOPICS,
        "selected_publisher": publisher, "people_filters": people_filters,
        "selected_min_price": price_min, "selected_max_price": price_max, "in_stock": in_stock,
        "selected_sort": sort,
        "filter_sort": sort, "stock_query": stock_params.urlencode(), "clear_query": clear_params.urlencode(),
    }, status=404 if empty_facet else 200)


def page_not_found(request, exception):
    return render(request, "404.html", {"seo_not_found": True}, status=404)


EDITION_PAGE_SIZE = 24


def _request_grouping_enabled(request):
    cached = getattr(request, "work_grouping_enabled", None)
    if cached is not None:
        return bool(cached)
    from .models import is_work_grouping_enabled
    return is_work_grouping_enabled(getattr(request, "maintenance_settings", None))


def _edition_books(code):
    return (
        Book.objects.public().filter(source_work_code=code)
        .select_related("publisher", "author")
        .only(
            "pk", "title", "title_latin", "slug", "public_slug", "code", "source_work_code",
            "translator", "price", "sale_price", "stock", "cover_url", "isbn", "format_size",
            "pages", "publication_year", "cover_type", "edition_number",
            "publisher__id", "publisher__name", "publisher__slug", "publisher__discount_percent",
            "author__id", "author__name",
        )
        .order_by("-stock", "pk")
    )


@require_safe
def work_detail(request, code):
    if not re.fullmatch(r"[0-9]{1,40}", code):
        raise Http404
    editions = _edition_books(code)
    selected_id = request.GET.get("edition", "")
    selected = None
    if re.fullmatch(r"[0-9]{1,18}", selected_id):
        selected = editions.filter(pk=int(selected_id)).first()
    book = selected or editions.first()
    if book is None:
        raise Http404
    return redirect(book.get_absolute_url())


@never_cache
def book_detail(request, slug=None, public_slug=None, edition_id=None, edition_label=None):
    if slug is not None:
        lookup = {"slug": slug}
    elif public_slug is not None:
        lookup = {"public_slug": public_slug}
    else:
        lookup = {"pk": edition_id}
    if (slug is not None or edition_id is not None) and request.method in {"GET", "HEAD"}:
        legacy = get_object_or_404(Book.objects.public().only("slug", "public_slug", "code", "title_latin"), **lookup)
        destination = legacy.get_absolute_url()
        if destination != request.path:
            query_string = request.GET.urlencode()
            return redirect(destination + (f"?{query_string}" if query_string else ""), permanent=True)
    book = get_object_or_404(Book.objects.public().select_related("publisher", "author").prefetch_related("categories"), **lookup)
    form = ReviewForm()
    if request.method == "POST":
        if not request.user.is_authenticated:
            messages.info(request, "برای ثبت دیدگاه ابتدا وارد شوید.")
            return redirect(f"{reverse('login')}?next={book.get_absolute_url()}")
        form = ReviewForm(request.POST)
        if form.is_valid():
            Review.objects.update_or_create(
                book=book, user=request.user, defaults={**form.cleaned_data, "approved": False},
            )
            messages.success(request, "دیدگاه شما ثبت شد و پس از تأیید مدیر نمایش داده می‌شود.")
            return redirect(book.get_absolute_url())
    editions = ()
    edition_page = None
    if book.source_work_code and _request_grouping_enabled(request):
        editions = _edition_books(book.source_work_code).exclude(pk=book.pk)
        edition_page = catalog_page(editions, EDITION_PAGE_SIZE, request.GET.getlist("editions"))
        editions = edition_page.object_list
    elif "editions" in request.GET:
        raise Http404
    reviews = list(book.reviews.filter(approved=True))
    rating_count = len(reviews)
    rating_value = sum(review.rating for review in reviews) / rating_count if rating_count else 0
    admin_edit_url = ""
    if (
        admin.site.has_permission(request)
        and request.session.get(ADMIN_PANEL_SESSION_KEY) == str(request.user.pk)
        and request.user.has_perm("store.change_book")
    ):
        admin_edit_url = reverse("admin:store_book_change", args=[book.pk])
    return render(request, "store/book_detail.html", {
        "book": book, "form": form, "has_description": bool(book.description.strip()), "editions": editions, "edition_page": edition_page,
        "reviews": reviews, "rating_avg": rating_value, "rating_floor": int(rating_value), "rating_count": rating_count,
        "cover_absolute_url": request.build_absolute_uri(book.cover_url) if book.cover_url else "",
        "canonical_url": request.build_absolute_uri(book.get_absolute_url()),
        "admin_edit_url": admin_edit_url,
        "admin_bot_sync_url": reverse("admin:store_book_bot_sync", args=[book.pk]) if admin_edit_url else "",
    })

def _cart_lines(request):
    cart = request.session.get("cart", {})
    if not isinstance(cart, dict):
        cart = {}
        request.session["cart_notice"] = "سبد خرید نامعتبر بود و پاک شد."
    ids = [int(key) for key in list(cart)[:MAX_CART_LINES] if str(key).isdigit()]
    books = Book.objects.public().select_related("publisher").in_bulk(ids)
    lines, total, clean_cart = [], 0, {}
    changed = False
    for key, amount in cart.items():
        if not str(key).isdigit() or int(key) not in books:
            changed = True
            continue
        book = books[int(key)]
        try:
            requested = int(amount)
        except (TypeError, ValueError):
            requested = 1
            changed = True
        if book.stock < 1:
            changed = True
            continue
        quantity = min(max(1, requested), book.cart_quantity_limit)
        if str(quantity) != str(amount):
            changed = True
        clean_cart[str(book.pk)] = quantity
        line_total = quantity * book.current_price
        lines.append({
            "book": book, "quantity": quantity, "line_total": line_total,
            "max_quantity": book.cart_quantity_limit,
        })
        total += line_total
    if clean_cart != cart:
        changed = True
        request.session["cart"] = clean_cart
    if changed and "cart_notice" not in request.session:
        request.session["cart_notice"] = "تعداد سبد با موجودی فعلی هماهنگ شد؛ کتاب ناموجود از سبد کنار گذاشته شد."
    return lines, total

def _guest_cart_gate(request):
    if request.user.is_authenticated:
        return None
    cart = request.session.get("cart")
    if not isinstance(cart, dict) or sum(n for n in cart.values() if isinstance(n, int) and n > 0) < 10:
        return None
    from .context_processors import cart_summary
    if cart_summary(request)["cart_count"] < 10:
        return None
    target = f"{reverse('login')}?next={reverse('cart')}"
    if request.headers.get("Accept") == "application/json":
        return JsonResponse({"redirect": target, "message": "برای ادامهٔ خرید وارد حساب خود شوید."})
    return redirect(target)


def cart_detail(request):
    if gate := _guest_cart_gate(request):
        return gate
    lines, total = _cart_lines(request)
    notice = request.session.pop("cart_notice", None)
    if notice:
        messages.warning(request, notice)
    return render(request, "store/cart.html", {"lines": lines, "total": total})

@require_POST
def cart_add(request, book_id):
    if gate := _guest_cart_gate(request):
        return gate
    book = get_object_or_404(Book.objects.public(), pk=book_id)
    cart = request.session.get("cart", {})
    if not isinstance(cart, dict):
        cart = {}
    asynchronous = request.headers.get("Accept") == "application/json"
    if str(book_id) not in cart and len(cart) >= MAX_CART_LINES:
        if asynchronous:
            return JsonResponse({"message": "سبد خرید به سقف تعداد اقلام رسیده است."}, status=409)
        messages.warning(request, "سبد خرید به سقف تعداد اقلام رسیده است.")
        return redirect("cart")
    if book.stock < 1:
        if asynchronous:
            return JsonResponse({"message": "این کتاب فعلاً موجود نیست."}, status=409)
        messages.error(request, "این کتاب فعلاً موجود نیست.")
    else:
        try:
            requested = max(1, int(request.POST.get("quantity", 1)))
            existing = max(0, int(cart.get(str(book.pk), 0)))
        except (TypeError, ValueError):
            requested, existing = 1, 0
        cart[str(book.pk)] = min(existing + requested, book.cart_quantity_limit)
        request.session["cart"] = cart
        if gate := _guest_cart_gate(request):
            return gate
        if asynchronous:
            from .context_processors import cart_summary
            message = "کتاب به سبد خرید اضافه شد." if cart[str(book.pk)] > existing else "تعداد این کتاب در سبد به سقف قابل خرید رسیده است."
            return JsonResponse({"message": message, "count": cart_summary(request)["cart_count"], "added": cart[str(book.pk)] > existing})
        messages.success(request, "کتاب به سبد خرید اضافه شد.", extra_tags="cart-added")
    next_url = request.POST.get("next", "")
    if next_url.startswith("/") and url_has_allowed_host_and_scheme(next_url, {request.get_host()}, require_https=request.is_secure()):
        return redirect(next_url)
    return redirect("cart")

@require_POST
def cart_update(request, book_id):
    if gate := _guest_cart_gate(request):
        return gate
    cart = request.session.get("cart", {})
    if not isinstance(cart, dict):
        cart = {}
    book = get_object_or_404(Book.objects.public(), pk=book_id)
    adjustment = request.POST.get("adjust")
    try:
        if adjustment in {"increase", "decrease"}:
            current = int(cart.get(str(book_id), 0))
            if current < 1:
                return redirect("cart")
            quantity = current + 1 if adjustment == "increase" else max(1, current - 1)
        else:
            quantity = int(request.POST.get("quantity", ""))
    except (TypeError, ValueError):
        messages.warning(request, "تعداد واردشده معتبر نیست.")
        return redirect("cart")
    if quantity > 0 and str(book_id) not in cart and len(cart) >= MAX_CART_LINES:
        messages.warning(request, "سبد خرید به سقف تعداد اقلام رسیده است.")
        return redirect("cart")
    if quantity < 1 or book.stock < 1:
        cart.pop(str(book_id), None)
        if book.stock < 1 and quantity > 0:
            messages.warning(request, "این کتاب ناموجود شده و از سبد خرید حذف شد.")
    else:
        limit = book.cart_quantity_limit
        cart[str(book_id)] = min(quantity, limit)
        if quantity > limit:
            messages.warning(request, f"تعداد «{book.title}» به سقف قابل خرید کاهش یافت.")
    request.session["cart"] = cart
    return _guest_cart_gate(request) or redirect("cart")

@require_POST
def cart_remove(request, book_id):
    cart = request.session.get("cart", {})
    if isinstance(cart, dict):
        cart.pop(str(book_id), None)
    request.session["cart"] = cart
    return redirect("cart")

def _checkout_gateways():
    from . import mellat, sep

    return [(code, label) for code, label, ready in (
        ("sep", "درگاه سامان", sep.configured()),
        ("mellat", "درگاه ملت (به‌پرداخت)", mellat.configured()),
    ) if ready]


def _start_checkout_payment(request, order_id, gateway):
    from . import mellat, sep

    start_payment = mellat.start_order_payment if gateway == "mellat" else sep.start_order_payment
    return start_payment(request, order_id)


@never_cache
@require_http_methods(["GET", "POST"])
@login_required(login_url="register")
def checkout(request):
    gateways = _checkout_gateways()
    existing_order_id = request.GET.get("order")
    if existing_order_id is not None:
        order_id = _filter_number(existing_order_id)
        access = Q(user=request.user)
        if order_id == request.session.get("last_order_id"):
            access |= Q(user__isnull=True)
        order = get_object_or_404(
            Order.objects.filter(access).prefetch_related("items"),
            pk=order_id, sales_channel="web",
        )
        if order.user_id is None:
            gateways = [gateway for gateway in gateways if gateway[0] == "sep"]
        extras_form = CheckoutExtrasForm(request.POST if request.method == "POST" else None, gateways=gateways)
        payable = order.status == "pending" and not order.stock_released and order.remaining_payment
        if request.method == "POST" and payable and gateways and extras_form.is_valid():
            gateway = extras_form.cleaned_data["payment_method"] or gateways[0][0]
            return _start_checkout_payment(request, order.pk, gateway)
        return render(request, "store/checkout.html", {
            "existing_order": order, "payable": payable, "extras_form": extras_form, "gateways": gateways,
        })

    mobile = VerifiedMobile.objects.filter(user=request.user).first()
    if not mobile and not (request.user.is_active and request.user.is_staff):
        return redirect(f"{reverse('mobile_login')}?next={reverse('checkout')}")
    checkout_key = request.POST.get("checkout_key", "")
    if request.method == "POST" and len(checkout_key) == 64:
        existing_id = Order.objects.filter(user=request.user, checkout_key=checkout_key).values_list("pk", flat=True).first()
        if existing_id:
            request.session["last_order_id"] = existing_id
            return redirect(reverse("checkout", query={"order": existing_id}))
    lines, subtotal = _cart_lines(request)
    notice = request.session.pop("cart_notice", None)
    if notice:
        messages.warning(request, notice)
    if not lines:
        messages.info(request, "سبد خرید شما خالی است.")
        return redirect("book_list")
    if not request.session.get("checkout_key"):
        request.session["checkout_key"] = secrets.token_hex(32)
    latest, delivery = customer_order_details(request.user)
    saved_id = request.GET.get("address", "")
    addresses = DeliveryAddress.objects.filter(user=request.user)
    if saved_id:
        if not re.fullmatch(r"[0-9]{1,18}", saved_id):
            raise Http404
        saved = get_object_or_404(addresses, pk=saved_id)
    else:
        saved = addresses.first()
    destination = saved or delivery or latest
    initial = {
        "phone": "0" + mobile.phone[-10:] if mobile else (latest.phone if latest else ""),
        "customer_name": request.user.get_full_name() or (latest.customer_name if latest else ""),
        "province": destination.province if destination else "",
        "city": destination.city if destination else "",
        "address": destination.address if destination else "",
        "postal_code": destination.postal_code if destination else "",
    }
    form = CheckoutForm(
        request.POST or None, initial=initial, subtotal=subtotal,
        book_count=sum(line["quantity"] for line in lines),
        legacy_delivery=delivery if not saved else None,
    )
    form.fields["phone"].disabled = mobile is not None
    extras_form = CheckoutExtrasForm(request.POST or None, gateways=gateways)
    wallet = WalletAccount.objects.filter(user=request.user).first() if request.user.is_authenticated else None

    def render_checkout():
        return render(request, "store/checkout.html", {
            "form": form, "extras_form": extras_form, "lines": lines, "subtotal": subtotal,
            "book_savings": sum(line["book"].discount_amount * line["quantity"] for line in lines),
            "checkout_key": request.session["checkout_key"],
            "wallet_balance": wallet.balance if wallet else 0,
            "saved_addresses": addresses, "selected_address": saved, "gateways": gateways,
        })

    if notice and request.method == "POST":
        form.add_error(None, "موجودی سبد به‌روز شد؛ لطفاً تعداد و مبلغ جدید را بررسی و دوباره ثبت سفارش را بزنید.")
        return render_checkout()
    if request.method == "POST" and checkout_key != request.session["checkout_key"]:
        form.add_error(None, "این فرم منقضی شده است. لطفاً سفارش را دوباره بررسی کنید.")
        return render_checkout()
    if request.method == "POST" and form.is_valid() and extras_form.is_valid():
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=request.user.pk)
            existing_id = Order.objects.filter(user=request.user, checkout_key=checkout_key).values_list("pk", flat=True).first()
            if existing_id:
                request.session["last_order_id"] = existing_id
                return redirect(reverse("checkout", query={"order": existing_id}))
            if Order.objects.filter(user=request.user, status="pending", checkout_key__isnull=False).count() >= 3:
                form.add_error(None, "حداکثر سه سفارش پرداخت‌نشده می‌توانید داشته باشید.")
                return render_checkout()
            cart = request.session.get("cart", {})
            cart_ids = [int(key) for key in cart if str(key).isdigit()]
            locked_books = {
                book.pk: book for book in Book.objects.public().select_for_update(of=("self",))
                .select_related("publisher").filter(pk__in=cart_ids).order_by("pk")
            }
            locked_lines, unavailable = [], []
            for key, raw_quantity in cart.items():
                if not str(key).isdigit() or int(key) not in locked_books:
                    unavailable.append("یکی از کتاب‌های سبد دیگر در فروشگاه موجود نیست.")
                    continue
                book = locked_books[int(key)]
                try:
                    quantity = int(raw_quantity)
                except (TypeError, ValueError):
                    quantity = 0
                if not 1 <= quantity <= book.cart_quantity_limit:
                    unavailable.append(f"تعداد درخواستی «{book.title}» دیگر قابل خرید نیست.")
                    continue
                locked_lines.append({"book": book, "quantity": quantity})
            if unavailable or not locked_lines:
                form.add_error(None, " ".join(unavailable) or "سبد خرید خالی است؛ لطفاً کتاب‌ها را دوباره انتخاب کنید.")
                return render_checkout()

            subtotal = sum(line["quantity"] * line["book"].current_price for line in locked_lines)
            order = form.save(commit=False)
            order.sales_channel = "web"
            order.user = request.user if request.user.is_authenticated else None
            order.subtotal = subtotal
            order.tracking_code = secrets.token_hex(8).upper()
            rate = ShippingRate.objects.filter(code=order.shipping_method, active=True).first()
            if not rate:
                form.add_error("shipping_method", "هزینه این روش ارسال هنوز در سامانه تنظیم نشده است؛ لطفاً روش دیگری انتخاب کنید یا با پشتیبانی تماس بگیرید.")
                return render_checkout()
            order.shipping_cost = shipping_cost(rate, subtotal, sum(line["quantity"] for line in locked_lines))

            if extras_form.cleaned_data["use_wallet"] and not extras_form.cleaned_data["payment_method"]:
                wallet = WalletAccount.objects.select_for_update().filter(user=request.user).first()
                if not wallet or wallet.balance < order.total:
                    extras_form.add_error("use_wallet", "موجودی کیف پول برای پرداخت کل سفارش کافی نیست. روش پرداخت را دوباره بررسی کنید.")
                    return render_checkout()
                order.wallet_amount = order.total
            order.status = "paid" if order.wallet_amount == order.total else "pending"
            order.checkout_key = checkout_key
            try:
                with transaction.atomic():
                    order.save()
            except IntegrityError:
                existing = Order.objects.filter(user=request.user, checkout_key=checkout_key).first()
                if not existing:
                    raise
                request.session["last_order_id"] = existing.pk
                return redirect(reverse("checkout", query={"order": existing.pk}))
            for line in locked_lines:
                book = line["book"]
                OrderItem.objects.create(
                    order=order, book=book, title_snapshot=book.title,
                    unit_price=book.current_price, quantity=line["quantity"],
                    stock_reserved=book.has_counted_stock,
                    list_price_snapshot=book.price,
                    discount_snapshot=book.publisher.discount_percent if book.publisher_id else 0,
                    publisher_snapshot=book.publisher.name if book.publisher_id else "",
                )
            if order.wallet_amount and wallet:
                wallet.balance -= order.wallet_amount
                wallet.save(update_fields=["balance", "updated_at"])
                WalletTransaction.objects.create(
                    user=request.user, order=order, kind="order_payment", direction="debit",
                    amount=order.wallet_amount, status="posted", note=f"پرداخت سفارش {order.tracking_code}",
                    processed_at=timezone.now(),
                )
            reserved_books = []
            for line in locked_lines:
                book = line["book"]
                if book.has_counted_stock:
                    book.stock -= line["quantity"]
                    reserved_books.append(book)
            Book.objects.bulk_update(reserved_books, ["stock"], batch_size=100)
            notify_order_status(order)

        request.session["cart"] = {}
        request.session.pop("checkout_key", None)
        request.session["last_order_id"] = order.id
        if not order.remaining_payment:
            messages.success(request, "سفارش ثبت و تسویه شد.")
        elif gateways:
            gateway = extras_form.cleaned_data["payment_method"] or gateways[0][0]
            return _start_checkout_payment(request, order.pk, gateway)
        return redirect(reverse("checkout", query={"order": order.pk}))
    return render_checkout()

@login_required
def wallet_view(request):
    wallet, _ = WalletAccount.objects.get_or_create(user=request.user)
    form = WalletTopUpForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        from .sep import configured, start_wallet_topup

        if configured():
            return start_wallet_topup(request, wallet, form.cleaned_data["amount"])
        form.add_error(None, "درگاه پرداخت فعلاً در دسترس نیست.")
    transactions = WalletTransaction.objects.filter(user=request.user).select_related("order", "processed_by")[:30]
    return render(request, "store/wallet.html", {"wallet": wallet, "form": form, "transactions": transactions})

@never_cache
def order_confirmation(request):
    order_id = request.session.get("last_order_id")
    if order_id and request.user.is_authenticated:
        return redirect(reverse("checkout", query={"order": order_id}))
    return redirect("order_lookup")


@never_cache
@require_http_methods(["GET", "HEAD"])
def order_invoice(request, order_id):
    order_access = Q(user_id=request.user.pk) if request.user.is_authenticated else Q(pk__in=[])
    if order_id == request.session.get("last_order_id"):
        order_access |= Q(user__isnull=True)
    orders = Order.objects.filter(order_access)
    back_url = reverse("account")
    if order_id == request.session.get("last_order_id"):
        back_url = reverse("checkout", query={"order": order_id}) if request.user.is_authenticated else reverse("order_lookup")
    return invoice_response(request, orders, order_id, back_url)


@never_cache
@require_http_methods(["GET", "POST"])
def order_lookup(request):
    order=None; error=""
    code=request.POST.get("code", "")[:64].strip().upper(); phone=normalize_phone(request.POST.get("phone", "")[:40])
    if request.method == "POST":
        if not code or not phone:
            error = "کد سفارش و شماره موبایل را وارد کنید."
        else:
            order = Order.objects.filter(tracking_code=code, phone=phone).prefetch_related("items").first()
            if not order:
                error = "سفارشی با این کد و شماره موبایل پیدا نشد."
    return render(request,"store/order_lookup.html",{"order":order,"error":error})

def faq(request):
    groups, schema = faq_content(getattr(request, "catalog_mode", False))
    return render(request, "store/faq.html", {"faq_groups": groups, "faq_schema": schema})


def about(request): return render(request, "store/about.html")
def terms(request): return render(request, "store/terms.html")
def podcast(request):
    from .models import PodcastEpisode, SummaryTopic
    return render(request, "store/podcast.html", {"topics": SummaryTopic.objects.all(), "episodes": PodcastEpisode.objects.filter(published=True).select_related("topic")})

@require_http_methods(["GET", "HEAD"])
def postal_dispatch_image(request, pk):
    pages = PostalDispatchPage.objects.filter(dispatch_date__lte=timezone.localdate()).exclude(image=b"")
    page = get_object_or_404(pages, pk=pk)
    response = HttpResponse(page.image, content_type="image/jpeg")
    response["Cache-Control"] = "private, no-store"
    response["X-Robots-Tag"] = "noindex, noarchive"
    return response


@never_cache
@require_http_methods(["GET", "HEAD"])
def postal_tracking(request):
    archive = PostalDispatchPage.objects.filter(dispatch_date__lte=timezone.localdate())
    days = list(archive.order_by("-dispatch_date").values_list("dispatch_date", flat=True).distinct())
    months = sorted(
        {jalali_month_start(day) for day in days}
        | set(PostalDispatchMonth.objects.values_list("month_start", flat=True)),
        reverse=True,
    )
    requested_day = next((day for day in days if day.isoformat() == request.GET.get("day")), None)
    default_month = jalali_month_start(requested_day) if requested_day else (months[0] if months else None)
    selected_month = next((month for month in months if month.isoformat() == request.GET.get("month")), default_month)
    if selected_month:
        end = next_jalali_month(selected_month)
        days = [day for day in days if selected_month <= day < end]
    selected_day = requested_day if requested_day in days else (days[0] if days else None)
    pages = archive.filter(dispatch_date=selected_day).annotate(
        has_image=Case(When(image=b"", then=Value(False)), default=Value(True)),
    ).values("pk", "tracking_code", "has_image")
    dispatch_page = Paginator(pages, 1).get_page(request.GET.get("sheet"))
    return render(request, "store/postal_tracking.html", {
        "months": [(month, display_jalali_month(month)) for month in months],
        "selected_month": selected_month, "days": days, "selected_day": selected_day,
        "dispatch_page": dispatch_page,
    })


@require_http_methods(["GET", "HEAD"])
def legacy_support(request):
    return redirect(f"{reverse('home')}?chat=1")


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def support_messages(request):
    if request.method == "POST":
        form = TicketForm(request.POST)
        if not form.is_valid():
            return JsonResponse({"error": "موضوع و متن پیام را بررسی کنید."}, status=400)
        message = form.save(commit=False)
        message.user = request.user
        message.save()
        return JsonResponse(
            {"id": message.pk, "subject": message.subject, "message": message.message},
            status=201,
        )
    conversations = list(
        SupportTicket.objects.filter(user=request.user).order_by("-pk")
        .values("id", "subject", "message", "reply", "closed")[:50]
    )
    for conversation in conversations:
        conversation["url"] = reverse("support_ticket_detail", args=[conversation["id"]])
    return JsonResponse({"conversations": conversations})


@never_cache
@login_required
@require_safe
def support_ticket_detail(request, pk):
    ticket = get_object_or_404(SupportTicket, pk=pk, user=request.user)
    return render(request, "store/support_ticket_detail.html", {"ticket": ticket})


def return_policy(request): return render(request,"store/return_policy.html")
@never_cache
@require_http_methods(["GET", "POST", "HEAD"])
@transaction.atomic
def return_request(request):
    form=ReturnRequestForm(request.POST or None)
    if request.method=="POST" and form.is_valid():
        order=Order.objects.select_for_update().filter(tracking_code=form.cleaned_data["tracking_code"].strip().upper(),phone=normalize_phone(form.cleaned_data["phone"])).first()
        if not order:
            form.add_error(None,"سفارشی با این کد و شماره موبایل پیدا نشد.")
        elif order.received_at and timezone.now() > order.received_at + timedelta(days=RETURN_WINDOW_DAYS):
            form.add_error(None, f"مهلت ثبت درخواست مرجوعی ({fa_num(RETURN_WINDOW_DAYS)} روز پس از دریافت) گذشته است.")
        elif ReturnRequest.objects.filter(order=order, approved=False).exists():
            form.add_error(None, "درخواست مرجوعی این سفارش در حال بررسی است.")
        else:
            ReturnRequest.objects.create(order=order,reason=form.cleaned_data["reason"])
            messages.success(request,"درخواست مرجوعی ثبت شد تا پشتیبانی بررسی کند.")
            return redirect("return_request")
    return render(request,"store/return_request.html",{"form":form})

def shipping_info(request):
    rates = {rate.code: rate for rate in ShippingRate.objects.filter(active=True)}
    return render(request, "store/shipping.html", {
        "zones": [
            {
                "name": label,
                "methods": [
                    {"rate": rates[code], "details": DESCRIPTIONS[code], "is_postal": code in POSTAL}
                    for code in METHODS if code in rates and shipping_available(code, tehran)
                ],
            }
            for tehran, label in ((True, "شهر تهران"), (False, "سایر شهرهای ایران"))
        ],
    })
def contact(request): return render(request,"store/contact.html")
def customer_order_details(user):
    history = Order.objects.filter(user=user).order_by("-created_at", "-pk")
    return history.first(), history.exclude(address="").first()


@never_cache
@login_required
def account(request):
    history = Order.objects.filter(user=request.user).order_by("-created_at", "-pk")
    if request.resolver_match.url_name == "my_orders":
        orders = Paginator(history, 25).get_page(request.GET.get("page"))
        return render(request, "store/account.html", {"orders": orders})
    wallet, _ = WalletAccount.objects.get_or_create(user=request.user)
    return render(request, "store/account.html", {
        "order_count": history.count(), "latest": history.first(), "wallet": wallet,
        "address_count": DeliveryAddress.objects.filter(user=request.user).count(),
        "mobile": VerifiedMobile.objects.filter(user=request.user).first(),
    })


@never_cache
@login_required
def account_addresses(request):
    _, delivery = customer_order_details(request.user)
    return render(request, "store/account_addresses.html", {
        "addresses": DeliveryAddress.objects.filter(user=request.user),
        "delivery": delivery,
    })


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def account_address_edit(request, pk=None):
    addresses = DeliveryAddress.objects.filter(user=request.user)
    address = get_object_or_404(addresses, pk=pk) if pk is not None else DeliveryAddress(user=request.user)
    form = DeliveryAddressForm(request.POST if request.method == "POST" else None, instance=address)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "نشانی ذخیره شد.")
        return redirect("account_addresses")
    return render(request, "store/account_edit.html", {
        "form": form, "heading": "ویرایش نشانی" if pk is not None else "افزودن نشانی",
        "back_url": reverse("account_addresses"),
    })


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def account_profile(request):
    form = AccountProfileForm(request.POST if request.method == "POST" else None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        # A concurrent account or permission change must remain intact.
        for field in form.changed_data:
            setattr(request.user, field, form.cleaned_data[field])
        if form.changed_data:
            request.user.save(update_fields=form.changed_data)
        messages.success(request, "اطلاعات حساب ذخیره شد.")
        return redirect("account")
    return render(request, "store/account_edit.html", {
        "form": form, "heading": "ویرایش حساب", "back_url": reverse("account"),
    })


def pledge(request):
    return render(request, "store/pledge.html")


def bank_accounts(request):
    return render(request, "store/bank_accounts.html")












