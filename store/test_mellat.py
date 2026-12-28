from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from unittest.mock import patch

from .mellat import bank_order_id
from .models import Order, SepPayment


@override_settings(
    MELLAT_ENABLED=True, MELLAT_TERMINAL_ID="123", MELLAT_USERNAME="test",
    MELLAT_PASSWORD="test", MELLAT_PUBLIC_ORIGIN="https://shop.example",
    SEP_TERMINAL_ID="456", SEP_PUBLIC_ORIGIN="https://shop.example",
)
class MellatTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(username="mellat-buyer")
        self.order = Order.objects.create(
            user=user, tracking_code="MELLAT-TEST", phone="09120000000",
            shipping_method="pickup", subtotal=10000, sales_channel="web",
        )
        self.client.force_login(user)
        session = self.client.session
        session["last_order_id"] = self.order.pk
        session.save()

    def test_choice_and_settlement_are_idempotent(self):
        checkout = reverse("checkout", query={"order": self.order.pk})
        self.assertRedirects(self.client.get(reverse("order_confirmation")), checkout)
        page = self.client.get(checkout)
        self.assertContains(page, 'value="mellat"')
        self.assertContains(page, 'value="sep"')
        self.assertContains(page, "gateway-saman.png")
        self.assertContains(page, "gateway-behpardakht.png")
        with patch("store.mellat.call_bank", return_value="0,RefToken") as bank:
            self.assertContains(self.client.post(checkout, {"payment_method": "mellat"}), "RefToken")
            self.assertEqual(bank.call_args.args[2]["amount"], 100000)
        payment = SepPayment.objects.get()
        url = reverse("mellat_callback", args=[payment.reservation])
        payload = dict(RefId="RefToken", ResCode="0", SaleOrderId=bank_order_id(payment), SaleReferenceId="123456")

        with patch("store.sep.post_json") as sep_api:
            self.client.post(reverse("sep_start"))
            sep_api.assert_not_called()
        with patch("store.mellat.call_bank", side_effect=["0", "0"]) as bank:
            self.client.post(url, {**payload, "SaleOrderId": 1})
            bank.assert_not_called()
            response = self.client.post(url, payload)
            invoice = reverse("order_invoice", args=[self.order.pk])
            self.assertContains(response, invoice)
            self.assertEqual(self.client.get(invoice).status_code, 200)
            self.client.post(url, payload)
            self.assertEqual([x.args[0] for x in bank.call_args_list], ["bpVerifyRequest", "bpSettleRequest"])
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "paid")
        self.assertEqual(SepPayment.objects.count(), 1)

    def test_failed_settlement_needs_review(self):
        with patch("store.mellat.call_bank", side_effect=["0,RefToken", "43", "46"]):
            self.client.post(reverse("mellat_start"))
            payment = SepPayment.objects.get()
            self.client.post(reverse("mellat_callback", args=[payment.reservation]), {
                "RefId": payment.token, "ResCode": "0", "SaleOrderId": bank_order_id(payment),
                "SaleReferenceId": "123456",
            })
        payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(payment.state, "review")
        self.assertEqual(self.order.status, "pending")
