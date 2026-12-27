from datetime import timedelta
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from .local_dates import display_jalali_month, jalali_month_start, next_jalali_month, parse_jalali_day
from .models import Order, PostalDispatchMonth, PostalDispatchPage, SepPayment, WalletAccount, WalletTransaction
from .sep import finish_verification


class PostalTrackingTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="postal")
        self.wallet = WalletAccount.objects.create(user=self.user, balance=8500)
        self.client.force_login(self.user)
        self.url = reverse("postal_tracking")

    def test_archive_rejects_paid_lookup_requests(self):
        self.assertEqual(self.client.post(self.url, {"code": "۱۲۳۴۵۶"}).status_code, 405)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, 8500)
        self.assertNotContains(self.client.get(self.url), "استعلام وضعیت مرسوله")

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

    def test_admin_pdf_upload_and_permanent_archive(self):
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
        self.assertEqual(self.client.get(reverse("postal_dispatch_image", args=[first.pk])).status_code, 200)
        archive = self.client.get(self.url, {"day": first.dispatch_date.isoformat()})
        self.assertContains(archive, reverse("postal_dispatch_image", args=[first.pk]))

    def test_month_folder_and_code_only_entry(self):
        self.user.is_staff = self.user.is_superuser = True
        self.user.save()
        folder_url = reverse("admin:store_postaldispatchmonth_add")
        self.assertEqual(self.client.post(folder_url, {"month_start": "۱۴۰۳/۱۲/۱۷"}).status_code, 302)
        month = PostalDispatchMonth.objects.get()
        self.assertEqual(month.month_start, parse_jalali_day("1403/12/1"))
        month_url = reverse("admin:store_postaldispatchmonth_change", args=[month.pk])
        self.assertContains(self.client.get(month_url), "افزودن به پوشه")
        page_url = reverse("admin:store_postaldispatchpage_add")
        for date, code in (("1403/12/17", "۱۲۳۴۵۶"), ("1404/01/01", "654321")):
            self.assertEqual(self.client.post(page_url, {
                "dispatch_date": date, "tracking_code": code, "public_copy": "on",
            }).status_code, 302)
        end = next_jalali_month(month.month_start)
        self.assertEqual(end, parse_jalali_day("1404/01/01"))
        self.assertEqual(PostalDispatchMonth.objects.count(), 2)
        pages_url = reverse("admin:store_postaldispatchpage_changelist")
        self.assertContains(self.client.get(pages_url, {
            "dispatch_date__gte": month.month_start, "dispatch_date__lt": end,
        }), "123456")
        archive = self.client.get(self.url, {"month": month.month_start.isoformat()})
        self.assertContains(archive, display_jalali_month(jalali_month_start(end)))
        self.assertContains(archive, "123456")
        self.assertNotContains(archive, "654321")
        entry = PostalDispatchPage.objects.get(tracking_code="123456")
        self.assertEqual(self.client.get(reverse("postal_dispatch_image", args=[entry.pk])).status_code, 404)
