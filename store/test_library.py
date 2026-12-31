from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.test import Client, TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse

from .admin_auth import ADMIN_PANEL_SESSION_KEY
from .models import Book, PersonalShelf, PersonalShelfBook, Publisher, StoreSetting
from .views import MAX_CART_LINES


class LibraryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("library-owner")
        cls.other = users.create_user("library-other")
        cls.publisher = Publisher.objects.create(name="ناشر آزمون", slug="fixture", discount_percent=15)
        cls.book = Book.objects.create(title="کتاب آزمایشی", slug="library-book", price=1000, stock=4, publisher=cls.publisher)
        cls.unavailable = Book.objects.create(title="کتاب ناموجود آزمون", slug="library-empty", price=2000)

    def setUp(self):
        cache.clear()
        self.client.force_login(self.owner)
        self.add_url = reverse("library_add", args=[self.book.pk])
        self.library_url = reverse("personal_library")
        self.create_url = reverse("library_create_shelf")

    def add(self, book, shelf):
        return self.client.post(reverse("library_add", args=[book.pk]), {"shelf": shelf.pk})

    def act(self, shelf, action, **data):
        return self.client.post(reverse("library_shelf_action", args=[shelf.pk]), {"action": action, **data})

    def new_shelf(self, name, slot=1, owner=None):
        return PersonalShelf.objects.create(owner=owner or self.owner, name=name, slot=slot)

    def test_guest_csrf_and_ownership(self):
        self.assertRedirects(Client().get(self.add_url), f"{reverse('login')}?next={self.add_url}", fetch_redirect_response=False)
        shelf = self.new_shelf("قفسه خصوصی", owner=self.other)
        self.assertNotContains(self.client.get(self.library_url), shelf.name)
        self.assertEqual(self.add(self.book, shelf).status_code, 404)
        self.assertEqual(self.act(shelf, "delete").status_code, 404)
        self.assertEqual(self.act(shelf, "cart_all").status_code, 404)
        checked = Client(enforce_csrf_checks=True)
        checked.force_login(self.owner)
        self.assertEqual(checked.post(self.create_url, {"name": "قفسه"}).status_code, 403)
        self.assertEqual(self.client.get(self.create_url).status_code, 405)
        self.assertIn("no-store", self.client.get(self.library_url)["Cache-Control"])

    def test_create_rename_delete_and_persistence(self):
        picker = self.client.get(self.add_url)
        self.assertContains(picker, self.book.title)
        self.assertContains(picker, "noindex")
        self.client.post(self.create_url, {"name": "   "})
        self.client.post(self.create_url, {"name": "الف" * 61})
        self.assertFalse(PersonalShelf.objects.exists())
        self.client.post(self.add_url, {"action": "create", "name": "  رمان‌ها  "})
        shelf = PersonalShelf.objects.get()
        self.assertEqual(shelf.name, "رمان‌ها")
        self.assertTrue(shelf.entries.filter(book=self.book).exists())
        for name in ("قفسه دوم", "قفسه سوم", "قفسه چهارم"):
            self.client.post(self.create_url, {"name": name})
        self.assertEqual(PersonalShelf.objects.count(), 3)
        self.act(shelf, "rename", name="ادبیات")
        self.client.post(reverse("logout"))
        self.assertEqual(self.client.get(self.library_url).status_code, 302)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(self.library_url), "ادبیات")
        self.act(shelf, "delete")
        self.assertFalse(PersonalShelfBook.objects.exists())
        self.assertTrue(Book.objects.filter(pk=self.book.pk).exists())
        self.client.post(self.create_url, {"name": "جایگزین"})
        self.assertEqual(PersonalShelf.objects.get(name="جایگزین").slot, 1)

    def test_duplicate_capacity_and_atomic_move(self):
        source = self.new_shelf("مبدأ")
        full = self.new_shelf("پر", slot=2)
        free = self.new_shelf("خالی", slot=3)
        self.add(self.book, source)
        self.add(self.book, source)
        entry = source.entries.get()
        for slot in range(1, 11):
            book = Book.objects.create(title=f"نمونه {slot}", slug=f"sample-{slot}", price=10)
            full.entries.create(book=book, slot=slot)
        self.add(self.book, full)
        self.assertEqual(full.entries.count(), 10)
        self.act(source, "move", entry=entry.pk, target=full.pk)
        self.assertTrue(source.entries.filter(pk=entry.pk).exists())
        self.add(self.book, free)
        self.act(source, "move", entry=entry.pk, target=free.pk)
        self.assertTrue(source.entries.filter(pk=entry.pk).exists())
        self.act(free, "remove", entry=free.entries.get().pk)
        self.act(source, "move", entry=entry.pk, target=free.pk)
        self.assertTrue(free.entries.filter(pk=entry.pk, book=self.book).exists())
        self.assertFalse(source.entries.exists())
        self.assertEqual(self.act(source, "remove", entry=entry.pk).status_code, 404)

    def test_database_constraints(self):
        shelf = self.new_shelf("قفسه")
        shelf.entries.create(book=self.book, slot=1)
        for invalid in (
            lambda: self.new_shelf("قفسه اضافه", slot=4),
            lambda: self.new_shelf("جای تکراری"),
            lambda: shelf.entries.create(book=self.book, slot=2),
            lambda: shelf.entries.create(book=self.unavailable, slot=1),
            lambda: shelf.entries.create(book=self.unavailable, slot=11),
        ):
            with self.assertRaises(IntegrityError), transaction.atomic():
                invalid()

    def test_live_price_and_bulk_cart_keep_items_and_existing_quantities(self):
        shelf = self.new_shelf("خواندنی‌ها")
        self.add(self.book, shelf)
        self.add(self.unavailable, shelf)
        entry = shelf.entries.get(book=self.book)
        unavailable_entry = shelf.entries.get(book=self.unavailable)
        self.assertContains(self.client.get(self.library_url), "۸۵۰ تومان")
        self.assertContains(self.client.get(self.library_url), "ناموجود")
        self.assertEqual(self.act(shelf, "cart_selected", selected=[99999]).status_code, 404)
        self.act(shelf, "cart_selected", selected=[unavailable_entry.pk])
        self.assertFalse(self.client.session.get("cart"))
        self.act(shelf, "cart_one", entry=entry.pk)
        self.assertEqual(self.client.session["cart"], {str(self.book.pk): 1})
        session = self.client.session
        session["cart"] = {str(self.book.pk): 3, "900000": 2}
        session.save()
        Book.objects.filter(pk=self.unavailable.pk).update(stock=2, price=2400)
        self.assertContains(self.client.get(self.library_url), "۳٬۲۵۰ تومان")
        self.act(shelf, "cart_selected", selected=[unavailable_entry.pk, unavailable_entry.pk])
        self.act(shelf, "cart_all")
        self.assertEqual(self.client.session["cart"], {str(self.book.pk): 3, str(self.unavailable.pk): 1, "900000": 2})
        self.assertEqual(shelf.entries.count(), 2)

    def test_cart_limit_and_catalog_mode(self):
        shelf = self.new_shelf("قفسه")
        self.add(self.book, shelf)
        session = self.client.session
        cart = {str(900000 + pk): 1 for pk in range(MAX_CART_LINES)}
        session["cart"] = cart
        session.save()
        self.act(shelf, "cart_all")
        self.assertEqual(self.client.session["cart"], cart)
        session = self.client.session
        session["cart"] = {}
        session.save()
        StoreSetting.objects.update_or_create(pk=1, defaults={"catalog_mode": True})
        self.assertNotContains(self.client.get(self.library_url), "افزودن همهٔ موجودها")
        self.act(shelf, "cart_all")
        self.assertEqual(self.client.session["cart"], {})

    def test_product_cards_and_admin(self):
        Publisher.objects.filter(pk=self.publisher.pk).update(show_on_homepage=True)
        self.assertContains(self.client.get(reverse("home")), "data-clickable-book")
        self.assertNotContains(self.client.get(reverse("home")), "اطلاعات نسخه")
        self.assertContains(self.client.get(self.book.get_absolute_url()), self.add_url)
        shelf = self.new_shelf("نمونه ادمین")
        self.add(self.book, shelf)
        staff = get_user_model().objects.create_superuser("library-admin", password="fixture-only")
        self.client.force_login(staff)
        session = self.client.session
        session[ADMIN_PANEL_SESSION_KEY] = str(staff.pk)
        session.save()
        self.assertContains(self.client.get(reverse("admin:store_personalshelf_changelist")), shelf.name)
        self.assertContains(self.client.get(reverse("admin:store_personalshelf_change", args=[shelf.pk])), self.book.title)


class LibraryConcurrencyTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_concurrent_requests_cannot_overbook_last_slot(self):
        owner = get_user_model().objects.create_user("concurrent-owner")
        shelf = PersonalShelf.objects.create(owner=owner, name="قفسه", slot=1)
        books = [
            Book.objects.create(title=f"کتاب {index}", slug=f"race-{index}", price=100)
            for index in range(11)
        ]
        for slot, book in enumerate(books[:9], 1):
            shelf.entries.create(book=book, slot=slot)
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(owner)
        ready = Barrier(2)

        def add_book(client, book):
            close_old_connections()
            try:
                ready.wait(timeout=5)
                return client.post(reverse("library_add", args=[book.pk]), {"shelf": shelf.pk}).status_code
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as workers:
            attempts = [workers.submit(add_book, client, book) for client, book in zip(clients, books[9:])]
            self.assertEqual([attempt.result(timeout=10) for attempt in attempts], [302, 302])
        self.assertEqual(shelf.entries.count(), 10)
