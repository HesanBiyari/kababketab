from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.core.management import call_command
from django.template.loader import render_to_string

from scripts.catalog_bot.scraper import make_soup, parse_book_page
from .iran_bulk import card_prices, fetch_publisher_prices
from .iran_live import Fetcher
from .models import Book, CatalogBotJob, Publisher
from .test_iran_live import html


def card(code, title, *, price="123،000", discounted=False):
    strike = f'<span class="bg-danger">٪10</span><s class="price">{price}</s>' if discounted else ""
    actual = "110،700" if discounted else price
    return (f'<a class="product-card-simple" href="/book/{code}-test" data-entity-id="{code}">'
            f'<h5>{title}</h5>{strike}<div class="primary-price"><span class="toman">{actual}</span></div></a>')


class PriceCardsTests(SimpleTestCase):
    def test_exact_back_cover_and_no_inferred_stock(self):
        rows = card_prices(make_soup(card("2807", "خاطرات", discounted=True) + card("8168", "غمنامه", price="4،800")))
        self.assertEqual(rows["2807"].price, "123000")
        self.assertEqual(rows["8168"].price, "4800")
        self.assertEqual(rows["8168"].stock_status, "")
        self.assertEqual(card_prices(make_soup(card("2807", "خاطرات") * 2)), {})

    def test_pagination_fragment(self):
        import json
        client = Fetcher(1)
        first = '<div id="lv_brand_products">' + card("2807", "خاطرات") + '</div><a class="paging-item last" data-page-index="2"></a>'
        second = json.dumps({"isSuccess": True, "html": card("8168", "غمنامه", price="4،800")}).encode()
        with patch.object(client, "get", side_effect=[first.encode(), second]) as get:
            prices = fetch_publisher_prices(client, ("33", "33-نشر-چشمه"), 36)
        self.assertEqual(list(prices), ["2807", "8168"])
        self.assertIn("page=2", get.call_args.args[0])
        self.assertTrue(get.call_args.kwargs["ajax"])

    def test_direct_page_fallback(self):
        client = Fetcher(1)
        first = '<div id="lv_brand_products">' + card("2807", "خاطرات") + '</div><a class="paging-item last" data-page-index="2"></a>'
        last = '<div id="lv_brand_products">' + card("8168", "غمنامه") + '</div><a class="paging-item active" data-page-index="2"></a>'
        with patch.object(client, "get", side_effect=[first.encode(), b'{}', b'{}', last.encode()]) as get:
            prices = fetch_publisher_prices(client, ("33", "33-نشر-چشمه"), 36)
        self.assertIn("8168", prices)
        self.assertIn("?page=2", get.call_args.args[0])

    def test_canonical_work_code_shared_by_editions(self):
        page = '<link rel="canonical" href="https://www.iranketab.ir/book/2807-test">' + html().decode() + html(code="300").decode()
        rows = parse_book_page(page)
        self.assertEqual([(row.code, row.source_work_code) for row in rows], [("2807", "2807"), ("300", "2807")])

    def test_intro_excludes_author_bio(self):
        page = html().decode() + (
            '<div id="section_about"><div class="section"><h6>معرفی کتاب خاطرات</h6>'
            '<div class="card">معرفی آزمایشی<br>پاراگراف دوم</div></div>'
            '<div class="section"><h6>درباره نویسنده</h6><div class="card">نباید وارد شود</div></div></div>'
        )
        self.assertEqual(parse_book_page(page)[0].description, "معرفی آزمایشی\nپاراگراف دوم")


class LiveBulkTests(TestCase):
    def setUp(self):
        self.publisher = Publisher.objects.create(name="نشر چشمه", slug="cheshme")
        self.book = Book.objects.create(code="2807", title="خاطرات", slug="memoir", isbn="9781",
                                        publisher=self.publisher, price=100000, stock=5)

    def test_card_price_only_and_stock_fallback(self):
        fetcher = Fetcher(1)
        prices = card_prices(make_soup(card("2807", "خاطرات", price="139،000")))
        prices["2807"].stock_status = "موجود"
        fetcher.cache.remember_cards(self.publisher.pk, prices)
        with patch.object(fetcher, "get", return_value=html("yes")) as get:
            self.assertEqual(fetcher.read(self.book, "live_price")[0].price, "139000")
            get.assert_not_called()
            self.assertEqual(fetcher.read(self.book, "live_stock")[0].stock_status, "موجود")
            self.assertEqual(get.call_count, 1)

    def test_same_work_multiple_editions_reuses_detail(self):
        other = Book.objects.create(code="300", title="خاطرات", slug="other", isbn="9781", price=100000)
        fetcher = Fetcher(1)
        with patch.object(fetcher, "get", return_value=html() + html("yes", code="300")) as get:
            self.assertEqual(fetcher.read(self.book, "live_both")[0].stock_status, "ناموجود")
            self.assertEqual(fetcher.read(other, "live_both")[0].stock_status, "موجود")
            self.assertEqual(get.call_count, 1)

    def test_unknown_valid_row_zero_stock_preserves_price_and_intro(self):
        page = html("?", price="") + '<div id="section_about"><div class="section"><h6>معرفی کتاب خاطرات</h6><div class="card">معرفی آزمایشی</div></div></div>'.encode()
        job = CatalogBotJob.objects.create(mode="live_both", preview=False)
        with patch.object(Fetcher, "get", return_value=page):
            call_command("run_catalog_bot_job")
        self.book.refresh_from_db()
        job.refresh_from_db()
        self.assertEqual(job.status, "done", job.summary)
        self.assertEqual((self.book.stock, self.book.price, self.book.description), (0, 100000, "معرفی آزمایشی"))
        self.book.description = "متن دستی"
        self.book.save(update_fields=["description"])
        CatalogBotJob.objects.create(mode="live_both", preview=False)
        with patch.object(Fetcher, "get", return_value=page):
            call_command("run_catalog_bot_job")
        self.book.refresh_from_db()
        self.assertEqual(self.book.description, "متن دستی")

    def test_bulk_price_job_uses_cards_for_publisher(self):
        Book.objects.bulk_create([Book(code=str(code), title="خاطرات", slug=f"b{code}", publisher=self.publisher,
                                      price=100000, stock=5) for code in range(1000, 1035)])
        cards = card_prices(make_soup("".join(card(code, "خاطرات", price="139،000") for code in ["2807", *map(str, range(1000, 1035))])))
        for row in cards.values():
            row.stock_status = "موجود"
        job = CatalogBotJob.objects.create(mode="live_price", preview=False)
        with patch("store.iran_live.fetch_publisher_prices", return_value=cards) as get_cards, patch.object(Fetcher, "get") as detail:
            call_command("run_catalog_bot_job")
        job.refresh_from_db()
        self.book.refresh_from_db()
        self.assertEqual(job.status, "done", job.summary)
        self.assertEqual((self.book.price, self.book.stock, job.summary["card_price_hits"]), (139000, 5, 36))
        get_cards.assert_called_once()
        detail.assert_not_called()

    @override_settings(BOOK_WORK_GROUPING_ENABLED=True)
    def test_grouped_detail_and_hidden_price(self):
        self.book.source_work_code = "2807"
        self.book.stock = 0
        self.book.save(update_fields=["source_work_code", "stock"])
        other_publisher = Publisher.objects.create(name="ناشر دوم", slug="other-pub")
        Book.objects.create(code="300", title="خاطرات", slug="another", source_work_code="2807",
                            publisher=other_publisher, translator="مترجم دیگر", price=123000, stock=1)
        response = self.client.get(self.book.get_absolute_url())
        self.assertContains(response, "نسخه‌های این اثر")
        grouped = self.client.get(self.book.get_work_url())
        self.assertEqual(grouped.status_code, 200)
        self.assertContains(grouped, "نشر چشمه")
        self.assertContains(grouped, other_publisher.name)
        self.assertContains(response, "ناشر دوم")
        self.assertNotContains(response, 'class="productprice"')
        self.assertNotContains(response, '"offers"')

    @override_settings(BOOK_WORK_GROUPING_ENABLED=False)
    def test_grouping_disabled_preserves_individual_products(self):
        from django.urls import reverse
        self.book.source_work_code = "2807"
        self.book.save(update_fields=["source_work_code"])
        other = Book.objects.create(code="300", title="Other edition", slug="other-edition", source_work_code="2807",
                                    price=123000, stock=1)
        self.assertEqual(self.book.get_work_url(), self.book.get_absolute_url())
        self.assertRedirects(self.client.get(reverse("work_detail", args=["2807"])), self.book.get_absolute_url())
        response = self.client.get(other.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["editions"].exists())
        self.assertEqual(Book.objects.filter(source_work_code="2807").count(), 2)

    def test_unavailable_card_hides_price(self):
        self.book.stock = 0
        rendered = render_to_string("store/_book_card.html", {"book": self.book, "request": {"catalog_mode": False}})
        self.assertIn("ناموجود", rendered)
        self.assertNotIn('class="price"', rendered)
        self.book.stock = 2
        rendered = render_to_string("store/_book_card.html", {"book": self.book, "request": {"catalog_mode": False}})
        self.assertIn('class="price"', rendered)

    def test_import_all_editions_preview_and_apply(self):
        from .catalog_bot import CatalogBotForm
        from .test_iran_live import jpeg
        from tempfile import TemporaryDirectory
        from pathlib import Path
        form = CatalogBotForm({"mode": "live_import", "codes": "https://www.iranketab.ir/book/2807-test#pts=2807", "preview": "on"})
        self.assertTrue(form.is_valid(), form.errors)
        self.book.description = "متن دستی"
        self.book.save(update_fields=["description"])
        publisher = '<div><span>انتشارات:</span><a>نشر چشمه</a></div>'
        page = '<link rel="canonical" href="https://www.iranketab.ir/book/2807-test">' + (
            html("yes").decode() + html("?", code="300", isbn="9782").decode()
        ).replace("<h2>کتاب خاطرات</h2>", "<h2>کتاب خاطرات</h2>" + publisher)
        page += '<div id="section_about"><div class="section"><h6>معرفی کتاب خاطرات</h6><div class="card">معرفی آزمایشی</div></div></div>'
        self.assertEqual(len([r for r in parse_book_page(page) if r.publisher]), 2)
        with TemporaryDirectory() as directory, self.settings(MEDIA_ROOT=Path(directory)):
            with patch.object(Fetcher, "get", side_effect=lambda url, limit, **kwargs: jpeg() if "/Images/" in url else page.encode()):
                job = form.save()
                call_command("run_catalog_bot_job")
                job.refresh_from_db()
                self.assertEqual(job.status, "done", job.summary)
                self.assertEqual(job.summary["new_candidates"], 1)
                self.assertFalse(Book.objects.filter(code="300").exists())
                job = CatalogBotJob.objects.create(mode="live_import", preview=False, summary={"codes": ["2807"]})
                call_command("run_catalog_bot_job")
                job.refresh_from_db()
                self.assertEqual(job.status, "done", job.summary)
                self.assertEqual(job.summary["created"], 1, job.summary)
                self.book.refresh_from_db()
                other = Book.objects.get(code="300")
                self.assertEqual(self.book.description, "متن دستی")
                self.assertEqual(self.book.source_work_code, "2807")
                self.assertEqual((other.source_work_code, other.description, other.stock), ("2807", "معرفی آزمایشی", 0))

    def test_one_transient_error_retries(self):
        import requests
        fetcher = Fetcher(1)
        with patch.object(fetcher, "get", side_effect=[requests.Timeout(), html("yes")]) as get:
            row, _image, error = fetcher.read(self.book, "live_stock")
        self.assertEqual(error, "")
        self.assertEqual(row.stock_status, "موجود")
        self.assertEqual(get.call_count, 2)

    def test_source_error_brake_leaves_batch_untouched(self):
        Book.objects.bulk_create([Book(code=str(code), title="خاطرات", slug=f"b{code}", price=100000, stock=5)
                                  for code in range(1000, 1007)])
        job = CatalogBotJob.objects.create(mode="live_both", preview=False)
        with patch.object(Fetcher, "get", return_value=b"<html>unexpected response</html>"):
            call_command("run_catalog_bot_job")
        job.refresh_from_db()
        self.assertEqual(job.status, "failed")
        self.assertEqual(job.summary["checked"], 0)
        self.assertTrue(job.summary["source_error_batch"])
        self.assertEqual(Book.objects.filter(stock=5, price=100000).count(), 8)


    def test_price_only_card_preserves_price_without_stock_signal(self):
        from .iran_rebuild import save_edition
        from scripts.catalog_bot.scraper import BookRow
        job = CatalogBotJob.objects.create(mode="live_price", preview=False)
        row = BookRow(code="2807", title=self.book.title, price="123000")
        created, fields, notice = save_edition("2807", row, None, job, allow_create=False)
        self.assertFalse(created)
        self.assertNotIn("price", fields)
        self.assertTrue(notice)
        self.book.refresh_from_db()
        self.assertEqual((self.book.price, self.book.stock), (100000, 5))
