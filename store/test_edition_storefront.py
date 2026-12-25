from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Book, Order, ShippingRate, StoreSetting, VerifiedMobile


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
        )
        cls.other = Book.objects.create(
            title="یادداشت‌های برادران کارامازوف", slug="یادداشت-دیگر",
            source_work_code="79446", code="79446", stock=5, price=140000,
        )

    def test_exact_edition_links_and_comparison(self):
        url = "/books/143403-the-notebooks-for-the-brothers-karamazov/"
        self.assertEqual(self.selected.get_absolute_url(), url)
        search = self.client.get(reverse("book_list"), {"q": "کارامازوف"})
        self.assertContains(search, f'href="{url}"')
        self.assertNotContains(search, 'href="/work/79446/"')
        facts = search.content.split(b'<dl class="search-book-facts">', 1)[1]
        self.assertLess(facts.index("کد کتاب".encode()), facts.index("شابک".encode()))
        detail = self.client.get(url)
        self.assertEqual(detail.context["book"], self.selected)
        self.assertCountEqual(detail.context["editions"], [self.selected, self.other])
        self.assertContains(detail, f'href="{self.other.get_absolute_url()}"')
        comparison_url = f"/work/79446/?edition={self.selected.pk}"
        self.assertContains(detail, f'data-edition-compare href="{comparison_url}"')
        self.assertContains(detail, "مقایسهٔ ۲ نسخه")
        comparison = self.client.get(comparison_url)
        self.assertTemplateUsed(comparison, "store/work_detail.html")
        self.assertEqual(list(comparison.context["editions"]), [self.selected, self.other])
        self.assertContains(comparison, "data-selected-edition", count=1)
        self.assertContains(comparison, "نسخهٔ انتخاب‌شده")
        self.assertContains(comparison, f'href="{self.other.get_absolute_url()}"')
        self.assertNotContains(comparison, "data-cart-add")
        self.assertEqual(comparison.context["canonical_url"], "http://testserver/work/79446/")
        self.client.force_login(get_user_model().objects.create_user(username="book-comparator", is_staff=True))
        self.assertContains(self.client.get(comparison_url), "data-cart-add", count=2)
        self.assertRedirects(
            self.client.get(reverse("book_detail", args=[self.selected.slug]) + "?ref=partner"),
            url + "?ref=partner", status_code=301,
        )

    def test_single_edition_has_no_comparison_button_or_cross_group_selection(self):
        single = Book.objects.create(title="نسخهٔ تکی", slug="single-edition", source_work_code="999", price=1000)
        self.assertNotContains(self.client.get(single.get_absolute_url()), "data-edition-compare")
        response = self.client.get(reverse("work_detail", args=["79446"]), {"edition": single.pk})
        self.assertIsNone(response.context["selected_edition"])
        self.assertNotContains(response, "data-selected-edition")

    def test_full_title_matches_punctuation_spaces_and_spelling(self):
        query = {"q": "دفتر یادداشتهای داستایوفسکی：برادران کارامازوف"}
        suggestions = self.client.get(reverse("book_suggestions"), query).json()["books"]
        self.assertEqual(suggestions[0], {"title": self.selected.title, "url": self.selected.get_absolute_url()})
        search = self.client.get(reverse("book_list"), query)
        self.assertEqual(search.context["books"][0], self.selected)
        self.assertContains(search, self.selected.title)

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
        self.assertRedirects(self.client.post(checkout, {**data, "phone": "09123456789"}), reverse("order_confirmation"))
        order = Order.objects.get(user=staff)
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
