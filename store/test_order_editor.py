from datetime import datetime
from io import BytesIO

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from .models import Book, Order, OrderItem, SepPayment, ShippingRate


class OrderEditorTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser(username="order-editor")
        cls.book = Book.objects.create(title="کتاب تست", slug="test-book", price=10000, stock=5)
        cls.order = Order.objects.create(
            tracking_code="EDITOR-TEST", customer_name="خریدار", phone="09120000000",
            shipping_method="pickup", shipping_cost=5000, subtotal=10000, sales_channel="web",
        )
        cls.item = OrderItem.objects.create(
            order=cls.order, book=cls.book, title_snapshot=cls.book.title, unit_price=10000, quantity=1,
        )

    def setUp(self):
        self.client.force_login(self.admin)
        self.url = reverse("admin:store_order_change", args=[self.order.pk])
        self.payload = {
            "customer_name": self.order.customer_name,
            "phone": self.order.phone,
            "shipping_method": "freight",
            "status": "pending",
            "items-TOTAL_FORMS": 1,
            "items-INITIAL_FORMS": 1,
            "items-0-id": self.item.pk,
            "items-0-book": self.book.pk,
            "items-0-unit_price": 12000,
            "items-0-quantity": 3,
            "_continue": "1",
        }

    def test_edit_line_and_show_saved_shipping_method(self):
        self.assertContains(self.client.get(self.url), 'name="items-0-quantity"')
        response = self.client.post(self.url, self.payload, follow=True)
        self.assertRedirects(response, self.url)
        self.assertContains(response, 'aria-live="polite">ارسال با باربری')
        self.item.refresh_from_db()
        self.order.refresh_from_db()
        self.book.refresh_from_db()
        self.assertEqual((self.item.quantity, self.item.unit_price), (3, 12000))
        self.assertEqual((self.order.subtotal, self.order.remaining_payment), (36000, 41000))
        self.assertEqual(self.book.stock, 3)

    def test_replace_book_updates_both_stocks_and_snapshot(self):
        replacement = Book.objects.create(title="کتاب جایگزین", slug="replacement", stock=4, price=13000)
        response = self.client.post(self.url, {**self.payload, "items-0-book": replacement.pk})
        self.assertRedirects(response, self.url)
        self.item.refresh_from_db()
        self.book.refresh_from_db()
        replacement.refresh_from_db()
        self.assertEqual((self.item.book, self.item.title_snapshot), (replacement, replacement.title))
        self.assertEqual((self.book.stock, replacement.stock), (6, 1))

    def test_insufficient_stock_leaves_order_unchanged(self):
        response = self.client.post(self.url, {**self.payload, "items-0-quantity": 7, "shipping_cost": 55000})
        self.assertContains(response, "کافی نیست")
        self.item.refresh_from_db()
        self.order.refresh_from_db()
        self.book.refresh_from_db()
        self.assertEqual((self.item.quantity, self.order.subtotal, self.book.stock), (1, 10000, 5))
        self.assertEqual((self.order.shipping_method, self.order.shipping_cost), ("pickup", 5000))

    def test_processing_order_can_override_shipping_without_changing_rate(self):
        self.order.status = "paid"
        self.order.shipping_cost = 50000
        self.order.save(update_fields=["status", "shipping_cost"])
        rate, _ = ShippingRate.objects.update_or_create(code="freight", defaults={"price": 50000})
        page = self.client.get(self.url)
        self.assertContains(page, 'aria-label="ویرایش اقلام و مبالغ سفارش"')
        self.assertContains(page, 'name="shipping_cost" value="50000"')

        payload = {**self.payload, "status": "paid", "shipping_cost": 55000}
        self.assertRedirects(self.client.post(self.url, payload), self.url)
        self.order.refresh_from_db()
        self.book.refresh_from_db()
        rate.refresh_from_db()
        self.assertEqual((self.order.status, self.order.shipping_method), ("paid", "freight"))
        self.assertEqual((self.order.subtotal, self.order.shipping_cost, self.order.total), (36000, 55000, 91000))
        self.assertEqual((self.book.stock, rate.price), (3, 50000))

    def test_negative_shipping_cost_rejects_all_changes(self):
        response = self.client.post(self.url, {**self.payload, "shipping_cost": -1})
        self.assertTrue(response.context["adminform"].form.has_error("shipping_cost", "min_value"))
        self.order.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual((self.order.shipping_cost, self.item.quantity), (5000, 1))

    def test_create_manual_order_with_item_and_destination(self):
        url = reverse("admin:store_order_add")
        page = self.client.get(url)
        self.assertContains(page, 'id="destination-choices"')
        self.assertNotContains(page, 'value="preparing"')
        self.assertNotContains(page, 'value="refunded"')
        payload = {
            **self.payload, "items-INITIAL_FORMS": 0, "items-0-id": "",
            "province": "کرمان", "city": "بم",
        }
        rejected = self.client.post(url, {**payload, "city": "شیراز"})
        self.assertContains(rejected, "شهر باید متعلق")
        self.assertEqual(Order.objects.count(), 1)
        response = self.client.post(url, payload)
        self.assertEqual(response.status_code, 302)
        created = Order.objects.exclude(pk=self.order.pk).get()
        self.assertRegex(created.tracking_code, r"^[A-F0-9]{16}$")
        self.assertEqual((created.sales_channel, created.subtotal, created.city), ("admin", 36000, "بم"))
        self.assertEqual(created.items.get().book, self.book)
        self.book.refresh_from_db()
        self.assertEqual(self.book.stock, 2)

    def test_create_empty_manual_order_assigns_unique_code_and_subtotal(self):
        payload = {key: value for key, value in self.payload.items() if not key.startswith("items-0")}
        payload.update({"items-TOTAL_FORMS": 0, "items-INITIAL_FORMS": 0})
        for _ in range(2):
            self.assertEqual(self.client.post(reverse("admin:store_order_add"), payload).status_code, 302)
        orders = Order.objects.filter(sales_channel="admin")
        self.assertEqual(len(set(orders.values_list("tracking_code", flat=True))), 2)
        self.assertEqual(set(orders.values_list("subtotal", flat=True)), {0})

    def test_issued_payment_protects_order_amount_from_admin_post(self):
        SepPayment.objects.create(order=self.order, reservation="1" * 32, terminal=123, amount=150000, state="issued")
        response = self.client.get(self.url)
        self.assertNotContains(response, 'name="items-0-unit_price"')
        self.assertNotContains(response, 'name="shipping_cost"')
        self.assertRedirects(self.client.post(self.url, {**self.payload, "shipping_cost": 55000}), self.url)
        self.order.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual((self.item.quantity, self.item.unit_price, self.order.remaining_payment), (1, 10000, 15000))

    def test_processing_order_edit_preserves_captured_payment(self):
        self.order.status = "paid"
        self.order.save(update_fields=["status"])
        payment = SepPayment.objects.create(
            order=self.order, reservation="2" * 32, terminal=123, amount=150000, state="paid",
        )
        self.assertContains(self.client.get(self.url), "data-order-pencil")
        payload = {**self.payload, "status": "paid", "shipping_cost": 490000}
        self.assertRedirects(self.client.post(self.url, payload), self.url)
        self.order.refresh_from_db()
        self.item.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual((self.order.shipping_cost, self.item.quantity), (490000, 3))
        self.assertEqual((payment.amount, payment.state), (150000, "paid"))

    def test_editor_layout_and_availability_by_status(self):
        for status, _ in Order.STATUS:
            with self.subTest(status=status):
                Order.objects.filter(pk=self.order.pk).update(status=status)
                response = self.client.get(self.url)
                self.assertNotContains(response, "برای روستا، شهرِ مسیر پستی")
                if status == "delivered":
                    self.assertNotContains(response, "data-order-pencil")
                    self.assertNotContains(response, 'name="shipping_method"')
                else:
                    self.assertContains(response, "data-order-pencil")
                    content = response.content.decode()
                    start = content.index('id="order-shipping-fields"')
                    self.assertGreater(content.index('name="shipping_method"'), start)
                    self.assertEqual(content.count('name="shipping_method"'), 1)

    def test_completed_order_ignores_amount_and_shipping_changes(self):
        Order.objects.filter(pk=self.order.pk).update(status="delivered")
        payload = {**self.payload, "status": "delivered", "shipping_cost": 490000}
        self.assertRedirects(self.client.post(self.url, payload), self.url)
        self.order.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual((self.order.shipping_method, self.order.shipping_cost, self.item.quantity), ("pickup", 5000, 1))

    def test_cancelled_order_with_released_stock_can_be_edited_without_stock_changes(self):
        Order.objects.filter(pk=self.order.pk).update(status="cancelled", stock_released=True)
        payload = {**self.payload, "status": "cancelled", "shipping_cost": 490000}
        self.assertRedirects(self.client.post(self.url, payload), self.url)
        self.order.refresh_from_db()
        self.item.refresh_from_db()
        self.book.refresh_from_db()
        self.assertEqual((self.order.shipping_cost, self.item.quantity, self.book.stock), (490000, 3, 5))

    def test_calendar_export_accepts_selected_shamsi_range(self):
        url = reverse("admin:store-order-export")
        Order.objects.filter(pk=self.order.pk).update(status="paid", created_at=timezone.make_aware(datetime(2021, 3, 20, 12)))
        response = self.client.get(url)
        self.assertContains(response, "انتخاب تاریخ", count=2)
        self.assertEqual(response.context["calendar"]["years"][1399][1], 30)
        self.assertEqual(response.context["calendar"]["years"][1400][1], 29)

        response = self.client.post(url, {"start": "۱۳۹۹/۱۲/۳۰", "end": "۱۳۹۹/۱۲/۳۰"})
        self.assertEqual(response.status_code, 200)
        with BytesIO(b"".join(response.streaming_content)) as content:
            workbook = load_workbook(content, read_only=True)
            try:
                self.assertEqual(workbook["Orders"]["D2"].value, self.book.title)
            finally:
                workbook.close()
