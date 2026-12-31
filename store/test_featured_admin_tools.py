from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .admin_auth import ADMIN_CAPTCHA_SESSION_KEY, ADMIN_PANEL_SESSION_KEY
from .models import Book, Order, OrderItem, Publisher, StoreSetting


class FeaturedBestsellerTests(TestCase):
    def setUp(self):
        cache.delete("store.featured-bestseller.ids.v2")
        self.addCleanup(cache.delete, "store.featured-bestseller.ids.v2")

    def test_completed_sales_rank_and_rotate_at_tehran_midnight(self):
        bestsellers = [
            Book.objects.create(title=f"book {index}", slug=f"bestseller-{index}", price=100,
                                stock=5, cover_url="/cover.webp")
            for index in range(10)
        ]
        sold_out = Book.objects.create(title="sold out", slug="sold-out", price=100, stock=0, cover_url="/sold-out.webp")
        no_cover = Book.objects.create(title="no cover", slug="no-cover", price=100, stock=5)
        signed = Book.objects.create(title="signed", slug="signed", price=100, stock=5,
                                     is_signed=True, cover_url="/signed.webp")
        paid = Order.objects.create(status="paid", tracking_code="FEATURED-PAID", subtotal=7500)
        pending = Order.objects.create(status="pending", tracking_code="FEATURED-PENDING", subtotal=20000)
        sales = [(paid, book, 10 - index) for index, book in enumerate(bestsellers)]
        for order, book, quantity in [*sales, (paid, sold_out, 50), (paid, no_cover, 50),
                                      (paid, signed, 50), (pending, bestsellers[-1], 200)]:
            OrderItem.objects.create(order=order, book=book, quantity=quantity, title_snapshot=book.title, unit_price=100)
        start = datetime(2026, 1, 4, 12, tzinfo=ZoneInfo("Asia/Tehran"))
        with patch("store.featured_bestseller.timezone.now", return_value=start):
            page = self.client.get(reverse("home"))
            self.assertEqual(page.context["featured_books"], bestsellers[:5])
            self.assertContains(page, 'class="featured-bestseller-cover"', count=5)
            self.assertContains(page, bestsellers[0].get_absolute_url())
            self.assertNotContains(page, '<svg class="varaq ')
        with patch("store.featured_bestseller.timezone.now", return_value=start + timedelta(hours=4)):
            same_day = self.client.get(reverse("home"), {"featured_bestseller": "1"})
            self.assertEqual(same_day.context["featured_books"], bestsellers[:5])
        with patch("store.featured_bestseller.timezone.now", return_value=start + timedelta(hours=12)):
            fragment = self.client.get(reverse("home"), {"featured_bestseller": "1"})
            self.assertEqual(fragment.context["featured_books"], bestsellers[5:])
            self.assertContains(fragment, 'class="featured-bestseller-cover"', count=5)
            self.assertEqual(fragment.headers["Cache-Control"], "no-store")

    def test_curated_bestsellers_cover_catalog_without_sales(self):
        book = Book.objects.create(title="curated", slug="curated", price=100, stock=2, cover_url="/cover.webp")
        StoreSetting.load().homepage_bestsellers.add(book)
        self.assertEqual(self.client.get(reverse("home")).context["featured_books"], [book])

    def test_featured_fills_group_and_cards_use_persian_percentages(self):
        publisher = Publisher.objects.create(name="ناشر", slug="publisher", discount_percent="30.5",
                                             show_on_homepage=True)
        available = [
            Book.objects.create(title=f"پیشنهاد {index}", slug=f"suggestion-{index}", price=1000,
                                stock=5, cover_url="/cover.webp", publisher=publisher)
            for index in range(6)
        ]
        page = self.client.get(reverse("home"))
        self.assertEqual(len(set(page.context["featured_books"])), 5)
        self.assertTrue(set(page.context["featured_books"]).issubset(available))
        self.assertContains(page, '<span class="discount" dir="rtl">۳۰٫۵٪</span>', count=6, html=True)
        self.assertContains(page, '<span class="offtag" dir="rtl">۳۰٫۵٪</span>', count=6, html=True)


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

    def test_view_on_site_uses_current_admin_session(self):
        self.client.force_login(self.editor)
        edit = reverse("admin:store_book_change", args=[self.book.pk])
        preview = reverse("admin:store_book_storefront", args=[self.book.pk])
        self.assertContains(self.client.get(edit), f'href="{preview}"')
        self.assertContains(self.client.get(edit), 'name="bot_sync_locked"')
        response = self.client.get(preview, follow=True)
        self.assertRedirects(response, self.book.get_absolute_url())
        self.assertContains(response, "book-admin-toolbar")

    def test_view_store_from_dashboard_activates_toolbar(self):
        self.client.force_login(self.editor)
        storefront = reverse("admin:storefront")
        self.assertContains(self.client.get(reverse("admin:index")), f'href="{storefront}"')
        self.assertRedirects(self.client.get(storefront), reverse("home"))
        self.assertContains(self.client.get(self.book.get_absolute_url()), "book-admin-toolbar")

    def test_book_change_form_saves_the_same_setting(self):
        self.client.force_login(self.editor)
        edit = reverse("admin:store_book_change", args=[self.book.pk])
        response = self.client.post(edit, {
            "title": self.book.title, "slug": self.book.slug, "price": self.book.price,
            "stock": self.book.stock, "weight_grams": self.book.weight_grams,
            "consecutive_missed_runs": 0, "bot_sync_locked": "on", "_continue": "1",
        })
        self.assertRedirects(response, edit)
        self.book.refresh_from_db()
        self.assertTrue(self.book.bot_sync_locked)

    def test_toolbar_can_lock_and_unlock_only_its_book(self):
        other = Book.objects.create(title="other", slug="other", price=100)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.editor)
        preview = reverse("admin:store_book_storefront", args=[self.book.pk])
        action = reverse("admin:store_book_bot_sync", args=[self.book.pk])
        client.get(preview, follow=True)
        self.assertEqual(client.get(action).status_code, 405)
        self.assertEqual(client.post(action, {"bot_sync_locked": "on"}).status_code, 403)
        token = client.cookies["csrftoken"].value
        response = client.post(action, {"bot_sync_locked": "on", "csrfmiddlewaretoken": token}, follow=True)
        self.assertContains(response, 'name="bot_sync_locked" checked')
        self.book.refresh_from_db()
        self.assertTrue(self.book.bot_sync_locked)
        self.assertFalse(other.bot_sync_locked)
        client.post(action, {"csrfmiddlewaretoken": token})
        self.book.refresh_from_db()
        self.assertFalse(self.book.bot_sync_locked)

        self.client.force_login(self.reader)
        self.client.get(preview)
        self.assertEqual(self.client.post(action, {"bot_sync_locked": "on"}).status_code, 403)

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
