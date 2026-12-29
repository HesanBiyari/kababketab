from django.test import TestCase
from django.urls import reverse

from .models import Author, Book, Publisher, StoreSetting


class CatalogSearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.cheshmeh = Publisher.objects.create(name="نشر چشمه", slug="cheshmeh")
        other = Publisher.objects.create(name="ناشر دیگر", slug="other")
        author = Author.objects.create(name="صادق هدايت", slug="hedayat")
        cls.book = Book.objects.create(
            title="بوف کور", slug="owl", publisher=cls.cheshmeh, author=author,
            code="B-12", isbn="۹۷۸-۰-۳۰۶-۴۰۶۱۵-۷", stock=2, price=100,
        )
        cls.prefix = Book.objects.create(title="بوف کور و داستان‌ها", slug="owl-plus", publisher=other, price=100)
        cls.words = Book.objects.create(title="بوف عجیب کور", slug="owl-words", publisher=other, price=100)
        cls.translation = Book.objects.create(
            title="اثر دیگر", slug="translated", translator="مترجم آزمون", publisher=cls.cheshmeh, price=100,
        )
        Book.objects.create(
            title="بی‌ارتباط", slug="unrelated", description="بوف کور و چشمه", publisher=other, price=100,
        )

    def search(self, **params):
        return self.client.get(reverse("book_list"), params)

    def test_list_and_suggestions_share_ranked_public_editions(self):
        books = [self.book, self.prefix, self.words]
        self.assertEqual(list(self.search(q="بوف كور").context["books"]), books)
        response = self.client.get(reverse("book_suggestions"), {"q": "بوف کور"})
        self.assertEqual([book["url"] for book in response.json()["books"]], [book.get_absolute_url() for book in books])
        self.assertEqual(list(self.search(q="مترجم آزمون").context["books"]), [self.translation])
        self.assertEqual(list(self.search(q="صادق هدایت").context["books"]), [self.book])
        self.assertEqual({book.publisher_id for book in self.search(q="چشمه").context["books"]}, {self.cheshmeh.pk})

    def test_numeric_search_uses_full_normalized_isbn_or_exact_catalog_code(self):
        for query in ("۹۷۸‐۰‐۳۰۶‐۴۰۶۱۵‐۷", "9780306406157", "٩٧٨ ٠ ٣٠٦ ٤٠٦١٥ ٧", "b-12"):
            with self.subTest(query=query):
                self.assertEqual(list(self.search(q=query).context["books"]), [self.book])
        self.assertEqual(self.search(q="978").context["page_obj"].paginator.count, 0)

    def test_invalid_page_and_stock_filter(self):
        for page in ("0", "-1", "abc", "999999"):
            self.assertEqual(self.search(q="بوف", page=page).context["page_obj"].number, 1)
        self.assertEqual(list(self.search(q="بوف", stock="1").context["books"]), [self.book])

    def test_default_page_has_multiple_publishers_and_manual_bestseller_is_not_newest(self):
        for index in range(26):
            Book.objects.create(title=f"تازه {index}", slug=f"new-{index}", publisher=self.prefix.publisher, price=100, stock=1)
        settings = StoreSetting.load()
        settings.homepage_bestsellers.add(self.book)
        self.assertEqual(len({book.publisher_id for book in self.search().context["books"]}), 2)
        popular = self.search(sort="popular")
        self.assertEqual(list(popular.context["books"])[0], self.book)
        self.assertEqual(popular.context["page_obj"].paginator.count, Book.objects.public().count())
        self.assertNotIn(self.book, self.search(sort="newest").context["books"])

    def test_showcase_uses_distinct_homepage_publishers(self):
        settings = StoreSetting.load()
        settings.hero_book_1 = settings.hero_book_2 = self.book
        settings.save()
        for index, publisher in enumerate((self.cheshmeh, self.prefix.publisher,
                                         Publisher.objects.create(name="نشر سوم", slug="third"))):
            publisher.show_on_homepage = True
            publisher.save()
            Book.objects.create(title="داستان", slug=f"hero-{index}", publisher=publisher,
                                cover_url="/cover.jpg", price=100, stock=1)
        showcase = self.client.get(reverse("home")).context["showcase"]
        self.assertEqual(len({book.publisher_id for book in showcase}), 3)
