from html.parser import HTMLParser
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from .models import Book, Order, OrderItem


class AdminLinksParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = set()

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = dict(attrs).get("href", "")
        url = urlsplit(href)
        if (
            href.startswith("/admin/")
            and url.path != reverse("admin:logout")
            and set(parse_qs(url.query)) <= {"phone", "user_id", "order_id"}
        ):
            self.links.add(href)


class AdminNavigationTests(TestCase):
    def test_admin_navigation_links_open(self):
        manager = get_user_model().objects.create_superuser(username="admin-audit")
        buyer = get_user_model().objects.create_user(username="admin-audit-buyer")
        order = Order.objects.create(
            user=buyer, tracking_code="AUDIT", customer_name="خریدار آزمایشی",
            phone="09120000000", shipping_method="pickup", subtotal=10000,
        )
        Book.objects.create(title="کتاب آزمایشی", slug="audit-book", price=10000)
        self.client.force_login(manager)
        paths = {reverse("admin:index"), reverse("admin:store-dashboard")}
        checked = set()
        while paths:
            path = paths.pop()
            if path in checked:
                continue
            checked.add(path)
            with self.subTest(path=path):
                response = self.client.get(path, follow=True)
                self.assertEqual(response.status_code, 200)
                self.assertNotEqual(response.request["PATH_INFO"], reverse("admin:login"))
                if response.headers["Content-Type"].startswith("text/html"):
                    links = AdminLinksParser()
                    links.feed(response.content.decode())
                    paths.update(links.links - checked)
        self.assertIn(reverse("admin:store-customers"), checked)
        self.assertIn(reverse("admin:store-order-print", args=[order.pk]), checked)
        self.assertIn(reverse("admin:store-order-preview", args=[order.pk]), checked)
        self.assertIn(reverse("admin:store-order-label", args=[order.pk]), checked)
        self.assertIn(reverse("admin:store-customer-detail") + f"?user_id={buyer.pk}", checked)
        self.assertIn(reverse("admin:store_postaldispatchpage_add"), checked)

    def test_content_section_lists_dispatch_archive(self):
        manager = get_user_model().objects.create_superuser(username="content-audit")
        self.client.force_login(manager)
        response = self.client.get(reverse("admin:store-section", args=["content"]))
        self.assertContains(response, reverse("admin:store_postaldispatchpage_changelist"))
        self.assertContains(response, reverse("admin:store_postaldispatchpage_add"))

    def test_order_export_filter_dropdown_and_discount(self):
        manager = get_user_model().objects.create_superuser(username="export-audit")
        self.client.force_login(manager)
        order = Order.objects.create(
            tracking_code="INCLUDED", customer_name="خریدار آزمایشی", phone="09120000000",
            shipping_method="pickup", subtotal=70, status="paid", wallet_amount=70,
        )
        OrderItem.objects.create(
            order=order, title_snapshot="کتاب آزمایشی", list_price_snapshot=100,
            unit_price=70, discount_snapshot=30, publisher_snapshot="چشمه", quantity=1,
        )
        Order.objects.create(
            tracking_code="EXCLUDED", customer_name="نمونه", phone="09120000000",
            shipping_method="pickup", subtotal=100, status="pending",
        )
        day = timezone.localdate().isoformat()
        response = self.client.post(reverse("admin:store-order-export"), {
            "start": day, "end": day,
        })
        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(BytesIO(b"".join(response.streaming_content)))
        response.close()
        sheet = workbook.active
        self.assertEqual(sheet.max_row, 2)
        self.assertEqual([sheet.cell(1, col).value for col in (1, 2, 3)],
                         ["عکس جلد کتاب", "مرکز پخش / وضعیت تهیه", "توضیحات"])
        self.assertEqual(sheet["E2"].value, order.tracking_code)
        self.assertEqual(sheet["CV2"].value, 0.3)
        self.assertIn("=IF(ROUND(", sheet["CT2"].value)
        self.assertIn("ققنوس", sheet.data_validations.dataValidation[0].formula1)

        Order.objects.filter(pk=order.pk).update(wallet_amount=60)
        response = self.client.post(reverse("admin:store-order-export"), {"start": day, "end": day})
        underpaid = load_workbook(BytesIO(b"".join(response.streaming_content)))
        response.close()
        self.assertEqual(underpaid.active["CT2"].value, 1)
