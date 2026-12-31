from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Book, Publisher, StoreSetting, WalletAccount


class StorefrontHeaderTests(TestCase):
    def test_guest_sees_link_without_balance(self):
        response = self.client.get("/")
        self.assertContains(response, 'href="/wallet/"')
        self.assertNotContains(response, 'class="nav-balance"')
        self.assertEqual(self.client.get(reverse("wallet")).status_code, 302)

    def test_balance_is_private_live_and_read_only(self):
        StoreSetting.objects.create(pk=1, catalog_mode=True)
        a, b = [get_user_model().objects.create_user(name) for name in ("first", "second")]
        account = WalletAccount.objects.create(user=a, balance=123456)
        self.client.force_login(a)
        response = self.client.get("/")
        self.assertContains(response, "۱۲۳٬۴۵۶ تومان")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertLess(response.content.index(b"about-dropdown"), response.content.index(b"nav-wallet"))
        account.balance = 100
        account.save()
        self.assertContains(self.client.get("/"), "۱۰۰ تومان")
        self.client.force_login(b)
        other = self.client.get("/")
        self.assertContains(other, "۰ تومان")
        self.assertNotContains(other, "۱۰۰ تومان")
        self.assertFalse(WalletAccount.objects.filter(user=b).exists())

    def test_publisher_card_order_and_cover_priority(self):
        for i in range(2):
            publisher = Publisher.objects.create(name=str(i), slug=str(i), show_on_homepage=True)
            for j in range(14):
                Book.objects.create(
                    publisher=publisher, title=str(j), slug=f"{i}-{j}", price=10,
                    stock=int(j < 13), cover_url="/cover.jpg", is_featured=j == 1,
                )
        start = datetime(2026, 1, 4, 12, tzinfo=ZoneInfo("Asia/Tehran"))
        with patch("store.views.timezone.now", return_value=start):
            response = self.client.get("/")
        self.assertEqual([book.title for book in response.context["showcase"]], ["1", "1", "12"])
        rows = response.context["publisher_rows"].object_list
        self.assertEqual(len(rows), 2)
        for publisher in rows:
            self.assertEqual([b.title for b in publisher.homepage_books], list(map(str, range(12, 0, -1))))
            self.assertTrue(all(b.publisher_id == publisher.pk for b in publisher.homepage_books))
        with patch("store.views.timezone.now", return_value=start + timedelta(days=1)):
            rotated = self.client.get("/").context["publisher_rows"].object_list
        for publisher in rotated:
            self.assertEqual([b.title for b in publisher.homepage_books], [*map(str, range(10, -1, -1)), "13"])
            self.assertTrue(all(b.publisher_id == publisher.pk for b in publisher.homepage_books))

    def test_featured_and_promo_use_available_thumbnail(self):
        from tempfile import TemporaryDirectory
        from django.core.files.base import ContentFile
        from django.core.files.storage import default_storage
        from .templatetags.book_media import thumbnail_name

        name = "book-covers/" + "a" * 64 + ".jpg"
        with TemporaryDirectory() as root, self.settings(MEDIA_ROOT=root):
            original = default_storage.url(name)
            Book.objects.create(title="cover", slug="cover", stock=1, price=100, cover_url=original)
            self.assertContains(self.client.get("/"), original, count=2)
            target = default_storage.save(thumbnail_name(name), ContentFile(b"fixture"))
            response = self.client.get("/")
            self.assertContains(response, default_storage.url(target), count=2)
            self.assertNotContains(response, original)
