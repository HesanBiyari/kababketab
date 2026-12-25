from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Book, Order, OrderItem, SepPayment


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
        response = self.client.post(self.url, {**self.payload, "items-0-quantity": 7})
        self.assertContains(response, "کافی نیست")
        self.item.refresh_from_db()
        self.order.refresh_from_db()
        self.book.refresh_from_db()
        self.assertEqual((self.item.quantity, self.order.subtotal, self.book.stock), (1, 10000, 5))
        self.assertEqual(self.order.shipping_method, "pickup")

    def test_issued_payment_protects_order_amount_from_admin_post(self):
        SepPayment.objects.create(order=self.order, reservation="1" * 32, terminal=123, amount=150000, state="issued")
        response = self.client.get(self.url)
        self.assertNotContains(response, 'name="items-0-unit_price"')
        self.assertRedirects(self.client.post(self.url, self.payload), self.url)
        self.order.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual((self.item.quantity, self.item.unit_price, self.order.remaining_payment), (1, 10000, 15000))
