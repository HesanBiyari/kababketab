from types import SimpleNamespace
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import MobileChallenge, Order, VerifiedMobile
from .sms import notify_order_status


@override_settings(
    IPPANEL_ENABLED=True,
    IPPANEL_API_KEY="test",
    IPPANEL_SENDER="+983000505",
    IPPANEL_LOGIN_PATTERN="login",
    IPPANEL_ORDER_PATTERN="status",
    IPPANEL_SHIPPED_PATTERN="shipped",
)
class SMSTests(TestCase):
    def test_registration_sms_limits_are_shared_across_sessions(self):
        route = reverse("register")
        data = {"phone": "09123456789"}
        with patch("store.mobile_login.send_pattern") as send:
            missing_phone = self.client.post(route, {**data, "phone": ""})
            self.assertContains(missing_phone, "شماره موبایل ایران را وارد کنید")
            send.assert_not_called()
            self.client.post(route, data)
            response = Client().post(route, {**data, "phone": "+989123456789"})
            self.assertContains(response, "دو دقیقه")
            now = timezone.now()
            MobileChallenge.objects.update(resend_after=now, send_attempts=[
                (now - timedelta(minutes=3 * i)).timestamp() for i in range(1, 11)
            ])
            response = Client().post(route, data)
            self.assertContains(response, "سقف ۱۰ درخواست")
            send.assert_called_once()

    def test_mobile_binding_then_one_time_login_in_requesting_session(self):
        user = get_user_model().objects.create_user(username="customer", password="old-password")
        route = reverse("mobile_login")
        self.client.force_login(user)
        with patch("store.mobile_login.send_pattern") as send:
            self.client.post(route, {"phone": "۰۹۱۲۳۴۵۶۷۸۹"})
            args = send.call_args.args
            self.assertEqual(args[:2], ("login", "+989123456789"))
            self.assertEqual(len(args[2]["code"]), 6)
            self.assertRedirects(
                self.client.post(route, {"action": "verify", "code": args[2]["code"]}),
                reverse("account"),
                fetch_redirect_response=False,
            )
        self.assertEqual(VerifiedMobile.objects.get(user=user).phone, "+989123456789")
        self.client.logout()
        MobileChallenge.objects.all().delete()
        with patch("store.mobile_login.send_pattern") as send:
            response = self.client.post(route, {"phone": "09123456789"})
            self.assertContains(response, 'id="sms-code"')
            self.assertNotContains(response, 'id="sms-phone"')
            code = send.call_args.args[2]["code"]
            self.client.post(route, {"phone": "09123456789"})
            send.assert_called_once()
        stranger = Client()
        stranger.post(route, {"action": "verify", "code": code})
        self.assertNotIn("_auth_user_id", stranger.session)
        self.assertRedirects(
            self.client.post(route, {"action": "verify", "code": code, "next": "https://example.com/"}),
            reverse("home"),
            fetch_redirect_response=False,
        )
        self.assertEqual(self.client.session["_auth_user_id"], str(user.pk))
        self.assertEqual(MobileChallenge.objects.get().attempts_left, 0)

    def test_login_targets_each_accounts_verified_number(self):
        phones = ("+989121234567", "+989351234567")
        with patch("store.mobile_login.send_pattern") as send:
            for index, phone in enumerate(phones):
                user = get_user_model().objects.create_user(username=f"customer-{index}")
                VerifiedMobile.objects.create(user=user, phone=phone)
                response = Client().post(reverse("mobile_login"), {"phone": phone})
                self.assertEqual(response.status_code, 200)
        self.assertEqual(tuple(call.args[1] for call in send.call_args_list), phones)

    def test_unknown_phone_only_creates_an_account_after_valid_code(self):
        route = reverse("login")
        with patch("store.mobile_login.send_pattern") as send:
            response = self.client.post(route, {"phone": "09123456789"})
        self.assertContains(response, 'id="sms-code"')
        self.assertFalse(VerifiedMobile.objects.exists())
        code = send.call_args.args[2]["code"]
        wrong_code = "111111" if code != "111111" else "222222"
        response = self.client.post(route, {"action": "verify", "code": wrong_code})
        self.assertContains(response, 'aria-invalid="true"')
        self.assertFalse(VerifiedMobile.objects.exists())
        self.assertRedirects(self.client.post(route, {"action": "verify", "code": code}), reverse("home"))
        self.assertFalse(VerifiedMobile.objects.get().user.has_usable_password())

    def test_send_limit_covers_multiple_numbers_and_sessions_on_same_ip(self):
        with patch("store.middleware.time", return_value=1000), patch("store.mobile_login.send_pattern") as send:
            for index in range(7):
                response = Client().post(reverse("login"), {"phone": f"091234560{index:02d}"})
        self.assertEqual(send.call_count, 6)
        self.assertContains(response, "درخواست‌های پیامک از این اتصال زیاد بوده است")

    @override_settings(RATELIMIT_RULES={})
    def test_verification_limit_applies_across_resends(self):
        route = reverse("login")
        phone = "09123456789"
        with patch("store.middleware.time", return_value=1000), patch("store.mobile_login.send_pattern") as send:
            self.client.post(route, {"phone": phone})
            for attempt in range(12):
                if attempt in (5, 10):
                    MobileChallenge.objects.update(resend_after=timezone.now())
                    self.client.post(route, {"action": "resend"})
                code = send.call_args.args[2]["code"]
                wrong = "111111" if code != "111111" else "222222"
                self.client.post(route, {"action": "verify", "code": wrong})
            self.client.post(route, {"action": "verify", "code": code})
        self.assertFalse(VerifiedMobile.objects.exists())
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_customer_otp_does_not_authenticate_staff(self):
        staff = get_user_model().objects.create_user(username="staff", is_staff=True)
        VerifiedMobile.objects.create(user=staff, phone="+989123456789")
        with patch("store.mobile_login.send_pattern") as send:
            self.client.post(reverse("login"), {"phone": "09123456789"})
        response = self.client.post(reverse("login"), {"action": "verify", "code": send.call_args.args[2]["code"]})
        self.assertContains(response, 'aria-invalid="true"')
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(VerifiedMobile.objects.count(), 1)

    def test_status_uses_one_pattern_after_commit(self):
        order = SimpleNamespace(pk=123, tracking_code="KB-123", phone="09123456789", postal_tracking_code="123456789")
        with patch("store.sms.send_pattern") as send:
            for status, pattern, params in (
                ("preparing", "status", {"order_code": "KB-123", "order_status": dict(Order.STATUS)["preparing"]}),
                ("shipped", "shipped", {"order_code": "KB-123", "postal_tracking_code": "123456789"}),
            ):
                order.status = status
                order.get_status_display = lambda: dict(Order.STATUS)[order.status]
                send.reset_mock()
                with self.captureOnCommitCallbacks(execute=True):
                    notify_order_status(order)
                    send.assert_not_called()
                send.assert_called_once_with(pattern, "+989123456789", params)
