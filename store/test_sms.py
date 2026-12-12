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
        data = {"phone": "09123456789", "username": "customer", "password1": "Long-Test-Pass99",
                "password2": "Long-Test-Pass99"}
        with patch("store.mobile_login.send_pattern") as send:
            missing_phone = self.client.post(route, {**data, "phone": ""})
            self.assertIn("phone", missing_phone.context["form"].errors)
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
            self.client.post(route, {"phone": "۰۹۱۲۳۴۵۶۷۸۹", "password": "wrong"})
            send.assert_not_called()
            self.client.post(route, {"phone": "۰۹۱۲۳۴۵۶۷۸۹", "password": "old-password"})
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

    def test_unknown_phone_does_not_send_or_create_a_challenge(self):
        with patch("store.mobile_login.send_pattern") as send:
            response = self.client.post(reverse("mobile_login"), {"phone": "09123456789"})
        self.assertEqual(response.status_code, 200)
        send.assert_not_called()
        self.assertFalse(MobileChallenge.objects.exists())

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
