import csv
import io

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from .book_csv_import import BookCSVImportError, MAX_CSV_BYTES, import_books_csv
from .models import Author, Book, Category, Publisher


class BookCSVImportTests(TestCase):
    def setUp(self):
        self.book = Book.objects.create(
            title="کتاب پیشین", slug="prior-book", code="OLD-1", isbn="9780000000001",
            price=200_000, stock=1, pages=100,
        )

    def csv_file(self, rows):
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow([
            "عنوان", "کد کتاب", "شابک", "نویسنده", "مترجم", "ناشر", "موضوع‌ها",
            "معرفی کتاب", "قیمت", "قیمت با تخفیف", "موجودی", "وزن (گرم)",
            "تعداد صفحه", "سال انتشار شمسی", "قطع", "نوع جلد",
        ])
        writer.writerows(rows)
        return SimpleUploadedFile("books.csv", output.getvalue().encode("utf-8-sig"), content_type="text/csv")

    def test_import_updates_by_isbn_and_creates_new_book(self):
        uploaded = self.csv_file([
            ["", "", "9780000000001", "نویسنده موجود", "مترجم", "ناشر موجود", "ادبیات، رمان", "", "", "150000", "7", "400", "256", "۱۴۰۲", "رقعی", "شومیز"],
            ["کتاب تازه", "NEW-2", "9780000000002", "نویسنده تازه", "", "ناشر تازه", "کودک", "معرفی کوتاه", "300000", "", "3", "250", "120", "1404", "وزیری", "گالینگور"],
        ])

        result = import_books_csv(uploaded)

        self.assertEqual(result, {"created": 1, "updated": 1, "skipped": 0, "total": 2})
        self.book.refresh_from_db()
        self.assertEqual(self.book.stock, 7)
        self.assertEqual(self.book.price, 200_000)  # empty cells preserve current values
        self.assertEqual(self.book.sale_price, 150_000)
        self.assertEqual(self.book.pages, 256)
        self.assertEqual(self.book.publication_year, 1402)
        self.assertEqual(self.book.author.name, "نویسنده موجود")
        self.assertEqual(set(self.book.categories.values_list("name", flat=True)), {"ادبیات", "رمان"})
        new_book = Book.objects.get(isbn="9780000000002")
        self.assertEqual(new_book.title, "کتاب تازه")
        self.assertEqual(new_book.publisher.name, "ناشر تازه")
        self.assertEqual(new_book.stock, 3)

    def test_invalid_row_rolls_back_every_change_in_file(self):
        uploaded = self.csv_file([
            ["", "", "9780000000001", "", "", "", "", "", "", "", "9", "", "bad", "", "", ""],
            ["کتاب تازه", "NEW-3", "9780000000003", "", "", "", "", "", "250000", "", "1", "", "", "", "", ""],
        ])

        with self.assertRaises(BookCSVImportError) as caught:
            import_books_csv(uploaded)

        self.assertIn("ردیف 2", caught.exception.errors[0])
        self.book.refresh_from_db()
        self.assertEqual(self.book.stock, 1)
        self.assertFalse(Book.objects.filter(isbn="9780000000003").exists())
        self.assertFalse(Author.objects.exists())
        self.assertFalse(Publisher.objects.exists())
        self.assertFalse(Category.objects.exists())

    def test_admin_csv_upload_requires_book_permission(self):
        user_model = get_user_model()
        manager = user_model.objects.create_user(username="book-manager", password="safe-password-123", is_staff=True)
        manager.user_permissions.add(Permission.objects.get(codename="change_book"))
        self.client.force_login(manager)

        response = self.client.get(reverse("admin:store-book-csv-import"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "بارگذاری گروهی اطلاعات و جلد کتاب‌ها")

    def test_admin_csv_post_imports_uploaded_file(self):
        manager = get_user_model().objects.create_user(username="csv-manager", password="safe-password-123", is_staff=True)
        manager.user_permissions.add(Permission.objects.get(codename="change_book"))
        self.client.force_login(manager)
        uploaded = self.csv_file([["کتاب بارگذاری‌شده", "9009", "9780000000009", "", "", "نشر چشمه", "", "", "180000", "", "2", "", "160", "", "", ""]])

        response = self.client.post(reverse("admin:store-book-csv-import"), {"csv_file": uploaded})

        self.assertRedirects(response, reverse("admin:store-book-csv-import"))
        self.assertEqual(Book.objects.get(isbn="9780000000009").title, "کتاب بارگذاری‌شده")

    def test_admin_rejects_wrong_extension_and_oversized_upload(self):
        manager = get_user_model().objects.create_user(username="upload-manager", password="safe-password-123", is_staff=True)
        manager.user_permissions.add(Permission.objects.get(codename="change_book"))
        self.client.force_login(manager)
        url = reverse("admin:store-book-csv-import")

        wrong_type = SimpleUploadedFile("books.txt", b"not csv", content_type="text/plain")
        response = self.client.post(url, {"csv_file": wrong_type})
        self.assertContains(response, "پسوند CSV")

        too_large = SimpleUploadedFile("books.csv", b"x" * (MAX_CSV_BYTES + 1), content_type="text/csv")
        response = self.client.post(url, {"csv_file": too_large})
        self.assertContains(response, "20 مگابایت")
        self.assertEqual(Book.objects.count(), 1)

    def test_textual_stock_status_is_rejected_with_actionable_message(self):
        uploaded = self.csv_file([
            ["کتاب آزمایشی", "TEST-STATUS", "9780000000010", "", "", "", "", "", "180000", "", "موجود", "", "", "", "", ""],
        ])

        with self.assertRaises(BookCSVImportError) as caught:
            import_books_csv(uploaded)

        self.assertIn("عبارت‌هایی مثل «موجود» تعداد را مشخص نمی‌کنند", caught.exception.errors[0])
        self.assertFalse(Book.objects.filter(isbn="9780000000010").exists())

    def test_supplier_price_and_availability_update_preserves_metadata(self):
        header = "کد کتاب,نام کتاب,قیمت پشت جلد (تومان),وضعیت موجودی\n"
        for price, availability, expected_price, expected_stock in [
            ("", "ناموجود", 200_000, 0),
            ("", "موجود", 200_000, 1),
            ("250000", "", 250_000, 1),
        ]:
            data = header + f"OLD-1,عنوان دیگری,{price},{availability}\n"
            uploaded = SimpleUploadedFile("books.csv", data.encode(), content_type="text/csv")
            result = import_books_csv(uploaded, price_stock_only=True)
            self.assertEqual(result["updated"], 1)
            self.book.refresh_from_db()
            self.assertEqual((self.book.price, self.book.stock), (expected_price, expected_stock))
            self.assertEqual(self.book.title, "کتاب پیشین")

    def test_full_import_adds_unavailable_book_at_source_list_price(self):
        data = (
            "کد کتاب,نام کتاب,قیمت پشت جلد (تومان),وضعیت موجودی\n"
            "NEW-1,کتاب تازه,585000,ناموجود\n"
        )
        result = import_books_csv(SimpleUploadedFile("books.csv", data.encode()))
        self.assertEqual(result["created"], 1)
        book = Book.objects.get(code="NEW-1")
        self.assertEqual((book.price, book.stock), (585_000, 0))

    def test_unauthorized_staff_cannot_open_csv_import(self):
        manager = get_user_model().objects.create_user(username="limited-manager", password="safe-password-123", is_staff=True)
        self.client.force_login(manager)

        response = self.client.get(reverse("admin:store-book-csv-import"))

        self.assertEqual(response.status_code, 302)
