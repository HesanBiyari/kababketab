from importlib import import_module

from django.db import migrations, models


OnlineIndex = import_module("store.migrations.0046_book_catalog_indexes").OnlineIndex


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("store", "0047_catalog_bot_upgrade")]
    operations = [
        OnlineIndex(
            model_name="book",
            index=models.Index(
                fields=["source_work_code", "-stock", "id"],
                condition=~models.Q(source_work_code=""),
                name="book_work_stock_idx",
            ),
        ),
        OnlineIndex(
            model_name="book",
            index=models.Index(
                fields=["id"],
                condition=models.Q(description="") & ~models.Q(code=""),
                name="book_missing_desc_idx",
            ),
        ),
        OnlineIndex(
            model_name="book",
            index=models.Index(
                fields=["isbn"],
                condition=~models.Q(isbn=""),
                name="book_isbn_idx",
            ),
        ),
    ]
