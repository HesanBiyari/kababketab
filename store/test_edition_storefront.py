from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Book, Order, Publisher, ShippingRate, StoreSetting, VerifiedMobile


class EditionStorefrontTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        StoreSetting.objects.update_or_create(pk=1, defaults={
            "catalog_mode": True, "work_grouping_enabled": True,
        })
        cls.selected = Book.objects.create(
            title="دفتر یادداشت‌های داستایفسکی: برادران کارامازوف",
            title_latin="The Notebooks for the Brothers Karamazov", slug="دفتر-یادداشت",
            source_work_code="79446", code="143403", isbn="9786228089447", stock=2, price=180000,
            publisher=Publisher.objects.create(name="نیلوفر", slug="niloufar", show_on_homepage=True),
            description="معرفی نسخهٔ نیلوفر",
        )
        cls.other = Book.objects.create(
            title="یادداشت‌های برادران کارامازوف", slug="یادداشت-دیگر",
            source_work_code="79446", code="79446", stock=5, price=140000,
        )

    def test_exact_edition_links_and_page_order(self):
        url = "/books/143403-the-notebooks-for-the-brothers-karamazov/"
        self.assertEqual(self.selected.get_absolute_url(), url)
        search = self.client.get(reverse("book_list"), {"q": "کارامازوف"})
        self.assertContains(search, f'href="{url}"')
        self.assertContains(search, f"کتاب {self.selected.title} | انتشارات نیلوفر")
        self.assertContains(self.client.get(reverse("home")), f"کتاب {self.selected.title} | انتشارات نیلوفر")
        self.assertNotContains(search, 'href="/work/79446/"')
        facts = search.content.split(b'<dl class="search-book-facts">', 1)[1]
        self.assertLess(facts.index("کد کتاب".encode()), facts.index("شابک".encode()))
        detail = self.client.get(url)
        self.assertEqual(detail.context["book"], self.selected)
        self.assertEqual(list(detail.context["editions"]), [self.other])
        self.assertContains(detail, f'href="{self.other.get_absolute_url()}"')
        self.assertNotContains(detail, "data-edition-compare")
        self.assertNotContains(detail, "محصولات مشابه")
        self.assertContains(detail, "data-selected-edition", count=1)
        self.assertContains(detail, '<article class="bookcard search-book" data-selected-edition')
        self.assertContains(detail, '<h1 id="selected-book-title">', count=1)
        html = detail.content.decode().split("<body", 1)[1]
        self.assertIn("معرفی نسخهٔ نیلوفر", html.split("<summary>توضیحات تکمیلی</summary>", 1)[1].split("</details>", 1)[0])
        positions = [html.index(marker) for marker in (
            "data-selected-edition", "توضیحات تکمیلی", "معرفی نسخهٔ نیلوفر", "نسخه‌های دیگر این کتاب",
        )]
        self.assertEqual(positions, sorted(positions))
        other_detail = self.client.get(self.other.get_absolute_url())
        self.assertEqual(other_detail.context["book"], self.other)
        self.assertEqual(list(other_detail.context["editions"]), [self.selected])
        self.assertRedirects(self.client.get(f"/work/79446/?edition={self.selected.pk}"), url)
        self.assertNotContains(detail, "data-cart-add")
        self.assertEqual(detail.context["canonical_url"], f"http://testserver{url}")
        self.client.force_login(get_user_model().objects.create_user(username="book-comparator", is_staff=True))
        staff_detail = self.client.get(url)
        self.assertContains(staff_detail, "data-cart-add", count=2)
        self.assertContains(staff_detail, 'id="quantity"', count=1)
        self.assertRedirects(
            self.client.get(reverse("book_detail", args=[self.selected.slug]) + "?ref=partner"),
            url + "?ref=partner", status_code=301,
        )

    def test_single_edition_has_no_comparison_button_or_cross_group_selection(self):
        single = Book.objects.create(title="نسخهٔ تکی", slug="single-edition", source_work_code="999", price=1000)
        self.assertNotContains(self.client.get(single.get_absolute_url()), "data-edition-compare")
        self.assertRedirects(
            self.client.get(reverse("work_detail", args=["79446"]), {"edition": single.pk}),
            self.other.get_absolute_url(),
        )

    def test_full_title_matches_punctuation_spaces_and_spelling(self):
        query = {"q": "دفتر یادداشتهای داستایوفسکی：برادران کارامازوف"}
        suggestions = self.client.get(reverse("book_suggestions"), query).json()["books"]
        self.assertEqual(suggestions[0], {
            "title": f"کتاب {self.selected.title} | انتشارات نیلوفر",
            "url": self.selected.get_absolute_url(),
        })
        search = self.client.get(reverse("book_list"), query)
        self.assertEqual(search.context["books"][0], self.selected)
        self.assertContains(search, self.selected.title)

    def test_signed_edition_is_hidden_without_hiding_regular_siblings(self):
        signed = Book.objects.create(
            title="کارامازوف (نسخهٔ امضاشده)", slug="signed-karamazov",
            source_work_code=self.selected.source_work_code, code="55555", isbn=self.selected.isbn,
            publisher=self.selected.publisher, price=120000, stock=5,
        )
        self.assertTrue(signed.is_signed)
        for route, data in (
            ("home", {}),
            ("book_list", {"q": "کارامازوف"}),
            ("publisher_detail", {}),
        ):
            args = [self.selected.publisher.slug] if route == "publisher_detail" else []
            response = self.client.get(reverse(route, args=args), data)
            self.assertContains(response, self.selected.get_absolute_url())
            self.assertNotContains(response, signed.get_absolute_url())
        suggestions = self.client.get(reverse("book_suggestions"), {"q": "کارامازوف"}).json()["books"]
        self.assertNotIn(signed.get_absolute_url(), {item["url"] for item in suggestions})
        self.assertEqual(self.client.get(signed.get_absolute_url()).status_code, 404)
        self.assertEqual(self.client.get(reverse("book_detail", args=[signed.slug])).status_code, 404)
        detail = self.client.get(self.selected.get_absolute_url())
        self.assertNotContains(detail, signed.get_absolute_url())
        self.assertRedirects(
            self.client.get(reverse("work_detail", args=[signed.source_work_code]), {"edition": signed.pk}),
            self.other.get_absolute_url(),
        )
        self.client.force_login(get_user_model().objects.create_user(username="signed-book-shopper", is_staff=True))
        self.assertEqual(self.client.post(reverse("cart_add", args=[signed.pk])).status_code, 404)
        session = self.client.session
        session["cart"] = {str(signed.pk): 1, str(self.selected.pk): 1}
        session.save()
        cart = self.client.get(reverse("cart"))
        self.assertNotContains(cart, signed.title)
        self.assertEqual(self.client.session["cart"], {str(self.selected.pk): 1})

    def test_backfill_filters_exact_signed_code_and_title_not_work_or_isbn(self):
        code = Book(code="213696", title="فهرست نبایدها", slug="old-signed-code", price=1000)
        normal = Book(code="197361", title=code.title, slug="ordinary-list", price=1000)
        title = Book(code="99", title="فهرست نبایدها (نسخهٔ امضا‌شده)", slug="old-signed-title", price=1000)
        for book in (code, normal, title):
            book.source_work_code = "161800"
            book.isbn = "9780000000000"
        Book.objects.bulk_create([code, normal, title])
        migration = import_module("store.migrations.0055_hide_signed_editions")
        migration.hide_existing_signed_editions(apps, SimpleNamespace(connection=connection))
        self.assertEqual(
            set(Book.objects.filter(source_work_code="161800", is_signed=True).values_list("code", flat=True)),
            {code.code, title.code},
        )

    def test_catalog_sales_only_for_active_staff(self):
        url = self.selected.get_absolute_url()
        add = reverse("cart_add", args=[self.selected.pk])
        User = get_user_model()
        for user in [None, User.objects.create_user(username="regular")]:
            if user:
                self.client.force_login(user)
            self.assertNotContains(self.client.get(url), "data-cart-add")
            self.assertRedirects(self.client.post(add, {"quantity": 1}), reverse("book_list"))
        staff = User.objects.create_user(username="staff", is_staff=True)
        self.client.force_login(staff)
        page = self.client.get(url)
        self.assertContains(page, "data-cart-add")
        self.assertIn("no-store", page.headers["Cache-Control"])
        self.assertIn("Cookie", page.headers["Vary"])
        self.client.post(add, {"quantity": 1}, HTTP_ACCEPT="application/json")
        self.assertEqual(self.client.session["cart"], {str(self.selected.pk): 1})
        checkout = reverse("checkout")
        ShippingRate.objects.update_or_create(code="pickup", defaults={"price": 0, "active": True})
        self.assertEqual(self.client.get(checkout).status_code, 200)
        data = {
            "checkout_key": self.client.session["checkout_key"], "customer_name": "خریدار نمونه",
            "shipping_method": "pickup", "province": "تهران", "city": "تهران",
        }
        self.assertContains(self.client.post(checkout, {**data, "phone": "123"}), "شماره موبایل ایران را وارد کنید")
        response = self.client.post(checkout, {**data, "phone": "09123456789"})
        order = Order.objects.get(user=staff)
        self.assertRedirects(response, reverse("checkout", query={"order": order.pk}))
        self.assertEqual((order.items.get().book, order.phone), (self.selected, "09123456789"))
        self.assertFalse(VerifiedMobile.objects.filter(user=staff).exists())

    def test_identical_codes_and_latin_titles_keep_distinct_urls(self):
        duplicate = Book.objects.create(
            code=self.selected.code, title_latin=self.selected.title_latin,
            title="نسخه دیگر", slug="edited-title", price=1000,
        )
        self.assertNotEqual(duplicate.get_absolute_url(), self.selected.get_absolute_url())
        self.assertEqual(self.client.get(duplicate.get_absolute_url()).context["book"], duplicate)

    def test_existing_books_receive_stable_ascii_urls_on_backfill(self):
        legacy = Book.objects.bulk_create([Book(
            code="143403", title_latin=self.selected.title_latin,
            title="قدیمی", slug="کتاب-قدیمی", price=1000,
        )])[0]
        fallback_url = legacy.get_absolute_url()
        self.assertIn(f"/books/edition/{legacy.pk}/143403-", fallback_url)
        self.assertEqual(self.client.get(fallback_url).context["book"], legacy)
        migration = import_module("store.migrations.0052_backfill_book_public_slugs")
        migration.backfill_public_slugs(apps, SimpleNamespace(connection=connection))
        legacy.refresh_from_db()
        url = legacy.get_absolute_url()
        self.assertIn(f"--{legacy.pk}/", url)
        self.assertRedirects(self.client.get(fallback_url), url, status_code=301)
        legacy.title_latin = "Updated Title"
        legacy.save(update_fields=["title_latin"])
        self.assertEqual(legacy.get_absolute_url(), url)

    @override_settings(RATELIMIT_RULES={"book_detail": {"POST": (1, 3600)}})
    def test_previous_and_current_review_urls_share_quota(self):
        self.client.post(reverse("book_detail", args=[self.selected.slug]))
        self.assertEqual(self.client.post(self.selected.get_absolute_url()).status_code, 429)
