from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from .catalog_search import suggested_books
from .models import Author, Book, Category, Publisher, StoreSetting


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

    def test_persian_spacing_marks_digits_and_known_spelling_rank_exact_first(self):
        title = Book.objects.create(title="گفت‌وگوی كُهن ۱۲", slug="old-dialogue", price=100)
        Book.objects.create(title="گفت وگوی کهن ١٢ و داستان", slug="dialogue-more", price=100)
        for query in ("گفت  وگوی کهن 12", "گفت‌وگوي كهن ١٢", "گُفت\tوگوی کهن ۱۲"):
            with self.subTest(query=query):
                result = self.search(q=query).context["books"]
                self.assertEqual(len(result), 2)
                self.assertEqual(result[0], title)
        variant = Book.objects.create(title="داستان‌های داستایفسکی", slug="russian", price=100)
        self.assertEqual(list(self.search(q="داستایوفسکی").context["books"]), [variant])

    def test_query_boundaries_and_pending_edition_suggestion(self):
        self.assertTrue(self.search(q=" \u200c\t ").context["books"])
        self.assertIn(self.book, self.search(q="ب").context["books"])
        for query in ("\x00' & ! :( '", "هیچمطابقتیندارد", " ".join(f"ناشناخته{i}" for i in range(50))):
            with self.subTest(query=query):
                response = self.search(q=query)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(list(response.context["books"]), [])
        Book.objects.filter(pk=self.book.pk).update(public_slug=None)
        self.book.refresh_from_db()
        with self.assertNumQueries(1):
            from .catalog_search import suggested_books
            rows = suggested_books("بوف کور")
        self.assertEqual(rows[0]["url"], self.book.get_absolute_url())
        response = self.client.get(reverse("book_suggestions"), {"q": "ب"})
        self.assertEqual(response.json(), {"books": []})

    def test_combined_filters_deterministic_pagination_and_catalog_changes(self):
        from .models import Category
        topic = Category.objects.create(name="موضوع آزمایشی", slug="search-topic")
        books = Book.objects.bulk_create([
            Book(title=f"آزمون صفحه {i}", slug=f"search-page-{i}", price=100 + i,
                 author=self.book.author, translator="مُترجم كتاب", publisher=self.cheshmeh, stock=1)
            for i in range(30)
        ])
        topic.books.add(*books)
        options = {
            "q": "آزمون صفحه", "stock": "1", "category": topic.slug, "min_price": "102",
            "publisher_name": "انتشارات چشمه", "author_name": "صادق هدايت",
            "translator_name": "مترجم كتاب",
        }
        first = self.search(**options, sort="cheap").context["page_obj"]
        second = self.search(**options, sort="cheap", page="2").context["page_obj"]
        self.assertEqual(first.paginator.count, 28)
        self.assertEqual(first.object_list, books[2:26])
        self.assertEqual(second.object_list, books[26:])
        newest = self.search(**options, sort="newest").context["books"]
        self.assertEqual(newest[0], books[-1])
        Book.objects.filter(pk=books[-1].pk).update(stock=0)
        second = self.search(**options, sort="cheap", page="2").context["page_obj"]
        self.assertEqual(second.paginator.count, 27)
        self.assertEqual(second.object_list, books[26:-1])
        Book.objects.filter(pk__in=[book.pk for book in books[24:]]).delete()
        self.assertEqual(self.search(**options, sort="cheap", page="2").context["page_obj"].number, 1)


class SuggestionCacheTests(TransactionTestCase):
    def test_committed_bulk_changes_invalidate_and_rolled_back_changes_do_not_leak(self):
        from django.core.cache import caches
        from django.db import connection, transaction
        from .catalog_search import suggested_books

        if connection.vendor != "postgresql":
            self.skipTest("The suggestion cache uses PostgreSQL transactional invalidation.")
        caches["catalog_search"].clear()
        publisher = Publisher.objects.create(name="ناشر نخست", slug="cached-pub")
        author = Author.objects.create(name="نویسنده نخست", slug="cached-author")
        book = Book.objects.create(title="منظومه کش", slug="cached-book", price=100,
                                   publisher=publisher, author=author)
        with self.assertNumQueries(2):
            before = suggested_books("منظومه")
        with self.assertNumQueries(1):
            self.assertEqual(suggested_books("منظومه"), before)
        self.assertEqual(suggested_books("نویسنده دوم"), [])
        Author.objects.filter(pk=author.pk).update(name="نویسنده دوم")
        self.assertEqual(suggested_books("نویسنده دوم"), before)
        self.assertEqual(suggested_books("منظومه"), before)
        Book.objects.filter(pk=book.pk).update(stock=4)
        with self.assertNumQueries(1):
            self.assertEqual(suggested_books("منظومه"), before)
        with transaction.atomic():
            Publisher.objects.filter(pk=publisher.pk).update(name="ناشر موقت")
            self.assertIn("ناشر موقت", suggested_books("منظومه")[0]["title"])
            transaction.set_rollback(True)
        self.assertEqual(suggested_books("منظومه"), before)
        publisher.name = "ناشر تازه"
        Publisher.objects.bulk_update([publisher], ["name"])
        self.assertIn("ناشر تازه", suggested_books("منظومه")[0]["title"])
        Book.objects.filter(pk=book.pk).update(is_signed=True)
        self.assertEqual(suggested_books("منظومه"), [])

    def test_cached_page_reads_current_stock_and_invalidates_membership(self):
        from django.core.cache import caches
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        if connection.vendor != "postgresql":
            self.skipTest("The result cache uses PostgreSQL transactional invalidation.")
        caches["catalog_search"].clear()
        old = Book.objects.create(title="داستان انبار", slug="cached-list-old", stock=1, price=100)
        url = reverse("book_list")
        params = {"q": "داستان انبار"}
        self.client.get(url, params)
        Book.objects.filter(pk=old.pk).update(stock=0, price=240)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url, params)
        hit = list(response.context["books"])
        self.assertEqual([(b.pk, b.stock, b.price) for b in hit], [(old.pk, 0, 240)])
        self.assertFalse(any("to_tsvector" in query["sql"] for query in queries))
        new = Book.objects.create(title="داستان انبار", slug="cached-list-new", stock=2, price=75)
        response = self.client.get(url, params)
        self.assertEqual(response.context["page_obj"].paginator.count, 2)
        self.assertEqual(list(response.context["books"]), [new, old])
        Book.objects.filter(pk=old.pk).delete()
        self.assertEqual(list(self.client.get(url, params).context["books"]), [new])
