import csv
import io
import logging
import secrets
from collections import Counter
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin.models import LogEntry
from django.contrib.admin.utils import unquote
from django.contrib.contenttypes.models import ContentType
from django import forms
from datetime import timedelta
import hashlib
import json
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import BigIntegerField, Count, F, OuterRef, Prefetch, Q, Subquery, Sum, Value
from django.db.models.functions import Cast, Greatest
from django.http import FileResponse, Http404, HttpResponse, JsonResponse, QueryDict
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.template.response import TemplateResponse
from django.utils import formats, timezone
from django.utils.html import format_html, format_html_join
from django.utils.http import url_has_allowed_host_and_scheme
from django.urls import path, reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from .admin_auth import ADMIN_CAPTCHA_SESSION_KEY, ADMIN_PANEL_SESSION_KEY, CaptchaAdminAuthenticationForm
from .admin_dates import DispatchDateFilter, JalaliAdminDates, JalaliDateFilter, JalaliModelAdmin
from .local_dates import JalaliDateField, display_jalali, jalali_calendar_data, jalali_month_start, next_jalali_month
from .models import BotExcludedEdition, PersonalShelf, PersonalShelfBook
from .models import Article, Author, Book, BookShelf, BookShelfItem, Category, Order, OrderItem, PodcastEpisode, Publisher, ReturnRequest, Review, ShippingRate, StoreNavLink, StorePage, StoreSetting, SupportTicket, SummaryTopic, SupplierOffer, SupplierSource, WalletAccount, WalletTransaction
from .wallet_services import adjust_wallet_balance, process_wallet_transaction, settle_order_discounts
from .models import PostalDispatchMonth, PostalDispatchPage, SepPayment
from .postal_dispatch import render_dispatch_upload
from .order_export import build_order_workbook
from .sep import PAYMENT_GRACE
from .sms import iranian_mobile, notify_order_status, notify_support_reply
from .invoices import invoice_response
from .forms import AdminOrderForm, EDITABLE_ORDER_STATUSES
from .utils import _PERSIAN_DIGITS


@admin.register(SepPayment)
class SepPaymentAdmin(JalaliModelAdmin):
    list_display = ("order", "provider", "terminal", "amount", "state", "reference", "rrn", "created_at")
    list_filter = ("provider", "state")
    search_fields = ("order__tracking_code", "reference", "rrn")
    fields = list_display
    readonly_fields = list_display

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
from .book_csv_import import BookCSVImportError, MAX_CSV_BYTES, import_books_csv
from .book_cover_import import MAX_COVER_ZIP_BYTES, import_book_covers

logger = logging.getLogger(__name__)


def customer_order_search_query(term):
    fields = (
        "customer_name", "phone", "email", "address", "postal_code", "customer_note",
        "postal_tracking_code", "tracking_code", "shipping_method", "status",
        "user__username", "user__first_name", "user__last_name", "user__email",
        "items__title_snapshot", "items__book__title", "items__book__title_latin",
        "items__book__isbn", "items__book__code", "items__book__translator",
        "items__book__author__name", "items__book__publisher__name",
    )
    query = Q()
    for field in fields:
        query |= Q(**{f"{field}__icontains": term})
    return query

class BookStockFilter(admin.SimpleListFilter):
    title = "وضعیت موجودی"
    parameter_name = "availability"

    def lookups(self, request, model_admin):
        return (("available", "موجود در انبار"), ("unavailable", "ناموجود"))

    def queryset(self, request, queryset):
        if self.value() == "available":
            return queryset.filter(stock__gt=0)
        if self.value() == "unavailable":
            return queryset.filter(stock=0)
        return queryset


@admin.register(Book)
class BookAdmin(JalaliModelAdmin):
    change_list_template = "admin/store/book/change_list.html"
    change_form_template = "admin/store/book/change_form.html"
    exclude = ("diamonds_reward", "last_seen_on_iranketab_at", "consecutive_missed_runs", "last_iranketab_404_on",
               "last_stock_status_reason", "cover_download_attempts", "last_cover_attempt_at")
    list_display = ("cover_preview", "title", "product_id", "stock_status", "price", "sale_price", "stock", "category_names", "is_featured")
    list_display_links = ("cover_preview", "title")
    list_filter = ("is_featured", "publisher", "categories", BookStockFilter)
    search_fields = ("title", "title_latin", "isbn", "code", "author__name", "translator", "publisher__name", "categories__name")
    search_help_text = "عنوان، نویسنده، مترجم، ناشر، شابک یا کد کتاب"
    prepopulated_fields = {"slug": ("title",)}
    autocomplete_fields = ("author", "publisher", "categories")
    list_editable = ("price", "sale_price", "stock", "is_featured")
    list_per_page = 40
    inlines = []

    def get_urls(self):
        return [
            path("<int:object_id>/storefront/", self.admin_site.admin_view(self.storefront_view), name="store_book_storefront"),
            path("<int:object_id>/bot-sync/", self.admin_site.admin_view(self.set_bot_sync), name="store_book_bot_sync"),
        ] + super().get_urls()

    def view_on_site(self, obj):
        return reverse("admin:store_book_storefront", args=[obj.pk]) if not obj.is_signed else None

    def storefront_view(self, request, object_id):
        book = get_object_or_404(Book.objects.public(), pk=object_id)
        if not self.has_view_or_change_permission(request, book):
            raise PermissionDenied
        # The admin wrapper has already checked the authenticated staff session and captcha.
        if self.has_change_permission(request, book):
            request.session[ADMIN_PANEL_SESSION_KEY] = str(request.user.pk)
        return redirect(book.get_absolute_url())

    @transaction.atomic
    def set_bot_sync(self, request, object_id):
        if request.method != "POST":
            return HttpResponse(status=405, headers={"Allow": "POST"})
        book = get_object_or_404(Book.objects.public(), pk=object_id)
        # Match the access requirements of the storefront editing toolbar.
        if (request.session.get(ADMIN_PANEL_SESSION_KEY) != str(request.user.pk)
                or not self.has_change_permission(request, book)):
            raise PermissionDenied
        locked = request.POST.get("bot_sync_locked") == "on"
        if Book.objects.filter(pk=book.pk).exclude(bot_sync_locked=locked).update(bot_sync_locked=locked):
            book.bot_sync_locked = locked
            label = str(Book._meta.get_field("bot_sync_locked").verbose_name)
            self.log_change(request, book, [{"changed": {"fields": [label]}}])
        return redirect(book.get_absolute_url())

    def _exclude_deleted_editions(self, books):
        codes = books.filter(code__regex=r"^[0-9]{1,40}$").order_by().values_list("code", flat=True).distinct()
        BotExcludedEdition.objects.using(books.db).bulk_create(
            (BotExcludedEdition(code=code) for code in codes), ignore_conflicts=True,
            batch_size=500,
        )

    @transaction.atomic
    def delete_model(self, request, obj):
        self._exclude_deleted_editions(Book.objects.filter(pk=obj.pk))
        super().delete_model(request, obj)

    @transaction.atomic
    def delete_queryset(self, request, queryset):
        self._exclude_deleted_editions(queryset)
        super().delete_queryset(request, queryset)

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("categories")

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(request, extra_context)
        if hasattr(response, "context_data") and response.context_data and "cl" in response.context_data:
            cl = response.context_data["cl"]
            response.context_data["product_filters"] = [
                {"title": spec.title, "choices": list(spec.choices(cl))} for spec in cl.filter_specs
            ]
        return response

    @admin.display(description="جلد")
    def cover_preview(self, obj):
        if obj.cover_url:
            return format_html('<img class="kb-product-cover" src="{}" alt="" loading="lazy">', obj.cover_url)
        return format_html('<span class="kb-product-cover kb-cover-empty" aria-label="بدون جلد">{}</span>', "—")

    @admin.display(description="شناسه", ordering="pk")
    def product_id(self, obj):
        return obj.pk

    def save_model(self, request, obj, form, change):
        if "stock" in form.changed_data:
            obj.last_stock_status_reason = ""
        super().save_model(request, obj, form, change)

    @admin.display(description="موجودی", ordering="stock")
    def stock_status(self, obj):
        return format_html('<span class="kb-stock-status {}">{}</span>',
                           "available" if obj.stock else "unavailable",
                           "موجود در انبار" if obj.stock else "ناموجود")

    @admin.display(description="دسته‌ها")
    def category_names(self, obj):
        return "، ".join(category.name for category in obj.categories.all()) or "—"

class BookShelfItemInline(admin.TabularInline):
    model = BookShelfItem
    extra = 1
    autocomplete_fields = ("book",)
    fields = ("book", "position")

@admin.register(BookShelf)
class BookShelfAdmin(JalaliModelAdmin):
    list_display = ("title", "position", "is_active")
    list_editable = ("position", "is_active")
    search_fields = ("title", "kicker")
    inlines = (BookShelfItemInline,)

class SupplierOfferInline(admin.TabularInline):
    model = SupplierOffer
    extra = 0
    can_delete = False
    fields = ("source", "source_isbn", "regular_price", "sale_price", "stock", "checked_at", "product_url")
    readonly_fields = fields
    show_change_link = True
    max_num = 0

BookAdmin.inlines = [SupplierOfferInline]

@admin.register(Category)
class CategoryAdmin(JalaliModelAdmin):
    list_display = ("name", "parent", "slug")
    list_editable = ("slug",)
    search_fields = ("name", "slug", "parent__name")
    list_per_page = 40
    prepopulated_fields = {"slug": ("name",)}

@admin.register(StoreNavLink)
class StoreNavLinkAdmin(JalaliModelAdmin):
    list_display = ("label", "url", "position", "is_active")
    list_editable = ("position", "is_active")
    search_fields = ("label", "url")
    ordering = ("position", "pk")

@admin.register(StorePage)
class StorePageAdmin(JalaliModelAdmin):
    change_list_template = "admin/store/storepage/change_list.html"
    list_display = ("title", "position", "is_published", "show_in_nav")
    list_editable = ("position", "is_published", "show_in_nav")
    search_fields = ("title", "slug", "intro", "books__title")
    prepopulated_fields = {"slug": ("title",)}
    filter_horizontal = ("books",)
    list_per_page = 40

@admin.register(Publisher)
class PublisherAdmin(JalaliModelAdmin):
    show_facets = admin.ShowFacets.NEVER
    list_display = ("name", "show_on_homepage", "homepage_position", "discount_percent")
    list_editable = ("show_on_homepage", "homepage_position", "discount_percent")
    list_filter = ("show_on_homepage",)
    search_fields = ("name",)
    prepopulated_fields = {"slug": ("name",)}

@admin.register(Author)
class AuthorAdmin(JalaliModelAdmin):
    search_fields = ("name",)
    prepopulated_fields = {"slug": ("name",)}

@admin.register(Article)
class ArticleAdmin(JalaliModelAdmin):
    list_display = ("title", "premium", "published", "created_at")
    list_filter = ("premium", "published", "topics")
    prepopulated_fields = {"slug": ("title",)}
    filter_horizontal = ("topics",)

class OrderSearchDatesForm(forms.Form):
    start = JalaliDateField(label="از تاریخ شمسی", required=False)
    end = JalaliDateField(label="تا تاریخ شمسی", required=False)

    def clean(self):
        data = super().clean()
        start, end = data.get("start"), data.get("end")
        if start and end and start > end:
            self.add_error("end", "تاریخ پایان باید بعد از تاریخ شروع یا برابر آن باشد.")
        return data


class OrderExportForm(forms.Form):
    start = JalaliDateField(label="از تاریخ شمسی سفارش")
    end = JalaliDateField(label="تا تاریخ شمسی سفارش")

    def clean(self):
        values = super().clean()
        if values.get("start") and values.get("end") and values["start"] > values["end"]:
            self.add_error("end", "تاریخ پایان باید برابر یا بعد از تاریخ شروع باشد.")
        return values


def excel_response(orders):
    orders = orders.prefetch_related(
        Prefetch("items", queryset=OrderItem.objects.select_related("book").order_by("pk")),
    )
    return FileResponse(
        build_order_workbook(orders.iterator(chunk_size=200)),
        as_attachment=True,
        filename=f"orders-{timezone.localdate()}.xlsx",
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def render_postal_labels(request, orders, single_order=None):
    orders = orders.prefetch_related(
        Prefetch("items", queryset=OrderItem.objects.select_related("book__publisher").order_by("pk"))
    )
    return TemplateResponse(request, "admin/store_order_print.html", {
        "orders": orders,
        "single_order": single_order,
    })


@admin.register(Order)
class OrderAdmin(JalaliModelAdmin):
    form = AdminOrderForm
    change_form_template = "admin/store/order/change_form.html"
    change_list_template = "admin/store/order/change_list.html"
    list_display = ("order_label", "customer_preview", "order_created_at", "status_badge", "order_total", "quick_status", "row_actions")
    list_display_links = ("order_label",)
    search_fields = ("tracking_code", "postal_tracking_code", "customer_name", "phone", "email")
    search_help_text = "کد سفارش، کد رهگیری پستی، نام، موبایل یا ایمیل"
    actions = (
        "mark_ready", "mark_shipped", "mark_delivered", "mark_incomplete",
        "mark_price_difference", "mark_out_of_stock", "mark_ordered", "export_selected", "print_postal_labels",
    )
    list_per_page = 40
    list_filter = (JalaliDateFilter,)
    readonly_fields = ("tracking_code", "order_created_at", "subtotal", "coupon_discount", "wallet_amount")
    fieldsets = (
        ("اطلاعات سفارش", {"fields": ("tracking_code", "order_created_at", "status", "user")}),
        ("مشخصات خریدار", {"fields": ("customer_name", "phone", "email")}),
        ("ارسال و تحویل", {"fields": ("province", "city", "address", "postal_code", "postal_tracking_code")}),
        ("روش و هزینهٔ ارسال", {"fields": ("shipping_method", "shipping_cost")}),
        ("یادداشت مشتری", {"fields": ("customer_note",)}),
    )
    inlines = []

    def get_queryset(self, request):
        queryset = super().get_queryset(request).annotate(
            display_total=Greatest(Value(0), F("subtotal") - F("coupon_discount"))
            + Cast("shipping_cost", BigIntegerField()) + F("postal_credit"),
        )
        status = request.GET.get("status__exact")
        if status in dict(Order.STATUS):
            queryset = queryset.filter(status__in=[status, *(
                old for old, replacement in Order.LEGACY_STATUS.items() if replacement == status
            )])
        return queryset

    @admin.display(description="تاریخ ثبت", ordering="created_at")
    def order_created_at(self, order):
        return display_jalali(order.created_at)

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        if "user" in form.base_fields:
            form.base_fields["user"].label = "حساب مشتری"
        return form

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        if request.method == "POST" and object_id is not None:
            with transaction.atomic():
                order = self.get_object(request, unquote(object_id))
                if order:
                    Order.objects.select_for_update().filter(pk=order.pk).first()
                return super().changeform_view(request, object_id, form_url, extra_context)
        return super().changeform_view(request, object_id, form_url, extra_context)

    def get_readonly_fields(self, request, obj=None):
        if obj is not None and not can_edit_order_items(obj):
            return (*self.readonly_fields, "shipping_method", "shipping_cost")
        return self.readonly_fields

    def render_change_form(self, request, context, *args, obj=None, **kwargs):
        if obj:
            context["can_change_order_books"] = request.user.has_perm("store.change_book")
            context["order_items_locked"] = not can_edit_order_items(obj)
            if not context["order_items_locked"] and self.has_change_permission(request, obj):
                context["order_items_editable"] = True
                context["order_item_rows"] = obj.items.select_related("book").order_by("pk")
            paid_amount = obj.sep_payments.filter(state="paid").aggregate(amount=Sum("amount"))["amount"]
            context["bank_payment_toman"] = (paid_amount or 0) // 10
            context["order_history"] = LogEntry.objects.filter(
                content_type=ContentType.objects.get_for_model(obj),
                object_id=str(obj.pk),
            ).select_related("user").order_by("-action_time", "-pk")[:5]
            if obj.user_id:
                context["customer_order_count"] = self.get_queryset(request).filter(user_id=obj.user_id).count()
        return super().render_change_form(request, context, *args, obj=obj, **kwargs)

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(request, extra_context)
        context = getattr(response, "context_data", None)
        if not context or "cl" not in context:
            return response
        params = request.GET.copy()
        selected = params.pop("status__exact", [""])[-1]
        params.pop("p", None)
        counts = dict(super().get_queryset(request).order_by().values("status").annotate(n=Count("pk")).values_list("status", "n"))
        for old, replacement in Order.LEGACY_STATUS.items():
            counts[replacement] = counts.get(replacement, 0) + counts.pop(old, 0)
        tabs = []
        for value, label in [("", "همه"), *Order.STATUS]:
            query = params.copy()
            if value:
                query["status__exact"] = value
            tabs.append({
                "label": label,
                "count": counts.get(value, 0) if value else sum(counts.values()),
                "url": "?" + query.urlencode(),
                "current": value == selected,
            })
        context["order_status_tabs"] = tabs
        context["order_changelist_query"] = params.urlencode()
        for order in context["cl"].result_list:
            order.quick_status_allowed = self.has_change_permission(request, order)
        return response

    @admin.action(description="خروجی اکسل سفارش‌های انتخاب‌شده", permissions=["view"])
    def export_selected(self, request, queryset):
        return excel_response(queryset)

    @admin.action(description="چاپ برچسب پستی سفارش‌های انتخاب‌شده", permissions=["view"])
    def print_postal_labels(self, request, queryset):
        return render_postal_labels(request, queryset)

    @admin.display(description="سفارش", ordering="tracking_code")
    def order_label(self, order):
        return format_html(
            '<span class="kb-order-customer-name">{}</span><bdi class="kb-order-code">{}</bdi>',
            order.customer_name, order.tracking_code,
        )

    @admin.display(description="مشتری")
    def customer_preview(self, order):
        return format_html(
            '<a class="kb-order-action-btn kb-order-preview" href="{}" aria-haspopup="dialog" aria-label="{}" title="پیش‌نمایش اطلاعات مشتری">'
            '<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">'
            '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></svg></a>',
            reverse("admin:store-order-preview", args=[order.pk]),
            f"پیش‌نمایش اطلاعات مشتری، سفارش {order.tracking_code}",
        )

    @admin.display(description="وضعیت", ordering="status")
    def status_badge(self, order):
        return format_html('<span class="kb-order-badge" data-status="{}">{}</span>', order.status, order.get_status_display())

    @admin.display(description="مجموع", ordering="display_total")
    def order_total(self, order):
        return f"{formats.number_format(order.total, force_grouping=True)} تومان"

    @admin.display(description="عملیات")
    def row_actions(self, order):
        return format_html(
            '<div class="kb-order-row-actions">'
            '<a class="kb-order-action-btn" href="{}">چاپ فاکتور</a>'
            '<a class="kb-order-action-btn" href="{}" target="_blank" rel="noopener">برچسب پستی</a>'
            '</div>',
            reverse("admin:store-order-invoice", args=[order.pk]),
            reverse("admin:store-order-label", args=[order.pk]),
        )

    @admin.display(description="تغییر وضعیت سفارش")
    def quick_status(self, order):
        if not order.quick_status_allowed:
            return None
        form_id = f"kb-order-status-form-{order.pk}"
        displayed_status = Order.LEGACY_STATUS.get(order.status, order.status)
        options = format_html_join(
            "",
            '<option value="{}"{}>{}</option>',
            ((code, " disabled" if code == displayed_status else "", label) for code, label in Order.STATUS),
        )
        return format_html(
            '<div class="kb-order-status-control">'
            '<select name="status" form="{}" aria-label="{}" required>'
            '<option value="" selected disabled>انتخاب وضعیت</option>{}</select>'
            '<button type="submit" form="{}">ثبت</button>'
            '<label><input type="checkbox" name="skip_sms" value="1" form="{}"> بدون پیامک</label></div>',
            form_id, f"وضعیت جدید سفارش {order.tracking_code}", options, form_id, form_id,
        )

    def _bulk_fulfilment(self, request, queryset, status, allowed):
        with transaction.atomic():
            orders = list(Order.objects.select_for_update().filter(
                pk__in=queryset.values("pk"), status__in=allowed, stock_released=False,
            ).exclude(status=status).order_by("pk"))
            for order in orders:
                order.status = status
                fields = ["status"]
                if status == "delivered" and not order.received_at:
                    order.received_at = timezone.now()
                    fields.append("received_at")
                order.save(update_fields=fields)
                if status == "shipped":
                    notify_order_status(order)
                self.log_change(request, order, f"تغییر گروهی وضعیت به {order.get_status_display()}")
        self.message_user(request, f"وضعیت {len(orders)} سفارش واجد شرایط تغییر کرد.")

    @admin.action(description="علامت‌گذاری سفارش‌های قابل آماده‌سازی به‌عنوان آماده", permissions=["change"])
    def mark_ready(self, request, queryset):
        self._bulk_fulfilment(request, queryset, "ready", ("paid", "preparing"))

    @admin.action(description="علامت‌گذاری سفارش‌های آماده به‌عنوان ارسال‌شده", permissions=["change"])
    def mark_shipped(self, request, queryset):
        self._bulk_fulfilment(request, queryset, "shipped", ("ready",))

    @admin.action(description="تغییر وضعیت سفارش‌های ارسال‌شده به تکمیل‌شده", permissions=["change"])
    def mark_delivered(self, request, queryset):
        self._bulk_fulfilment(request, queryset, "delivered", ("shipped",))

    processing_statuses = ("paid", "preparing", "ready", "ordered", "price_difference", "out_of_stock", "incomplete")

    @admin.action(description="تغییر وضعیت به ناقص", permissions=["change"])
    def mark_incomplete(self, request, queryset):
        self._bulk_fulfilment(request, queryset, "incomplete", self.processing_statuses)

    @admin.action(description="تغییر وضعیت به اختلاف قیمت", permissions=["change"])
    def mark_price_difference(self, request, queryset):
        self._bulk_fulfilment(request, queryset, "price_difference", self.processing_statuses)

    @admin.action(description="تغییر وضعیت به ناموجود", permissions=["change"])
    def mark_out_of_stock(self, request, queryset):
        self._bulk_fulfilment(request, queryset, "out_of_stock", self.processing_statuses)

    @admin.action(description="تغییر وضعیت به سفارش داده‌شده", permissions=["change"])
    def mark_ordered(self, request, queryset):
        self._bulk_fulfilment(request, queryset, "ordered", self.processing_statuses)

    def set_order_status(self, request, order, status):
        with transaction.atomic():
            locked = Order.objects.select_for_update().get(pk=order.pk)
            if locked.status == status:
                self.message_user(request, f"وضعیت سفارش {locked.tracking_code} تغییری نکرد.")
                return
            locked.status = status
            fields = ["status"]
            if status == "delivered" and not locked.received_at:
                locked.received_at = timezone.now()
                fields.append("received_at")
            locked.save(update_fields=fields)
            settle_order_discounts(locked, status, request.user)
            if status in {"paid", "shipped"} and request.POST.get("skip_sms") != "1":
                notify_order_status(locked)
            self.log_change(request, locked, f"تغییر وضعیت به {locked.get_status_display()}")
        self.message_user(request, f"وضعیت سفارش {locked.tracking_code} به {locked.get_status_display()} تغییر کرد.")

    def save_model(self, request, obj, form, change):
        with transaction.atomic():
            previous = (
                Order.objects.select_for_update().values_list("status", flat=True).get(pk=obj.pk)
                if change else None
            )
            if not change:
                obj.sales_channel = "admin"
                obj.tracking_code = secrets.token_hex(8).upper()
                obj.subtotal = 0
            if obj.status == "delivered" and not obj.received_at:
                obj.received_at = timezone.now()
            super().save_model(request, obj, form, change)
            form.previous_order_status = previous

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        order = form.instance
        if form.previous_order_status != order.status:
            settle_order_discounts(order, order.status, request.user)
        if order.status in {"paid", "shipped"} and form.previous_order_status != order.status:
            notify_order_status(order)


def can_edit_order_items(order):
    if not order or order.status not in EDITABLE_ORDER_STATUSES:
        return False
    if order.status == "pending" and (
        order.wallet_amount or order.wallet_transactions.filter(status="pending").exists()
        or order.sep_payments.filter(state="paid").exists()
    ):
        return False
    return not order.sep_payments.filter(
        Q(state__in=("verifying", "review"))
        | Q(state__in=("starting", "issued"), created_at__gt=timezone.now() - PAYMENT_GRACE)
    ).exists()


def can_add_manual_order_items(order):
    return order is None or not order.pk or (
        order.sales_channel == "admin" and order.status == "pending" and can_edit_order_items(order)
    )


class OrderItemForm(forms.ModelForm):
    class Meta:
        model = OrderItem
        fields = ("book", "unit_price", "quantity")
        labels = {"book": "انتخاب کتاب"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "book" in self.fields and self.instance.pk and not self.instance.book_id:
            self.fields["book"].required = False


class OrderItemFormSet(forms.BaseInlineFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        changes = [form for form in self.forms if form.has_changed()]
        if not changes:
            return
        order = self.instance
        if self.data.get("status") not in EDITABLE_ORDER_STATUSES:
            raise ValidationError("تغییر اقلام را پیش از نهایی کردن سفارش ذخیره کنید.")
        if order.pk and not can_edit_order_items(order):
            raise ValidationError("ویرایش اقلام برای این سفارش در دسترس نیست.")
        if not order.pk and self.data.get("status") != "pending":
            raise ValidationError("سفارش جدیدِ دارای اقلام را ابتدا در وضعیت در انتظار پرداخت ثبت کنید.")

        stored_items = {item.pk: item for item in OrderItem.objects.filter(order=order)} if order.pk else {}
        subtotal = sum(item.line_total for item in stored_items.values())
        stock_delta = Counter()
        stock_changes = []
        item_ids = [form.instance.pk for form in self.forms if form.instance.pk]
        if len(item_ids) != len(set(item_ids)):
            raise ValidationError("هر قلم سفارش فقط یک بار قابل ویرایش است.")
        for form in changes:
            item = form.instance
            previous = stored_items.get(item.pk)
            if previous is None and (item.pk or self.max_num == 0 or not can_add_manual_order_items(order)):
                raise ValidationError("فقط اقلام ثبت‌شدهٔ همین سفارش قابل ویرایش‌اند.")
            if item.quantity < 1:
                raise ValidationError("تعداد هر کتاب باید دست‌کم یک باشد.")
            subtotal += item.line_total - (previous.line_total if previous else 0)
            if not order.stock_released and (previous is None or {"book", "quantity"} & set(form.changed_data)):
                stock_changes.append((item, previous))

        if subtotal > 2_147_483_647:
            raise ValidationError("جمع اقلام سفارش از حداکثر مبلغ مجاز بیشتر است.")
        book_ids = {
            line.book_id
            for item, previous in stock_changes
            for line in (item, previous)
            if line and line.book_id
        }
        books = {
            book.pk: book
            for book in Book.objects.select_for_update().filter(pk__in=book_ids).order_by("pk")
        }
        for item, previous in stock_changes:
            if previous and previous.book_id and previous.stock_reserved:
                stock_delta[previous.book_id] += previous.quantity
            book = books.get(item.book_id)
            item.stock_reserved = bool(book and book.has_counted_stock)
            if item.stock_reserved:
                stock_delta[book.pk] -= item.quantity
            elif book and not book.stock and (
                not previous or previous.book_id != book.pk or item.quantity > previous.quantity
            ):
                raise ValidationError("کتاب «%(title)s» ناموجود است.", params={"title": book.title})

        stock_updates = []
        for book in books.values():
            if book.has_counted_stock and stock_delta[book.pk]:
                book.stock += stock_delta[book.pk]
                if book.stock < 0:
                    raise ValidationError("موجودی «%(title)s» برای تعداد درخواستی کافی نیست.", params={"title": book.title})
                stock_updates.append(book)
        self.item_subtotal = subtotal
        self.stock_updates = stock_updates

    def set_book_snapshot(self, instance):
        book = instance.book
        instance.title_snapshot = book.title
        instance.list_price_snapshot = book.price
        instance.discount_snapshot = book.publisher.discount_percent if book.publisher_id else 0
        instance.publisher_snapshot = book.publisher.name if book.publisher_id else ""

    def save_new(self, form, commit=True):
        self.set_book_snapshot(form.instance)
        return super().save_new(form, commit)

    def save_existing(self, form, instance, commit=True):
        if "book" in form.changed_data:
            self.set_book_snapshot(instance)
        return super().save_existing(form, instance, commit)

    def save(self, commit=True):
        items = super().save(commit=commit)
        if items and commit:
            Book.objects.bulk_update(self.stock_updates, ["stock"])
            self.instance.subtotal = self.item_subtotal
            self.instance.save(update_fields=["subtotal"])
        return items


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    form = OrderItemForm
    formset = OrderItemFormSet
    autocomplete_fields = ("book",)
    verbose_name_plural = "اقلام سفارش"
    extra = 0
    can_delete = False
    fields = ("product", "book", "unit_price", "quantity", "line_total")
    readonly_fields = ("product", "line_total")

    def has_add_permission(self, request, obj=None):
        return (
            can_add_manual_order_items(obj)
            and (request.user.has_perm("store.view_book") or request.user.has_perm("store.change_book"))
            and super().has_add_permission(request, obj)
        )

    def get_fields(self, request, obj=None):
        product = "product_edit_link" if request.user.has_perm("store.change_book") else "product"
        if obj is not None and not can_edit_order_items(obj):
            return (product, "unit_price", "quantity", "line_total")
        if not request.user.has_perm("store.view_book") and not request.user.has_perm("store.change_book"):
            return (product, "unit_price", "quantity", "line_total")
        return (product, *self.fields[1:])

    def get_readonly_fields(self, request, obj=None):
        product = "product_edit_link" if request.user.has_perm("store.change_book") else "product"
        if obj is not None and not can_edit_order_items(obj):
            return (product, "unit_price", "quantity", "line_total")
        return (product, "line_total")

    @admin.display(description="محصول")
    def product(self, item):
        return render_to_string("admin/store/order/_product.html", {"item": item})

    @admin.display(description="محصول")
    def product_edit_link(self, item):
        return render_to_string("admin/store/order/_product.html", {"item": item, "can_change_order_books": True})

    @admin.display(description="مجموع")
    def line_total(self, item):
        if not item or not item.pk:
            return "—"
        return f"{formats.number_format(item.line_total, force_grouping=True)} تومان"

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("book")

OrderAdmin.inlines = [OrderItemInline]

class SupportTicketAdmin(JalaliModelAdmin):
    change_form_template = "admin/store/supportticket/conversation.html"
    list_display = ("subject", "customer_identity", "created_at", "conversation_status")
    list_select_related = ("user", "user__verifiedmobile")
    list_filter = ("closed", "created_at")
    search_fields = (
        "subject", "message", "reply", "user__username", "user__email",
        "user__first_name", "user__last_name", "user__verifiedmobile__phone",
    )
    fields = ("reply", "closed")

    def save_model(self, request, obj, form, change):
        # Django admin wraps the change form POST in a transaction.
        database = obj._state.db
        previous = SupportTicket.objects.using(database).select_for_update().values_list("reply", flat=True).get(pk=obj.pk)
        super().save_model(request, obj, form, change)
        if obj.reply.strip() and obj.reply.strip() != previous.strip():
            notify_support_reply(obj)

    @admin.display(description="نام و شمارهٔ مشتری")
    def customer_identity(self, conversation):
        user = conversation.user
        name = user.get_full_name()
        phone = getattr(getattr(user, "verifiedmobile", None), "phone", "")
        return " · ".join(filter(None, (name, phone))) or user.get_username()

    def render_change_form(self, request, context, *args, obj=None, **kwargs):
        if obj:
            user = obj.user
            context["customer_phone"] = getattr(getattr(user, "verifiedmobile", None), "phone", "")
            context["customer_label"] = self.customer_identity(obj)
            if request.user.has_perm("store.view_order") or request.user.has_perm("store.change_order"):
                orders = list(user.orders.prefetch_related("items").order_by("-created_at", "-pk")[:5])
                context["customer_orders"] = orders
                context["can_view_customer_orders"] = True
                if orders:
                    context["customer_label"] = user.get_full_name() or orders[0].customer_name or context["customer_label"]
        return super().render_change_form(request, context, *args, obj=obj, **kwargs)

    @admin.display(description="وضعیت گفت‌وگو")
    def conversation_status(self, conversation):
        if conversation.closed:
            return "بسته"
        return "پاسخ داده شده" if conversation.reply else "در انتظار پاسخ"

    def has_add_permission(self, request):
        return False

class ReturnRequestAdmin(JalaliModelAdmin):
    list_display = ("order", "created_at", "approved")
    list_filter = ("approved", "created_at")
    search_fields = ("order__tracking_code", "order__customer_name", "reason")
    list_editable = ("approved",)
    readonly_fields = ("order", "reason", "created_at")

@admin.register(Review)
class ReviewAdmin(JalaliModelAdmin):
    list_display = ("book", "user", "rating", "approved", "created_at")
    list_filter = ("approved",)
    search_fields = ("book__title", "body")
    list_select_related = ("book", "user")


for model in (OrderItem, SummaryTopic):
    admin.site.register(model, JalaliModelAdmin)

@admin.register(StoreSetting)
class StoreSettingAdmin(JalaliModelAdmin):
    list_display = ("announcement", "updated_at")
    autocomplete_fields = ("hero_book_1", "hero_book_2", "hero_book_3", "homepage_bestsellers")
    fieldsets = (
        ("چیدمان صفحهٔ اصلی", {
            "fields": ("hero_book_1", "hero_book_2", "hero_book_3", "homepage_bestsellers"),
            "description": "کتاب‌های بنر را به ترتیب انتخاب کنید. جای خالی بنر خودکار پر می‌شود. بدون انتخاب پرفروش‌ها، رتبه‌بندی واقعی فروش نمایش داده می‌شود. حداکثر هشت کتاب در ویترین پرفروش‌ها دیده می‌شود.",
        }),
        ("اعلان سایت", {"fields": ("announcement",), "description": "خالی باشد نمایش داده نمی‌شود"}),
        ("نوار خبری صفحهٔ اصلی", {
            "fields": ("homepage_ticker_enabled", "homepage_ticker_text", "homepage_ticker_speed"),
        }),
        ("گروه‌بندی آثار", {"fields": ("work_grouping_enabled",), "description": "فعال یا غیرفعال‌سازی نمایش همه نسخه‌های یک اثر در یک صفحه مشترک بدون نیاز به راه‌اندازی مجدد سرور."}),
    )
    def has_add_permission(self, request): return False
    def has_delete_permission(self, request, obj=None): return False


class CatalogModeForm(forms.ModelForm):
    class Meta:
        model = StoreSetting
        fields = ("catalog_mode",)
        help_texts = {"catalog_mode": "قیمت و امکان خرید فقط برای کارکنانی نمایش داده می‌شود که وارد حساب مدیریتی شده‌اند."}


class MaintenanceSettingsForm(forms.ModelForm):
    class Meta:
        model = StoreSetting
        fields = ("maintenance_enabled", "maintenance_roles", "maintenance_bypass_key",
                  "maintenance_admin_notice", "maintenance_page", "maintenance_logo", "maintenance_message")
        widgets = {
            "maintenance_roles": forms.CheckboxSelectMultiple,
            "maintenance_bypass_key": forms.PasswordInput(render_value=True),
            "maintenance_message": forms.Textarea(attrs={"rows": 4}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["maintenance_page"].queryset = StorePage.objects.filter(is_published=True)

    def clean_maintenance_bypass_key(self):
        key = self.cleaned_data["maintenance_bypass_key"]
        import re
        if key and not re.fullmatch(r"[A-Za-z0-9_-]{6,128}", key):
            raise forms.ValidationError("کلید باید ۶ تا ۱۲۸ حرف لاتین، عدد، خط تیره یا زیرخط باشد.")
        return key

    def clean_maintenance_logo(self):
        from urllib.parse import urlsplit
        logo = self.cleaned_data["maintenance_logo"].strip()
        try:
            parts = urlsplit(logo)
        except ValueError:
            raise forms.ValidationError("نشانی لوگو معتبر نیست.")
        if "\\" in logo or any(ord(char) < 32 for char in logo):
            raise forms.ValidationError("نشانی لوگو معتبر نیست.")
        if logo and not ((logo.startswith("/") and not logo.startswith("//") and not parts.netloc)
                         or (parts.scheme == "https" and parts.netloc)):
            raise forms.ValidationError("مسیر داخلی یا نشانی HTTPS وارد کنید.")
        return logo

admin.site.register(SupportTicket, SupportTicketAdmin)
admin.site.register(ReturnRequest, ReturnRequestAdmin)

@admin.register(WalletAccount)
class WalletAccountAdmin(JalaliModelAdmin):
    change_form_template = "admin/store/walletaccount/change_form.html"
    list_display = ("customer_name", "customer_phone", "customer_email", "balance", "updated_at")
    search_fields = ("user__username", "user__first_name", "user__last_name", "user__email",
                     "user__verifiedmobile__phone", "user__orders__customer_name", "user__orders__phone")
    readonly_fields = ("customer_name", "customer_phone", "customer_email", "user", "balance", "created_at", "updated_at")
    fields = readonly_fields

    def has_add_permission(self, request): return False

    def get_queryset(self, request):
        orders = Order.objects.filter(user_id=OuterRef("user_id")).order_by("-created_at", "-pk")
        return super().get_queryset(request).select_related("user", "user__verifiedmobile").annotate(
            order_name=Subquery(orders.exclude(customer_name="").values("customer_name")[:1]),
            order_phone=Subquery(orders.exclude(phone="").values("phone")[:1]),
            order_email=Subquery(orders.exclude(email="").values("email")[:1]),
        )

    @admin.display(description="نام و نام خانوادگی")
    def customer_name(self, wallet):
        return wallet.user.get_full_name() or wallet.order_name or "—"

    @admin.display(description="شماره موبایل")
    def customer_phone(self, wallet):
        mobile = getattr(wallet.user, "verifiedmobile", None)
        if mobile:
            return "0" + mobile.phone[-10:]
        legacy = wallet.user.username.removeprefix("legacy-mobile-")
        return wallet.order_phone or ("0" + legacy if len(legacy) == 10 and legacy.isdecimal() else "—")

    @admin.display(description="ایمیل")
    def customer_email(self, wallet):
        return wallet.user.email or wallet.order_email or "—"

    def get_urls(self):
        return [
            path("<int:wallet_id>/adjust/", self.admin_site.admin_view(self.adjust),
                 name="store_walletaccount_adjust"),
            *super().get_urls(),
        ]

    def adjust(self, request, wallet_id):
        wallet = get_object_or_404(self.get_queryset(request), pk=wallet_id)
        if not self.has_change_permission(request, wallet):
            raise PermissionDenied
        change_url = reverse("admin:store_walletaccount_change", args=[wallet.pk])
        form = WalletAdjustmentForm(request.POST if request.method == "POST" else None,
                                    initial={"version": wallet.updated_at.isoformat()})
        if request.method == "POST" and form.is_valid():
            data = form.cleaned_data
            try:
                adjust_wallet_balance(wallet.pk, request.user, data["direction"], data["amount"], data["note"], data["version"])
            except ValidationError as error:
                wallet.refresh_from_db(fields=["balance", "updated_at"])
                form = WalletAdjustmentForm({**data, "version": wallet.updated_at.isoformat()})
                form.is_valid()
                form.add_error(None, error)
            else:
                self.message_user(request, "تغییر موجودی در گردش کیف پول ثبت شد.")
                return redirect(change_url)
        return TemplateResponse(request, "admin/store/walletaccount/adjust.html", {
            **self.admin_site.each_context(request), "title": "تغییر موجودی کیف پول", "form": form,
            "customer": self.customer_name(wallet), "phone": self.customer_phone(wallet),
            "wallet": wallet, "change_url": change_url,
        })


class WalletAdjustmentForm(forms.Form):
    direction = forms.ChoiceField(label="نوع تغییر", choices=WalletTransaction.DIRECTIONS)
    amount = forms.IntegerField(label="مبلغ (تومان)", min_value=1, max_value=2_147_483_647)
    note = forms.CharField(label="دلیل تغییر", max_length=240)
    version = forms.CharField(widget=forms.HiddenInput, max_length=40)

@admin.action(description="تأیید درخواست شارژ انتخاب‌شده", permissions=["change"])
def approve_wallet_topups(modeladmin, request, queryset):
    count = sum(bool(process_wallet_transaction(entry.pk, request.user, approve=True)) for entry in queryset.filter(status="pending", kind="topup"))
    modeladmin.message_user(request, f"{count} درخواست شارژ تأیید شد.")

@admin.action(description="رد درخواست شارژ انتخاب‌شده", permissions=["change"])
def reject_wallet_topups(modeladmin, request, queryset):
    count = sum(bool(process_wallet_transaction(entry.pk, request.user, approve=False)) for entry in queryset.filter(status="pending", kind="topup"))
    modeladmin.message_user(request, f"{count} درخواست شارژ رد شد.")

@admin.register(WalletTransaction)
class WalletTransactionAdmin(JalaliModelAdmin):
    list_display = ("user", "kind", "direction", "amount", "status", "created_at", "processed_by")
    list_filter = ("kind", "direction", "status", "created_at")
    search_fields = ("user__username", "user__first_name", "user__last_name", "user__email", "order__tracking_code", "note")
    readonly_fields = tuple(f.name for f in WalletTransaction._meta.fields)
    actions = (approve_wallet_topups, reject_wallet_topups)
    def has_add_permission(self, request): return False
    def has_delete_permission(self, request, obj=None): return False

@admin.register(SupplierSource)
class SupplierSourceAdmin(JalaliModelAdmin):
    list_display = ("name", "format", "enabled", "use_for_price", "use_for_stock", "update_store_prices", "priority", "last_sync_at", "last_sync_status")
    list_filter = ("enabled", "format", "update_store_prices", "use_for_price", "use_for_stock")
    search_fields = ("name", "slug", "feed_url")
    readonly_fields = ("last_sync_at", "last_sync_status", "last_sync_message")
    fieldsets = (
        ("مشخصات منبع", {"fields": ("name", "slug", "enabled")}),
        ("اتصال فید مجاز", {"fields": ("feed_url", "format", "token_env_var")}),
        ("سیاست مرجع", {"fields": ("use_for_price", "use_for_stock", "update_store_prices", "priority", "offer_ttl_hours")}),
        ("آخرین همگام‌سازی", {"fields": ("last_sync_at", "last_sync_status", "last_sync_message")}),
    )

@admin.register(SupplierOffer)
class SupplierOfferAdmin(JalaliModelAdmin):
    list_display = ("book", "source", "regular_price", "sale_price", "stock", "checked_at")
    list_filter = ("source",)
    search_fields = ("book__title", "book__isbn", "source_isbn")
    readonly_fields = ("checked_at",)
    list_per_page = 40

@admin.register(ShippingRate)
class ShippingRateAdmin(JalaliModelAdmin):
    list_display = ("code", "price", "postal_percent", "postal_increment", "active")
    list_editable = ("price", "postal_percent", "postal_increment", "active")
    fields = ("code", "price", "postal_percent", "postal_increment", "active")

@admin.register(PodcastEpisode)
class PodcastEpisodeAdmin(JalaliModelAdmin):
    list_display = ("title", "topic", "published", "created_at")
    list_filter = ("published", "topic")
    search_fields = ("title", "description")

admin.site.site_header = "مدیریت کباب و کتاب"
admin.site.site_title = "مدیریت فروشگاه"
admin.site.index_title = "مدیریت کتاب‌ها، سفارش‌ها و محتوا"

User = get_user_model()
try:
    admin.site.unregister(User)
except admin.sites.NotRegistered:
    pass

@admin.register(User)
class StoreUserAdmin(JalaliAdminDates, UserAdmin):
    list_display = ("username", "first_name", "last_name", "email", "is_staff", "is_active", "date_joined")
    search_fields = ("username", "first_name", "last_name", "email")
    list_filter = ("is_staff", "is_active", "date_joined")
    ordering = ("-date_joined",)

class PostalDispatchMonthForm(forms.ModelForm):
    def clean_month_start(self):
        day = self.cleaned_data["month_start"]
        return jalali_month_start(day)


@admin.register(PostalDispatchMonth)
class PostalDispatchMonthAdmin(JalaliModelAdmin):
    form = PostalDispatchMonthForm
    list_display = ("month_name", "archive_links")
    list_display_links = ("month_name",)

    @admin.display(description="پوشه", ordering="month_start")
    def month_name(self, month):
        return str(month)

    @admin.display(description="محتوای پوشه")
    def archive_links(self, month):
        filters = urlencode({"dispatch_date__gte": month.month_start, "dispatch_date__lt": next_jalali_month(month.month_start)})
        today = timezone.localdate()
        day = today if month.month_start <= today < next_jalali_month(month.month_start) else month.month_start
        initial = urlencode({"dispatch_date": day})
        return format_html('<a href="{}?{}">برگه‌ها و کدها</a> · <a href="{}?{}">افزودن به پوشه</a>',
                           reverse("admin:store_postaldispatchpage_changelist"), filters,
                           reverse("admin:store_postaldispatchpage_add"), initial)

    def get_readonly_fields(self, request, obj=None):
        return ("month_start", "archive_links") if obj else ()

    def has_delete_permission(self, request, obj=None):
        return False


class PostalDispatchUploadForm(forms.ModelForm):
    upload = forms.FileField(label="عکس یا فایل PDF", required=False)
    public_copy = forms.BooleanField(label="این نسخه برای انتشار عمومی آماده است و اطلاعات شخصی ندارد.")

    def clean_upload(self):
        upload = self.cleaned_data["upload"]
        return render_dispatch_upload(upload) if upload else []

    def clean_tracking_code(self):
        code = "".join(self.cleaned_data["tracking_code"].translate(_PERSIAN_DIGITS).split())
        if code and (not code.isascii() or not code.isdecimal()):
            raise forms.ValidationError("کد رهگیری را با رقم وارد کنید.")
        return code

    def clean_dispatch_date(self):
        day = self.cleaned_data["dispatch_date"]
        if day > timezone.localdate():
            raise forms.ValidationError("تاریخ ارسال نمی‌تواند بعد از امروز باشد.")
        return day

    def clean(self):
        cleaned = super().clean()
        if not self.errors and not (cleaned.get("upload") or cleaned.get("tracking_code")):
            raise forms.ValidationError("کد رهگیری، عکس یا فایل PDF وارد کنید.")
        return cleaned


@admin.register(PostalDispatchPage)
class PostalDispatchPageAdmin(JalaliModelAdmin):
    form = PostalDispatchUploadForm
    fields = ("dispatch_date", "tracking_code", "upload", "public_copy")
    list_display = ("dispatch_date", "tracking_code", "id")
    list_filter = (DispatchDateFilter,)
    search_fields = ("tracking_code",)

    def has_change_permission(self, request, obj=None):
        return False

    def has_view_permission(self, request, obj=None):
        return obj is None and super().has_view_permission(request, obj)

    def save_model(self, request, obj, form, change):
        images = form.cleaned_data["upload"]
        if images:
            obj.image = images[0]
        super().save_model(request, obj, form, change)
        PostalDispatchPage.objects.bulk_create(
            PostalDispatchPage(dispatch_date=obj.dispatch_date, image=image) for image in images[1:]
        )
        PostalDispatchMonth.objects.get_or_create(month_start=jalali_month_start(obj.dispatch_date))


class KababBookAdminSite(admin.AdminSite):
    site_header = "مدیریت کباب و کتاب"
    site_title = "مدیریت فروشگاه"
    index_title = "داشبورد فروشگاه"

    login_form = CaptchaAdminAuthenticationForm

    @property
    def login_template(self):
        return "admin/login_recaptcha.html" if settings.ADMIN_RECAPTCHA_ENABLED else None

    def has_permission(self, request):
        return super().has_permission(request) and (
            not settings.ADMIN_RECAPTCHA_ENABLED
            or request.session.get(ADMIN_CAPTCHA_SESSION_KEY) == str(request.user.pk)
        )

    def login(self, request, extra_context=None):
        context = dict(extra_context or {})
        if settings.ADMIN_RECAPTCHA_ENABLED:
            context.update(
                recaptcha_site_key=settings.ADMIN_RECAPTCHA_SITE_KEY if settings.ADMIN_RECAPTCHA_SECRET_KEY else "",
                recaptcha_origin=settings.ADMIN_RECAPTCHA_ORIGIN,
            )
        response = super().login(request, context)
        verified_user = getattr(request, "admin_login_user", None)
        if response.status_code == 302 and verified_user is not None and verified_user == str(request.user.pk):
            request.session[ADMIN_PANEL_SESSION_KEY] = verified_user
            if settings.ADMIN_RECAPTCHA_ENABLED:
                request.session[ADMIN_CAPTCHA_SESSION_KEY] = verified_user
        return response

    sections = (
        ("orders", "سفارشات و محصولات", {"Order", "ReturnRequest", "Book"}),
        ("catalog", "کتاب‌ها و صفحهٔ اصلی", {"BookShelf", "Category", "Publisher", "Author", "StorePage"}),
        ("customers", "مشتریان", {"WalletAccount", "WalletTransaction", "PersonalShelf"}),
        ("content", "محتوا و پشتیبانی", {"Article", "PodcastEpisode", "SummaryTopic", "SupportTicket", "Review", "PostalDispatchMonth", "PostalDispatchPage"}),
        ("inventory", "انبار و تأمین‌کننده‌ها", {"SupplierSource", "SupplierOffer"}),
        ("settings", "تنظیمات فروشگاه", {"StoreSetting", "ShippingRate", "StoreNavLink"}),
    )

    def each_context(self, request):
        context = super().each_context(request)
        config = getattr(request, "maintenance_settings", None)
        if config is None:
            config = StoreSetting.objects.filter(pk=1).first()
        match = request.resolver_match
        context["admin_dashboard_active"] = bool(match and match.url_name in {"index", "store-dashboard"})
        context["maintenance_notice"] = bool(config and config.maintenance_enabled and config.maintenance_admin_notice)
        return context

    def get_app_list(self, request, app_label=None):
        apps = super().get_app_list(request, app_label)
        store_models = next((app["models"] for app in apps if app["app_label"] == "store"), [])
        extra_links = {
            "orders": ("OrderSearch", "جست‌وجوی سفارش‌ها", "store-orders", "store.view_order"),
            "customers": ("CustomerSearch", "جست‌وجوی مشتریان", "store-customers", "store.view_order"),
            "inventory": ("SupplierSync", "همگام‌سازی تأمین‌کننده‌ها", "store-supplier-sync", "store.view_suppliersource"),
            "catalog": ("BookImport", "بارگذاری دستی CSV", "store-book-csv-import", "store.change_book"),
        }
        grouped = []
        used = set()
        for slug, title, model_names in self.sections:
            models = [model for model in store_models if model["object_name"] in model_names]
            if slug == "orders":
                order = {"Order": 0, "ReturnRequest": 1, "Book": 2}
                models.sort(key=lambda model: order.get(model["object_name"], 99))
                for model in models:
                    if model["object_name"] == "Book":
                        model["name"] = "محصولات"
                if app_label in (None, "store") and request.user.has_perm("store.change_book"):
                    models.append({"object_name": "BookImport", "name": "بارگذاری کتاب‌ها با CSV",
                                   "admin_url": reverse("admin:store-book-csv-import")})
            if slug == "settings" and app_label in (None, "store") and request.user.has_perm("store.change_storesetting"):
                models.append({"object_name": "MaintenanceSettings", "name": "حالت تعمیر و نگهداری",
                               "admin_url": reverse("admin:store-maintenance")})
                models.append({"object_name": "CatalogMode", "name": "حالت کاتالوگ",
                               "admin_url": reverse("admin:store-catalog-mode")})
            used.update(model_names)
            if slug == "orders":
                models.sort(key=lambda model: model["object_name"] != "Order")
            if slug == "settings":
                models = [{**model, "name": "پیکربندی عمومی"} if model["object_name"] == "StoreSetting" else model
                          for model in models]
            link = extra_links.get(slug)
            if link and app_label in (None, "store") and request.user.has_perm(link[3]):
                name, label, route, _ = link
                position = 1 if slug == "orders" and models and models[0]["object_name"] == "Order" else 0
                models.insert(position, {"object_name": name, "name": label, "admin_url": reverse(f"admin:{route}")})
            if slug == "orders" and app_label in (None, "store") and request.user.has_perm("store.view_order"):
                models.insert(1, {
                    "object_name": "OrderExport",
                    "name": "خروجی سفارشات",
                    "admin_url": reverse("admin:store-order-export"),
                })
            if slug == "catalog" and app_label in (None, "store") and request.user.is_superuser:
                models.append({"object_name": "CatalogBot", "name": "بات کاتالوگ", "admin_url": reverse("admin:store-catalog-bot")})
            if models:
                grouped.append(self.store_section(slug, title, models))
        remaining = [model for model in store_models if model["object_name"] not in used]
        if remaining:
            grouped.append(self.store_section("other", "سایر", remaining))
        for app in apps:
            if app["app_label"] == "auth":
                app["name"] = "مدیران پنل"
            if app["app_label"] != "store":
                grouped.append(app)
        match = request.resolver_match
        if match is None:
            return grouped
        route = match.url_name
        parent_path = self.navigation_parent(request)
        model_admin = getattr(match.func, "model_admin", None)
        for app in grouped:
            for model in app["models"]:
                target = model.get("admin_url") or model.get("add_url")
                model["active"] = bool(
                    target and target in {request.path, parent_path}
                    or model_admin and model_admin.model._meta.app_label == app["app_label"]
                    and model_admin.model._meta.object_name == model["object_name"]
                )
            app["active_model"] = any(model["active"] for model in app["models"])
            app["active"] = request.path == app["app_url"] or app["active_model"]
            if route == "app_list" and match.kwargs.get("app_label") == app["app_label"] and app["app_label"] != "store":
                app["active"] = True
        return grouped

    def navigation_parent(self, request):
        route = request.resolver_match.url_name
        routes = {
            "store-customer-detail": "store-customers",
            "store-customer-suggest": "store-customers",
            "store-book-suggest": "store_book_changelist",
            "store-book-csv-template": "store-book-csv-import",
            "store-catalog-bot-status": "store-catalog-bot",
            "auth_user_password_change": "auth_user_changelist",
        }
        if route in {"store-order-preview", "store-order-label", "store-order-invoice", "store-order-print"}:
            return reverse("admin:store_order_changelist")
        return reverse(f"admin:{routes[route]}") if route in routes else None

    def store_section(self, slug, title, models):
        return {
            "name": title, "app_label": "store", "has_module_perms": True, "models": models,
            "app_url": reverse("admin:store-section", args=[slug]),
        }

    def section_view(self, request, section):
        url = reverse("admin:store-section", args=[section])
        group = next((app for app in self.get_app_list(request, "store") if app["app_url"] == url), None)
        if group is None:
            raise Http404
        return TemplateResponse(request, "admin/store_section.html", {
            **self.each_context(request), "title": group["name"], "section_apps": [group],
        })

    def get_urls(self):
        custom_urls = [
            path("store/", self.admin_view(self.index), name="store-dashboard"),
            path("storefront/", self.admin_view(self.storefront_home), name="storefront"),
            path("store/catalog-mode/", self.admin_view(self.catalog_mode_view), name="store-catalog-mode"),
            path("store/maintenance/", self.admin_view(self.maintenance_view), name="store-maintenance"),
            path("store/section/<slug:section>/", self.admin_view(self.section_view), name="store-section"),
            path("store/customers/", self.admin_view(self.customer_list_view), name="store-customers"),
            path("store/customers/suggest/", self.admin_view(self.customer_suggestions_view), name="store-customer-suggest"),
            path("store/orders/", self.admin_view(self.order_search_view), name="store-orders"),
            path("store/books/suggest/", self.admin_view(self.book_suggestions_view), name="store-book-suggest"),
            path("store/orders/export/", self.admin_view(never_cache(self.export_orders_view)), name="store-order-export"),
            path("store/order/<int:order_id>/preview/", self.admin_view(never_cache(require_http_methods(["GET", "HEAD", "POST"])(self.preview_order_view))), name="store-order-preview"),
            path("store/order/<int:order_id>/label/", self.admin_view(never_cache(self.postal_label_view)), name="store-order-label"),

            path("store/order/<int:order_id>/invoice/", self.admin_view(self.order_invoice_view), name="store-order-invoice"),
            path("store/order/<int:order_id>/print/", self.admin_view(self.print_order_view), name="store-order-print"),
            path("store/customers/detail/", self.admin_view(self.customer_detail_view), name="store-customer-detail"),
            path("store/suppliers/sync/", self.admin_view(self.supplier_sync_view), name="store-supplier-sync"),
            path("store/catalog-bot/", self.admin_view(self.catalog_bot_view), name="store-catalog-bot"),
            path("store/catalog-bot/status.json", self.admin_view(never_cache(self.catalog_bot_status_json)), name="store-catalog-bot-status"),
            path("store/books/import-csv/", self.admin_view(self.book_csv_import_view), name="store-book-csv-import"),
            path("store/books/import-csv/template/", self.admin_view(self.book_csv_template_view), name="store-book-csv-template"),
        ]
        return custom_urls + super().get_urls()

    def storefront_home(self, request):
        if request.user.has_perm("store.change_book"):
            request.session[ADMIN_PANEL_SESSION_KEY] = str(request.user.pk)
        return redirect("home")

    def catalog_mode_view(self, request):
        if not request.user.has_perm("store.change_storesetting"):
            return self._permission_denied(request)
        config = StoreSetting.load()
        form = CatalogModeForm(request.POST if request.method == "POST" else None, instance=config)
        if request.method == "POST" and form.is_valid():
            form.save(commit=False).save(update_fields=["catalog_mode", "updated_at"])
            messages.success(request, "تنظیمات حالت کاتالوگ ذخیره شد.")
            return redirect("admin:store-catalog-mode")
        return TemplateResponse(request, "admin/store/catalog_mode.html", {
            **self.each_context(request), "title": "حالت کاتالوگ", "form": form,
        })

    def maintenance_view(self, request):
        if not request.user.has_perm("store.change_storesetting"):
            return self._permission_denied(request)
        config = StoreSetting.load()
        form = MaintenanceSettingsForm(request.POST if request.method == "POST" else None, instance=config)
        if request.method == "POST" and form.is_valid():
            form.save()
            messages.success(request, "تنظیمات حالت تعمیر و نگهداری ذخیره شد.")
            return redirect("admin:store-maintenance")
        return TemplateResponse(request, "admin/store/maintenance.html", {
            **self.each_context(request), "title": "حالت تعمیر و نگهداری", "form": form,
        })

    @transaction.atomic
    def catalog_bot_view(self, request):
        from .catalog_bot import CatalogBotForm, catalog_services
        from .models import CatalogBotJob, PublisherNameReport

        if not request.user.is_superuser:
            return self._permission_denied(request)
        if request.method == "POST" and "toggle_grouping" in request.POST:
            config = StoreSetting.load()
            target = request.POST.get("toggle_grouping")
            if target == "on":
                config.work_grouping_enabled = True
            elif target == "off":
                config.work_grouping_enabled = False
            else:
                config.work_grouping_enabled = None
            config.save(update_fields=["work_grouping_enabled", "updated_at"])
            label = "فعال" if config.work_grouping_enabled is True else ("غیرفعال" if config.work_grouping_enabled is False else "پیش‌فرض سرور")
            messages.success(request, f"گروه‌بندی نسخه‌های یک اثر روی حالت «{label}» ذخیره شد.")
            return redirect("admin:store-catalog-bot")
        if request.method == "POST":
            for action in ("resume", "stop", "pause"):
                if action in request.POST:
                    value = request.POST[action]
                    if not value.isdecimal() or len(value) > 18:
                        messages.error(request, "شناسهٔ اجرا معتبر نیست.")
                        return redirect("admin:store-catalog-bot")
        if request.method == "POST" and "pause" in request.POST:
            from .iran_live import NETWORK_MODES

            updated = CatalogBotJob.objects.filter(
                pk=int(request.POST["pause"]), status__in=["running", "queued"], mode__in=NETWORK_MODES
            ).update(status="paused", finished_at=timezone.now())
            if updated:
                messages.info(request, "اجرا پس از تکمیل بسته جاری با حفظ موقعیت متوقف می‌شود.")
            return redirect("admin:store-catalog-bot")
        if request.method == "POST" and "resume" in request.POST:
            from .iran_live import NETWORK_MODES

            with transaction.atomic():
                job = CatalogBotJob.objects.select_for_update().filter(
                    pk=int(request.POST["resume"]), mode__in=NETWORK_MODES, status__in=["failed", "paused"]).first()
                if job and (job.status == CatalogBotJob.Status.PAUSED or "total" not in job.summary or job.summary.get("checked", 0) < job.summary["total"]):
                    job.summary.pop("error", None)
                    job.status = "queued"
                    job.finished_at = None
                    job.save(update_fields=["summary", "status", "finished_at"])
                    messages.success(request, "درخواست ادامه از آخرین نقطه ذخیره در صف ثبت شد.")
            return redirect("admin:store-catalog-bot")
        if request.method == "POST" and "stop" in request.POST:
            from .iran_live import NETWORK_MODES

            CatalogBotJob.objects.filter(
                pk=int(request.POST["stop"]), status__in=["running", "queued", "paused"], mode__in=NETWORK_MODES
            ).update(status="failed", finished_at=timezone.now())
            messages.info(request, "اجرای زنده پس از پایان بسته جاری متوقف می‌شود.")
            return redirect("admin:store-catalog-bot")
        initial_mode = request.GET.get("mode", CatalogBotJob.Mode.LIVE_BOTH)
        if initial_mode not in CatalogBotForm.AVAILABLE_MODES:
            initial_mode = CatalogBotJob.Mode.LIVE_IMPORT
        form = CatalogBotForm(
            request.POST if request.method == "POST" else None,
            initial={"mode": initial_mode, "publisher": request.GET.get("publisher", "")[:160],
                     "codes": request.GET.get("codes", "")[:2000]},
        )
        if request.method == "POST" and form.is_valid():
            from .catalog_bot import lock_catalog_queue, publisher_key

            lock_catalog_queue()
            request_job = form.save(commit=False)
            pending = CatalogBotJob.objects.filter(
                status__in=(CatalogBotJob.Status.QUEUED, CatalogBotJob.Status.RUNNING),
                mode=request_job.mode,
                preview=request_job.preview,
            ).values_list("publisher", flat=True)
            if any(publisher_key(name) == publisher_key(request_job.publisher) for name in pending):
                messages.info(request, "درخواست مشابه در صف است یا در حال اجراست.")
            else:
                request_job.save()
                messages.success(request, "درخواست در صف بات ثبت شد.")
            return redirect("admin:store-catalog-bot")
        from .models import is_work_grouping_enabled
        config = StoreSetting.objects.filter(pk=1).only("work_grouping_enabled").first()
        worker, next_run = catalog_services()
        gaps = Book.objects.aggregate(
            covers=Count("pk", filter=Q(cover_url="")),
            descriptions=Count("pk", filter=Q(description="")),
            works=Count("pk", filter=Q(source_work_code="")),
        )
        return TemplateResponse(request, "admin/store/catalog_bot.html", {
            "gaps": gaps, "worker": worker, "next_run": next_run,
            "last_success": CatalogBotJob.objects.filter(
                status="done", preview=False, finished_at__isnull=False,
            ).order_by("-finished_at").values_list("finished_at", flat=True).first(),
            **self.each_context(request),
            "title": "بات کاتالوگ ایران‌کتاب",
            "form": form,
            "jobs": self.catalog_jobs(),
            "publisher_name_reports": Paginator(PublisherNameReport.objects.all(), 50).get_page(
                request.GET.get("publisher_reports_page")
            ),
            "active_jobs": CatalogBotJob.objects.filter(status__in=["queued", "running"]).count(),
            "paused_jobs": CatalogBotJob.objects.filter(status="paused").count(),
            "grouping_enabled": is_work_grouping_enabled(config),
            "grouping_override": config.work_grouping_enabled if config else None,
            "publishers": Publisher.objects.order_by("name").values_list("name", flat=True),
        })

    def catalog_jobs(self):
        from .iran_live import NETWORK_MODES
        from .models import CatalogBotJob

        labels = {
            "verified": "بررسی معتبر", "new_candidates": "نامزد ثبت",
            "prices": "قیمت", "stocks": "موجودی", "covers": "جلد",
            "descriptions": "معرفی", "work_links": "شناسه اثر",
            "unknown_stock": "موجودی نامشخص", "requests": "درخواست شبکه",
            "failed_batches": "بسته ناموفق", "skipped": "ردشده", "matched": "منطبق",
            "limit": "سقف بررسی", "seconds": "مدت پردازش (ثانیه)",
            "card_price_hits": "قیمت از فهرست", "detail_cache_hits": "صفحهٔ اثر از کش",
            "brakes": "توقف محافظتی", "quarantined": "کنارگذاشته‌شده",
        }
        jobs = list(CatalogBotJob.objects.order_by("-pk")[:30])
        for job in jobs:
            s = job.summary or {}
            job.has_known_total = bool(s.get("total") and "checked" in s and not s.get("phase"))
            running = job.status in {CatalogBotJob.Status.QUEUED, CatalogBotJob.Status.RUNNING}
            network = job.mode in NETWORK_MODES
            if job.has_known_total and running and s["checked"]:
                elapsed = (timezone.now() - job.created_at).total_seconds()
                job.eta_minutes = max(1, round(elapsed * (s["total"] - s["checked"]) / s["checked"] / 60))
            job.can_pause = network and running
            job.can_stop = network and (running or job.status == CatalogBotJob.Status.PAUSED)
            job.can_resume = network and (
                job.status == CatalogBotJob.Status.PAUSED
                or job.status == CatalogBotJob.Status.FAILED
                and ("total" not in s or s.get("checked", 0) < s["total"])
            )
            job.metrics = [(label, s[key]) for key, label in labels.items() if s.get(key) is not None]
        return jobs

    def catalog_bot_status_json(self, request):
        from django.http import JsonResponse
        from .models import CatalogBotJob

        if not request.user.is_superuser:
            return JsonResponse({"error": "forbidden"}, status=403)
        rows = []
        jobs = self.catalog_jobs()
        for job in jobs:
            s = job.summary or {}
            checked = int(s.get("checked") or 0)
            total = int(s.get("total") or 0)
            rows.append({
                "id": job.pk,
                "status": job.status,
                "status_label": job.get_status_display(),
                "mode": job.mode,
                "mode_label": job.get_mode_display(),
                "checked": checked,
                "total": total,
                "percent": round((checked * 100 / total), 1) if total > 0 else 0,
                "changed": int(s.get("changed") or 0),
                "updated": int(s.get("updated") or 0),
                "created": int(s.get("created") or 0),
                "unchanged": int(s.get("unchanged") or 0),
                "errors": int(s.get("errors") or 0),
                "warnings": int(s.get("warnings") or 0),
                "requests": int(s.get("requests") or 0),
                "seconds": s.get("seconds") or 0,
                "circuit_state": s.get("circuit_state") or "closed",
                "error": s.get("error") or "",
            })
        version = hashlib.sha256(json.dumps([
            (job.pk, job.status, job.summary, job.finished_at) for job in jobs
        ], sort_keys=True, default=str).encode()).hexdigest()
        data = {
            "active_jobs": CatalogBotJob.objects.filter(status__in=[CatalogBotJob.Status.QUEUED, CatalogBotJob.Status.RUNNING]).count(),
            "paused_jobs": CatalogBotJob.objects.filter(status=CatalogBotJob.Status.PAUSED).count(),
            "jobs": rows,
            "report_version": version,
        }
        if request.GET.get("version") != version:
            data["report_html"] = render_to_string(
                "admin/store/_catalog_jobs.html", {"jobs": jobs}, request=request,
            )
        return JsonResponse(data)

    def book_csv_import_view(self, request):
        if not request.user.has_perm("store.change_book"):
            return self._permission_denied(request)
        errors = []
        if request.method == "POST":
            uploaded_file = request.FILES.get("csv_file")
            cover_zip = request.FILES.get("cover_zip")
            price_stock_only = request.POST.get("import_mode") == "price_stock"
            if not uploaded_file and not cover_zip:
                errors = ["فایل CSV یا ZIP جلدها را انتخاب کنید."]
            elif uploaded_file and not uploaded_file.name.lower().endswith(".csv"):
                errors = ["فقط فایل با پسوند CSV پذیرفته می‌شود."]
            elif cover_zip and not cover_zip.name.lower().endswith(".zip"):
                errors = ["بستهٔ جلدها باید فایل ZIP باشد."]
            elif price_stock_only and (not uploaded_file or cover_zip):
                errors = ["برای به‌روزرسانی قیمت و موجودی فقط فایل CSV انتخاب کنید."]
            else:
                try:
                    with transaction.atomic():
                        result = import_books_csv(
                            uploaded_file, price_stock_only=price_stock_only,
                            preserve_existing_description=True, skip_invalid=True, unknown_as_unavailable=True,
                            approved_only=True,
                        ) if uploaded_file else None
                        covers = import_book_covers(cover_zip) if cover_zip else None
                except BookCSVImportError as exc:
                    errors = exc.errors
                except Exception as exc:
                    logger.error("Book CSV import failed (%s).", type(exc).__name__)
                    errors = ["ورود فایل انجام نشد. ساختار فایل و مقادیر را بررسی کنید؛ جزئیات فنی بدون داده‌های محرمانه در گزارش برنامه ثبت شد."]
                else:
                    if result is not None:
                        messages.success(request, f"ورود CSV انجام شد؛ {result['created']} کتاب تازه و {result['updated']} کتاب به‌روزشده.")
                        for issue in result.get("errors", []):
                            messages.warning(request, issue)
                        if result["skipped"]:
                            messages.info(request, f"{result['skipped']} ردیف ثبت نشد؛ تطبیق کتاب یا اطلاعات لازم برای ایجاد کتاب تازه کامل نبود.")
                    if covers is not None:
                        linked, unmatched = covers
                        messages.info(request, f"{linked} جلد به کتاب‌ها وصل شد. {unmatched} عکس ثبت نشد (کد منطبق نداشت یا عکس نامعتبر/بیش‌ازحد بزرگ بود).")
                    return redirect("admin:store-book-csv-import")
        context = {
            **self.each_context(request),
            "title": "بارگذاری گروهی کتاب‌ها با CSV",
            "opts": Book._meta,
            "has_permission": True,
            "errors": errors,
            "max_upload_mb": MAX_CSV_BYTES // (1024 * 1024),
            "max_cover_zip_mb": MAX_COVER_ZIP_BYTES // (1024 * 1024),
        }
        return TemplateResponse(request, "admin/store/book_csv_import.html", context)

    def book_csv_template_view(self, request):
        if not request.user.has_perm("store.change_book"):
            return self._permission_denied(request)
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="kababoketab-books-template.csv"'
        response.write("\ufeff")
        writer = csv.writer(response)
        writer.writerow(["عنوان", "اسم لاتین", "کد کتاب", "شابک", "نویسنده", "مترجم", "ناشر", "موضوع‌ها", "معرفی کتاب", "قیمت", "موجودی", "وضعیت موجودی", "وزن (گرم)", "تعداد جلد", "تعداد صفحه", "سال انتشار شمسی", "سال انتشار میلادی", "قطع", "نوع جلد", "سری چاپ", "نشانی جلد", "پیشنهاد ویژه"])
        return response

    def _permission_denied(self, request):
        messages.error(request, "برای مدیریت کتاب‌ها دسترسی لازم را ندارید.")
        return redirect("admin:index")

    def supplier_sync_view(self, request):
        if not request.user.has_perm("store.view_suppliersource"):
            raise PermissionDenied
        from .models import SupplierSource as SS

        sources = SS.objects.all().order_by("name")
        context = {
            **self.each_context(request), "title": "مدیریت قیمت و تأمین‌کننده‌ها",
            "sources": sources, "opts": SS._meta, "has_permission": True,
        }
        return TemplateResponse(request, "admin/store_suppliers.html", context)

    def book_suggestions_view(self, request):
        if not request.user.has_perm("store.view_book"):
            raise PermissionDenied
        term = request.GET.get("q", "").strip()
        suggestions = []
        if term:
            matches = Book.objects.filter(
                Q(title__icontains=term) | Q(title_latin__icontains=term) | Q(isbn__icontains=term) |
                Q(code__icontains=term) | Q(author__name__icontains=term) | Q(translator__icontains=term) |
                Q(publisher__name__icontains=term) | Q(categories__name__icontains=term)
            ).select_related("author", "publisher").distinct().order_by("title")[:10]
            for book in matches:
                details = [book.title]
                if book.author_id:
                    details.append(book.author.name)
                if book.publisher_id:
                    details.append(book.publisher.name)
                if book.title_latin:
                    details.append(book.title_latin)
                suggestions.append({"value": book.title, "label": " — ".join(details)})
        return JsonResponse({"suggestions": suggestions})

    def customer_suggestions_view(self, request):
        if not request.user.has_perm("store.view_order"):
            raise PermissionDenied
        term = request.GET.get("q", "").strip()
        suggestions = []
        if term:
            matches = Order.objects.filter(customer_order_search_query(term)).select_related("user").prefetch_related(
                "items"
            ).distinct().order_by("-created_at")[:8]
            for order in matches:
                label = order.customer_name or (order.user.get_full_name() if order.user_id else "")
                if order.phone:
                    label = f"{label} — {order.phone}" if label else order.phone
                item = order.items.first()
                if item:
                    label = f"{label} · {item.title_snapshot}" if label else item.title_snapshot
                if label:
                    suggestions.append({"value": order.customer_name or label, "label": f"مشتری: {label}"})

            users = User.objects.filter(is_staff=False).filter(
                Q(username__icontains=term) | Q(first_name__icontains=term) |
                Q(last_name__icontains=term) | Q(email__icontains=term)
            ).order_by("first_name", "last_name")[:6]
            for user in users:
                name = user.get_full_name() or user.username
                label = f"{name} — {user.email}" if user.email else name
                suggestions.append({"value": name, "label": f"مشتری: {label}"})

            books = Book.objects.filter(
                Q(title__icontains=term) | Q(title_latin__icontains=term) | Q(isbn__icontains=term) |
                Q(author__name__icontains=term) | Q(translator__icontains=term) | Q(publisher__name__icontains=term)
            ).select_related("author", "publisher").distinct().order_by("title")[:8]
            for book in books:
                label = book.title
                if book.author_id:
                    label += f" — {book.author.name}"
                suggestions.append({"value": book.title, "label": f"کتاب: {label}"})

        unique = []
        seen = set()
        for suggestion in suggestions:
            key = (suggestion["value"], suggestion["label"])
            if key not in seen:
                seen.add(key)
                unique.append(suggestion)
        return JsonResponse({"suggestions": unique[:20]})

    def customer_list_view(self, request):
        if not request.user.has_perm("store.view_order"):
            raise PermissionDenied
        term = request.GET.get("q", "").strip()
        orders = Order.objects.select_related("user").order_by("-created_at")
        if term:
            matches = orders.filter(customer_order_search_query(term)).order_by()
            orders = orders.filter(
                Q(pk__in=matches.values("pk")) | Q(user_id__in=matches.exclude(user=None).values("user_id"))
            )
        customers_by_phone = {}
        users_with_orders = set()
        for order in orders.iterator(chunk_size=500):
            key = f"user:{order.user_id}" if order.user_id else (iranian_mobile(order.phone) or order.phone or f"order:{order.pk}")
            customer = customers_by_phone.setdefault(key, {
                "name": order.customer_name, "phone": order.phone, "email": order.email,
                "order_count": 0, "total_spent": 0, "latest_order": order, "user": order.user,
            })
            customer["order_count"] += 1
            if order.status in {"paid", "preparing", "ready", "shipped", "delivered"}:
                customer["total_spent"] += order.total
            if not customer["email"] and order.email:
                customer["email"] = order.email
            if not customer["user"] and order.user:
                customer["user"] = order.user
            if order.user_id:
                users_with_orders.add(order.user_id)
        users = User.objects.filter(is_staff=False).select_related("verifiedmobile").order_by("-date_joined", "-pk")
        if term:
            users = users.filter(
                Q(username__icontains=term) | Q(first_name__icontains=term) |
                Q(last_name__icontains=term) | Q(email__icontains=term) |
                Q(verifiedmobile__phone=iranian_mobile(term) or term) |
                Q(verifiedmobile__phone__icontains=term) | Q(orders__address__icontains=term) | Q(orders__postal_code__icontains=term) |
                Q(orders__customer_note__icontains=term) | Q(orders__items__title_snapshot__icontains=term) |
                Q(orders__items__book__title__icontains=term) | Q(orders__items__book__title_latin__icontains=term)
            ).distinct()
        for user in users.iterator(chunk_size=500):
            if user.pk in users_with_orders:
                continue
            key = f"user:{user.pk}"
            customers_by_phone[key] = {
                "name": (user.get_full_name() or user.username),
                "phone": getattr(getattr(user, "verifiedmobile", None), "phone", ""),
                "email": user.email, "order_count": 0, "total_spent": 0, "latest_order": None,
                "user": user, "user_id": user.pk,
            }
        customers = sorted(customers_by_phone.values(), key=lambda row: row["latest_order"].created_at if row["latest_order"] else row["user"].date_joined, reverse=True)
        order_count = sum(customer["order_count"] for customer in customers)
        active_count = sum(bool(customer["order_count"]) for customer in customers)
        customer_count = len(customers)
        page = Paginator(customers, 30).get_page(request.GET.get("page"))
        context = {
            **self.each_context(request), "title": "جست‌وجوی مشتریان",
            "query": term, "page_obj": page, "customers": page.object_list,
            "customer_count": customer_count, "order_count": order_count,
            "active_rate": 100 * active_count / customer_count if customer_count else 0,
            "average_orders": order_count / customer_count if customer_count else 0,
            "opts": Order._meta, "has_permission": True,
        }
        return TemplateResponse(request, "admin/store_customers.html", context)

    def order_search_view(self, request):
        if not request.user.has_perm("store.view_order"):
            raise PermissionDenied
        term = request.GET.get("q", "").strip()
        dates = request.GET.copy()
        for key, legacy in (("start", "from"), ("end", "to")):
            if key not in dates and legacy in dates:
                dates[key] = dates[legacy]
        date_form = OrderSearchDatesForm(dates)
        valid_dates = date_form.is_valid()
        start = date_form.cleaned_data.get("start")
        end = date_form.cleaned_data.get("end")
        orders = Order.objects.select_related("user").prefetch_related("items").order_by("-created_at")
        if term:
            orders = orders.filter(customer_order_search_query(term)).distinct()
        if not valid_dates:
            orders = orders.none()
        if start:
            orders = orders.filter(created_at__date__gte=start)
        if end:
            orders = orders.filter(created_at__date__lte=end)
        context = {
            **self.each_context(request), "title": "جست‌وجوی سفارش‌ها",
            "query": term, "date_form": date_form, "orders": orders[:500],
            "opts": Order._meta, "has_permission": True,
        }
        return TemplateResponse(request, "admin/store_orders.html", context)

    def export_orders_view(self, request):
        order_admin = self._registry[Order]
        if not order_admin.has_view_or_change_permission(request):
            raise PermissionDenied
        form = OrderExportForm(request.POST if request.method == "POST" else None)
        if form.is_valid():
            values = form.cleaned_data
            orders = order_admin.get_queryset(request).filter(
                created_at__date__range=(values["start"], values["end"]),
                status="paid",
            )
            return excel_response(orders)
        return TemplateResponse(request, "admin/store/order/export.html", {
            **self.each_context(request), "title": "خروجی سفارشات", "form": form,
            "opts": Order._meta, "calendar": jalali_calendar_data(timezone.localdate()),
        })

    def preview_order_view(self, request, order_id):
        order_admin = self._registry[Order]
        order = get_object_or_404(order_admin.get_queryset(request).select_related("user"), pk=order_id)
        if not order_admin.has_view_or_change_permission(request, order):
            raise PermissionDenied
        can_edit = order_admin.has_change_permission(request, order)
        actions = {
            "ready": order_admin.mark_ready, "shipped": order_admin.mark_shipped,
            "delivered": order_admin.mark_delivered, "price_difference": order_admin.mark_price_difference,
            "out_of_stock": order_admin.mark_out_of_stock, "ordered": order_admin.mark_ordered,
            "incomplete": order_admin.mark_incomplete,
        }
        if request.method == "POST":
            if not can_edit:
                raise PermissionDenied
            next_url = request.POST.get("next") or request.GET.get("next", "")
            if request.POST.get("manual_status"):
                status = request.POST.get("status", "")
                if status not in dict(Order.STATUS):
                    raise Http404
                order_admin.set_order_status(request, order, status)
                if "changelist_query" in request.POST:
                    query = QueryDict(request.POST["changelist_query"], mutable=True)
                    query.pop("p", None)
                    query["status__exact"] = status
                    return redirect(f'{reverse("admin:store_order_changelist")}?{query.urlencode()}')
            else:
                action = actions.get(request.POST.get("status", ""))
                if action is None:
                    raise Http404
                action(request, Order.objects.filter(pk=order.pk))
            if url_has_allowed_host_and_scheme(next_url, {request.get_host()}, require_https=request.is_secure()):
                return redirect(next_url)
            return redirect("admin:store_order_changelist")
        return TemplateResponse(request, "admin/store/order/_preview.html", {
            "order": order,
            "items": order.items.select_related("book").order_by("pk"),
            "can_edit": can_edit,
            "status_actions": [(code, label) for code, label in Order.STATUS if code in actions and order.status != code],
        })

    def postal_label_view(self, request, order_id):
        order_admin = self._registry[Order]
        queryset = order_admin.get_queryset(request).filter(pk=order_id)
        order = get_object_or_404(queryset)
        if not order_admin.has_view_or_change_permission(request, order):
            raise PermissionDenied
        return render_postal_labels(request, queryset, single_order=order)

    def order_invoice_view(self, request, order_id):
        if not request.user.has_perm("store.view_order"):
            raise PermissionDenied
        return invoice_response(
            request, Order.objects.all(), order_id,
            reverse("admin:store_order_change", args=[order_id]),
        )

    def print_order_view(self, request, order_id):
        if not request.user.has_perm("store.view_order"):
            raise PermissionDenied
        return self.postal_label_view(request, order_id)

    def customer_detail_view(self, request):
        if not request.user.has_perm("store.view_order"):
            raise PermissionDenied
        phone = request.GET.get("phone", "").strip()
        user_id = request.GET.get("user_id", "").strip()
        account = User.objects.select_related("verifiedmobile").filter(pk=user_id, is_staff=False).first() if user_id.isdigit() else None
        orders = Order.objects.filter(user=account).select_related("user").prefetch_related("items").order_by("-created_at") if account else (Order.objects.filter(phone=phone).select_related("user").prefetch_related("items").order_by("-created_at") if phone else Order.objects.none())
        first_order = orders.first()
        if account:
            phone = getattr(getattr(account, "verifiedmobile", None), "phone", "") or (first_order.phone if first_order else "")
        user = account or (first_order.user if first_order else None)
        emails = sorted({email for email in orders.values_list("email", flat=True) if email})
        tickets = (user.tickets.order_by("-created_at")
                   if user and request.user.has_perm("store.view_supportticket") else SupportTicket.objects.none())
        context = {
            **self.each_context(request), "title": "پرونده مشتری",
            "phone": phone, "first_order": first_order, "orders": orders,
            "emails": emails, "customer_user": user, "tickets": tickets,
            "wallet": WalletAccount.objects.filter(user=user).first() if user and request.user.has_perm("store.view_walletaccount") else None,
            "opts": Order._meta, "has_permission": True,
        }
        return TemplateResponse(request, "admin/store_customer_detail.html", context)

    def index(self, request, extra_context=None):
        extra_context = extra_context or {}
        if not request.user.is_superuser:
            return super().index(request, extra_context)
        now = timezone.now()
        month_ago = now - timedelta(days=30)
        paid_statuses = ("paid", "preparing", "shipped", "delivered")
        paid_orders = Order.objects.filter(status__in=paid_statuses, created_at__gte=month_ago)
        revenue = paid_orders.aggregate(v=Sum("subtotal"), n=Sum("coupon_discount"))
        extra_context["store_dashboard"] = {
            "pending_orders": Order.objects.filter(status="pending").count(),
            "open_tickets": SupportTicket.objects.filter(closed=False).count(),
            "returns_waiting": ReturnRequest.objects.filter(approved=False).count(),
            "reviews_count": Review.objects.count(),
            "pending_topups": WalletTransaction.objects.filter(kind="topup", status="pending").count(),
            "recent_orders": Order.objects.prefetch_related("items").order_by("-created_at")[:10],
            "out_of_stock": Book.objects.filter(stock=0).count(),
            "low_stock": Book.objects.filter(stock__gt=0, stock__lte=3).count(),
            "month_orders": paid_orders.count(),
            "month_revenue": max(0, (revenue["v"] or 0) - (revenue["n"] or 0)),
            "suppliers": SupplierSource.objects.all().order_by("name"),
        }
        return super().index(request, extra_context)

admin.site.index_template = "admin/store_index.html"


class PersonalShelfBookInline(admin.TabularInline):
    model = PersonalShelfBook
    fields = readonly_fields = ("book",)
    extra = 0

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(PersonalShelf)
class PersonalShelfAdmin(admin.ModelAdmin):
    list_display = ("name", "owner", "book_count")
    list_select_related = ("owner",)
    search_fields = ("name", "owner__username")
    fields = ("owner", "name")
    readonly_fields = ("owner",)
    inlines = (PersonalShelfBookInline,)

    def has_add_permission(self, request):
        return False

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(book_total=Count("entries"))

    @admin.display(description="تعداد کتاب", ordering="book_total")
    def book_count(self, obj):
        return obj.book_total

    def save_model(self, request, obj, form, change):
        obj.save(update_fields=["name"])

