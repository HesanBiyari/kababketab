import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("store", "0013_book_latin_title_and_volume_count"),
    ]

    operations = [
        migrations.CreateModel(
            name="BookShelf",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("title", models.CharField(max_length=120, verbose_name="نام ردیف")),
                ("kicker", models.CharField(blank=True, max_length=120, verbose_name="متن کوچک بالای عنوان")),
                ("position", models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب نمایش")),
                ("is_active", models.BooleanField(default=True, verbose_name="نمایش در سایت")),
            ],
            options={
                "verbose_name": "ردیف کتاب صفحهٔ اصلی",
                "verbose_name_plural": "ردیف‌های کتاب صفحهٔ اصلی",
                "ordering": ["position", "pk"],
            },
        ),
        migrations.CreateModel(
            name="BookShelfItem",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("position", models.PositiveSmallIntegerField(default=0, verbose_name="ترتیب کتاب در ردیف")),
                ("book", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="curated_shelf_items", to="store.book", verbose_name="کتاب")),
                ("shelf", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="items", to="store.bookshelf", verbose_name="ردیف")),
            ],
            options={
                "verbose_name": "کتاب در ردیف صفحهٔ اصلی",
                "verbose_name_plural": "کتاب‌ها در ردیف صفحهٔ اصلی",
                "ordering": ["position", "pk"],
            },
        ),
        migrations.AddConstraint(
            model_name="bookshelfitem",
            constraint=models.UniqueConstraint(fields=("shelf", "book"), name="unique_book_per_shelf"),
        ),
    ]
