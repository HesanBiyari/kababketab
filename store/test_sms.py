from types import SimpleNamespace
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import MobileChallenge, Order, SupportTicket, VerifiedMobile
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
    def test_domestic_login_number_is_displayed_and_both_forms_share_one_identity(self):
        route = reverse("login")
        with patch("store.mobile_login.timezone.now", return_value=timezone.now()), patch("store.mobile_login.send_pattern") as send:
            response = self.client.post(route, {"phone": "\u200e۰۹۱۲-۳۴۵-۶۷۸۹\u200f"})
            self.assertContains(response, '<bdi dir="ltr">09123456789</bdi>', html=True)
            self.assertContains(response, '<div class="phone-auth-meter" aria-hidden="true"><i></i><i></i><i></i><i></i></div>', html=True)
            send.assert_called_once()
            pattern, recipient, params = send.call_args.args
            self.assertEqual((pattern, recipient), ("login", "+989123456789"))
            duplicate = Client().post(route, {"phone": "+989123456789"})
            self.assertContains(duplicate, 'data-otp-seconds="60"')
            send.assert_called_once()

        with patch("store.apps.timezone.now", return_value=timezone.now()) as now:
            response = self.client.post(route, {"action": "verify", "code": params["code"]})
            self.assertRedirects(response, reverse("home"))
            self.assertEqual(self.client.session.get_expiry_date(), now.return_value + timedelta(days=14))
            self.assertGreaterEqual(int(response.cookies["sessionid"]["max-age"]), 14 * 86400 - 1)
        self.assertEqual(VerifiedMobile.objects.get().phone, "+989123456789")

    @override_settings(IPPANEL_NAMED_LOGIN_PATTERN="named-login")
    def test_existing_named_customer_gets_personalized_sms_and_welcome(self):
        user = get_user_model().objects.create_user(username="customer-named", first_name="مریم")
        VerifiedMobile.objects.create(user=user, phone="+989123456789")
        route = reverse("login")
        with patch("store.mobile_login.send_pattern") as send:
            self.client.post(route, {"phone": "09123456789"})
            pattern, phone, params = send.call_args.args
            self.assertEqual((pattern, phone, params["name"]), ("named-login", "+989123456789", "مریم"))
            welcome = self.client.post(route, {"action": "verify", "code": params["code"]}, follow=True)
            self.assertContains(welcome, "مریم، خوش آمدید.")
            self.client.logout()
            self.client.post(route, {"phone": "09351234567"})
            self.assertEqual(send.call_args.args[:2], ("login", "+989351234567"))
            self.assertNotIn("name", send.call_args.args[2])

    def test_registration_sms_limits_are_shared_across_sessions(self):
        route = reverse("register")
        data = {"phone": "09123456789"}
        with patch("store.mobile_login.send_pattern") as send:
            missing_phone = self.client.post(route, {**data, "phone": ""})
            self.assertContains(missing_phone, "شماره موبایل ایران را وارد کنید")
            send.assert_not_called()
            self.client.post(route, data)
            response = Client().post(route, {**data, "phone": "+989123456789"})
            self.assertContains(response, 'data-otp-state="resend"')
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
            self.assertEqual(len(args[2]["code"]), 4)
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
        wrong_code = "1111" if code != "1111" else "2222"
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
    def test_phone_lock_is_shared_across_resends_sessions_and_phone_spellings(self):
        route = reverse("login")
        phone = "09123456789"
        start = timezone.now()
        other = Client()
        with patch("store.mobile_login.timezone.now", return_value=start) as now, patch(
            "store.mobile_login.send_pattern",
        ) as send, patch("store.mobile_login.secrets.randbelow", return_value=1234):
            self.client.post(route, {"phone": phone})
            for attempt in range(1, 5):
                response = self.client.post(route, {"action": "verify", "code": "1111"})
                self.assertContains(response, "کد اشتباه است")
                self.assertNotContains(response, 'data-otp-state="lock"')
                self.assertEqual(MobileChallenge.objects.get().failed_attempts, attempt)

            now.return_value = start + timedelta(seconds=60)
            second = other.post(route, {"phone": "۰۰۹۸-۹۱۲-۳۴۵-۶۷۸۹"})
            self.assertContains(second, 'id="sms-code"')
            self.assertEqual(send.call_count, 2)
            fifth = other.post(route, {"action": "verify", "code": "1111"})
            self.assertContains(fifth, 'data-otp-state="lock"')
            self.assertContains(fifth, 'data-otp-seconds="1200"')
            self.assertEqual(MobileChallenge.objects.get().locked_until, now.return_value + timedelta(minutes=20))

            for browser, payload in (
                (self.client, {"action": "verify", "code": "1234"}),
                (other, {"action": "resend"}),
                (Client(), {"phone": "۹۸۹۱۲۳۴۵۶۷۸۹"}),
            ):
                self.assertContains(browser.post(route, payload), 'data-otp-state="lock"')
            self.assertEqual(send.call_count, 2)

            # A different IP must still respect the existing phone lock.
            other.defaults["REMOTE_ADDR"] = "192.0.2.9"
            self.assertContains(other.post(route, {"action": "resend"}), 'data-otp-state="lock"')
            now.return_value += timedelta(minutes=20)
            available = other.post(route, {"action": "resend"})
            self.assertNotContains(available, 'data-otp-state="lock"')
            challenge = MobileChallenge.objects.get()
            self.assertEqual(challenge.failed_attempts, 0)
            self.assertIsNone(challenge.locked_until)
            other.post(route, {"action": "verify", "code": "1111"})
            self.assertEqual(MobileChallenge.objects.get().failed_attempts, 1)
            self.assertRedirects(other.post(route, {"action": "verify", "code": "۱۲۳۴"}), reverse("home"))
            self.assertEqual(MobileChallenge.objects.get().failed_attempts, 0)

    def test_customer_otp_does_not_authenticate_staff(self):
        staff = get_user_model().objects.create_user(username="staff", is_staff=True)
        VerifiedMobile.objects.create(user=staff, phone="+989123456789")
        with patch("store.mobile_login.send_pattern") as send:
            self.client.post(reverse("login"), {"phone": "09123456789"})
        response = self.client.post(reverse("login"), {"action": "verify", "code": send.call_args.args[2]["code"]})
        self.assertContains(response, 'aria-invalid="true"')
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(VerifiedMobile.objects.count(), 1)

    @patch("store.mobile_login.secrets.randbelow", return_value=7)
    @patch("store.mobile_login.send_pattern")
    def test_ip_lock_sixth_failure_across_sessions(self, send, rand):
        route = reverse("login")
        start = timezone.now()
        with patch("store.mobile_login.timezone.now", return_value=start) as now:
            for index in range(2):
                browser = Client()
                browser.post(route, {"phone": f"0912345678{index}"})
                self.assertEqual(send.call_args.args[2], {"code": "0007"})
                for attempt in range(3):
                    response = browser.post(route, {"action": "verify", "code": "5555"})
                    self.assertEqual(response.status_code, 429 if index == 1 and attempt == 2 else 200)
            now.return_value = start + timedelta(seconds=3599)
            blocked = Client().post(reverse("register"), {"phone": "09123456782"})
            self.assertEqual(blocked.status_code, 429)
            self.assertEqual(blocked["Retry-After"], "1")
            self.assertEqual(send.call_count, 2)
            Client().post(route, {"phone": "09123456783"}, REMOTE_ADDR="192.0.2.1")
            self.assertEqual(send.call_count, 3)
            now.return_value = start + timedelta(hours=1)
            Client().post(route, {"phone": "09123456782"})
            self.assertEqual(send.call_count, 4)

    @patch("store.mobile_login.secrets.randbelow", return_value=7)
    @patch("store.mobile_login.send_pattern")
    def test_sixth_incorrect_code_on_locked_phone_also_locks_ip(self, send, rand):
        route = reverse("login")
        self.client.post(route, {"phone": "09123456789"})
        for _ in range(5):
            self.assertEqual(self.client.post(route, {"action": "verify", "code": "9999"}).status_code, 200)
        self.assertEqual(self.client.post(route, {"action": "verify", "code": "9999"}).status_code, 429)
        self.assertEqual(self.client.post(route, {"action": "verify", "code": "0007"}).status_code, 429)
        self.assertEqual(Client().post(route, {"phone": "09123456788"}).status_code, 429)
        send.assert_called_once()

    def test_status_uses_one_pattern_after_commit(self):
        order = SimpleNamespace(pk=123, tracking_code="KB-123", phone="09123456789", postal_tracking_code="123456789")
        with patch("store.sms.send_pattern") as send:
            for status, pattern, params in (
                ("preparing", "status", {}),
                ("shipped", "shipped", {}),
            ):
                order.status = status
                order.get_status_display = lambda: dict(Order.STATUS_CHOICES)[order.status]
                send.reset_mock()
                with self.captureOnCommitCallbacks(execute=True):
                    notify_order_status(order)
                    send.assert_not_called()
                send.assert_called_once_with(pattern, "+989123456789", params)


@override_settings(
    IPPANEL_ENABLED=True,
    IPPANEL_API_KEY="test",
    IPPANEL_SENDER="+983000505",
    IPPANEL_LOGIN_PATTERN="login",
    IPPANEL_SUPPORT_REPLY_PATTERN="reply",
)
class SupportSMSTests(TestCase):
    def setUp(self):
        self.customer = get_user_model().objects.create_user(username="support-customer")
        self.staff = get_user_model().objects.create_superuser(username="support-staff")

    @patch("store.sms.send_pattern")
    def test_creating_ticket_does_not_send_sms_even_with_verified_mobile(self, send):
        VerifiedMobile.objects.create(user=self.customer, phone="+989123456789")
        self.client.force_login(self.customer)
        route = reverse("support_messages")
        data = {"subject": "موجودی کتاب", "message": "پیام آزمایشی"}
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(route, data)
        self.assertEqual(response.status_code, 201)
        self.assertTrue(SupportTicket.objects.filter(pk=response.json()["id"], user=self.customer).exists())
        send.assert_not_called()

    @patch("store.sms.send_pattern")
    def test_new_and_changed_replies_notify_but_closing_does_not(self, send):
        self.customer.first_name = "مریم"
        self.customer.save(update_fields=["first_name"])
        VerifiedMobile.objects.create(user=self.customer, phone="+989123456789")
        ticket = SupportTicket.objects.create(user=self.customer, subject="استعلام", message="موجود است؟")
        self.client.force_login(self.staff)
        route = reverse("admin:store_supportticket_change", args=[ticket.pk])
        for reply, count in (("در حال بررسی", 1), ("در حال بررسی", 1), ("موجود است", 2), ("", 2)):
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self.client.post(route, {"reply": reply, "closed": "on"}).status_code, 302)
            self.assertEqual(send.call_count, count)
        send.assert_called_with("reply", "+989123456789", {"name": "مریم", "ticket_id": str(ticket.pk)})

    def test_reply_link_preserves_login_destination_and_checks_ticket_owner(self):
        ticket = SupportTicket.objects.create(
            user=self.customer, subject="عنوان خصوصی", message="پیام", reply="پاسخ خصوصی",
        )
        route = reverse("support_ticket_detail", args=[ticket.pk])
        self.assertRedirects(self.client.get(route), f"{reverse('login')}?next={route}", fetch_redirect_response=False)
        other = get_user_model().objects.create_user(username="support-other")
        self.client.force_login(other)
        self.assertEqual(self.client.get(route).status_code, 404)
        self.client.logout()
        VerifiedMobile.objects.create(user=self.customer, phone="+989123456789")
        with patch("store.mobile_login.send_pattern") as send:
            login_url = reverse("login")
            self.client.post(login_url, {"phone": "09123456789", "next": route})
            code = send.call_args.args[2]["code"]
            self.assertRedirects(self.client.post(login_url, {"action": "verify", "code": code, "next": route}), route)
        response = self.client.get(route)
        self.assertContains(response, ticket.reply)
        self.assertIn("no-store", response.headers["Cache-Control"])
