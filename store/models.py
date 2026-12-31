from decimal import Decimal, ROUND_HALF_UP
import re

from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator, RegexValidator, URLValidator
from django.db import IntegrityError, models, router, transaction
from django.db.models import Case, When, F, Value, IntegerField, DecimalField, ExpressionWrapper
from django.db.models.functions import Round
from django.urls import reverse
from django.utils import timezone
from scripts.catalog_bot.edition_filter import is_signed_edition

from .local_dates import display_jalali, display_jalali_month
from .book_urls import collision_slug, edition_slug

class Category(models.Model):
    name = models.CharField("نام موضوع", max_length=120)
    slug = models.SlugField(unique=True, allow_unicode=True)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="children")
    class Meta:
        ordering = ["name"]
        verbose_name = "موضوع"
        verbose_name_plural = "موضوع‌ها"
    def __str__(self): return self.name

class Publisher(models.Model):
    logo_url = models.URLField("نشانی تصویر ناشر", max_length=500, blank=True)
    name = models.CharField("نام ناشر", max_length=160)
    slug = models.SlugField(unique=True, allow_unicode=True)
    show_on_homepage = models.BooleanField("نمایش در صفحهٔ اصلی", default=False)
    homepage_position = models.PositiveSmallIntegerField("ترتیب نمایش در صفحهٔ اصلی", null=True, blank=True, help_text="ناشرهای بدون ترتیب، بعد از ناشرهای مرتب‌شده نمایش داده می‌شوند.")
    discount_percent = models.DecimalField(
        "درصد تخفیف کتاب‌های این ناشر",
        max_digits=5,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    class Meta:
        ordering = ["name"]
        verbose_name = "ناشر"
        verbose_name_plural = "ناشرها"
    def __str__(self): return self.name

class PublisherNameReport(models.Model):
    source_number = models.CharField(max_length=40)
    configured_name = models.CharField(max_length=160)
    observed_name = models.CharField(max_length=160)
    detected_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-detected_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["source_number", "configured_name", "observed_name"],
                name="publisher_name_report_unique",
            )
        ]


class Author(models.Model):
    name = models.CharField("نام نویسنده", max_length=160)
    slug = models.SlugField(unique=True, allow_unicode=True)
    bio = models.TextField("زندگی‌نامه", blank=True)
    class Meta:
        ordering = ["name"]
        verbose_name = "نویسنده"
        verbose_name_plural = "نویسنده‌ها"
    def __str__(self): return self.name

def validate_book_cover_url(value):
    prefix = settings.MEDIA_URL.rstrip("/") + "/book-covers/"
    if value.startswith(prefix) and re.fullmatch(r"[a-f0-9]{64}(?:_[A-Za-z0-9]{7})?\.(jpg|webp)", value[len(prefix):]):
        return
    URLValidator(schemes=("http", "https"))(value)

class BotExcludedEdition(models.Model):
    """Source edition codes deliberately removed by a store administrator."""

    code = models.CharField(max_length=40, primary_key=True)


class BookQuerySet(models.QuerySet):
    def bot_candidates(self):
        return self.exclude(code__in=BotExcludedEdition.objects.values("code"))

    def public(self):
        return self.filter(is_signed=False)


class Book(models.Model):
    title = models.CharField("عنوان", max_length=240)
    title_latin = models.CharField("عنوان لاتین", max_length=240, blank=True)
    slug = models.SlugField(unique=True, allow_unicode=True)
    public_slug = models.SlugField(max_length=160, unique=True, null=True, editable=False)
    code = models.CharField("کد کتاب", max_length=40, blank=True, db_index=True)
    source_work_code = models.CharField("کد اثر ایران‌کتاب", max_length=40, blank=True, db_index=True, validators=[RegexValidator(r"^[0-9]{1,40}$")])
    iranketab_owned_values = models.JSONField(default=dict, db_default={}, editable=False)
    is_signed = models.BooleanField("نسخهٔ امضاشده", default=False, db_default=False)
    isbn = models.CharField("شابک", max_length=32, blank=True)
    author = models.ForeignKey(Author, null=True, blank=True, on_delete=models.SET_NULL, related_name="books")
    translator = models.CharField("مترجم", max_length=160, blank=True)
    publisher = models.ForeignKey(Publisher, null=True, blank=True, on_delete=models.SET_NULL, related_name="books")
    categories = models.ManyToManyField(Category, blank=True, related_name="books", verbose_name="موضوع‌ها")
    description = models.TextField("معرفی کتاب", blank=True)
    price = models.PositiveIntegerField("قیمت (تومان)")
    sale_price = models.PositiveIntegerField("قیمت با تخفیف (تومان)", null=True, blank=True)
    stock = models.PositiveIntegerField("موجودی", default=0)
    weight_grams = models.PositiveIntegerField("وزن (گرم)", default=0)
    pages = models.PositiveIntegerField("تعداد صفحه", null=True, blank=True)
    volume_count = models.PositiveSmallIntegerField("تعداد جلد", null=True, blank=True)
    publication_year = models.PositiveSmallIntegerField("سال انتشار شمسی", null=True, blank=True)
    publication_year_gregorian = models.PositiveSmallIntegerField("سال انتشار میلادی", null=True, blank=True)
    format_size = models.CharField("قطع", max_length=60, blank=True)
    cover_type = models.CharField("نوع جلد", max_length=60, blank=True)
    edition_number = models.PositiveSmallIntegerField("سری چاپ", null=True, blank=True)
    cover_url = models.CharField("نشانی تصویر جلد", max_length=200, blank=True, validators=[validate_book_cover_url])
    last_seen_on_iranketab_at = models.DateTimeField("آخرین مشاهده در ایران‌کتاب", null=True, blank=True)
    last_iranketab_check_at = models.DateTimeField(blank=True, null=True, editable=False, db_index=True)
    iranketab_quarantined_at = models.DateTimeField(null=True, editable=False)
    last_iranketab_404_on = models.DateField(blank=True, null=True, editable=False)
    consecutive_missed_runs = models.PositiveSmallIntegerField("اجراهای پیاپی دیده‌نشده در ایران‌کتاب", default=0)
    last_stock_status_reason = models.CharField("دلیل آخرین وضعیت موجودی", max_length=32, blank=True)
    cover_download_attempts = models.PositiveSmallIntegerField("تلاش‌های دانلود جلد", default=0)
    last_cover_attempt_at = models.DateTimeField("آخرین تلاش دانلود جلد", null=True, blank=True)
    bot_sync_locked = models.BooleanField(
        "توقف به‌روزرسانی قیمت و موجودی با بات", default=False, db_default=False,
        help_text="با فعال کردن این گزینه، قیمت و موجودی این کتاب را می‌توانید دستی مدیریت کنید.",
    )
    is_featured = models.BooleanField("پیشنهاد ویژه", default=False)
    diamonds_reward = models.PositiveSmallIntegerField("الماس خرید", default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    objects = BookQuerySet.as_manager()
    class Meta:
        indexes = [
            models.Index(Case(When(stock__gt=0, then=0), default=1), F("created_at").desc(), F("id").desc(), name="book_avail_recent_idx"),
            models.Index(F("publisher"), Case(When(stock__gt=0, then=0), default=1), F("created_at").desc(), F("id").desc(), name="book_pub_avail_recent_idx"),
            models.Index(fields=["-created_at", "-id"], condition=models.Q(stock__gt=0), name="book_instock_recent_idx"),
            models.Index(fields=["source_work_code", "-stock", "id"], condition=~models.Q(source_work_code=""), name="book_work_stock_idx"),
            models.Index(fields=["id"], condition=models.Q(description="") & ~models.Q(code=""), name="book_missing_desc_idx"),
            models.Index(fields=["-is_featured", "-id"], condition=models.Q(stock__gt=0) & ~models.Q(cover_url=""), name="book_home_cover_idx"),
            models.Index(fields=["isbn"], condition=~models.Q(isbn=""), name="book_isbn_idx"),
        ]
        ordering = ["-created_at"]
        verbose_name = "کتاب"
        verbose_name_plural = "کتاب‌ها"
    def __str__(self): return self.title
    @property
    def has_counted_stock(self):
        # Iran Ketab reports availability without a count.
        return self.last_stock_status_reason != "explicit"

    @property
    def cart_quantity_limit(self):
        line_limit = 100
        return min(self.stock, line_limit) if self.has_counted_stock or not self.stock else line_limit

    @property
    def current_price(self):
        if self.publisher_id and self.publisher.discount_percent > 0:
            rate = self.publisher.discount_percent
            discounted = Decimal(self.price) * (Decimal("100") - rate) / Decimal("100")
            return int(discounted.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        return self.sale_price if self.sale_price is not None else self.price
    @property
    def discount_amount(self): return max(0, self.price - self.current_price)
    @property
    def discount_percent(self):
        if self.publisher_id and self.publisher.discount_percent > 0 and self.current_price < self.price:
            return self.publisher.discount_percent.normalize()
        return round((self.price - self.current_price) * 100 / self.price) if self.price else 0
    def save(self, **kwargs):
        update_fields = kwargs.get("update_fields")
        if (update_fields is None or {"title", "code", "is_signed"}.intersection(update_fields)) and is_signed_edition(self.title, self.code):
            self.is_signed = True
            if update_fields is not None:
                kwargs["update_fields"] = {*update_fields, "is_signed"}
        if not self._state.adding or self.public_slug:
            return super().save(**kwargs)
        database = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        kwargs["using"] = database
        with transaction.atomic(using=database):
            super().save(**kwargs)
            books = type(self).objects.using(database)
            base = edition_slug(self)
            try:
                with transaction.atomic(using=database):
                    books.filter(pk=self.pk).update(public_slug=base)
            except IntegrityError:
                if not books.filter(public_slug=base).exists():
                    raise
                base = collision_slug(base, self.pk)
                books.filter(pk=self.pk).update(public_slug=base)
            self.public_slug = base

    def get_absolute_url(self):
        if self.public_slug:
            return reverse("book_permalink", args=[self.public_slug])
        return reverse("book_permalink_pending", args=[self.pk, edition_slug(self)])
    def get_work_url(self, grouping_enabled=None):
        enabled = is_work_grouping_enabled() if grouping_enabled is None else bool(grouping_enabled)
        if enabled and self.source_work_code:
            return reverse("work_detail", args=[self.source_work_code])
        return self.get_absolute_url()


def current_book_price_expression():
    discounted_price = Round(
        ExpressionWrapper(
            F("price") * (Value(100) - F("publisher__discount_percent")) / Value(100),
            output_field=DecimalField(max_digits=15, decimal_places=4),
        ),
        precision=0,
        output_field=IntegerField(),
    )
    return Case(
        When(publisher__discount_percent__gt=0, then=discounted_price),
        When(sale_price__isnull=False, then=F("sale_price")),
        default=F("price"),
        output_field=IntegerField(),
    )

class BookShelf(models.Model):
    title = models.CharField("نام ردیف", max_length=120)
    kicker = models.CharField("متن کوچک بالای عنوان", max_length=120, blank=True)
    position = models.PositiveSmallIntegerField("ترتیب نمایش", default=0)
    is_active = models.BooleanField("نمایش در سایت", default=True)

    class Meta:
        ordering = ["position", "pk"]
        verbose_name = "ردیف کتاب صفحهٔ اصلی"
        verbose_name_plural = "ردیف‌های کتاب صفحهٔ اصلی"

    def __str__(self): return self.title

class BookShelfItem(models.Model):
    shelf = models.ForeignKey(BookShelf, on_delete=models.CASCADE, related_name="items", verbose_name="ردیف")
    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name="curated_shelf_items", verbose_name="کتاب")
    position = models.PositiveSmallIntegerField("ترتیب کتاب در ردیف", default=0)

    class Meta:
        ordering = ["position", "pk"]
        constraints = [models.UniqueConstraint(fields=["shelf", "book"], name="unique_book_per_shelf")]
        verbose_name = "کتاب در ردیف صفحهٔ اصلی"
        verbose_name_plural = "کتاب‌ها در ردیف صفحهٔ اصلی"

    def __str__(self): return f"{self.shelf}: {self.book}"


class PersonalShelf(models.Model):
    CAPACITY = 3
    NAME_LIMIT = 60
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, verbose_name="صاحب کتابخانه")
    name = models.CharField("نام قفسه", max_length=NAME_LIMIT)
    slot = models.PositiveSmallIntegerField(editable=False)

    class Meta:
        ordering = ["slot"]
        verbose_name = "قفسهٔ شخصی"
        verbose_name_plural = "کتابخانه‌های کاربران"
        constraints = [
            models.CheckConstraint(condition=models.Q(slot__range=(1, 3)), name="personal_shelf_slot_range"),
            models.UniqueConstraint(fields=["owner", "slot"], name="personal_shelf_owner_slot"),
        ]

    def __str__(self):
        return self.name


class PersonalShelfBook(models.Model):
    CAPACITY = 10
    shelf = models.ForeignKey(PersonalShelf, on_delete=models.CASCADE, related_name="entries", verbose_name="قفسه")
    book = models.ForeignKey(Book, on_delete=models.CASCADE, verbose_name="کتاب")
    slot = models.PositiveSmallIntegerField(editable=False)

    class Meta:
        ordering = ["slot"]
        verbose_name = "کتاب قفسهٔ شخصی"
        verbose_name_plural = "کتاب‌های قفسهٔ شخصی"
        constraints = [
            models.CheckConstraint(condition=models.Q(slot__range=(1, 10)), name="personal_book_slot_range"),
            models.UniqueConstraint(fields=["shelf", "slot"], name="personal_book_shelf_slot"),
            models.UniqueConstraint(fields=["shelf", "book"], name="personal_book_shelf_book"),
        ]

    def __str__(self):
        return str(self.book)


class SupplierSource(models.Model):
    """A supplier catalog exposed as an authorized JSON or CSV feed."""
    FORMAT_CHOICES = [("json", "JSON"), ("csv", "CSV"), ("qoqnoosp_xlsx", "فایل رسمی محصولات ققنوس (ZIP/XLSX)"), ("cheshmehdis_api", "API رسمی پخش چشمه"), ("gbook_html", "صفحات محصول کتاب گستر (gbook.ir)")]
    name = models.CharField("نام منبع", max_length=120)
    slug = models.SlugField("شناسه", unique=True, allow_unicode=True)
    feed_url = models.URLField("نشانی فید محصول", blank=True)
    format = models.CharField("قالب فید", max_length=16, choices=FORMAT_CHOICES, default="json")
    enabled = models.BooleanField("فعال", default=False)
    update_store_prices = models.BooleanField("اجازهٔ اعمال قیمت و موجودی روی فروشگاه", default=False)
    use_for_price = models.BooleanField("مرجع انتخاب قیمت", default=True)
    use_for_stock = models.BooleanField("مرجع انتخاب موجودی", default=True)
    priority = models.PositiveSmallIntegerField("اولویت در قیمت‌های برابر", default=100)
    offer_ttl_hours = models.PositiveSmallIntegerField("اعتبار داده (ساعت)", default=24)
    token_env_var = models.CharField("نام متغیر محیطی توکن", max_length=120, blank=True)
    last_sync_at = models.DateTimeField("آخرین همگام‌سازی", null=True, blank=True)
    last_sync_status = models.CharField("نتیجه آخرین همگام‌سازی", max_length=16, blank=True)
    last_sync_message = models.TextField("گزارش آخرین همگام‌سازی", blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "منبع تأمین کتاب"
        verbose_name_plural = "منابع تأمین کتاب"

    def __str__(self): return self.name

class SupplierOffer(models.Model):
    source = models.ForeignKey(SupplierSource, on_delete=models.CASCADE, related_name="offers", verbose_name="منبع")
    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name="supplier_offers", verbose_name="کتاب")
    source_isbn = models.CharField("شابک منبع", max_length=32)
    regular_price = models.PositiveIntegerField("قیمت بدون تخفیف منبع (تومان)")
    sale_price = models.PositiveIntegerField("قیمت تخفیف‌خورده منبع (تومان)", null=True, blank=True)
    stock = models.PositiveIntegerField("موجودی منبع", default=0)
    product_url = models.URLField("صفحه محصول در منبع", blank=True)
    checked_at = models.DateTimeField("آخرین بررسی", auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["source", "book"], name="unique_supplier_offer_per_book")]
        ordering = ["source__name", "book__title"]
        verbose_name = "قیمت و موجودی تأمین‌کننده"
        verbose_name_plural = "قیمت‌ها و موجودی تأمین‌کننده‌ها"

    def __str__(self): return f"{self.book} — {self.source}"

class Review(models.Model):
    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name="reviews")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    rating = models.PositiveSmallIntegerField("امتیاز", choices=[(i, str(i)) for i in range(1, 6)])
    body = models.TextField("دیدگاه")
    approved = models.BooleanField(
        "تأیید برای نمایش عمومی",
        default=False,
        db_default=False,
        help_text="با فعال کردن این گزینه، دیدگاه و امتیاز آن در صفحهٔ کتاب نمایش داده می‌شوند.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["book", "user"], name="one_review_per_user_book")]
        verbose_name = "دیدگاه"
        verbose_name_plural = "دیدگاه‌ها"
    def __str__(self): return f"{self.user} — {self.book}"

class SummaryTopic(models.Model):
    name = models.CharField("موضوع خلاصه", max_length=120, unique=True)
    slug = models.SlugField(unique=True, allow_unicode=True)
    class Meta:
        ordering = ["name"]
        verbose_name = "موضوع خلاصه"
        verbose_name_plural = "موضوع‌های خلاصه"
    def __str__(self): return self.name

class PodcastEpisode(models.Model):
    title = models.CharField("عنوان اپیزود", max_length=240)
    topic = models.ForeignKey(SummaryTopic, null=True, blank=True, on_delete=models.SET_NULL, related_name="episodes")
    description = models.TextField("توضیحات", blank=True)
    audio_url = models.URLField("نشانی فایل صوتی", blank=True)
    published = models.BooleanField("منتشر شده", default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ["-created_at"]
        verbose_name = "اپیزود پادکست"
        verbose_name_plural = "اپیزودهای پادکست"
    def __str__(self): return self.title

class Article(models.Model):
    title = models.CharField("عنوان مقاله", max_length=240)
    slug = models.SlugField(unique=True, allow_unicode=True)
    excerpt = models.TextField("خلاصه", blank=True)
    body = models.TextField("متن مقاله")
    cover_url = models.URLField("نشانی تصویر", blank=True)
    premium = models.BooleanField("ویژهٔ اعضا", default=False)
    topics = models.ManyToManyField(SummaryTopic, blank=True, related_name="articles", verbose_name="موضوع‌ها")
    published = models.BooleanField("منتشر شده", default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ["-created_at"]
        verbose_name = "مقاله"
        verbose_name_plural = "مقاله‌ها"
    def __str__(self): return self.title

class MembershipPlan(models.Model):
    PERIODS = [("month", "یک‌ماهه"), ("quarter", "سه‌ماهه"), ("year", "یک‌ساله")]
    title = models.CharField("عنوان", max_length=100)
    period = models.CharField("مدت", max_length=16, choices=PERIODS, unique=True)
    days = models.PositiveSmallIntegerField("تعداد روز")
    price = models.PositiveIntegerField("قیمت (تومان)")
    active = models.BooleanField("فعال", default=True)
    def __str__(self): return self.title
    class Meta:
        verbose_name = "پلن عضویت الماسی"
        verbose_name_plural = "پلن‌های عضویت الماسی"

class Membership(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memberships")
    plan = models.ForeignKey(MembershipPlan, on_delete=models.PROTECT)
    starts_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    active = models.BooleanField(default=True)
    def __str__(self): return f"{self.user} — {self.plan}"
    class Meta:
        verbose_name = "عضویت الماسی"
        verbose_name_plural = "عضویت‌های الماسی"

class WalletAccount(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="wallet", verbose_name="مشتری")
    balance = models.PositiveIntegerField("موجودی (تومان)", default=0)
    created_at = models.DateTimeField("تاریخ ایجاد", auto_now_add=True)
    updated_at = models.DateTimeField("آخرین تغییر", auto_now=True)
    class Meta:
        verbose_name = "کیف پول"
        verbose_name_plural = "کیف پول‌ها"
    def __str__(self): return f"کیف پول {self.user} — {self.balance:,} تومان"

class Coupon(models.Model):
    DISCOUNT_TYPES = [("percent", "درصدی"), ("fixed", "مبلغ ثابت")]
    code = models.CharField("کد تخفیف", max_length=40, unique=True)
    discount_type = models.CharField("نوع تخفیف", max_length=10, choices=DISCOUNT_TYPES, default="percent")
    value = models.PositiveIntegerField("درصد یا مبلغ (تومان)", validators=[MinValueValidator(1)])
    maximum_discount = models.PositiveIntegerField("سقف تخفیف (تومان)", null=True, blank=True)
    minimum_order = models.PositiveIntegerField("حداقل مبلغ کتاب‌ها (تومان)", default=0)
    starts_at = models.DateTimeField("شروع اعتبار", null=True, blank=True)
    expires_at = models.DateTimeField("پایان اعتبار", null=True, blank=True)
    usage_limit = models.PositiveIntegerField("سقف کل استفاده", null=True, blank=True)
    per_customer_limit = models.PositiveSmallIntegerField("سقف استفاده برای هر مشتری", default=1, validators=[MinValueValidator(1)])
    active = models.BooleanField("فعال", default=True)
    created_at = models.DateTimeField("تاریخ ایجاد", auto_now_add=True)
    class Meta:
        ordering = ["-created_at"]
        verbose_name = "کد تخفیف"
        verbose_name_plural = "کدهای تخفیف"
    def save(self, *args, **kwargs):
        self.code = self.code.strip().upper()
        super().save(*args, **kwargs)
    def clean(self):
        from django.core.exceptions import ValidationError
        if self.discount_type == "percent" and self.value > 100:
            raise ValidationError({"value": "تخفیف درصدی نمی‌تواند بیشتر از ۱۰۰ باشد."})
        if self.starts_at and self.expires_at and self.expires_at <= self.starts_at:
            raise ValidationError({"expires_at": "پایان اعتبار باید بعد از شروع آن باشد."})
    def __str__(self): return self.code

class CouponRedemption(models.Model):
    STATUSES = [("reserved", "رزروشده برای سفارش"), ("used", "مصرف‌شده"), ("released", "آزادشده")]
    coupon = models.ForeignKey(Coupon, on_delete=models.PROTECT, related_name="redemptions", verbose_name="کد تخفیف")
    order = models.OneToOneField("Order", on_delete=models.CASCADE, related_name="coupon_redemption", verbose_name="سفارش")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="coupon_redemptions", verbose_name="مشتری")
    phone = models.CharField("موبایل", max_length=20, blank=True)
    email = models.EmailField("ایمیل", blank=True)
    discount_amount = models.PositiveIntegerField("مبلغ تخفیف (تومان)")
    status = models.CharField("وضعیت", max_length=12, choices=STATUSES, default="reserved")
    created_at = models.DateTimeField("تاریخ ثبت", auto_now_add=True)
    class Meta:
        ordering = ["-created_at"]
        verbose_name = "مصرف کد تخفیف"
        verbose_name_plural = "مصرف کدهای تخفیف"
    def __str__(self): return f"{self.coupon.code} — {self.order.tracking_code}"

class DeliveryAddress(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="delivery_addresses")
    province = models.CharField("استان", max_length=80)
    city = models.CharField("شهر", max_length=80)
    address = models.CharField("نشانی کامل", max_length=500)
    postal_code = models.CharField("کد پستی", max_length=20)

    class Meta:
        ordering = ["-pk"]
        verbose_name = "نشانی ارسال"
        verbose_name_plural = "نشانی‌های ارسال"


class Order(models.Model):
    checkout_key = models.CharField(max_length=64, null=True, blank=True, unique=True, editable=False)

    STATUS = [
        ("pending", "در انتظار پرداخت"),
        ("in_review", "در انتظار بررسی"),
        ("paid", "در حال انجام"),
        ("ready", "آماده"),
        ("shipped", "ارسال‌شده"),
        ("delivered", "تکمیل‌شده"),
        ("cancelled", "لغوشده"),
        ("out_of_stock", "ناموجود"),
        ("incomplete", "ناقص"),
        ("price_difference", "اختلاف قیمت"),
        ("ordered", "سفارش داده‌شده"),
    ]
    LEGACY_STATUS = {"preparing": "paid", "refunded": "cancelled"}
    STATUS_CHOICES = STATUS + [("preparing", "در حال انجام"), ("refunded", "لغوشده")]
    SALES_CHANNELS = [("web", "فروشگاه اینترنتی"), ("admin", "مدیر وب")]
    sales_channel = models.CharField("کانال فروش", max_length=12, choices=SALES_CHANNELS, blank=True)
    SHIPPING = [("tehran_express", "پیک ویژه تهران با بیمه"), ("tehran_courier", "پیک تهران (بازهٔ ۱۵ تا ۲۱)"), ("post_insured", "پست پیشتاز با بسته‌بندی ویژه و بیمه"), ("post_standard", "پست پیشتاز با بسته‌بندی معمولی"), ("freight", "ارسال با باربری"), ("pickup", "تحویل حضوری تهران")]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="orders")
    tracking_code = models.CharField("کد سفارش", max_length=24, unique=True)
    customer_name = models.CharField("نام تحویل‌گیرنده", max_length=150)
    phone = models.CharField("شماره موبایل", max_length=20)
    email = models.EmailField("ایمیل", blank=True)
    address = models.TextField("نشانی", blank=True)
    postal_code = models.CharField("کد پستی", max_length=20, blank=True)
    customer_note = models.TextField("یادداشت مشتری", blank=True)
    postal_tracking_code = models.CharField("کد رهگیری پستی", max_length=40, blank=True)
    province = models.CharField("استان", max_length=80, blank=True)
    city = models.CharField("شهر", max_length=80, blank=True)
    shipping_method = models.CharField("روش ارسال", max_length=24, choices=SHIPPING)
    received_at = models.DateTimeField("تاریخ دریافت", null=True, blank=True)
    status = models.CharField("وضعیت", max_length=16, choices=STATUS_CHOICES, default="pending")
    subtotal = models.PositiveIntegerField("جمع کالا (تومان)")
    shipping_cost = models.PositiveIntegerField("هزینه ارسال (تومان)", default=0)
    postal_credit = models.PositiveIntegerField("اعتبار رهگیری (تومان)", default=0)
    coupon = models.ForeignKey(Coupon, null=True, blank=True, on_delete=models.SET_NULL, related_name="orders", verbose_name="کد تخفیف")
    coupon_discount = models.PositiveIntegerField("مبلغ تخفیف (تومان)", default=0)
    wallet_amount = models.PositiveIntegerField("پرداخت از کیف پول (تومان)", default=0)
    stock_released = models.BooleanField("موجودی بازگردانده شده", default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ["-created_at"]
        verbose_name = "سفارش"
        verbose_name_plural = "سفارش‌ها"
    @property
    def total(self): return max(0, self.subtotal - self.coupon_discount) + self.shipping_cost + self.postal_credit

    @property
    def book_savings(self):
        return sum(
            (item.list_price_snapshot - item.unit_price) * item.quantity
            for item in self.items.all()
            if item.list_price_snapshot is not None and item.list_price_snapshot > item.unit_price
        )
    @property
    def remaining_payment(self): return max(0, self.total - self.wallet_amount)
    def __str__(self): return self.tracking_code

class RequestQuota(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    count = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField(db_index=True)


class VerifiedMobile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    phone = models.CharField(max_length=13, unique=True)


class MobileChallenge(models.Model):
    phone = models.CharField(max_length=13, primary_key=True)
    nonce = models.CharField(max_length=48)
    digest = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    resend_after = models.DateTimeField()
    attempts_left = models.PositiveSmallIntegerField()
    failed_attempts = models.PositiveSmallIntegerField(default=0, db_default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    send_attempts = models.JSONField(default=list, blank=True)


class SepPayment(models.Model):
    provider = models.CharField(max_length=8, choices=[("sep", "سامان"), ("mellat", "ملت")], default="sep")
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="sep_payments", null=True, blank=True)
    topup_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    reservation = models.CharField(max_length=32, unique=True)
    terminal = models.PositiveBigIntegerField()
    amount = models.PositiveBigIntegerField(help_text="IRR")
    token = models.CharField(max_length=128, blank=True)
    verification_started_at = models.DateTimeField(null=True, blank=True)
    reference = models.CharField(max_length=50, unique=True, null=True, blank=True)
    rrn = models.CharField(max_length=32, blank=True)
    state = models.CharField(max_length=16, default="starting", db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.CheckConstraint(
            condition=models.Q(order__isnull=False, topup_user__isnull=True)
            | models.Q(order__isnull=True, topup_user__isnull=False),
            name="sep_payment_has_one_purpose",
        )]


class ShippingRate(models.Model):
    code = models.CharField("روش ارسال", max_length=24, choices=Order.SHIPPING, unique=True)
    price = models.PositiveIntegerField("هزینه (تومان)")
    per_kg_cost = models.PositiveIntegerField("هزینه هر کیلوگرم اضافه (تومان)", default=0)
    postal_percent = models.DecimalField("درصد پست برای یک کتاب", max_digits=5, decimal_places=2, default=5)
    postal_increment = models.DecimalField("افزایش درصد پست به‌ازای هر کتاب اضافه", max_digits=5, decimal_places=2, default="0.5")
    active = models.BooleanField("فعال", default=True)
    def __str__(self): return f"{self.get_code_display()} — {self.price} تومان"
    class Meta:
        verbose_name = "هزینه ارسال"
        verbose_name_plural = "هزینه‌های ارسال"
class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    book = models.ForeignKey(Book, null=True, on_delete=models.SET_NULL)
    title_snapshot = models.CharField("عنوان کتاب", max_length=240)
    unit_price = models.PositiveIntegerField("قیمت واحد (تومان)")
    list_price_snapshot = models.PositiveIntegerField("قیمت پشت‌جلد هنگام خرید", null=True, blank=True)
    discount_snapshot = models.DecimalField("درصد تخفیف هنگام خرید", max_digits=5, decimal_places=2, null=True, blank=True)
    publisher_snapshot = models.CharField("ناشر هنگام خرید", max_length=160, blank=True)
    quantity = models.PositiveSmallIntegerField("تعداد")
    stock_reserved = models.BooleanField(default=True, editable=False)
    @property
    def line_total(self): return self.unit_price * self.quantity
    def __str__(self): return self.title_snapshot

class WalletTransaction(models.Model):
    KINDS = [("topup", "درخواست شارژ"), ("order_payment", "پرداخت سفارش"), ("refund", "بازگشت وجه سفارش"), ("adjustment", "اصلاح مدیریتی"), ("wheel_prize", "جایزهٔ گردونهٔ شانس")]
    DIRECTIONS = [("credit", "افزایش"), ("debit", "کاهش")]
    KINDS += [("gateway_topup", "شارژ اینترنتی"), ("postal_credit", "اعتبار خریداری‌شدهٔ رهگیری"), ("postal_lookup", "هزینهٔ استعلام پستی")]
    STATUSES = [("pending", "در انتظار بررسی"), ("posted", "ثبت‌شده"), ("rejected", "ردشده")]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="wallet_transactions", verbose_name="مشتری")
    order = models.ForeignKey(Order, null=True, blank=True, on_delete=models.PROTECT, related_name="wallet_transactions", verbose_name="سفارش")
    kind = models.CharField("نوع گردش", max_length=20, choices=KINDS)
    direction = models.CharField("جهت", max_length=8, choices=DIRECTIONS)
    amount = models.PositiveIntegerField("مبلغ (تومان)", validators=[MinValueValidator(1)])
    status = models.CharField("وضعیت", max_length=10, choices=STATUSES, default="pending")
    note = models.CharField("توضیح", max_length=240, blank=True)
    postal_request_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField("تاریخ ثبت", auto_now_add=True)
    processed_at = models.DateTimeField("تاریخ پردازش", null=True, blank=True)
    processed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="processed_wallet_transactions", verbose_name="مدیر پردازش‌کننده")
    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["order", "kind"], condition=models.Q(order__isnull=False), name="unique_wallet_order_kind"),
            models.UniqueConstraint(fields=["user", "postal_request_id"], name="unique_user_postal_request"),
        ]
        verbose_name = "گردش کیف پول"
        verbose_name_plural = "گردش‌های کیف پول"
    def __str__(self): return f"{self.get_kind_display()} — {self.amount:,} تومان"

class PostalDispatchMonth(models.Model):
    month_start = models.DateField("ماه ارسال", unique=True, help_text="یک تاریخ از ماه شمسی موردنظر وارد کنید.")

    class Meta:
        ordering = ["-month_start"]
        verbose_name = "پوشهٔ ماهانهٔ ارسال پستی"
        verbose_name_plural = "پوشه‌های ماهانهٔ ارسال پستی"

    def __str__(self):
        return display_jalali_month(self.month_start)


class PostalDispatchPage(models.Model):
    dispatch_date = models.DateField("تاریخ ارسال", default=timezone.localdate, db_index=True)
    image = models.BinaryField(blank=True, default=bytes)
    tracking_code = models.CharField("کد رهگیری پستی", max_length=40, blank=True, db_default="")

    class Meta:
        ordering = ["dispatch_date", "pk"]
        verbose_name = "برگهٔ ارسال پستی"
        verbose_name_plural = "برگه‌های ارسال پستی"

    def __str__(self):
        return display_jalali(self.dispatch_date, "date")


class SupportTicket(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="tickets")
    subject = models.CharField("موضوع", max_length=180)
    message = models.TextField("پیام")
    reply = models.TextField("پاسخ پشتیبانی", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    closed = models.BooleanField("بسته شده", default=False)
    def __str__(self): return self.subject
    class Meta:
        ordering = ["-created_at"]
        verbose_name = "گفت‌وگوی پشتیبانی"
        verbose_name_plural = "گفت‌وگوهای پشتیبانی"

class ReturnRequest(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="return_requests")
    reason = models.TextField("شرح مغایرت یا ایراد")
    created_at = models.DateTimeField(auto_now_add=True)
    approved = models.BooleanField("تأیید شده", default=False)
    def __str__(self): return f"مرجوعی {self.order}"
    class Meta:
        verbose_name = "درخواست مرجوعی"
        verbose_name_plural = "درخواست‌های مرجوعی"


class StoreSetting(models.Model):
    """تنظیمات فروشگاه — فقط یک رکورد (pk=1) نگهداری می‌شود."""
    announcement = models.CharField("اعلان نوار بالا", max_length=300, blank=True, help_text="خالی باشد نمایش داده نمی‌شود")
    homepage_ticker_enabled = models.BooleanField("نمایش نوار خبری", default=True)
    homepage_ticker_text = models.CharField(
        "متن نوار خبری", max_length=300, blank=True,
        default="ارسال به سراسر ایران | ضمانت سلامت کتاب | انتخاب از میان ناشران معتبر | پشتیبانی سریع | کتاب‌های تازه",
        help_text="عبارت‌ها را با | جدا کنید. متن خالی نمایش داده نمی‌شود.",
    )
    homepage_ticker_speed = models.PositiveSmallIntegerField(
        "سرعت حرکت (پیکسل در ثانیه)", default=45,
        validators=[MinValueValidator(15), MaxValueValidator(100)],
    )
    catalog_mode = models.BooleanField("حالت کاتالوگ", default=False, help_text="نمایش اطلاعات کتاب‌ها بدون قیمت و امکان خرید.")
    work_grouping_enabled = models.BooleanField(
        "گروه‌بندی نسخه‌های یک اثر",
        null=True,
        blank=True,
        default=None,
        help_text="فعال/غیرفعال‌سازی نمایش همه نسخه‌های یک اثر در یک صفحه مشترک. حالت خالی از تنظیمات محیطی تبعیت می‌کند.",
    )
    maintenance_enabled = models.BooleanField("فعال‌سازی حالت تعمیر و نگهداری", default=False)
    maintenance_message = models.TextField("متن حالت تعمیر و نگهداری", default="به زودی برمی‌گردیم... شماره تماس: 02166410976", blank=True)
    maintenance_logo = models.CharField("نشانی لوگوی حالت تعمیر", max_length=500, blank=True, help_text="خالی باشد لوگوی اصلی سایت نمایش داده می‌شود. مسیر داخلی یا نشانی HTTPS وارد کنید.")
    maintenance_roles = models.ManyToManyField("auth.Group", blank=True, verbose_name="نقش‌های مستثنا", related_name="+")
    maintenance_bypass_key = models.CharField("کلید عبور", max_length=128, blank=True, help_text="اختیاری. با افزودن ?کلید به نشانی، دسترسی در همین نشست برقرار می‌شود.")
    maintenance_admin_notice = models.BooleanField("نمایش پیام فعال بودن به مدیر", default=True)
    maintenance_page = models.ForeignKey("StorePage", verbose_name="صفحهٔ سفارشی تعمیر", blank=True, null=True, on_delete=models.SET_NULL, related_name="+", help_text="در صورت انتخاب، عنوان و متن معرفی این صفحه نمایش داده می‌شود.")
    kebab_per_10000 = models.PositiveSmallIntegerField("سیخ کباب به‌ازای هر ۱۰٬۰۰۰ تومان خرید", default=1)
    kebab_promo_enabled = models.BooleanField("نمایش معرفی سیخ کباب در صفحهٔ اصلی", default=True)
    kebab_promo_kicker = models.CharField("متن کوچک معرفی سیخ کباب", max_length=120, default="امتیاز خرید، طعم خوشِ کتاب")
    kebab_promo_title = models.CharField("عنوان معرفی سیخ کباب", max_length=180, default="با خرید کتاب، سیخ کباب جمع کن!")
    kebab_promo_text = models.CharField("توضیح معرفی سیخ کباب", max_length=300, default="توی سایت ثبت‌نام کن، با خریدت امتیاز بگیر و از مزایای کباب و کتاب استفاده کن.")
    kebab_promo_button = models.CharField("متن دکمهٔ معرفی سیخ کباب", max_length=80, default="آشنایی با سیخ کباب‌ها")
    wheel_cooldown_days = models.PositiveSmallIntegerField("فاصلهٔ مجاز چرخش گردونه (روز)", default=3)
    free_shipping_threshold = models.PositiveIntegerField("سقف ارسال رایگان (تومان؛ ۰=غیرفعال)", default=0)
    hero_book_1 = models.ForeignKey(Book, verbose_name="کتاب شمارهٔ 1 بنر", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    hero_book_2 = models.ForeignKey(Book, verbose_name="کتاب شمارهٔ 2 بنر", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    hero_book_3 = models.ForeignKey(Book, verbose_name="کتاب شمارهٔ 3 بنر", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    homepage_bestsellers = models.ManyToManyField(Book, verbose_name="کتاب‌های بخش پرفروش‌ها", blank=True, related_name="+")
    updated_at = models.DateTimeField("آخرین تغییر", auto_now=True)
    class Meta:
        verbose_name = "تنظیمات فروشگاه"
        verbose_name_plural = "تنظیمات فروشگاه"
    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)
    @classmethod
    def load(cls):
        return cls.objects.get_or_create(pk=1)[0]
    def __str__(self): return "تنظیمات فروشگاه"


class StoreNavLink(models.Model):
    """پیوندهای قابل مدیریت برای صفحات یا دسته‌های سفارشی در منوی اصلی."""
    label = models.CharField("عنوان پیوند", max_length=100)
    url = models.CharField("نشانی", max_length=300, validators=[RegexValidator(regex=r"^(?:/(?!/)|https?://)", flags=re.IGNORECASE, message="نشانی باید مسیر داخلی سایت یا پیوند HTTP/HTTPS باشد.")], help_text="نشانی داخلی مثل /books/?category=... یا نشانی کامل صفحه")
    position = models.PositiveSmallIntegerField("ترتیب نمایش", default=0)
    is_active = models.BooleanField("نمایش در منوی سایت", default=True)

    class Meta:
        ordering = ["position", "pk"]
        verbose_name = "پیوند منوی سایت"
        verbose_name_plural = "پیوندهای منوی سایت"

    def __str__(self): return self.label


class StorePage(models.Model):
    title = models.CharField("عنوان صفحه", max_length=140)
    slug = models.SlugField("نشانی صفحه", unique=True, allow_unicode=True)
    intro = models.TextField("متن معرفی", blank=True)
    books = models.ManyToManyField(Book, blank=True, related_name="custom_pages", verbose_name="کتاب‌های این صفحه")
    position = models.PositiveSmallIntegerField("ترتیب در منو", default=0)
    is_published = models.BooleanField("انتشار صفحه", default=True)
    show_in_nav = models.BooleanField("نمایش در منوی اصلی", default=True)

    class Meta:
        ordering = ["position", "pk"]
        verbose_name = "صفحهٔ سفارشی فروشگاه"
        verbose_name_plural = "صفحه‌های سفارشی فروشگاه"

    def __str__(self): return self.title


class KebabAccount(models.Model):
    """حساب امتیاز سیخ کباب هر مشتری."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="kebab_account", verbose_name="مشتری")
    points = models.PositiveIntegerField("سیخ کباب فعلی", default=0)
    total_earned = models.PositiveIntegerField("مجموع کسب‌شده", default=0)
    last_spin_at = models.DateTimeField("آخرین چرخش گردونه", null=True, blank=True)
    created_at = models.DateTimeField("تاریخ ایجاد", auto_now_add=True)
    class Meta:
        verbose_name = "حساب سیخ کباب"
        verbose_name_plural = "حساب‌های سیخ کباب"
    def __str__(self): return f"سیخ کباب {self.user} — {self.points}"


class WheelPrize(models.Model):
    KINDS = [("points", "سیخ کباب"), ("wallet", "اعتبار کیف پول"), ("none", "بدون جایزه")]
    label = models.CharField("برچسب روی گردونه", max_length=80)
    kind = models.CharField("نوع جایزه", max_length=10, choices=KINDS, default="none")
    amount = models.PositiveIntegerField("مقدار جایزه (سیخ یا تومان)", default=0)
    weight = models.PositiveSmallIntegerField("وزن شانس", default=10, help_text="احتمال نسبی؛ عدد بزرگ‌تر = شانس بیشتر")
    active = models.BooleanField("فعال", default=True)
    class Meta:
        ordering = ["pk"]
        verbose_name = "جایزهٔ گردونه"
        verbose_name_plural = "جوایز گردونهٔ شانس"
    def __str__(self): return self.label


class KebabLedger(models.Model):
    KINDS = [("purchase", "خرید سفارش"), ("wheel", "گردونهٔ شانس"), ("adjustment", "اصلاح مدیریتی")]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="kebab_ledger", verbose_name="مشتری")
    order = models.ForeignKey(Order, null=True, blank=True, on_delete=models.SET_NULL, related_name="kebab_entries", verbose_name="سفارش")
    kind = models.CharField("نوع", max_length=12, choices=KINDS)
    points_change = models.IntegerField("تغییر امتیاز (مثبت/منفی)")
    reason = models.CharField("توضیح", max_length=240, blank=True)
    created_at = models.DateTimeField("تاریخ", auto_now_add=True)
    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["order", "kind"], condition=models.Q(order__isnull=False) & models.Q(kind="purchase"), name="unique_kebab_per_order")]
        verbose_name = "گردش سیخ کباب"
        verbose_name_plural = "گردش‌های سیخ کباب"
    def __str__(self): return f"{self.get_kind_display()} {self.points_change:+d} — {self.user}"









class CatalogCoverFile(models.Model):
    class State(models.TextChoices):
        STAGED = "staged"
        ACTIVE = "active"
        RETIRED = "retired"

    name = models.CharField(max_length=100, primary_key=True)
    state = models.CharField(max_length=8, choices=State.choices)
    due_at = models.DateTimeField(null=True, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)


class IranKetabPage(models.Model):
    """Canonical source paths only. Stock and prices always come from a fresh page."""

    code = models.CharField(max_length=40, primary_key=True)
    path = models.CharField(max_length=512)


class CatalogBotJob(models.Model):
    class Mode(models.TextChoices):
        FULL = "full", "ثبت کتاب‌های تازه و به‌روزرسانی کامل"
        NEW = "new", "فقط ثبت کتاب‌های تازه"
        PRICE = "price", "فقط قیمت و موجودی"
        DETAILS = "details", "فقط مشخصات"
        COVERS = "covers", "فقط جلدهای خالی از فایل"
        REPAIR = "repair", "زنده | ترمیم جلدهای خالی"
        LIVE_STOCK = "live_stock", "زنده | فقط موجودی"
        LIVE_PRICE = "live_price", "زنده | فقط قیمت پشت جلد"
        LIVE_BOTH = "live_both", "زنده | قیمت و موجودی"
        FAST = "live_fast", "زنده | قیمت و موجودی سریع"
        REBUILD = "live_rebuild", "ایران‌کتاب | بازسازی کامل کاتالوگ"
        LIVE_META = "live_meta", "ایران‌کتاب | مشخصات و توضیحات"
        LIVE_COVERS = "live_covers", "ایران‌کتاب | عکس جلد"
        LIVE_IMPORT = "live_import", "زنده | ثبت تمام نسخه‌های اثر"
        LIVE_DESC = "live_desc", "زنده | تکمیل معرفی کتاب"
        LIVE_GROUP = "live_group", "زنده | گروه‌بندی تدریجی آثار"

    class Status(models.TextChoices):
        QUEUED = "queued", "در صف"
        RUNNING = "running", "در حال اجرا"
        PAUSED = "paused", "متوقف‌شده"
        DONE = "done", "انجام شد"
        FAILED = "failed", "ناموفق"

    publisher = models.CharField(max_length=160, blank=True)
    mode = models.CharField(max_length=12, choices=Mode.choices)
    preview = models.BooleanField(default=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.QUEUED)
    summary = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

def is_work_grouping_enabled(config=None):
    """Resolve work grouping flag from StoreSetting without extra queries when cached."""
    if config is None:
        config = StoreSetting.objects.filter(pk=1).only("work_grouping_enabled").first()
    if config is not None and config.work_grouping_enabled is not None:
        return bool(config.work_grouping_enabled)
    return bool(settings.BOOK_WORK_GROUPING_ENABLED)

