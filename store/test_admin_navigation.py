from html.parser import HTMLParser
from io import BytesIO
from urllib.parse import parse_qs, urlencode, urlsplit

from django.contrib.auth import get_user_model
from unittest.mock import patch
from django.test import TestCase, override_settings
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
            href.startswith("/ehsan/")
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
        self.assertEqual(sheet.max_column, 14)
        self.assertEqual([sheet.cell(1, col).value for col in (1, 2, 3)],
                         ["وضعیت", "یادداشت", "تصویر"])
        self.assertIsNone(sheet["A2"].value)
        self.assertIsNone(sheet["B2"].value)
        self.assertEqual(sheet["G2"].value, 0.3)
        self.assertEqual(sheet["H2"].value, 70)
        self.assertEqual(sheet["K2"].value, order.phone)
        self.assertIn("ROUND(", sheet["N2"].value)
        self.assertIn("A2", sheet.data_validations.dataValidation[0])
        self.assertEqual(workbook["Lists"].sheet_state, "hidden")


class OrderListQuickStatusTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = get_user_model().objects.create_superuser(username="order-quick-admin")
        cls.order = Order.objects.create(
            tracking_code="QUICK1", customer_name="خریدار آزمایشی", phone="09120000000",
            shipping_method="pickup", subtotal=10000, status="paid",
            email="buyer@example.test", province="تهران", city="ری", address="نشانی آزمایشی محرمانه",
            postal_code="1234567890", postal_tracking_code="TESTPOST", customer_note="یادداشت آزمایشی",
        )

    def test_status_column_has_actions_and_source_column_is_removed(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse("admin:store_order_changelist"))
        self.assertEqual(response.status_code, 200)
        list_display = response.context["cl"].list_display
        self.assertNotIn("order_source", list_display)
        self.assertEqual(list_display.index("quick_status"), list_display.index("order_total") + 1)
        self.assertNotContains(response, "kb-order-quick-edit")
        self.assertNotContains(response, "column-order_source")
        self.assertContains(response, "column-quick_status")
        self.assertContains(response, "تغییر وضعیت سفارش")
        self.assertContains(response, 'class="kb-order-status-control"')
        self.assertContains(response, f'name="status" form="kb-order-status-form-{self.order.pk}"')
        for code, label in Order.STATUS:
            self.assertContains(response, f'<option value="{code}"')
            self.assertContains(response, label)
        self.assertContains(response, '<option value="paid" disabled>در حال انجام</option>')
        self.assertContains(response, f'id="kb-order-status-form-{self.order.pk}"')
        self.assertContains(response, 'class="kb-order-row-actions"')
        self.assertNotContains(response, "kb-order-quick-links")

    def test_customer_preview_is_between_order_and_date_and_loads_details_on_request(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse("admin:store_order_changelist"))
        columns = response.context["cl"].list_display
        self.assertEqual(list(columns[1:4]), ["order_label", "customer_preview", "order_created_at"])
        self.assertNotContains(response, 'id="changelist-filter"')
        preview_url = reverse("admin:store-order-preview", args=[self.order.pk])
        self.assertContains(response, f'href="{preview_url}" aria-haspopup="dialog"')
        preview = self.client.get(preview_url)
        for value in (
            self.order.customer_name, self.order.phone, self.order.email, self.order.province,
            self.order.city, self.order.address, self.order.postal_code,
            self.order.postal_tracking_code, self.order.customer_note,
        ):
            self.assertContains(preview, value)
        self.assertNotContains(response, self.order.address)

    def test_postal_label_uses_same_output_from_list_and_order_details(self):
        self.client.force_login(self.manager)
        label = self.client.get(reverse("admin:store-order-label", args=[self.order.pk]))
        detail_label = self.client.get(reverse("admin:store-order-print", args=[self.order.pk]))
        self.assertContains(label, 'class="sheet"')
        self.assertContains(label, self.order.address)
        self.assertEqual(label.content, detail_label.content)
        bulk_label = self.client.post(reverse("admin:store_order_changelist"), {
            "action": "print_postal_labels", "_selected_action": [self.order.pk], "index": "0",
        })
        self.assertContains(bulk_label, 'class="sheet"', count=1)
        self.assertContains(bulk_label, self.order.address)

    def test_status_tabs_filter_orders_and_keep_all_counts(self):
        ready_order = Order.objects.create(
            tracking_code="QUICK2", customer_name="خریدار دوم", phone="09120000001",
            shipping_method="pickup", subtotal=20000, status="ready",
        )
        self.client.force_login(self.manager)
        response = self.client.get(reverse("admin:store_order_changelist") + "?status__exact=ready")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([order.pk for order in response.context["cl"].result_list], [ready_order.pk])
        self.assertEqual(response.context["cl"].result_count, 1)
        tabs = {tab["label"]: tab for tab in response.context["order_status_tabs"]}
        self.assertEqual(tabs["همه"]["count"], 2)
        self.assertEqual(tabs["آماده"]["count"], 1)
        self.assertEqual(tabs["در حال انجام"]["count"], 1)
        self.assertTrue(tabs["آماده"]["current"])
        self.assertFalse(tabs["در حال انجام"]["current"])

        all_response = self.client.get(reverse("admin:store_order_changelist"))
        self.assertEqual({order.pk for order in all_response.context["cl"].result_list}, {self.order.pk, ready_order.pk})
        self.assertTrue({tab["label"]: tab for tab in all_response.context["order_status_tabs"]}["همه"]["current"])

    @override_settings(IPPANEL_ENABLED=True, IPPANEL_API_KEY="test", IPPANEL_SENDER="test",
                       IPPANEL_ORDER_PATTERN="paid", IPPANEL_SHIPPED_PATTERN="sent")
    @patch("store.sms.send_pattern")
    def test_sms_only_on_selected_transitions(self, send):
        self.client.force_login(self.manager)
        url = reverse("admin:store-order-preview", args=[self.order.pk])
        for status, skip, expected in (("pending", "", None), ("paid", "", "paid"), ("paid", "", None),
                                       ("shipped", "1", None), ("paid", "1", None), ("shipped", "", "sent")):
            send.reset_mock()
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(url, {"manual_status": "1", "status": status, "skip_sms": skip})
            self.assertEqual(response.status_code, 302)
            self.order.refresh_from_db()
            self.assertEqual(self.order.status, status)
            if expected:
                send.assert_called_once_with(expected, "+989120000000", {})
            else:
                send.assert_not_called()

    def test_manual_status_button_updates_any_order_status_and_redirects_to_tab(self):
        self.client.force_login(self.manager)
        next_url = reverse("admin:store_order_changelist") + "?status__exact=in_review"
        response = self.client.post(
            reverse("admin:store-order-preview", args=[self.order.pk]) + "?" + urlencode({"next": next_url}),
            {"manual_status": "1", "status": "in_review"},
        )
        self.assertRedirects(response, next_url, fetch_redirect_response=False)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "in_review")
        filtered = self.client.get(next_url)
        self.assertEqual([order.pk for order in filtered.context["cl"].result_list], [self.order.pk])

    def test_quick_status_control_updates_order_and_returns_to_target_tab(self):
        self.client.force_login(self.manager)
        next_url = reverse("admin:store_order_changelist") + "?q=QUICK&status__exact=ready"
        response = self.client.post(
            reverse("admin:store-order-preview", args=[self.order.pk]),
            {"manual_status": "1", "status": "ready", "changelist_query": "q=QUICK&p=2"},
        )
        self.assertRedirects(response, next_url, fetch_redirect_response=False)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "ready")
