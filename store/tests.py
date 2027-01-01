"""تست‌های فروشگاه کباب و کتاب — هر بخش پس از تغییر باید سبز بماند."""
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, Client, override_settings
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta

from .models import (
    Book, Category, Order, OrderItem, Publisher, Review, ShippingRate, StoreSetting,
    KebabAccount, KebabLedger, WalletAccount, WalletTransaction, Coupon,
    Author, SepPayment, VerifiedMobile,
)

User = get_user_model()


class WalletAdminTests(TestCase):
    def test_admin_adjusts_balance_with_audit_and_rejects_stale_or_invalid_changes(self):
        admin_user = User.objects.create_superuser(username="wallet-admin")
        customer = User.objects.create_user(username="legacy-mobile-9120000000", email="buyer@example.test")
        wallet = WalletAccount.objects.create(user=customer, balance=10_000)
        VerifiedMobile.objects.create(user=customer, phone="+989120000000")
        Order.objects.create(user=customer, customer_name="خریدار نمونه", phone="09120000000",
                             tracking_code="WALLET-ADMIN", shipping_method="pickup", subtotal=10_000)
        change = reverse("admin:store_walletaccount_change", args=[wallet.pk])
        adjust = reverse("admin:store_walletaccount_adjust", args=[wallet.pk])
        self.client.force_login(User.objects.create_user(username="staff", is_staff=True))
        self.assertEqual(self.client.post(adjust).status_code, 403)
        self.client.force_login(admin_user)
        page = self.client.get(change)
        for text in ("خریدار نمونه", "09120000000", "buyer@example.test", adjust):
            self.assertContains(page, text)
        self.assertNotContains(page, "<summary>مدیران پنل</summary>", html=True)
        self.assertContains(self.client.get(reverse("admin:store_walletaccount_changelist"), {"q": "خریدار نمونه"}),
                            "خریدار نمونه")
        data = {"direction": "credit", "amount": 2_000, "note": "اصلاح نمونه", "version": wallet.updated_at.isoformat()}
        self.assertRedirects(self.client.post(adjust, data), change)
        self.assertContains(self.client.post(adjust, data), "موجودی تغییر کرده است.")
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 12_000)
        data.update(direction="debit", amount=12_001, version=wallet.updated_at.isoformat())
        self.assertEqual(self.client.post(adjust, data).status_code, 200)
        data["amount"] = 12_000
        self.assertRedirects(self.client.post(adjust, data), change)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 0)
        self.assertEqual(
            set(WalletTransaction.objects.filter(user=customer, kind="adjustment", status="posted", processed_by=admin_user)
                .values_list("direction", "amount")),
            {("credit", 2_000), ("debit", 12_000)},
        )


class MaintenanceModeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from django.contrib.auth.models import Group
        cls.config = StoreSetting.load()
        cls.config.maintenance_enabled = True
        cls.config.maintenance_bypass_key = "private-key-123"
        cls.config.save()
        cls.staff = User.objects.create_user(username="maintenance-staff", is_staff=True)
        cls.customer = User.objects.create_user(username="maintenance-customer")
        cls.role = Group.objects.create(name="Editor")

    def test_public_is_blocked_but_admin_has_access(self):
        response = self.client.get(reverse("faq"))
        self.assertEqual(response.status_code, 503)
        self.assertContains(response, "به زودی برمی‌گردیم", status_code=503)
        self.assertEqual(response["Cache-Control"], "no-store")
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("faq")).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)

    def test_roles_and_key_bypass(self):
        self.config.maintenance_roles.add(self.role)
        self.customer.groups.add(self.role)
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get(reverse("faq")).status_code, 200)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("faq") + "?wrong").status_code, 503)
        response = self.client.get(reverse("faq") + "?private-key-123")
        self.assertRedirects(response, reverse("faq"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("faq")).status_code, 200)
        self.config.maintenance_bypass_key = "rotated-key-456"
        self.config.save()
        self.assertEqual(self.client.get(reverse("faq")).status_code, 503)

    def test_admin_can_disable_maintenance(self):
        admin = User.objects.create_superuser(username="maintenance-admin", password="test-password")
        self.client.force_login(admin)
        url = reverse("admin:store-maintenance")
        self.assertContains(self.client.get(url), "تنظیمات حالت تعمیر")
        response = self.client.post(url, {
            "maintenance_message": "متن آزمایشی", "maintenance_admin_notice": "on",
        })
        self.assertRedirects(response, url, fetch_redirect_response=False)
        self.config.refresh_from_db()
        self.assertFalse(self.config.maintenance_enabled)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("faq")).status_code, 200)


class ProductAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(username="product-admin", password="test-password")
        cls.available = Book.objects.create(title="کتاب موجود", slug="available", price=100, stock=2)
        Book.objects.create(title="کتاب ناموجود", slug="unavailable", price=200, stock=0)

    def test_products_are_grouped_with_orders_and_filterable(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("admin:store_book_changelist"), {"availability": "available"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.available.title)
        self.assertNotContains(response, "کتاب ناموجود")
        self.assertContains(response, "kb-product-filters")
        sections = response.context["available_apps"]
        orders = next(section for section in sections if section["name"] == "سفارشات و محصولات")
        self.assertIn("Book", [model["object_name"] for model in orders["models"]])

    def test_product_editor_uses_autocomplete_and_product_sections(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("admin:store_book_change", args=[self.available.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "اطلاعات محصول")
        self.assertContains(response, "kb-product-editor")
        self.assertContains(response, "admin-autocomplete")
        self.assertContains(response, 'name="description"')
        self.assertContains(response, 'name="stock"')
        self.assertContains(response, 'name="categories"')

    def test_product_editor_add_page(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("admin:store_book_add"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "افزودن محصول")

    def test_product_editor_saves_changes(self):
        self.client.force_login(self.admin)
        url = reverse("admin:store_book_change", args=[self.available.pk])
        page = self.client.get(url)
        data = {"title": "عنوان تازه", "slug": self.available.slug, "price": "120",
                "stock": "3", "weight_grams": "0", "_continue": "1"}
        for inline in page.context["inline_admin_formsets"]:
            prefix = inline.formset.prefix
            data.update({f"{prefix}-TOTAL_FORMS": "0", f"{prefix}-INITIAL_FORMS": "0",
                         f"{prefix}-MIN_NUM_FORMS": "0", f"{prefix}-MAX_NUM_FORMS": "0"})
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.available.refresh_from_db()
        self.assertEqual((self.available.title, self.available.price, self.available.stock), ("عنوان تازه", 120, 3))


class LoginSessionTests(TestCase):
    def test_customer_session_expires_two_weeks_after_login_even_after_a_write(self):
        User.objects.create_user(username="session-user", password="test-session-password")
        login_time = timezone.now()
        with patch("django.utils.timezone.now", return_value=login_time):
            self.assertTrue(self.client.login(username="session-user", password="test-session-password"))

        with patch("django.utils.timezone.now", return_value=login_time + timedelta(days=13)):
            session = self.client.session
            session["cart"] = {"1": 1}
            session.save()
            self.assertEqual(session.get_expiry_date(), login_time + timedelta(days=14))

        with patch("django.utils.timezone.now", return_value=login_time + timedelta(days=14)):
            self.assertRedirects(self.client.get(reverse("account")), reverse("login") + "?next=" + reverse("account"))

    def test_staff_session_retains_the_one_day_expiry(self):
        staff = User.objects.create_user(username="session-staff", is_staff=True)
        login_time = timezone.now()
        with patch("django.utils.timezone.now", return_value=login_time):
            self.client.force_login(staff)
            self.assertEqual(self.client.session.get_expiry_date(), login_time + timedelta(days=1))


class SetupMixin:
    @classmethod
    def setUpTestData(cls):
        cls.settings_obj = StoreSetting.load()
        cls.settings_obj.free_shipping_threshold = 0
        cls.settings_obj.save()
        cls.publisher = Publisher.objects.create(name="نشر آزمون", slug="test-pub")
        cls.author = Author.objects.create(name="نویسنده آزمون", slug="test-author")
        cls.category = Category.objects.create(name="رمان", slug="roman")
        cls.book = Book.objects.create(
            title="کتاب آزمون", slug="test-book", price=100_000, sale_price=90_000,
            stock=5, weight_grams=500, publisher=cls.publisher, author=cls.author,
            pages=200, publication_year=1400,
        )
        cls.book.categories.add(cls.category)
        cls.cheap = Book.objects.create(title="ارزان", slug="cheap-book", price=20_000, stock=10, publisher=cls.publisher)
        cls.cheap.categories.add(cls.category)
        cls.out = Book.objects.create(title="ناموجود", slug="out-book", price=50_000, stock=0)

        cls.user = User.objects.create_user(username="buyer", password="pass-123456", first_name="خریدار", last_name="تستی")
        WalletAccount.objects.create(user=cls.user, balance=500_000)
        cls.kebab = KebabAccount.objects.create(user=cls.user)

    def setUp(self):
        self.client = Client()


class PublicPagesTests(SetupMixin, TestCase):
    def test_home_ok(self):
        r = self.client.get(reverse("home"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "کباب و کتاب")

    def test_homepage_ticker_settings_and_escaping(self):
        config = StoreSetting.load()
        config.homepage_ticker_text = " ارسال سریع | | <b>کتاب</b> "
        config.homepage_ticker_speed = 36
        config.save()
        response = self.client.get(reverse("home"))
        self.assertEqual(response.context["ticker_items"], ["ارسال سریع", "<b>کتاب</b>"])
        self.assertContains(response, 'data-speed="36"')
        self.assertContains(response, "&lt;b&gt;کتاب&lt;/b&gt;")

        config.homepage_ticker_enabled = False
        config.save(update_fields=["homepage_ticker_enabled"])
        self.assertNotContains(self.client.get(reverse("home")), "data-home-ticker")

    def test_catalog_filters_keep_search_and_current_path(self):
        shop = reverse("book_list")
        response = self.client.get(shop, {"q": "نمونه", "min_price": "100", "page": 1})
        self.assertContains(response, '<details class="shopsidebar filter-panel">')
        self.assertContains(response, f'<form method="get" action="{shop}">')
        self.assertContains(response, 'name="q" value="نمونه"')
        self.assertContains(response, f'{shop}?{response.context["stock_query"].replace("&", "&amp;")}')
        self.assertIn("min_price=100&stock=1", response.context["stock_query"])
        self.assertIn("q=", response.context["clear_query"])
        self.assertNotIn("min_price", response.context["clear_query"])
        self.assertNotContains(response, "فقط تخفیف‌دارها")
        self.assertNotContains(response, 'sort=rating')

    def test_catalog_mode_hides_prices_and_blocks_direct_purchases(self):
        config = StoreSetting.load()
        config.catalog_mode = True
        config.save(update_fields=["catalog_mode"])
        self.assertRedirects(self.client.get(reverse("checkout")), reverse("book_list"))
        self.client.force_login(self.user)

        listing = self.client.get(reverse("book_list"))
        self.assertContains(listing, "اطلاعات بیشتر")
        self.assertNotContains(listing, "data-cart-add")
        detail = self.client.get(self.book.get_absolute_url())
        self.assertNotContains(detail, "currentprice")
        self.assertNotContains(detail, '"offers"')

        paths = [
            reverse("cart_add", args=[self.book.pk]),
            reverse("checkout"),
            reverse("sep_start"),
            reverse("wallet"),
        ]
        for path in paths:
            with self.subTest(path=path):
                self.assertRedirects(self.client.post(path), reverse("book_list"))
        self.assertFalse(Order.objects.exists())

        staff = User.objects.create_user(username="catalog-staff", is_staff=True)
        VerifiedMobile.objects.create(user=staff, phone="+989120000001")
        self.client.force_login(staff)
        detail = self.client.get(self.book.get_absolute_url())
        self.assertContains(detail, "data-cart-add")
        self.assertRedirects(
            self.client.post(reverse("cart_add", args=[self.book.pk]), {"quantity": 1}),
            reverse("cart"),
        )
        self.assertEqual(self.client.get(reverse("checkout")).status_code, 200)
        self.assertFalse(Order.objects.exists())

        self.client.logout()
        config.catalog_mode = False
        config.save(update_fields=["catalog_mode"])
        self.assertContains(self.client.get(self.book.get_absolute_url()), "data-cart-add")

    def test_book_list_sorts(self):
        for sort in ("popular", "cheap", "expensive", "rating", "newest"):
            r = self.client.get(reverse("book_list"), {"sort": sort})
            self.assertEqual(r.status_code, 200)
        r = self.client.get(reverse("book_list"), {"sort": "cheap"})
        books = list(r.context["books"])
        self.assertEqual(books[0].pk, self.cheap.pk)

    def test_bestsellers_rank_by_confirmed_quantity(self):
        for status, book, quantity in (
            ("paid", self.book, 2),
            ("delivered", self.book, 3),
            ("shipped", self.cheap, 4),
            ("pending", self.cheap, 100),
            ("cancelled", self.cheap, 100),
        ):
            order = Order.objects.create(tracking_code=status, status=status, subtotal=100_000)
            OrderItem.objects.create(
                order=order, book=book, title_snapshot=book.title,
                unit_price=100_000, quantity=quantity,
            )

        listing = self.client.get(reverse("book_list"))
        self.assertContains(listing, 'sort=popular"')
        response = self.client.get(reverse("book_list"), {"sort": "popular"})
        self.assertContains(response, 'class="active" aria-current="true">پرفروش‌ترین')
        self.assertEqual(
            [(book.pk, book.sold_count) for book in list(response.context["books"])[:2]],
            [(self.book.pk, 5), (self.cheap.pk, 4)],
        )

        with patch("store.views.BESTSELLER_LIMIT", 1):
            capped = self.client.get(reverse("book_list"), {"sort": "popular"})
        ranked = list(capped.context["books"])
        self.assertEqual(ranked[0].pk, self.book.pk)
        self.assertEqual(ranked[0].sold_count, 5)
        self.assertTrue(all(book.sold_count is None for book in ranked[1:]))
        self.assertEqual({book.pk for book in ranked}, set(Book.objects.public().values_list("pk", flat=True)))

    def test_book_list_filters(self):
        r = self.client.get(reverse("book_list"), {"category": self.category.slug})
        self.assertContains(r, "کتاب آزمون")
        r = self.client.get(reverse("book_list"), {"stock": "1"})
        self.assertNotContains(r, "out-book")
        r = self.client.get(reverse("book_list"), {"decade": "1400"})
        self.assertContains(r, "کتاب آزمون")
        r = self.client.get(reverse("book_list"), {"min_price": "50000", "max_price": "150000"})
        self.assertNotContains(r, "cheap-book")

    def test_book_detail_elements(self):
        r = self.client.get(self.book.get_absolute_url())
        self.assertNotContains(r, "<b>گارانتی</b>")
        self.assertNotContains(r, "<b>اصالت کالا</b>")
        self.assertContains(r, "قیمت فعلی")

    def test_static_pages_ok(self):
        for name in ("pledge", "bank_accounts", "faq", "about", "terms", "shipping_info", "return_policy", "postal_tracking"):
            r = self.client.get(reverse(name))
            self.assertEqual(r.status_code, 200, name)
        self.assertEqual(self.client.get("/privacy-policy/").status_code, 404)
        self.assertContains(r, f'<a href="{reverse("terms")}">قوانین و مقررات</a>', html=True)

    def test_order_lookup_finds_order(self):
        Order.objects.create(tracking_code="ABC123", customer_name="م", phone="09120000000", shipping_method="pickup", subtotal=10_000)
        r = self.client.post(reverse("order_lookup"), {"code": "ABC123", "phone": "09120000000"})
        self.assertContains(r, "ABC123")


class PublisherSortTests(SetupMixin, TestCase):
    def test_price_and_sales_keep_publisher_scope(self):
        url = reverse("publisher_detail", args=[self.publisher.slug])
        Book.objects.create(title="other", slug="other", price=1)
        order = Order.objects.create(tracking_code="SORT", status="paid", subtotal=90000)
        OrderItem.objects.create(order=order, book=self.book, quantity=1, unit_price=90000)
        for sort in ("cheap", "expensive", "popular"):
            response = self.client.get(url, {"sort": sort})
            books = list(response.context["page_obj"])
            self.assertEqual({b.pk for b in books}, set(self.publisher.books.public().values_list("pk", flat=True)))
            if sort == "popular":
                self.assertEqual(books[0], self.book)
            else:
                prices = [b.current_price for b in books]
                self.assertEqual(prices, sorted(prices, reverse=sort == "expensive"))


class CartTests(SetupMixin, TestCase):
    @override_settings(IPPANEL_ENABLED=True, IPPANEL_API_KEY="test", IPPANEL_SENDER="test", IPPANEL_LOGIN_PATTERN="login")
    @patch("store.mobile_login.send_pattern")
    def test_guest_tenth_copy_preserved_through_login(self, send):
        add = reverse("cart_add", args=[self.cheap.pk])
        cart = reverse("cart")
        self.assertRedirects(self.client.post(add, {"quantity": 9}), cart)
        result = self.client.post(reverse("cart_add", args=[self.book.pk]), HTTP_ACCEPT="application/json")
        target = reverse("login") + "?next=" + cart
        self.assertEqual(result.json()["redirect"], target)
        self.assertRedirects(self.client.get(cart), target, fetch_redirect_response=False)
        self.client.post(add)
        saved = self.client.session["cart"]
        self.assertEqual(sum(saved.values()), 10)
        self.client.post(target, {"phone": "09123456789"})
        response = self.client.post(target, {"action": "verify", "code": send.call_args.args[2]["code"]})
        self.assertRedirects(response, cart)
        self.assertEqual(self.client.session["cart"], saved)
        self.client.post(add)
        self.assertEqual(sum(self.client.session["cart"].values()), 11)

    def test_guest_update_requires_login_at_ten(self):
        update = reverse("cart_update", args=[self.cheap.pk])
        self.assertRedirects(self.client.post(update, {"quantity": 10}),
                             reverse("login") + "?next=/cart/", fetch_redirect_response=False)

    def test_quantity_buttons_update_line_and_total(self):
        add_url = reverse("cart_add", args=[self.book.pk])
        update_url = reverse("cart_update", args=[self.book.pk])
        self.client.post(add_url)
        cart = self.client.get(reverse("cart"))
        self.assertContains(cart, 'value="decrease"')
        self.assertContains(cart, 'value="increase"')
        self.assertNotContains(cart, "header-logout")
        for action, expected in (("increase", 2), ("decrease", 1), ("decrease", 1)):
            cart = self.client.post(update_url, {"adjust": action}, follow=True)
            self.assertEqual(self.client.session["cart"][str(self.book.pk)], expected)
            self.assertEqual(cart.context["total"], expected * self.book.current_price)
        self.book.stock = 1
        self.book.save(update_fields=["stock"])
        cart = self.client.post(update_url, {"adjust": "increase"}, follow=True)
        self.assertEqual(cart.context["lines"][0]["quantity"], 1)
        self.assertContains(cart, "<small>موجود</small>")
        self.assertNotContains(cart, "۱ نسخه موجود")

    def test_add_update_remove(self):
        r = self.client.post(reverse("cart_add", args=[self.book.pk]), {"quantity": 2})
        self.assertEqual(self.client.session["cart"][str(self.book.pk)], 2)
        self.client.post(reverse("cart_update", args=[self.book.pk]), {"quantity": 1})
        self.assertEqual(self.client.session["cart"][str(self.book.pk)], 1)
        self.client.post(reverse("cart_remove", args=[self.book.pk]))
        self.assertNotIn(str(self.book.pk), self.client.session["cart"])

    def test_add_clamps_to_stock(self):
        r = self.client.post(reverse("cart_add", args=[self.book.pk]), {"quantity": 99})
        self.assertEqual(self.client.session["cart"][str(self.book.pk)], 5)

    def test_cannot_add_out_of_stock(self):
        self.client.post(reverse("cart_add", args=[self.out.pk]), {"quantity": 1})
        self.assertEqual(self.client.session.get("cart", {}), {})

    def test_stale_cart_lines_are_cleaned(self):
        s = self.client.session
        s["cart"] = {str(self.out.pk): 1, "999999": 2, str(self.book.pk): 99}
        s.save()
        r = self.client.get(reverse("cart"))
        self.assertEqual(self.client.session["cart"], {str(self.book.pk): 5})


class CheckoutTests(SetupMixin, TestCase):
    def _fill_cart(self):
        s = self.client.session
        s["cart"] = {str(self.book.pk): 2}
        s.save()

    def _submit(self, data):
        if not self.client.session.get("checkout_key"):
            self.client.get(reverse("checkout"))
        return self.client.post(reverse("checkout"), {
            **data, "checkout_key": self.client.session.get("checkout_key", ""),
        })

    def test_guest_cannot_reserve_stock(self):
        self._fill_cart()
        self.assertRedirects(
            self.client.post(reverse("checkout")), reverse("register") + "?next=/checkout/",
            fetch_redirect_response=False,
        )
        self.assertFalse(Order.objects.exists())
        self.book.refresh_from_db()
        self.assertEqual(self.book.stock, 5)

    def test_duplicate_checkout_and_expiry(self):
        from django.core.management import call_command

        self._verified_login()
        self._fill_cart()
        self.client.get(reverse("checkout"))
        data = {
            "customer_name": "مشتری", "phone": "09129999999", "province": "تهران", "city": "تهران", "shipping_method": "pickup",
            "checkout_key": self.client.session["checkout_key"],
        }
        for _ in range(2):
            response = self.client.post(reverse("checkout"), data)
            order = Order.objects.get()
            self.assertRedirects(response, reverse("checkout", query={"order": order.pk}))
        self.assertEqual(order.phone, "09120000000")
        self.book.refresh_from_db()
        self.assertEqual(self.book.stock, 3)
        Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(hours=2))
        call_command("maintain_store_security")
        call_command("maintain_store_security")
        order.refresh_from_db()
        self.book.refresh_from_db()
        self.assertEqual(order.status, "cancelled")
        self.assertEqual(self.book.stock, 5)

    def _verified_login(self):
        VerifiedMobile.objects.create(user=self.user, phone="+989120000000")
        self.client.force_login(self.user)

    def test_wallet_pays_for_checkout_without_tracking_credit(self):
        self._verified_login()
        self._fill_cart()
        r = self._submit({
            "customer_name": "خریدار تستی", "phone": "09120000000",
            "address": "تهران", "province": "تهران", "city": "تهران", "shipping_method": "pickup", "use_wallet": "on",
        })
        order = Order.objects.latest("pk")
        self.assertEqual(order.status, "paid")
        self.assertEqual(order.postal_credit, 0)
        self.assertEqual(order.remaining_payment, 0)
        self.assertContains(self.client.get(reverse("account")), "خریدار تستی")
        self._fill_cart()
        checkout = self.client.get(reverse("checkout"))
        self.assertEqual(checkout.context["form"].initial["customer_name"], "خریدار تستی")
        self.assertEqual(checkout.context["form"].initial["address"], "تهران")
        wallet = WalletAccount.objects.get(user=self.user)
        self.assertFalse(KebabLedger.objects.filter(order=order, kind="purchase").exists())
        self.assertEqual(wallet.balance, 500_000 - order.wallet_amount)
        self.assertFalse(WalletTransaction.objects.filter(order=order, kind="postal_credit").exists())

    @override_settings(SEP_TERMINAL_ID="123", SEP_PUBLIC_ORIGIN="https://shop.example")
    def test_insufficient_wallet_is_rejected_and_saman_charges_the_full_amount(self):
        self._verified_login()
        self._fill_cart()
        WalletAccount.objects.filter(user=self.user).update(balance=5000)
        checkout_url = reverse("checkout")
        page = self.client.get(checkout_url)
        self.assertContains(page, 'type="checkbox" name="use_wallet"')
        self.assertContains(page, 'id="checkout-wallet-option" hidden')
        self.assertContains(page, 'id="checkout-shipping-cost"')
        self.assertContains(page, 'type="radio" name="shipping_method"')
        self.assertNotContains(page, '<select name="shipping_method"')
        self.assertNotContains(page, 'name="email"')
        self.assertNotContains(page, 'id_address_helptext')
        self.assertNotContains(page, 'placeholder="مثلاً زمان مناسب تحویل یا توضیح برای سفارش"')
        self.assertNotContains(page, f'<a href="{reverse("terms")}">شرایط خرید</a>', html=True)
        self.assertLess(page.content.index(b'id="id_shipping_method"'), page.content.index(b'class="checkout-payment"'))
        data = {
            "checkout_key": self.client.session["checkout_key"],
            "customer_name": "مشتری", "province": "تهران", "city": "تهران",
            "shipping_method": "pickup",
        }
        with patch("store.sep.post_json", return_value={"status": 1, "token": "test-token"}) as api:
            response = self.client.post(checkout_url, {**data, "use_wallet": "on"})
            self.assertContains(response, "موجودی کیف پول برای پرداخت کل سفارش کافی نیست.")
            self.assertFalse(Order.objects.exists())
            api.assert_not_called()
            response = self.client.post(checkout_url, data)
            self.assertTemplateUsed(response, "store/sep_redirect.html")
            self.assertContains(response, 'id="sep-continue"')
            self.assertContains(response, "test-token")
            order = Order.objects.get(user=self.user)
            self.assertEqual(order.status, "pending")
            self.assertEqual(order.wallet_amount, 0)
            self.assertEqual(order.remaining_payment, order.total)
            self.assertEqual(api.call_args.args[1]["Amount"], order.total * 10)
            self.assertRedirects(self.client.post(checkout_url, data), reverse("checkout", query={"order": order.pk}))
            self.assertContains(self.client.post(reverse("sep_start")), "test-token")
            api.assert_called_once()
        self.assertEqual(SepPayment.objects.count(), 1)
        self.assertFalse(WalletTransaction.objects.filter(order=order, kind="order_payment").exists())
        self.assertEqual(WalletAccount.objects.get(user=self.user).balance, 5000)
        self.assertFalse(self.client.session["cart"])

    @override_settings(
        MELLAT_ENABLED=True, MELLAT_TERMINAL_ID="123", MELLAT_USERNAME="test",
        MELLAT_PASSWORD="test", MELLAT_PUBLIC_ORIGIN="https://shop.example",
        SEP_TERMINAL_ID="456", SEP_PUBLIC_ORIGIN="https://shop.example",
    )
    def test_checkout_opens_selected_mellat_gateway_directly(self):
        self._verified_login()
        self._fill_cart()
        with patch("store.mellat.call_bank", return_value="0,RefToken") as mellat, patch("store.sep.post_json") as sep:
            response = self._submit({
                "customer_name": "مشتری", "province": "تهران", "city": "تهران",
                "shipping_method": "pickup", "payment_method": "mellat",
            })
        order = Order.objects.get(user=self.user)
        self.assertTemplateUsed(response, "store/mellat_redirect.html")
        self.assertContains(response, 'id="sep-continue"')
        self.assertEqual(order.sep_payments.get().provider, "mellat")
        self.assertEqual(mellat.call_args.args[2]["amount"], order.total * 10)
        sep.assert_not_called()

    @override_settings(SEP_TERMINAL_ID="123", SEP_PUBLIC_ORIGIN="https://shop.example")
    def test_checkout_full_wallet_skips_gateway_even_when_saman_available(self):
        self._verified_login()
        self._fill_cart()
        with patch("store.sep.post_json") as api:
            response = self._submit({
                "customer_name": "مشتری", "province": "تهران", "city": "تهران",
                "shipping_method": "pickup", "use_wallet": "on",
            })
            order = Order.objects.get(user=self.user)
            self.assertRedirects(response, reverse("checkout", query={"order": order.pk}))
            api.assert_not_called()
        self.assertEqual((order.status, order.wallet_amount), ("paid", order.total))
        self.assertFalse(SepPayment.objects.exists())

    @override_settings(SEP_TERMINAL_ID="123", SEP_PUBLIC_ORIGIN="https://shop.example")
    def test_saman_selection_keeps_wallet_balance_and_bank_failure_can_be_retried(self):
        self._verified_login()
        self._fill_cart()
        with patch("store.sep.post_json", side_effect=[OSError(), {"status": 1, "token": "test-token"}]) as api:
            response = self._submit({
                "customer_name": "مشتری", "province": "تهران", "city": "تهران",
                "shipping_method": "pickup", "payment_method": "sep", "use_wallet": "on",
            })
            self.assertTemplateUsed(response, "store/sep_result.html")
            order = Order.objects.get(user=self.user)
            self.assertEqual((order.status, order.wallet_amount), ("pending", 0))
            self.assertEqual(WalletAccount.objects.get(user=self.user).balance, 500000)
            self.assertEqual(api.call_args.args[1]["Amount"], order.total * 10)
            self.assertContains(self.client.post(reverse("sep_start")), "test-token")
        self.assertEqual(set(order.sep_payments.values_list("state", flat=True)), {"failed", "issued"})

    def test_legacy_coupon_is_ignored_at_checkout(self):
        Coupon.objects.create(code="SAVE10", discount_type="percent", value=50, maximum_discount=20_000, per_customer_limit=1)
        self._verified_login()
        self._fill_cart()
        r = self._submit({
            "customer_name": "م", "phone": "09120000000", "address": "تهران",
            "province": "تهران", "city": "تهران", "shipping_method": "pickup", "coupon_code": "SAVE10", "use_wallet": False,
        })
        order = Order.objects.latest("pk")
        self.assertEqual(order.coupon_discount, 0)
        self.assertIsNone(order.coupon_id)

    def test_postal_fee_and_order_without_payment(self):
        self._verified_login()
        self._fill_cart()
        wallet = WalletAccount.objects.get(user=self.user)
        starting_balance = wallet.balance
        response = self._submit({
            "customer_name": "مشتری", "province": "تهران", "city": "شهریار",
            "address": "نشانی نمونه", "postal_code": "1234567890", "shipping_method": "post_insured",
        })
        order = Order.objects.get()
        self.assertRedirects(response, reverse("checkout", query={"order": order.pk}))
        self.assertEqual(order.status, "pending")
        self.assertEqual(order.shipping_cost, 240_000 + order.subtotal * 55 // 1000)
        self.assertEqual(order.items.get().quantity, 2)
        self.assertEqual(order.wallet_amount, 0)
        self.assertFalse(order.sep_payments.exists())
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, starting_balance)

    def test_supplier_availability_supports_multiple_copies_through_checkout(self):
        self._verified_login()
        Book.objects.filter(pk=self.book.pk).update(stock=1, last_stock_status_reason="explicit")
        self.client.post(reverse("cart_add", args=[self.book.pk]))
        cart = self.client.post(
            reverse("cart_update", args=[self.book.pk]), {"adjust": "increase"}, follow=True,
        )
        self.assertEqual(cart.context["lines"][0]["quantity"], 2)
        self.assertEqual(cart.context["cart_count"], 2)
        self.assertContains(cart, "<small>موجود</small>")

        response = self._submit({
            "customer_name": "مشتری", "province": "تهران", "city": "شهریار",
            "address": "نشانی نمونه", "postal_code": "1234567890", "shipping_method": "post_insured",
        })
        order = Order.objects.get()
        self.assertRedirects(response, reverse("checkout", query={"order": order.pk}))
        self.assertEqual(order.items.get().quantity, 2)
        self.assertFalse(order.items.get().stock_reserved)
        self.book.refresh_from_db()
        self.assertEqual(self.book.stock, 1)

        from .wallet_services import settle_order_discounts
        settle_order_discounts(order, "cancelled")
        self.book.refresh_from_db()
        self.assertEqual(self.book.stock, 1)

    def test_pickup_is_rejected_outside_tehran_city(self):
        self._verified_login()
        self._fill_cart()
        response = self._submit({
            "customer_name": "مشتری", "province": "تهران", "city": "شهریار", "shipping_method": "pickup",
        })
        self.assertContains(response, "این روش ارسال برای شهر مقصد در دسترس نیست.")
        self.assertFalse(Order.objects.exists())


class HistoricalOrderTests(SetupMixin, TestCase):
    def test_retired_public_pages_are_unavailable(self):
        for route in ("/kebab/", "/kebab/wheel/", "/diamond/", "/diamond-membership/", "/diamond/buy/1/", "/my-account/diamond/"):
            with self.subTest(route=route):
                self.assertEqual(self.client.get(route).status_code, 404)

    def test_kebab_revoked_on_cancel(self):
        from .wallet_services import settle_order_discounts
        order = Order.objects.create(user=self.user, tracking_code="KEBAB1", customer_name="م", phone="09120000000", shipping_method="pickup", subtotal=100_000, status="paid")
        self.kebab.points = self.kebab.total_earned = 10
        self.kebab.save()
        KebabLedger.objects.create(user=self.user, order=order, kind="purchase", points_change=10)
        settle_order_discounts(order, "cancelled")
        self.kebab.refresh_from_db()
        self.assertEqual(self.kebab.points, 0)

    def test_cancel_restocks_items(self):
        from .wallet_services import settle_order_discounts
        order = Order.objects.create(user=self.user, tracking_code="RESTCK1", customer_name="م", phone="09120000000", shipping_method="pickup", subtotal=180_000, status="paid")
        OrderItem.objects.create(order=order, book=self.book, title_snapshot=self.book.title, unit_price=90_000, quantity=2)
        self.book.stock = 3
        self.book.save()
        settle_order_discounts(order, "cancelled")
        self.book.refresh_from_db()
        self.assertEqual(self.book.stock, 5)
        order.refresh_from_db()
        self.assertTrue(order.stock_released)
        # اجرای دوباره نبود تغییر مضاعف
        settle_order_discounts(order, "refunded")
        self.book.refresh_from_db()
        self.assertEqual(self.book.stock, 5)


class SupportChatTests(TestCase):
    def test_chat_delivers_messages_and_only_returns_the_current_users_replies(self):
        from .models import SupportTicket

        user = User.objects.create_user(username="chat-user")
        another = User.objects.create_user(username="another-chat-user")
        SupportTicket.objects.create(user=another, subject="Other", message="Private")
        self.client.force_login(user)
        url = reverse("support_messages")
        result = self.client.post(url, {"subject": "استعلام کتاب", "message": "نام کتاب"}, HTTP_ACCEPT="application/json")
        self.assertEqual(result.status_code, 201)
        SupportTicket.objects.filter(pk=result.json()["id"], user=user).update(reply="پاسخ فروشگاه")
        conversations = self.client.get(url, HTTP_ACCEPT="application/json").json()["conversations"]
        self.assertEqual(len(conversations), 1)
        self.assertEqual(conversations[0]["reply"], "پاسخ فروشگاه")

    def test_staff_reply_in_conversation_is_visible_in_customer_chat(self):
        from .models import SupportTicket

        customer = User.objects.create_user(username="conversation-customer")
        admin = User.objects.create_superuser(username="conversation-admin")
        conversation = SupportTicket.objects.create(user=customer, subject="استعلام", message="این کتاب موجود است؟")
        order = Order.objects.create(
            user=customer, tracking_code="CHAT-ORDER", customer_name="مشتری آزمایشی چت",
            phone="09123456789", address="نشانی سفارش چت", subtotal=100000,
            shipping_method="post_standard",
        )
        self.client.force_login(admin)
        path = reverse("admin:store_supportticket_change", args=[conversation.pk])
        response = self.client.get(path)
        self.assertContains(response, "admin-conversation-bubble")
        self.assertContains(response, conversation.message)
        self.assertContains(response, order.customer_name)
        self.assertContains(response, order.tracking_code)
        self.assertContains(response, order.address)
        result = self.client.post(path, {"reply": "بله، موجود است.", "_continue": "1"})
        self.assertEqual(result.status_code, 302)
        self.client.force_login(customer)
        response = self.client.get(reverse("support_messages"), HTTP_ACCEPT="application/json")
        self.assertEqual(response.json()["conversations"][0]["reply"], "بله، موجود است.")


class AuthTests(SetupMixin, TestCase):
    def test_register_login(self):
        with patch("store.mobile_login.configured", return_value=True), patch("store.mobile_login.send_pattern") as send:
            self.client.post(reverse("register"), {"phone": "09123456789"})
            self.assertFalse(VerifiedMobile.objects.filter(phone="+989123456789").exists())
            code = send.call_args.args[2]["code"]
            r = self.client.post(reverse("register"), {"action": "verify", "code": code})
        self.assertRedirects(r, reverse("home"))
        user = User.objects.get(verifiedmobile__phone="+989123456789")
        self.assertEqual(user.verifiedmobile.phone, "+989123456789")
        self.assertFalse(user.has_usable_password())

    def test_review_requires_login_and_upsert(self):
        config = StoreSetting.load()
        config.catalog_mode = True
        config.save(update_fields=["catalog_mode"])
        detail = self.book.get_absolute_url()
        review_data = {"rating": 5, "body": "عالی بود", "approved": True}
        response = self.client.post(detail, review_data)
        self.assertRedirects(response, reverse("login") + f"?next={detail}")

        self.client.force_login(self.user)
        response = self.client.post(detail, review_data, follow=True)
        self.assertContains(response, "دیدگاه شما ثبت شد و پس از تأیید مدیر نمایش داده می‌شود.")
        review = Review.objects.get(book=self.book, user=self.user)
        self.assertFalse(review.approved)
        self.assertNotContains(response, review.body)
        self.assertNotContains(response, "aggregateRating")

        change = reverse("admin:store_review_change", args=[review.pk])
        moderation_data = {"book": self.book.pk, "user": self.user.pk, **review_data}
        self.assertEqual(self.client.post(change, moderation_data).status_code, 302)
        review.refresh_from_db()
        self.assertFalse(review.approved)
        moderator = Client()
        moderator.force_login(User.objects.create_superuser(username="review-admin"))
        with self.settings(ADMIN_RECAPTCHA_ENABLED=False):
            self.assertContains(moderator.get(change), review.body)
            self.assertEqual(moderator.post(change, moderation_data).status_code, 302)
        review.refresh_from_db()
        self.assertTrue(review.approved)
        guest_page = Client().get(detail)
        self.assertContains(guest_page, review.body)
        self.assertContains(guest_page, '"reviewCount": 1')
        self.assertNotContains(guest_page, '"offers":')

        self.client.post(detail, {"rating": 4, "body": "خوب بود"})
        self.assertEqual(Review.objects.filter(book=self.book, user=self.user).count(), 1)
        review.refresh_from_db()
        self.assertEqual(review.rating, 4)
        self.assertFalse(review.approved)
        guest_page = Client().get(detail)
        self.assertNotContains(guest_page, review.body)
        self.assertNotContains(guest_page, "aggregateRating")


class SecurityBaselineTests(SetupMixin, TestCase):
    def test_admin_requires_login(self):
        r = self.client.get(reverse("admin:index"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("login", r.url)

    def test_wallet_page_requires_login(self):
        r = self.client.get(reverse("wallet"))
        self.assertEqual(r.status_code, 302)

    def test_xss_escaped_in_book_title(self):
        evil = Book.objects.create(title="<script>alert(1)</script>", slug="evil-book", price=1)
        r = self.client.get(evil.get_absolute_url())
        self.assertNotContains(r, "<script>alert(1)</script>")
        r = self.client.get(reverse("book_list"), {"q": "<script>"})
        self.assertEqual(r.status_code, 200)

    def test_order_lookup_without_match_shows_error(self):
        r = self.client.post(reverse("order_lookup"), {"code": "NOPE", "phone": "09120000000"})
        self.assertContains(r, "پیدا نشد")


class RateLimitAndSecurityTests(SetupMixin, TestCase):
    def test_rate_limit_blocks_after_threshold(self):
        from django.core.cache import cache
        cache.clear()
        with patch("store.middleware.time", return_value=1000):
            for _ in range(15):
                self.client.post(reverse("register"), {"phone": ""})
            r = self.client.post(reverse("login"), {"phone": ""})
        self.assertEqual(r.status_code, 429)

    def test_cart_limit_uses_route_and_ignores_untrusted_forwarded_header(self):
        from django.test import override_settings

        rules = {"cart_add": {"POST": (1, 300)}}
        with override_settings(RATELIMIT_RULES=rules):
            self.client.post(reverse("cart_add", args=[self.book.pk]), HTTP_X_FORWARDED_FOR="192.0.2.1")
            response = self.client.post(reverse("cart_add", args=[self.out.pk]), HTTP_X_FORWARDED_FOR="192.0.2.2")
        self.assertEqual(response.status_code, 429)

    def test_staff_without_order_access_cannot_print(self):
        staff = User.objects.create_user(username="limited-staff", is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(reverse("admin:store-order-print", args=[1])).status_code, 403)

    def test_rate_limit_not_applied_to_public_pages(self):
        from django.core.cache import cache
        cache.clear()
        for _ in range(6):
            r = self.client.get(reverse("home"))
        self.assertEqual(r.status_code, 200)

    def test_security_headers(self):
        r = self.client.get(reverse("home"))
        self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
        self.assertTrue(r.headers.get("X-Content-Type-Options", "").lower() in ("nosniff", ""))

    def test_customer_auth_pages_do_not_request_passwords(self):
        with patch("store.mobile_login.configured", return_value=True):
            for route in ("login", "register", "mobile_login"):
                response = self.client.get(reverse(route))
                self.assertContains(response, 'name="phone"')
                self.assertNotContains(response, 'type="password"')
                self.assertNotContains(response, 'name="username"')
