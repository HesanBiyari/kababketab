from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from .admin_auth import ADMIN_CAPTCHA_SESSION_KEY, ADMIN_PANEL_SESSION_KEY
from .models import Book, Order, OrderItem, StoreSetting


class FeaturedBestsellerTests(TestCase):
    def setUp(self):
        cache.delete("store.featured-bestseller.ids.v1")
        self.addCleanup(cache.delete, "store.featured-bestseller.ids.v1")

    def test_completed_sales_rank_and_rotate_at_four_hours(self):
        first = Book.objects.create(title="first sold", slug="first-sold", price=100, stock=5, cover_url="/first.webp")
        second = Book.objects.create(title="second sold", slug="second-sold", price=100, stock=5, cover_url="/second.webp")
        sold_out = Book.objects.create(title="sold out", slug="sold-out", price=100, stock=0, cover_url="/sold-out.webp")
        paid = Order.objects.create(status="paid", tracking_code="FEATURED-PAID", subtotal=7500)
        pending = Order.objects.create(status="pending", tracking_code="FEATURED-PENDING", subtotal=20000)
        for order, book, quantity in ((paid, first, 20), (paid, second, 5), (paid, sold_out, 50), (pending, second, 200)):
            OrderItem.objects.create(order=order, book=book, quantity=quantity, title_snapshot=book.title, unit_price=100)
        start = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(days=21000)
        with patch("store.featured_bestseller.timezone.now", return_value=start):
            page = self.client.get(reverse("home"))
            self.assertEqual(page.context["featured_book"], first)
            self.assertContains(page, first.get_absolute_url())
            self.assertNotContains(page, '<svg class="varaq ')
        with patch("store.featured_bestseller.timezone.now", return_value=start + timedelta(hours=4)):
            fragment = self.client.get(reverse("home"), {"featured_bestseller": "1"})
            self.assertEqual(fragment.context["featured_book"], second)
            self.assertEqual(fragment.headers["Cache-Control"], "no-store")

    def test_curated_bestsellers_cover_catalog_without_sales(self):
        book = Book.objects.create(title="curated", slug="curated", price=100, stock=2, cover_url="/cover.webp")
        StoreSetting.load().homepage_bestsellers.add(book)
        self.assertEqual(self.client.get(reverse("home")).context["featured_book"], book)


@override_settings(ADMIN_RECAPTCHA_ENABLED=False)
class BookAdminLinkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.book = Book.objects.create(title="book for admin editing", slug="edit-book", price=100, stock=5, cover_url="/cover.webp")
        cls.editor = get_user_model().objects.create_user("editor", is_staff=True, password="editor-test-password")
        cls.editor.user_permissions.add(*Permission.objects.filter(codename__in=("change_book", "change_order", "view_order")))
        cls.reader = get_user_model().objects.create_user("reader", is_staff=True, password="reader-test-password")
        cls.reader.user_permissions.add(*Permission.objects.filter(codename__in=("view_book", "change_order", "view_order")))
        cls.order = Order.objects.create(status="pending", tracking_code="ADMIN-LINK", subtotal=100)
        OrderItem.objects.create(order=cls.order, book=cls.book, quantity=1, title_snapshot=cls.book.title, unit_price=100)

    def test_toolbar_requires_admin_session_and_change_permission(self):
        detail = self.book.get_absolute_url()
        edit = reverse("admin:store_book_change", args=[self.book.pk])
        self.assertNotContains(self.client.get(detail), edit)
        self.client.force_login(self.editor)
        self.assertNotContains(self.client.get(detail), edit)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)
        self.assertNotContains(self.client.get(detail), edit)
        self.client.post(reverse("admin:login"), {"username": "editor", "password": "editor-test-password"})
        response = self.client.get(detail)
        self.assertContains(response, edit)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(self.client.get(edit).status_code, 200)
        self.client.logout()
        self.assertNotContains(self.client.get(detail), edit)
        self.client.post(reverse("admin:login"), {"username": "reader", "password": "reader-test-password"})
        self.assertNotContains(self.client.get(detail), edit)

    @override_settings(ADMIN_RECAPTCHA_ENABLED=True)
    def test_toolbar_respects_admin_captcha_gate(self):
        self.client.force_login(self.editor)
        detail = self.book.get_absolute_url()
        session = self.client.session
        session[ADMIN_PANEL_SESSION_KEY] = str(self.editor.pk)
        session.save()
        self.assertNotContains(self.client.get(detail), "book-admin-toolbar")
        session = self.client.session
        session[ADMIN_CAPTCHA_SESSION_KEY] = str(self.editor.pk)
        session.save()
        self.assertContains(self.client.get(detail), "book-admin-toolbar")

    def test_order_links_cover_and_snapshot_for_editors_only(self):
        change = reverse("admin:store_order_change", args=[self.order.pk])
        edit = reverse("admin:store_book_change", args=[self.book.pk])
        self.client.force_login(self.editor)
        self.assertContains(self.client.get(change), f'<a class="order-product" href="{edit}">')
        self.client.force_login(self.reader)
        self.assertNotContains(self.client.get(change), f'<a class="order-product" href="{edit}">')
