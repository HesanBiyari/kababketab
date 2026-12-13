from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Avg, Case, F, Prefetch, Q, Sum, Value, When
from django.db.models.functions import Replace
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST
from .forms import CheckoutExtrasForm, CheckoutForm, ReturnRequestForm, ReviewForm, TicketForm, WalletTopUpForm
from .models import Article, Book, BookShelf, BookShelfItem, Category, Membership, Order, OrderItem, Publisher, Review, StorePage, StoreSetting, SupportTicket, ReturnRequest, ShippingRate, SummaryTopic, WalletAccount, WalletTransaction, VerifiedMobile, current_book_price_expression
from .utils import normalize_phone
from .public_topics import PUBLIC_TOPICS, TOPIC_GROUPS, topic_category_ids
from .sms import notify_order_status
import secrets
from datetime import timedelta
from uuid import UUID, uuid4
from django.http import HttpResponse
from .models import PostalDispatchPage
from .postal_tracking import CHECKOUT_CREDIT, LOOKUP_PRICE, fetch_postal_events

MAX_CART_LINES = 40
MAX_LINE_QUANTITY = 20

SORT_OPTIONS = {
    "newest": ("-created_at", "-pk"),
    "cheap": ("_current_price", "pk"),
    "expensive": ("-_current_price", "-pk"),    "popular": ("-sold_count", "-created_at", "-pk"),
    "rating": ("-avg_rating", "-created_at", "-pk"),
}

def available_first(books):
    return books.order_by(Case(When(stock__gt=0, then=0), default=1), "-created_at", "-pk")


def publisher_list(request):
    query = request.GET.get("q", "").strip()[:100]
    publishers = Publisher.objects.filter(name__icontains=query)
    page = Paginator(publishers, 48).get_page(request.GET.get("page"))
    return render(request, "store/publisher_list.html", {"page_obj": page, "query": query})


def publisher_detail(request, slug):
    publisher = get_object_or_404(Publisher, slug=slug)
    books = available_first(publisher.books.select_related("author", "publisher"))
    page = Paginator(books, 24).get_page(request.GET.get("page"))
    return render(request, "store/publisher_detail.html", {"publisher": publisher, "page_obj": page})


def home(request):
    store_settings = StoreSetting.load()
    showcase = []
    for book in (store_settings.hero_book_1, store_settings.hero_book_2, store_settings.hero_book_3):
        if book and book.cover_url and book.stock > 0 and book not in showcase:
            showcase.append(book)
    if len(showcase) < 3:
        showcase.extend(Book.objects.filter(stock__gt=0).exclude(cover_url="")
                        .exclude(pk__in=[book.pk for book in showcase])
                        .order_by("-is_featured", "-pk")[:3 - len(showcase)])

    discounted_books = (
        Book.objects.select_related("author", "publisher").filter(stock__gt=0)
        .annotate(_current_price=current_book_price_expression())
        .filter(_current_price__lt=F("price")).order_by("-pk")[:8]
    )
    bestsellers = Book.objects.select_related("author", "publisher").annotate(sold_count=Sum("orderitem__quantity", filter=Q(orderitem__order__status__in=("paid", "preparing", "ready", "shipped", "delivered")))).filter(sold_count__gt=0).order_by(Case(When(stock__gt=0, then=0), default=1), "-sold_count", "title")[:8]
    curated_books = list(store_settings.homepage_bestsellers.select_related("author", "publisher").order_by(Case(When(stock__gt=0, then=0), default=1), "title", "pk")[:8])
    publishers = Publisher.objects.filter(show_on_homepage=True, books__isnull=False).distinct().prefetch_related(
        Prefetch("books", queryset=available_first(Book.objects.select_related("author", "publisher"))[:12],
                 to_attr="homepage_books")
    )
    publishers = publishers.order_by(F("homepage_position").asc(nulls_last=True), "name", "pk")
    publisher_rows = Paginator(publishers, 6).get_page(request.GET.get("publishers_page"))
    custom_shelves = BookShelf.objects.filter(is_active=True).prefetch_related(
        Prefetch("items", queryset=BookShelfItem.objects.select_related("book", "book__author", "book__publisher").order_by(Case(When(book__stock__gt=0, then=0), default=1), "position", "pk"))
    )
    return render(request, "store/home.html", {
        "showcase": showcase,
        "promo_books": Book.objects.filter(stock__gt=0).exclude(cover_url="").order_by("-pk")[:2],
        "bestsellers": curated_books or bestsellers,
        "discounted_books": discounted_books,
        "newest": Book.objects.select_related("author", "publisher").filter(stock__gt=0)[:8],
        "custom_shelves": custom_shelves,
        "articles": Article.objects.filter(published=True)[:4],
        "free_summary": Article.objects.filter(published=True, premium=False).first(),
        "publisher_rows": publisher_rows,
        "settings": store_settings,
    })

def store_page_detail(request, slug):
    page = get_object_or_404(StorePage.objects.prefetch_related("books__author", "books__publisher"), slug=slug, is_published=True)
    return render(request, "store/custom_page.html", {"store_page": page, "page_books": page.books.filter(stock__gt=0)})

def _filter_number(value, max_digits=18):
    if len(value) <= max_digits and value.isdecimal():
        return int(value)
    return None


def book_list(request):
    books = Book.objects.select_related("author", "publisher").all()
    query = request.GET.get("q", "").strip()[:100]; category = request.GET.get("category", ""); publisher = request.GET.get("publisher", "")
    if query:
        matching = Q(title__icontains=query) | Q(author__name__icontains=query) | Q(translator__icontains=query) | Q(publisher__name__icontains=query) | Q(isbn__icontains=query)
        normalized = query.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
        for separator in ("-", " ", "‐", "–", "‌"):
            normalized = normalized.replace(separator, "")
        if len(normalized) in (10, 13) and normalized[:-1].isascii() and normalized[:-1].isdigit() and normalized[-1:].upper() in "0123456789X":
            normalized_isbn = F("isbn")
            for separator in ("-", " ", "‐", "–", "‌"):
                normalized_isbn = Replace(normalized_isbn, Value(separator), Value(""))
            books = books.alias(_isbn_normalized=normalized_isbn)
            matching |= Q(_isbn_normalized__iexact=normalized)
        title_words = Q()
        for word in query.split():
            title_words &= Q(title__icontains=word)
        books = books.filter(matching | title_words | Q(title_latin__icontains=query) | Q(description__icontains=query))
        books = books.annotate(search_rank=Case(
            When(Q(title__iexact=query) | Q(isbn__iexact=query), then=Value(0)),
            When(title__istartswith=query, then=Value(1)),
            When(title__icontains=query, then=Value(2)),
            When(title_words, then=Value(3)),
            When(matching | Q(title_latin__icontains=query), then=Value(4)),
            default=Value(5),
        ))
    selected_obj = None
    age_categories = {"0", "6", "9", "12", "15", "18"}
    if category in age_categories:
        age_category = Category.objects.filter(slug=category).first()
        if age_category:
            parameters = request.GET.copy()
            parameters.pop("category", None)
            return redirect(reverse("book_list") + ("?" + parameters.urlencode() if parameters else ""))
    if category in PUBLIC_TOPICS:
        selected_obj = PUBLIC_TOPICS[category]
        books = books.filter(categories__id__in=topic_category_ids(selected_obj))
    elif category:
        category_id = _filter_number(category)
        selected_obj = Category.objects.filter(pk=category_id).first() if category_id is not None else Category.objects.filter(slug=category).first()
        if selected_obj:
            category_ids = [selected_obj.pk] + list(selected_obj.children.values_list("pk", flat=True))
            books = books.filter(categories__id__in=category_ids)
    if publisher and not request.GET.get("publisher_name", "").strip():
        publisher_id = _filter_number(publisher)
        books = books.filter(publisher_id=publisher_id) if publisher_id is not None else books.filter(publisher__slug=publisher)
    people_filters = {
        parameter: " ".join(request.GET.get(parameter, "")[:160].split())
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
            normalized_field = Replace(Replace(F(field), Value("ي"), Value("ی")), Value("ك"), Value("ک"))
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
        or request.GET.get("discounted") == "1"
    )
    if needs_current_price:
        books = books.annotate(_current_price=current_book_price_expression())
    if min_amount is not None:
        books = books.filter(_current_price__gte=min_amount)
    if max_amount is not None:
        books = books.filter(_current_price__lte=max_amount)
    in_stock = request.GET.get("stock", "")
    if in_stock == "1": books = books.filter(stock__gt=0)
    if request.GET.get("discounted") == "1":
        books = books.filter(_current_price__lt=F("price"))
    sort = request.GET.get("sort", "")
    if sort == "popular":
        books = books.annotate(sold_count=Sum("orderitem__quantity", filter=Q(orderitem__order__status__in=("paid", "preparing", "ready", "shipped", "delivered"))))
    elif sort == "rating":
        books = books.annotate(avg_rating=Avg("reviews__rating"))
    order_by = SORT_OPTIONS.get(sort)
    if query and not order_by:
        books = books.order_by("search_rank", "-created_at", "-pk")
    else:
        books = books.order_by(*order_by) if order_by else available_first(books)
    page_obj = Paginator(books.distinct(), 24).get_page(request.GET.get("page"))
    query_params = request.GET.copy()
    query_params.pop("page", None)
    sort_params = query_params.copy()
    sort_params.pop("sort", None)
    category_params = query_params.copy()
    category_params.pop("category", None)
    page_links = tuple(
        None if page == page_obj.paginator.ELLIPSIS else page
        for page in page_obj.paginator.get_elided_page_range(page_obj.number, on_each_side=1, on_ends=1)
    )
    return render(request, "store/book_list.html", {
        "books": page_obj.object_list, "page_obj": page_obj, "page_links": page_links,
        "query_string": query_params.urlencode(), "sort_query": sort_params.urlencode(),
        "category_query": category_params.urlencode(), "topic_groups": TOPIC_GROUPS,
        "query": query, "selected_category": category, "selected_category_obj": selected_obj,
        "selected_publisher": publisher, "people_filters": people_filters,
        "selected_min_price": price_min, "selected_max_price": price_max, "in_stock": in_stock,
        "selected_sort": sort, "discounted": request.GET.get("discounted", ""),
    })


def book_detail(request, slug):
    book = get_object_or_404(Book.objects.prefetch_related("categories", "reviews__user"), slug=slug)
    form = ReviewForm()
    if request.method == "POST":
        if not request.user.is_authenticated:
            messages.info(request, "برای ثبت دیدگاه ابتدا وارد شوید."); return redirect(f"/accounts/login/?next={book.get_absolute_url()}")
        form = ReviewForm(request.POST)
        if form.is_valid():
            Review.objects.update_or_create(book=book, user=request.user, defaults=form.cleaned_data)
            messages.success(request, "دیدگاه شما ثبت شد."); return redirect(book.get_absolute_url())
    related = Book.objects.filter(categories__in=book.categories.all(), stock__gt=0).exclude(pk=book.pk).distinct()[:4]
    if not related and book.publisher_id:
        related = Book.objects.filter(publisher=book.publisher, stock__gt=0).exclude(pk=book.pk)[:4]
    rating_avg = book.reviews.aggregate(v=Sum("rating"), n=Sum("rating", filter=Q(rating__gt=0)))
    rating_count = Review.objects.filter(book=book).count()
    rating_value = (rating_avg["v"] / rating_count) if rating_count and rating_avg["v"] else 0
    return render(request, "store/book_detail.html", {"book": book, "form": form, "related": related, "rating_avg": rating_value, "rating_floor": int(rating_value), "rating_count": rating_count, "canonical_url": request.build_absolute_uri(book.get_absolute_url())})

def _cart_lines(request):
    cart = request.session.get("cart", {})
    if not isinstance(cart, dict):
        cart = {}
        request.session["cart_notice"] = "سبد خرید نامعتبر بود و پاک شد."
    ids = [int(key) for key in list(cart)[:MAX_CART_LINES] if str(key).isdigit()]
    books = {book.pk: book for book in Book.objects.filter(pk__in=ids)}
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
        quantity = min(max(1, requested), book.stock, MAX_LINE_QUANTITY)
        if str(quantity) != str(amount):
            changed = True
        clean_cart[str(book.pk)] = quantity
        line_total = quantity * book.current_price
        lines.append({"book": book, "quantity": quantity, "line_total": line_total})
        total += line_total
    if clean_cart != cart:
        changed = True
        request.session["cart"] = clean_cart
    if changed and "cart_notice" not in request.session:
        request.session["cart_notice"] = "تعداد سبد با موجودی فعلی هماهنگ شد؛ کتاب ناموجود از سبد کنار گذاشته شد."
    return lines, total

def cart_detail(request):
    lines, total = _cart_lines(request)
    notice = request.session.pop("cart_notice", None)
    if notice:
        messages.warning(request, notice)
    store_settings = StoreSetting.load()
    threshold = store_settings.free_shipping_threshold
    free_ship_remaining = max(0, threshold - total) if threshold and threshold > total else None
    free_ship_active = bool(threshold) and total >= threshold
    return render(request, "store/cart.html", {
        "lines": lines, "total": total,
        "free_ship_remaining": free_ship_remaining, "free_ship_active": free_ship_active,
        "free_ship_threshold": threshold,
    })

@require_POST
def cart_add(request, book_id):
    book = get_object_or_404(Book, pk=book_id)
    cart = request.session.get("cart", {})
    if not isinstance(cart, dict):
        cart = {}
    if str(book_id) not in cart and len(cart) >= MAX_CART_LINES:
        messages.warning(request, "سبد خرید به سقف تعداد اقلام رسیده است.")
        return redirect("cart")
    if book.stock < 1:
        messages.error(request, "این کتاب فعلاً موجود نیست.")
    else:
        try:
            requested = max(1, int(request.POST.get("quantity", 1)))
            existing = max(0, int(cart.get(str(book.pk), 0)))
        except (TypeError, ValueError):
            requested, existing = 1, 0
        cart[str(book.pk)] = min(existing + requested, book.stock, MAX_LINE_QUANTITY)
        request.session["cart"] = cart
        messages.success(request, "کتاب به سبد خرید اضافه شد.", extra_tags="cart-added")
    next_url = request.POST.get("next", "")
    if not request.user.is_authenticated:
        return redirect(f"{reverse('register')}?next=/cart/")
    if next_url.startswith("/") and url_has_allowed_host_and_scheme(next_url, {request.get_host()}, require_https=request.is_secure()):
        return redirect(next_url)
    return redirect("cart")

@require_POST
def cart_update(request, book_id):
    cart = request.session.get("cart", {})
    if not isinstance(cart, dict):
        cart = {}
    book = get_object_or_404(Book, pk=book_id)
    try:
        quantity = int(request.POST.get("quantity", 1))
    except (TypeError, ValueError):
        quantity = 1
    if quantity > 0 and str(book_id) not in cart and len(cart) >= MAX_CART_LINES:
        messages.warning(request, "سبد خرید به سقف تعداد اقلام رسیده است.")
        return redirect("cart")
    if quantity < 1 or book.stock < 1:
        cart.pop(str(book_id), None)
        if book.stock < 1 and quantity > 0:
            messages.warning(request, "این کتاب ناموجود شده و از سبد خرید حذف شد.")
    else:
        cart[str(book_id)] = min(quantity, book.stock, MAX_LINE_QUANTITY)
        if quantity > book.stock:
            messages.warning(request, f"تعداد «{book.title}» با موجودی فعلی به {book.stock} کاهش یافت.")
    request.session["cart"] = cart
    return redirect("cart")

@require_POST
def cart_remove(request, book_id):
    cart = request.session.get("cart", {})
    if isinstance(cart, dict):
        cart.pop(str(book_id), None)
    request.session["cart"] = cart
    return redirect("cart")

@never_cache
@require_http_methods(["GET", "POST"])
@login_required(login_url="register")
def checkout(request):
    mobile = VerifiedMobile.objects.filter(user=request.user).first()
    if not mobile:
        return redirect(f"{reverse('mobile_login')}?next={reverse('checkout')}")
    checkout_key = request.POST.get("checkout_key", "")
    if request.method == "POST" and len(checkout_key) == 64:
        existing_id = Order.objects.filter(user=request.user, checkout_key=checkout_key).values_list("pk", flat=True).first()
        if existing_id:
            request.session["last_order_id"] = existing_id
            return redirect("order_confirmation")
    lines, subtotal = _cart_lines(request)
    notice = request.session.pop("cart_notice", None)
    if notice:
        messages.warning(request, notice)
    if not lines:
        messages.info(request, "سبد خرید شما خالی است.")
        return redirect("book_list")
    store_settings = StoreSetting.load()
    if not request.session.get("checkout_key"):
        request.session["checkout_key"] = secrets.token_hex(32)
    latest, delivery = customer_order_details(request.user)
    initial = {
        "phone": "0" + mobile.phone[-10:],
        "customer_name": latest.customer_name if latest else request.user.get_full_name(),
        "email": latest.email if latest else request.user.email,
        "address": delivery.address if delivery else "",
        "postal_code": delivery.postal_code if delivery else "",
    }
    form = CheckoutForm(request.POST or None, initial=initial)
    form.fields["phone"].disabled = True
    extras_form = CheckoutExtrasForm(request.POST or None, initial={"use_wallet": request.user.is_authenticated})
    wallet = WalletAccount.objects.filter(user=request.user).first() if request.user.is_authenticated else None

    def render_checkout():
        return render(request, "store/checkout.html", {
            "form": form, "extras_form": extras_form, "lines": lines, "subtotal": subtotal,
            "checkout_key": request.session["checkout_key"],
            "wallet_balance": wallet.balance if wallet else 0,
            "postal_credit": CHECKOUT_CREDIT,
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
                return redirect("order_confirmation")
            if Order.objects.filter(user=request.user, status="pending", checkout_key__isnull=False).count() >= 3:
                form.add_error(None, "حداکثر سه سفارش پرداخت‌نشده می‌توانید داشته باشید.")
                return render_checkout()
            cart = request.session.get("cart", {})
            cart_ids = [int(key) for key in cart if str(key).isdigit()]
            locked_books = {book.pk: book for book in Book.objects.select_for_update().filter(pk__in=cart_ids).order_by("pk")}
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
                if quantity < 1 or quantity > book.stock:
                    unavailable.append(f"موجودی «{book.title}» تغییر کرده است (موجودی فعلی: {book.stock}).")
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
            weight_grams = sum(line["book"].weight_grams * line["quantity"] for line in locked_lines)
            extra_kilos = max(0, (weight_grams - 1000 + 999) // 1000) if order.shipping_method in ("post_insured", "post_standard") else 0
            shipping_cost = rate.price + extra_kilos * rate.per_kg_cost
            if subtotal >= store_settings.free_shipping_threshold and store_settings.free_shipping_threshold > 0:
                shipping_cost = 0
                order.customer_note = (order.customer_note + "\n" if order.customer_note else "") + "ارسال رایگان (خرید بالای سقف تعیین‌شده)"
            order.shipping_cost = shipping_cost
            order.postal_credit = CHECKOUT_CREDIT

            if request.user.is_authenticated and extras_form.cleaned_data["use_wallet"]:
                wallet = WalletAccount.objects.select_for_update().filter(user=request.user).first()
            wallet_available = wallet.balance if wallet and extras_form.cleaned_data["use_wallet"] else 0
            order.wallet_amount = min(wallet_available, order.total - order.postal_credit)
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
                return redirect("order_confirmation")
            for line in locked_lines:
                OrderItem.objects.create(order=order, book=line["book"], title_snapshot=line["book"].title, unit_price=line["book"].current_price, quantity=line["quantity"])
            if order.wallet_amount and wallet:
                wallet.balance -= order.wallet_amount
                wallet.save(update_fields=["balance", "updated_at"])
                WalletTransaction.objects.create(
                    user=request.user, order=order, kind="order_payment", direction="debit",
                    amount=order.wallet_amount, status="posted", note=f"پرداخت سفارش {order.tracking_code}",
                    processed_at=timezone.now(),
                )
            # کسر موجودی رزروشدهٔ هر کتاب هنگام ثبت سفارش تا فروش بی‌از رخ ندهد
            for line in locked_lines:
                book = line["book"]
                book.stock = max(0, book.stock - line["quantity"])
            Book.objects.bulk_update([line["book"] for line in locked_lines], ["stock"], batch_size=100)
            notify_order_status(order)

        request.session["cart"] = {}
        request.session.pop("checkout_key", None)
        request.session["last_order_id"] = order.id
        if not order.remaining_payment:
            messages.success(request, "سفارش ثبت و تسویه شد.")
        return redirect("order_confirmation")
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
    from .sep import configured
    order_id=request.session.get("last_order_id")
    order=Order.objects.filter(pk=order_id).filter(Q(user_id=request.user.pk) | Q(user__isnull=True)).prefetch_related("items").first() if order_id else None
    return render(request,"store/order_confirmation.html",{"order":order, "sep_enabled": configured()})

@never_cache
@require_http_methods(["GET", "POST"])
def order_lookup(request):
    order=None; error=""
    code=request.POST.get("code", "")[:64].strip().upper(); phone=normalize_phone(request.POST.get("phone", "")[:40])
    if code and phone:
        order=Order.objects.filter(tracking_code=code,phone=phone).prefetch_related("items").first()
        if not order: error="سفارشی با این کد و شماره تماس پیدا نشد."
    return render(request,"store/order_lookup.html",{"order":order,"error":error})

def article_list(request):
    articles=Article.objects.filter(published=True).prefetch_related("topics")
    if not _is_diamond(request.user):
        articles = articles.filter(premium=False)
    topic=request.GET.get("topic","")
    topic_id = _filter_number(topic)
    if topic_id is not None:
        articles = articles.filter(topics__id=topic_id)
    from .models import SummaryTopic
    return render(request,"store/article_list.html",{"articles":articles.distinct(),"topics":SummaryTopic.objects.all(),"selected_topic":topic})
def _is_diamond(user): return user.is_authenticated and Membership.objects.filter(user=user,active=True,expires_at__gt=timezone.now()).exists()
def article_detail(request,slug):
    articles = Article.objects.filter(published=True)
    if not _is_diamond(request.user):
        articles = articles.filter(premium=False)
    article = get_object_or_404(articles, slug=slug)
    return render(request, "store/article_detail.html", {"article": article})

def faq(request):
    questions = [
        ("چطور بدون عضویت سفارش ثبت کنم؟", "کتاب‌ها را به سبد خرید اضافه کنید و در تسویه‌حساب، اطلاعات تماس و نشانی را وارد کنید؛ ساخت حساب کاربری الزامی نیست."),
        ("چه زمانی سفارش ارسال می‌شود؟", "آماده‌سازی معمولاً ۲ تا ۳ روز کاری زمان می‌برد. زمان نهایی ارسال به روش انتخابی و وضعیت موجودی بستگی دارد."),
        ("چطور موجودی کتاب را استعلام کنم؟", "برای استعلام موجودی و قیمت به‌روز از راه‌های تماس یا تیکت پشتیبانی استفاده کنید."),
        ("شرایط مرجوعی چیست؟", "برای مغایرت یا عیب فیزیکی کتاب، حداکثر تا ۱۰ روز پس از دریافت سفارش درخواست مرجوعی ثبت کنید."),
        ("عضویت الماسی چه دسترسی‌ای می‌دهد؟", "اشتراک فعال، دسترسی به خلاصه‌های ویژهٔ کتاب‌های غیرداستانی را فراهم می‌کند؛ خلاصه‌های رایگان نیز برای همه در دسترس‌اند."),
        ("پرداخت آنلاین فعال است؟", "ثبت سفارش در این نسخه فعال است؛ برای پرداخت آنلاین باید درگاه رسمی فروشگاه پیکربندی شود."),
    ]
    return render(request, "store/faq.html", {"questions": questions})

def about(request): return render(request, "store/about.html")
def terms(request): return render(request, "store/terms.html")
def privacy(request): return render(request, "store/privacy.html")
def podcast(request):
    from .models import PodcastEpisode, SummaryTopic
    return render(request, "store/podcast.html", {"topics": SummaryTopic.objects.all(), "episodes": PodcastEpisode.objects.filter(published=True).select_related("topic")})

def recent_dispatch_pages():
    today = timezone.localdate()
    return PostalDispatchPage.objects.filter(dispatch_date__range=(today - timedelta(days=6), today))


def postal_dispatch_image(request, pk):
    page = get_object_or_404(recent_dispatch_pages(), pk=pk)
    response = HttpResponse(page.image, content_type="image/jpeg")
    response["Cache-Control"] = "private, no-store"
    return response


@never_cache
@require_http_methods(["GET", "POST"])
def postal_tracking(request):
    code = request.POST.get("code", "").strip()
    events = None
    error = ""
    if request.method == "POST":
        if not request.user.is_authenticated:
            return redirect(f"{reverse('login')}?next={reverse('postal_tracking')}")
        code = code.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
        try:
            request_id = UUID(request.POST.get("request_id", ""))
        except ValueError:
            request_id = None
        if not (1 <= len(code) <= 40 and code.isascii() and code.isdecimal()):
            error = "کد رهگیری را فقط با ارقام وارد کنید."
        elif not request_id:
            error = "فرم استعلام منقضی شده است. دوباره تلاش کنید."
        else:
            with transaction.atomic():
                wallet, _ = WalletAccount.objects.select_for_update().get_or_create(user=request.user)
                if WalletTransaction.objects.filter(user=request.user, postal_request_id=request_id).exists():
                    error = "این درخواست قبلاً پردازش شده است."
                elif wallet.balance < LOOKUP_PRICE:
                    error = "موجودی کیف پول برای استعلام کافی نیست."
                else:
                    events = fetch_postal_events(code)
                    if events:
                        wallet.balance -= LOOKUP_PRICE
                        wallet.save(update_fields=["balance", "updated_at"])
                        WalletTransaction.objects.create(
                            user=request.user, kind="postal_lookup", direction="debit",
                            amount=LOOKUP_PRICE, status="posted", processed_at=timezone.now(),
                            postal_request_id=request_id,
                        )
                    elif events is None:
                        error = "استعلام آنلاین فعلاً در دسترس نیست."
                    else:
                        error = "هنوز رویدادی برای این کد در پاسخ سامانه ثبت نشده است."
    days = list(recent_dispatch_pages().order_by("-dispatch_date").values_list("dispatch_date", flat=True).distinct())
    selected_day = next((day for day in days if day.isoformat() == request.GET.get("day")), days[0] if days else None)
    pages = recent_dispatch_pages().filter(dispatch_date=selected_day).values_list("pk", flat=True)
    dispatch_page = Paginator(pages, 1).get_page(request.GET.get("sheet"))
    return render(request, "store/postal_tracking.html", {
        "events": events, "error": error, "code": code, "days": days, "selected_day": selected_day,
        "dispatch_page": dispatch_page, "request_id": uuid4(), "lookup_price": LOOKUP_PRICE,
    })

@login_required
def ticket_list(request):
    form=TicketForm(request.POST or None)
    if request.method=="POST" and form.is_valid():
        ticket=form.save(commit=False); ticket.user=request.user; ticket.save(); messages.success(request,"تیکت شما ثبت شد."); return redirect("tickets")
    return render(request,"store/tickets.html",{"tickets":SupportTicket.objects.filter(user=request.user).order_by("-pk")[:50],"form":form})

def return_policy(request): return render(request,"store/return_policy.html")
@transaction.atomic
def return_request(request):
    form=ReturnRequestForm(request.POST or None)
    if request.method=="POST" and form.is_valid():
        order=Order.objects.select_for_update().filter(tracking_code=form.cleaned_data["tracking_code"].strip().upper(),phone=normalize_phone(form.cleaned_data["phone"])).first()
        if not order:
            form.add_error(None,"سفارشی با این کد و شماره موبایل پیدا نشد.")
        elif order.received_at and (timezone.now()-order.received_at).days>10:
            form.add_error(None,"مهلت ثبت درخواست مرجوعی (۱۰ روز پس از ثبت) گذشته است.")
        elif ReturnRequest.objects.filter(order=order, approved=False).exists():
            form.add_error(None, "درخواست مرجوعی این سفارش در حال بررسی است.")
        else:
            ReturnRequest.objects.create(order=order,reason=form.cleaned_data["reason"])
            messages.success(request,"درخواست مرجوعی ثبت شد تا پشتیبانی بررسی کند.")
            return redirect("return_request")
    return render(request,"store/return_request.html",{"form":form})

def shipping_info(request): return render(request,"store/shipping.html")
def contact(request): return render(request,"store/contact.html")
def customer_order_details(user):
    history = Order.objects.filter(user=user).order_by("-created_at", "-pk")
    return history.first(), history.exclude(address="").first()


@login_required
def account(request):
    orders = Order.objects.filter(user=request.user).prefetch_related("items")
    latest, delivery = customer_order_details(request.user)
    wallet, _ = WalletAccount.objects.get_or_create(user=request.user)
    return render(request, "store/account.html", {
        "orders": orders, "wallet": wallet, "latest": latest, "delivery": delivery,
        "mobile": VerifiedMobile.objects.filter(user=request.user).first(),
    })
def pledge(request):
    return render(request, "store/pledge.html")


def bank_accounts(request):
    accounts = [
        {"bank": "بانک ملت", "owner": "کتابفروشی کباب و کتاب", "number": "—", "sheba": "—"},
        {"bank": "بانک صادرات", "owner": "کتابفروشی کباب و کتاب", "number": "—", "sheba": "—"},
    ]
    return render(request, "store/bank_accounts.html", {"accounts": accounts})











