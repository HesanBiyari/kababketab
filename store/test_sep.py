from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import Order, SepPayment


@override_settings(SEP_TERMINAL_ID="123", SEP_PUBLIC_ORIGIN="https://shop.example")
class SepTests(TestCase):
    def setUp(self):
        self.order = Order.objects.create(
            tracking_code="SEP-TEST", customer_name="Buyer", phone="09120000000",
            shipping_method="pickup", subtotal=10000, wallet_amount=2000, sales_channel="web",
        )
        session = self.client.session
        session["last_order_id"] = self.order.pk
        session.save()

    def start_payment(self):
        self.client.force_login(get_user_model().objects.create_user(username="payer"))
        with patch("store.sep.post_json", return_value={"status": 1, "token": "test-token"}) as api:
            response = self.client.post(reverse("sep_start"))
            self.assertContains(response, "test-token")
            self.assertEqual(api.call_args.args[1]["Amount"], 80000)
            session_key = api.call_args.args[1]["TxnRandomSessionKey"]
            self.assertIs(type(session_key), int)
            self.assertTrue(0 < session_key < 2**63)
        payment = SepPayment.objects.get()
        url = reverse("sep_callback", args=[payment.reservation])
        payload = dict(ResNum=payment.reservation, RefNum="receipt", State="OK", Status="2",
                       TerminalId="123", Amount="80000", Token="test-token")
        return url, payload, session_key

    def test_guest_must_register_before_token_is_requested(self):
        with patch("store.sep.post_json") as api:
            response = self.client.post(reverse("sep_start"))
            self.assertRedirects(response, reverse("register") + "?next=%2Forders%2Fconfirmation%2F")
            api.assert_not_called()
        self.assertFalse(SepPayment.objects.exists())
        with patch("store.mobile_login.configured", return_value=True), patch("store.mobile_login.send_pattern") as send:
            self.client.post(response.url, {"phone": "09123456789"})
            response = self.client.post(response.url, {
                "action": "verify", "code": send.call_args.args[2]["code"], "next": reverse("order_confirmation"),
            })
        self.assertRedirects(response, reverse("order_confirmation"), fetch_redirect_response=False)
        self.assertRedirects(
            self.client.get(response.url), reverse("checkout", query={"order": self.order.pk}),
        )
        self.assertEqual(self.client.session["last_order_id"], self.order.pk)

    def test_guest_callback_and_repeat(self):
        url, payload, session_key = self.start_payment()
        guest = Client(enforce_csrf_checks=True)
        with patch("store.sep.post_json", return_value={
            "Success": True, "ResultCode": 0, "TransactionDetail": {
                "RefNum": "receipt", "TerminalNumber": 123, "OrginalAmount": 80000,
                "AffectiveAmount": 80000, "RRN": "555",
            },
        }) as api:
            response = guest.post(url, payload)
            self.assertContains(response, "555")
            self.assertContains(response, self.order.tracking_code)
            self.assertContains(guest.post(url, payload), "555")
            api.assert_called_once()
            self.assertEqual(api.call_args.args[1]["TxnRandomSessionKey"], session_key)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "paid")

    def test_mismatch_and_timeout(self):
        url, payload, _ = self.start_payment()
        with patch("store.sep.post_json", side_effect=TimeoutError), self.assertLogs("store.sep", "WARNING") as logs:
            self.client.post(url, payload)
        self.assertIn("TimeoutError", logs.output[0])
        self.assertNotIn(payload["RefNum"], logs.output[0])
        self.assertEqual(SepPayment.objects.get().state, "verifying")
        with patch("store.sep.post_json", return_value={
            "Success": True, "ResultCode": 0, "TransactionDetail": {
                "RefNum": "receipt", "TerminalNumber": 123, "OrginalAmount": 1, "AffectiveAmount": 1,
            },
        }):
            self.client.post(url, payload)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "pending")
        self.assertEqual(SepPayment.objects.get().state, "review")

    def test_legacy_token_uses_its_original_key_format(self):
        payment = SepPayment.objects.create(
            order=self.order, reservation="a" * 32, token="legacy-token", terminal=123, amount=80000, state="issued",
        )
        url = reverse("sep_callback", args=[payment.reservation])
        with patch("store.sep.post_json", return_value={"Success": False, "ResultCode": -2}) as api:
            self.client.post(url, {
                "ResNum": payment.reservation, "RefNum": "legacy-ref", "State": "OK", "Status": "2",
                "TerminalId": "123", "Amount": "80000",
            })
        self.assertRegex(api.call_args.args[1]["TxnRandomSessionKey"], r"^[a-f0-9]{32}$")
        payment.refresh_from_db()
        self.assertEqual(payment.state, "review")


@override_settings(SEP_TERMINAL_ID="123", SEP_PUBLIC_ORIGIN="https://shop.example")
class WalletGatewayTests(TestCase):
    def test_gateway_topup_is_credited_once_after_verified_callback(self):
        from .models import WalletAccount, WalletTransaction

        user = get_user_model().objects.create_user(username="wallet-payer")
        self.client.force_login(user)
        with patch("store.sep.post_json", return_value={"status": 1, "token": "wallet-token"}) as api:
            response = self.client.post(reverse("wallet"), {"amount": 25000})
            self.assertContains(response, "wallet-token")
            self.assertContains(self.client.post(reverse("wallet"), {"amount": 25000}), "wallet-token")
            api.assert_called_once()
            self.assertEqual(api.call_args.args[1]["Amount"], 250000)
        wallet = WalletAccount.objects.get(user=user)
        self.assertEqual(wallet.balance, 0)
        payment = SepPayment.objects.get(topup_user=user)
        url = reverse("sep_callback", args=[payment.reservation])
        payload = dict(ResNum=payment.reservation, RefNum="wallet-ref", State="OK",
                       Status="2", TerminalId="123", Amount="250000")
        verification = {"Success": True, "ResultCode": 0, "TransactionDetail": {
            "RefNum": "wallet-ref", "TerminalNumber": 123, "OrginalAmount": 250000,
            "AffectiveAmount": 250000,
        }}
        guest = Client(enforce_csrf_checks=True)
        with patch("store.sep.post_json", return_value=verification) as api:
            self.assertContains(guest.post(url, dict(payload, Amount="1")), "پرداخت تکمیل نشد")
            api.assert_not_called()
            self.assertContains(guest.post(url, payload), "مبلغ به کیف پول اضافه شد")
            self.assertContains(guest.post(url, payload), "مبلغ به کیف پول اضافه شد")
            api.assert_called_once()
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 25000)
        self.assertEqual(WalletTransaction.objects.filter(user=user, kind="gateway_topup").count(), 1)
