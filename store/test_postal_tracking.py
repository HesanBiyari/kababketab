from datetime import timedelta
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from .models import Order, PostalDispatchPage, SepPayment, WalletAccount, WalletTransaction
from .sep import finish_verification


class PostalTrackingTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="postal")
        self.wallet = WalletAccount.objects.create(user=self.user, balance=8500)
        self.client.force_login(self.user)
        self.url = reverse("postal_tracking")
        self.payload = {"code": "۱۲۳۴۵۶", "request_id": str(uuid4())}

    @patch("store.views.fetch_postal_events", return_value=[{"event": "Delivered"}])
    def test_successful_lookup_charges_once(self, lookup):
        self.assertContains(self.client.post(self.url, self.payload), "Delivered")
        self.client.post(self.url, self.payload)
        self.client.get(self.url, {"code": "123456"})
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, 6800)
        lookup.assert_called_once_with("123456")

    @patch("store.views.fetch_postal_events", return_value=None)
    def test_provider_error_does_not_charge(self, lookup):
        response = self.client.post(self.url, self.payload)
        self.assertEqual(response.status_code, 200)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, 8500)

    @patch("store.views.fetch_postal_events")
    def test_insufficient_credit_does_not_call_provider(self, lookup):
        self.wallet.balance = 1699
        self.wallet.save()
        self.client.post(self.url, self.payload)
        lookup.assert_not_called()

    def test_gateway_credits_wallet_once(self):
        order = Order.objects.create(user=self.user, customer_name="Buyer", phone="09120000000",
                                     tracking_code="POSTAL", shipping_method="pickup", subtotal=10000,
                                     wallet_amount=10000, postal_credit=8500)
        started = timezone.now()
        payment = SepPayment.objects.create(order=order, amount=85000, terminal=123, reservation="a" * 32,
                                            state="verifying", verification_started_at=started, reference="postal-credit")
        reply = {"Success": True, "ResultCode": 0, "TransactionDetail": {
            "RefNum": "postal-credit", "TerminalNumber": 123, "OrginalAmount": 85000,
            "AffectiveAmount": 85000,
        }}
        finish_verification(payment.pk, started, reply)
        finish_verification(payment.pk, started, reply)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, 17000)
        self.assertEqual(WalletTransaction.objects.filter(order=order, kind="postal_credit").count(), 1)

    def test_admin_pdf_upload_and_archive_cutoff(self):
        self.user.is_staff = self.user.is_superuser = True
        self.user.save()
        buf = BytesIO()
        Image.new("RGB", (72, 72), "white").save(buf, format="PDF", save_all=True,
                                                 append_images=[Image.new("RGB", (72, 72), "black")])
        today = timezone.localdate()
        response = self.client.post(reverse("admin:store_postaldispatchpage_add"), {
            "dispatch_date": today.isoformat(), "public_copy": "on",
            "upload": SimpleUploadedFile("dispatch.pdf", buf.getvalue(), content_type="application/pdf"),
        })
        self.assertEqual(response.status_code, 302)
        first, second = list(PostalDispatchPage.objects.all())
        for page in [first, second]:
            response = self.client.get(reverse("postal_dispatch_image", args=[page.pk]))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Content-Type"], "image/jpeg")
        self.assertContains(self.client.get(self.url, {"sheet": 2}), reverse("postal_dispatch_image", args=[second.pk]))
        first.dispatch_date = today - timedelta(days=7)
        first.save()
        self.assertEqual(self.client.get(reverse("postal_dispatch_image", args=[first.pk])).status_code, 404)
