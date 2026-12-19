from django.db import migrations, models


LEGACY_SUPPLIER_SLUGS = ("qoqnoosp", "cheshmehdis", "gbook")


def deactivate_legacy_suppliers(apps, schema_editor):
    SupplierSource = apps.get_model("store", "SupplierSource")
    SupplierSource.objects.filter(slug__in=LEGACY_SUPPLIER_SLUGS).update(
        enabled=False,
        update_store_prices=False,
        use_for_price=False,
        use_for_stock=False,
    )


class Migration(migrations.Migration):

    dependencies = [
        ("store", "0039_iranketab_live"),
    ]

    operations = [
        migrations.AddField(
            model_name="book",
            name="last_iranketab_check_at",
            field=models.DateTimeField(blank=True, null=True, editable=False, db_index=True),
        ),
        migrations.AddField(
            model_name="book",
            name="last_iranketab_404_on",
            field=models.DateField(blank=True, null=True, editable=False),
        ),
        migrations.AddField(
            model_name="book",
            name="consecutive_missed_runs",
            field=models.PositiveSmallIntegerField(default=0, verbose_name="اجراهای پیاپی دیده‌نشده در ایران\u200cکتاب"),
        ),
        migrations.AddField(
            model_name="book",
            name="cover_download_attempts",
            field=models.PositiveSmallIntegerField(default=0, verbose_name="تلاش‌های دانلود جلد"),
        ),
        migrations.AddField(
            model_name="book",
            name="last_cover_attempt_at",
            field=models.DateTimeField(blank=True, null=True, verbose_name="آخرین تلاش دانلود جلد"),
        ),
        migrations.AddField(
            model_name="book",
            name="last_seen_on_iranketab_at",
            field=models.DateTimeField(blank=True, null=True, verbose_name="آخرین مشاهده در ایران\u200cکتاب"),
        ),
        migrations.AddField(
            model_name="book",
            name="last_stock_status_reason",
            field=models.CharField(blank=True, max_length=32, verbose_name="دلیل آخرین وضعیت موجودی"),
        ),
        migrations.RunPython(deactivate_legacy_suppliers, migrations.RunPython.noop),
    ]
