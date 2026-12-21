from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("store", "0046_book_catalog_indexes")]

    operations = [
        migrations.AddField(
            model_name="storesetting",
            name="work_grouping_enabled",
            field=models.BooleanField(
                blank=True,
                default=None,
                help_text="فعال/غیرفعال‌سازی نمایش همه نسخه‌های یک اثر در یک صفحه مشترک. حالت خالی از تنظیمات محیطی تبعیت می‌کند.",
                null=True,
                verbose_name="گروه‌بندی نسخه‌های یک اثر",
            ),
        ),
        migrations.AlterField(
            model_name="catalogbotjob",
            name="mode",
            field=models.CharField(
                choices=[
                    ("full", "ثبت کتاب‌های تازه و به‌روزرسانی کامل"),
                    ("new", "فقط ثبت کتاب‌های تازه"),
                    ("price", "فقط قیمت و موجودی"),
                    ("details", "فقط مشخصات"),
                    ("covers", "فقط جلدهای خالی از فایل"),
                    ("repair", "زنده | ترمیم جلدهای خالی"),
                    ("live_stock", "زنده | فقط موجودی"),
                    ("live_price", "زنده | فقط قیمت پشت جلد"),
                    ("live_both", "زنده | قیمت و موجودی"),
                    ("live_fast", "زنده | قیمت و موجودی سریع"),
                    ("live_rebuild", "ایران‌کتاب | بازسازی کامل کاتالوگ"),
                    ("live_meta", "ایران‌کتاب | مشخصات و توضیحات"),
                    ("live_covers", "ایران‌کتاب | عکس جلد"),
                    ("live_import", "زنده | ثبت تمام نسخه‌های اثر"),
                    ("live_desc", "زنده | تکمیل معرفی کتاب"),
                    ("live_group", "زنده | گروه‌بندی تدریجی آثار"),
                ],
                max_length=12,
            ),
        ),
        migrations.AlterField(
            model_name="catalogbotjob",
            name="status",
            field=models.CharField(
                choices=[
                    ("queued", "در صف"),
                    ("running", "در حال اجرا"),
                    ("paused", "متوقف‌شده"),
                    ("done", "انجام شد"),
                    ("failed", "ناموفق"),
                ],
                default="queued",
                max_length=12,
            ),
        ),
    ]
