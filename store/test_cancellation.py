from django.contrib.auth import get_user_model
from django.test import TestCase

from .models import KebabAccount, KebabLedger, Order, WalletAccount, WalletTransaction
from .wallet_services import refund_order_wallet, settle_order_discounts


class CancellationTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="local-buyer")
        self.order = Order.objects.create(
            user=self.user, tracking_code="TEST-CANCEL", customer_name="Buyer",
            shipping_method="pickup", subtotal=10000, wallet_amount=3000,
        )

    def test_guest_no_wallet(self):
        self.order.user = None
        self.order.save(update_fields=["user"])
        self.assertFalse(refund_order_wallet(self.order))
        self.assertFalse(WalletTransaction.objects.exists())

    def test_repeated_cancellation_and_refund(self):
        wallet = WalletAccount.objects.create(user=self.user, balance=100)
        WalletTransaction.objects.create(user=self.user, order=self.order, amount=3000,
                                         kind="order_payment", direction="debit", status="posted")
        points = KebabAccount.objects.create(user=self.user, points=17, total_earned=17)
        KebabLedger.objects.create(user=self.user, order=self.order, kind="purchase", points_change=7)
        for status in ("cancelled", "refunded", "refunded"):
            settle_order_discounts(self.order, status)
        wallet.refresh_from_db()
        points.refresh_from_db()
        self.assertEqual(wallet.balance, 3100)
        self.assertEqual(WalletTransaction.objects.filter(order=self.order, kind="refund").count(), 1)
        self.assertEqual(points.points, 10)
        self.assertEqual(KebabLedger.objects.filter(order=self.order, kind="adjustment").count(), 1)
