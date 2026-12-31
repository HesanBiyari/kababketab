from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Prefetch
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_http_methods, require_safe

from .models import Book, PersonalShelf, PersonalShelfBook
from .templatetags.fa import fa_digits
from .views import MAX_CART_LINES


class ShelfNameForm(forms.Form):
    name = forms.CharField(
        label="نام قفسه", max_length=PersonalShelf.NAME_LIMIT,
        error_messages={
            "required": "نام قفسه را وارد کنید.",
            "max_length": "نام قفسه باید حداکثر ۶۰ نویسه باشد.",
            "null_characters_not_allowed": "نام قفسه نامعتبر است.",
        },
    )


def _lock_owner(user):
    # Serialize slot allocation and cross-shelf moves for this owner.
    get_user_model().objects.select_for_update().values_list("pk", flat=True).get(pk=user.pk)


def _free_slot(rows, capacity):
    occupied = set(rows.values_list("slot", flat=True))
    return next((slot for slot in range(1, capacity + 1) if slot not in occupied), None)


def _create_shelf(request, shelves):
    form = ShelfNameForm(request.POST)
    if not form.is_valid():
        messages.error(request, form.errors["name"][0])
        return None
    slot = _free_slot(shelves, PersonalShelf.CAPACITY)
    if slot is None:
        messages.warning(request, "کتابخانهٔ شما به سقف ۳ قفسه رسیده است.")
        return None
    return shelves.create(owner=request.user, name=form.cleaned_data["name"], slot=slot)


def _put_book(request, shelf, book_id, entry=None):
    if shelf.entries.filter(book_id=book_id).exists():
        messages.info(request, "این کتاب از قبل در قفسهٔ مقصد هست.")
        return False
    slot = _free_slot(shelf.entries, PersonalShelfBook.CAPACITY)
    if slot is None:
        messages.warning(request, "قفسهٔ مقصد پر است.")
        return False
    if entry is None:
        shelf.entries.create(book_id=book_id, slot=slot)
    else:
        entry.shelf = shelf
        entry.slot = slot
        entry.save(update_fields=["shelf", "slot"])
    return True


def _library_redirect(shelf=None):
    url = reverse("personal_library")
    return redirect(f"{url}#shelf-{shelf.pk}" if shelf else url)


@never_cache
@login_required(login_url="login")
@require_safe
def library(request):
    entries = PersonalShelfBook.objects.select_related("book__publisher")
    shelves = list(PersonalShelf.objects.filter(owner=request.user).prefetch_related(
        Prefetch("entries", queryset=entries, to_attr="books_on_shelf"),
    ))
    for shelf in shelves:
        shelf.remaining = PersonalShelfBook.CAPACITY - len(shelf.books_on_shelf)
        available = [
            item.book for item in shelf.books_on_shelf
            if item.book.stock and not item.book.is_signed
        ]
        shelf.has_available = bool(available)
        shelf.total = sum(book.current_price for book in available)
    return render(request, "store/library.html", {
        "shelves": shelves,
        "remaining_shelves": PersonalShelf.CAPACITY - len(shelves),
    })


@never_cache
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def add_to_library(request, book_id):
    book = get_object_or_404(Book.objects.public(), pk=book_id)
    shelves = PersonalShelf.objects.filter(owner=request.user)
    if request.method == "POST":
        with transaction.atomic():
            _lock_owner(request.user)
            if request.POST.get("action") == "create":
                shelf = _create_shelf(request, shelves)
            else:
                shelf = next(
                    (row for row in shelves if str(row.pk) == request.POST.get("shelf")), None,
                )
                if shelf is None:
                    raise Http404
            if shelf and _put_book(request, shelf, book.pk):
                messages.success(request, "کتاب به قفسه اضافه شد.")
                return _library_redirect(shelf)
        return redirect("library_add", book_id=book.pk)

    shelves = list(shelves.prefetch_related("entries"))
    for shelf in shelves:
        saved = list(shelf.entries.all())
        shelf.contains_book = any(entry.book_id == book.pk for entry in saved)
        shelf.remaining = PersonalShelfBook.CAPACITY - len(saved)
    return render(request, "store/library_add.html", {
        "picked_book": book,
        "shelves": shelves,
        "can_create": len(shelves) < PersonalShelf.CAPACITY,
    })


@never_cache
@login_required(login_url="login")
@require_POST
@transaction.atomic
def create_shelf(request):
    _lock_owner(request.user)
    shelf = _create_shelf(request, PersonalShelf.objects.filter(owner=request.user))
    if shelf:
        messages.success(request, "قفسه ساخته شد.")
    return _library_redirect(shelf)


@never_cache
@login_required(login_url="login")
@require_POST
def shelf_action(request, shelf_id):
    action = request.POST.get("action")
    shelves = PersonalShelf.objects.filter(owner=request.user)
    if action in {"cart_all", "cart_selected", "cart_one"}:
        shelf = get_object_or_404(shelves, pk=shelf_id)
        if request.catalog_mode:
            messages.info(request, "امکان خرید در حالت کاتالوگ غیرفعال است.")
            return _library_redirect(shelf)
        return _add_shelf_books_to_cart(request, shelf, action)

    with transaction.atomic():
        _lock_owner(request.user)
        shelf = get_object_or_404(shelves, pk=shelf_id)
        if action == "rename":
            form = ShelfNameForm(request.POST)
            if form.is_valid():
                shelf.name = form.cleaned_data["name"]
                shelf.save(update_fields=["name"])
                messages.success(request, "نام قفسه تغییر کرد.")
            else:
                messages.error(request, form.errors["name"][0])
        elif action == "delete":
            shelf.delete()
            messages.success(request, "قفسه حذف شد.")
            return _library_redirect()
        elif action in {"remove", "move"}:
            entry = next(
                (row for row in shelf.entries.all() if str(row.pk) == request.POST.get("entry")), None,
            )
            if entry is None:
                raise Http404
            if action == "remove":
                entry.delete()
                messages.success(request, "کتاب از قفسه برداشته شد.")
            else:
                target = next(
                    (row for row in shelves if str(row.pk) == request.POST.get("target")), None,
                )
                if target is None:
                    raise Http404
                if _put_book(request, target, entry.book_id, entry=entry):
                    messages.success(request, "کتاب منتقل شد.")
        else:
            return HttpResponseBadRequest("عملیات نامعتبر است.")
    return _library_redirect(shelf)


def _add_shelf_books_to_cart(request, shelf, action):
    entries = list(shelf.entries.select_related("book"))
    by_id = {str(entry.pk): entry for entry in entries}
    if action != "cart_all":
        requested = request.POST.getlist("selected") if action == "cart_selected" else [request.POST.get("entry")]
        if not requested:
            messages.info(request, "دست‌کم یک کتاب را انتخاب کنید.")
            return _library_redirect(shelf)
        if not set(requested).issubset(by_id):
            raise Http404
        entries = [entry for entry in entries if str(entry.pk) in requested]

    cart = request.session.get("cart", {})
    cart = cart.copy() if isinstance(cart, dict) else {}
    added = saved = unavailable = full = 0
    for entry in entries:
        book = entry.book
        key = str(book.pk)
        if book.is_signed or not book.stock:
            unavailable += 1
        elif key in cart:
            saved += 1
        elif len(cart) >= MAX_CART_LINES:
            full += 1
        else:
            cart[key] = 1
            added += 1

    if added:
        request.session["cart"] = cart
        messages.success(request, f"{fa_digits(added)} کتاب به سبد خرید اضافه شد.")
    if saved:
        messages.info(request, f"{fa_digits(saved)} کتاب از قبل در سبد خرید بود.")
    if unavailable:
        messages.warning(request, f"{fa_digits(unavailable)} کتاب فعلاً قابل خرید نیست.")
    if full:
        messages.warning(request, f"ظرفیت سبد خرید برای {fa_digits(full)} کتاب کافی نبود.")
    if not entries:
        messages.info(request, "این قفسه خالی است.")
    return _library_redirect(shelf)
