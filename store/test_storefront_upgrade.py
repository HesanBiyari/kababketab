from datetime import date, datetime, timezone as utc
from unittest.mock import Mock, patch

import requests
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from .destinations import cities_by_province
from .forms import CheckoutForm
from .local_dates import JalaliDateField, display_jalali
from .models import Book, CatalogBotJob, DeliveryAddress, Order, ShippingRate, VerifiedMobile, WalletAccount


class JalaliDatesTests(SimpleTestCase):
    def test_leap_year_and_tehran_midnight(self):
        field = JalaliDateField()
        self.assertEqual(field.clean("۱۳۹۹/۱۲/۳۰"), date(2021, 3, 20))
        self.assertEqual(field.clean("۱۴۰۰/۰۱/۰۱"), date(2021, 3, 21))
        self.assertEqual(
            display_jalali(datetime(2021, 3, 20, 20, 31, tzinfo=utc.utc)),
            "۱۴۰۰/۰۱/۰۱ · ۰۰:۰۱",
        )
        self.assertEqual(display_jalali(None), "—")
        self.assertIsNone(JalaliDateField(required=False).clean(""))
        for value in ("۱۴۰۰/۱۲/۳۰", "۱۴۰۰/۱۳/۰۱", "1400/2/0", "9999/01/01"):
            with self.subTest(value=value), self.assertRaisesMessage(ValidationError, "تاریخ شمسی معتبر"):
                field.clean(value)


class DestinationAccountTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.user = User.objects.create_user(username="destination", first_name="آزمایشی")
        cls.other = User.objects.create_user(username="private")
        VerifiedMobile.objects.create(user=cls.user, phone="+989120001234")
        cls.book = Book.objects.create(title="آزمون مقصد", slug="destination-book", price=100000, stock=5)
        for method in ("pickup", "post_standard"):
            ShippingRate.objects.update_or_create(code=method, defaults={"price": 0, "active": True})
        cls.legacy = Order.objects.create(
            user=cls.user, tracking_code="OLDDEST", customer_name="آزمایشی", phone="09120001234",
            province="استان فارس", city="روستای آزمون", address="نشانی قدیمی", postal_code="1234567890",
            subtotal=100000, shipping_method="post_standard",
        )
        cls.private_order = Order.objects.create(
            user=cls.other, tracking_code="PRIVATEDEST", customer_name="آزمایشی", phone="09120005678",
            subtotal=100000, shipping_method="post_standard",
        )
        cls.private_address = DeliveryAddress.objects.create(
            user=cls.other, province="قم", city="قم", address="نشانی خصوصی", postal_code="1234567890",
        )
        WalletAccount.objects.create(user=cls.user, balance=12345)

    def setUp(self):
        self.client.force_login(self.user)

    def test_real_cities_are_linked_to_their_province(self):
        data = cities_by_province()
        self.assertEqual(len(data), 31)
        self.assertIn("تهران", data["تهران"])
        self.assertIn("مشهد", data["خراسان رضوی"])
        self.assertNotIn("مشهد", data["تهران"])
        self.assertNotIn("شمیرانات", data["تهران"])

    def test_submit_forged_city_in_checkout_then_accept_matching_pair(self):
        session = self.client.session
        session["cart"] = {str(self.book.pk): 1}
        session.save()
        url = reverse("checkout")
        response = self.client.get(url)
        key = response.context["checkout_key"]
        data = {
            "checkout_key": key, "customer_name": "آزمایشی",
            "province": "تهران", "city": "شیراز", "shipping_method": "pickup",
        }
        response = self.client.post(url, data)
        self.assertFormError(response.context["form"], "city", "شهر باید متعلق به استان انتخاب‌شده باشد.")
        self.assertEqual(Order.objects.count(), 2)
        response = self.client.post(url, {**data, "city": "تهران"})
        order = Order.objects.get(user=self.user, checkout_key=key)
        self.assertRedirects(response, reverse("checkout", query={"order": order.pk}))
        self.assertEqual((order.province, order.city), ("تهران", "تهران"))

    def test_preexisting_rural_address_is_available_but_cannot_be_forged(self):
        initial = {
            "province": self.legacy.province, "city": self.legacy.city,
            "address": self.legacy.address, "postal_code": self.legacy.postal_code,
        }
        data = {
            **initial, "customer_name": "آزمایشی", "phone": "09120001234",
            "province": "فارس", "shipping_method": "post_standard",
        }
        options = dict(initial=initial, subtotal=100000, book_count=1, legacy_delivery=self.legacy)
        self.assertTrue(CheckoutForm(data, **options).is_valid())
        self.assertFalse(CheckoutForm({**data, "address": "نشانی دیگر"}, **options).is_valid())
        self.assertFalse(CheckoutForm({**data, "city": "شهر ساختگی"}, **options).is_valid())
        self.legacy.refresh_from_db()
        self.assertEqual(self.legacy.province, "استان فارس")

    def test_account_routes_are_scoped_and_edit_validates_both_fields(self):
        route = reverse("account_addresses")
        response = self.client.get(route)
        self.assertContains(response, "نشانی قدیمی")
        self.assertNotContains(response, "نشانی خصوصی")
        self.assertContains(response, "noindex,follow")
        foreign_url = reverse("account_address_edit", args=[self.private_address.pk])
        self.assertEqual(self.client.get(foreign_url).status_code, 404)
        self.assertEqual(self.client.post(foreign_url, {}).status_code, 404)
        add = reverse("account_address_add")
        data = {"province": "قم", "city": "تهران", "address": "روستای الف، کوچه دوم", "postal_code": "1234567890"}
        self.assertEqual(self.client.post(add, data).status_code, 200)
        self.assertFalse(DeliveryAddress.objects.filter(user=self.user).exists())
        self.assertRedirects(self.client.post(add, {**data, "city": "قم"}), route)
        saved = DeliveryAddress.objects.get(user=self.user)
        self.assertRedirects(self.client.post(reverse("account_address_edit", args=[saved.pk]), {
            **data, "province": "فارس", "city": "شیراز",
        }), route)
        self.assertContains(self.client.get(reverse("account")), "۱۲٬۳۴۵")
        self.assertContains(self.client.get(reverse("my_orders")), "OLDDEST")
        self.assertNotContains(self.client.get(reverse("my_orders")), "PRIVATEDEST")
        self.assertEqual(self.client.get(reverse("order_invoice", args=[self.private_order.pk])).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(route).status_code, 302)


@override_settings(
    ADMIN_RECAPTCHA_ENABLED=True, ADMIN_RECAPTCHA_SITE_KEY="dummy-public",
    ADMIN_RECAPTCHA_SECRET_KEY="dummy-private",
)
class RecaptchaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("captcha-admin", password="test-passphrase-not-real")
        cls.staffless = get_user_model().objects.create_user("captcha-shopper", password="test-passphrase-not-real")

    def setUp(self):
        self.login_url = reverse("admin:login")
        self.index_url = reverse("admin:index")
        self.credentials = {"username": self.admin.username, "password": "test-passphrase-not-real", "next": self.index_url}
        self.client = Client(enforce_csrf_checks=True)
        page = self.client.get(self.login_url)
        self.assertContains(page, 'data-sitekey="dummy-public"')
        self.assertNotContains(page, "dummy-private")
        self.credentials["csrfmiddlewaretoken"] = self.client.cookies["csrftoken"].value

    @patch("store.admin_auth.requests.post")
    def test_success_and_single_use_response(self, verify):
        verify.return_value = Mock(status_code=200)
        verify.return_value.json.side_effect = [
            {"success": True, "hostname": "testserver"},
            {"success": False, "error-codes": ["timeout-or-duplicate"]},
        ]
        data = {**self.credentials, "g-recaptcha-response": "test-token"}
        self.assertRedirects(self.client.post(self.login_url, data), self.index_url)
        verify.assert_called_once()
        self.assertEqual(verify.call_args.kwargs["data"]["response"], "test-token")
        self.client.post(reverse("admin:logout"), {"csrfmiddlewaretoken": self.client.cookies["csrftoken"].value})
        data["csrfmiddlewaretoken"] = self.client.cookies["csrftoken"].value
        self.assertContains(self.client.post(self.login_url, data), "قبلاً استفاده شده است")
        self.assertNotIn("_auth_user_id", self.client.session)

    @patch("store.admin_auth.requests.post")
    def test_csrf_missing_invalid_hostname_and_timeout(self, verify):
        self.assertEqual(self.client.post(self.login_url, {"g-recaptcha-response": "token"}).status_code, 403)
        self.assertContains(self.client.post(self.login_url, self.credentials), "کادر «من ربات نیستم»")
        verify.assert_not_called()
        verify.return_value = Mock(status_code=200)
        verify.return_value.json.return_value = {"success": True, "hostname": "another.example"}
        data = {**self.credentials, "g-recaptcha-response": "mock"}
        self.assertContains(self.client.post(self.login_url, data), "پاسخ کپچا معتبر نیست")
        verify.side_effect = requests.Timeout()
        self.assertContains(self.client.post(self.login_url, data), "موقتاً در دسترس نیست")
        self.assertNotIn("_auth_user_id", self.client.session)

    @patch("store.admin_auth.requests.post")
    def test_other_auth_flow_missing_keys_and_nonstaff_cannot_enter(self, verify):
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.get(self.index_url), f"{self.login_url}?next={self.index_url}")
        with override_settings(ADMIN_RECAPTCHA_SECRET_KEY=""):
            self.assertContains(self.client.post(self.login_url, self.credentials), "تنظیمات کپچای مدیریت کامل نیست")
            verify.assert_not_called()
        verify.return_value = Mock(status_code=200)
        verify.return_value.json.return_value = {"success": True, "hostname": "testserver"}
        self.assertEqual(self.client.post(self.login_url, {
            **self.credentials, "username": self.staffless.username, "g-recaptcha-response": "mock",
        }).status_code, 200)
        self.assertEqual(self.client.get(self.index_url).status_code, 302)


class AdminUpgradeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("admin-upgrade", date_joined=datetime(2021, 3, 20, 20, 31, tzinfo=utc.utc))
        cls.book = Book.objects.create(title="جلد آزمایشی", slug="admin-book", price=50000)
        cls.order = Order.objects.create(
            tracking_code="JALALI", customer_name="خریدار", phone="09120001234",
            subtotal=100000, shipping_method="pickup",
        )
        Order.objects.filter(pk=cls.order.pk).update(created_at=datetime(2021, 3, 20, 20, 31, tzinfo=utc.utc))

    def setUp(self):
        self.client.force_login(self.admin)

    def test_old_urls_and_active_ancestors(self):
        self.assertEqual(reverse("admin:index"), "/ehsan/")
        for path in ("/admin", "/admin/", "/admin/login/", "/admin/store/book/"):
            self.assertEqual(self.client.get(path).status_code, 404)
        for route, args in (
            ("admin:store_book_add", []),
            ("admin:store_book_change", [self.book.pk]),
            ("admin:store_book_history", [self.book.pk]),
        ):
            with self.subTest(route=route):
                response = self.client.get(reverse(route, args=args))
                self.assertContains(response, f'href="{reverse("admin:store_book_changelist")}" aria-current="page"')
                self.assertContains(response, 'open data-current-group')
        response = self.client.get(reverse("admin:store-order-invoice", args=[self.order.pk]))
        self.assertContains(response, "۱۴۰۰/۰۱/۰۱")
        response = self.client.get(reverse("admin:store-order-preview", args=[self.order.pk]))
        self.assertContains(response, "۱۴۰۰/۰۱/۰۱")

    def test_public_search_does_not_advertise_management(self):
        self.client.logout()
        admin_url = reverse("admin:index")
        login_url = reverse("admin:login")
        for url in (admin_url, login_url):
            response = self.client.get(url)
            self.assertEqual(response.headers["X-Robots-Tag"], "noindex, nofollow")
        self.assertNotContains(self.client.get(reverse("robots")), admin_url)
        search = self.client.get(reverse("book_list"), {"q": "admin"})
        self.assertNotContains(search, admin_url)
        self.assertNotContains(search, "/admin/")

    def test_admin_model_and_reports_show_jalali_filter_gregorian_database(self):
        change = self.client.get(reverse("admin:auth_user_change", args=[self.admin.pk]))
        self.assertContains(change, "۱۴۰۰/۰۱/۰۱")
        orders = reverse("admin:store_order_changelist")
        response = self.client.get(orders, {"jalali_date": "۱۴۰۰/۰۱"})
        self.assertContains(response, "JALALI")
        self.assertContains(response, "۱۴۰۰/۰۱/۰۱")
        self.assertNotContains(self.client.get(orders, {"jalali_date": "۱۳۹۹/۱۲"}), "JALALI")
        report = self.client.get(reverse("admin:store-orders"), {"from": "۱۴۰۰/۰۱/۰۱", "to": "۱۴۰۰/۰۱/۰۱"})
        self.assertContains(report, "JALALI")
        self.order.refresh_from_db()
        self.assertEqual(self.order.created_at.date(), date(2021, 3, 20))

    def test_catalog_mock_status_duplicate_and_sensitive_controls(self):
        url = reverse("admin:store-catalog-bot")
        status_url = reverse("admin:store-catalog-bot-status")
        mock_job = CatalogBotJob.objects.create(
            mode=CatalogBotJob.Mode.LIVE_STOCK, status=CatalogBotJob.Status.RUNNING,
            summary={"checked": 2, "total": 10, "errors": 1, "issues": ["خطای آزمایشی"]},
        )
        self.assertContains(self.client.get(url), 'value="2" max="10"')
        status = self.client.get(status_url).json()
        self.assertEqual(status["jobs"][0]["percent"], 20.0)
        self.assertIn("خطای آزمایشی", status["report_html"])
        unchanged = self.client.get(status_url, {"version": status["report_version"]}).json()
        self.assertNotIn("report_html", unchanged)
        paused = self.client.post(url, {"pause": mock_job.pk})
        self.assertRedirects(paused, url)
        self.assertIn("ادامه از نقطه ذخیره", self.client.get(status_url).json()["report_html"])
        rebuild = self.client.post(url, {"mode": "live_rebuild"})
        self.assertContains(rebuild, "تأیید صریح")
        for _ in range(2):
            self.assertRedirects(self.client.post(url, {"mode": "live_price", "preview": "on"}), url)
        self.assertEqual(CatalogBotJob.objects.filter(mode="live_price").count(), 1)
