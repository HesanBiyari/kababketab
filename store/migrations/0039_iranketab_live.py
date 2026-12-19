# Renumbered from the upgrade ZIP's 0036_iranketab_live (based on an older
# tree whose latest migration was 0035) so it depends on this repo's latest
# migration, 0038_merge_storefront_branches.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('store', '0038_merge_storefront_branches'),
    ]

    operations = [
        migrations.AlterField(
            model_name='book',
            name='code',
            field=models.CharField(blank=True, db_index=True, max_length=40, verbose_name='کد کتاب'),
        ),
        migrations.AlterField(
            model_name='catalogbotjob',
            name='mode',
            field=models.CharField(choices=[('full', 'ثبت کتاب\u200cهای تازه و به\u200cروزرسانی کامل'), ('new', 'فقط ثبت کتاب‌های تازه'), ('price', 'فقط قیمت و موجودی'), ('details', 'فقط مشخصات'), ('covers', 'فقط جلدهای خالی از فایل'), ('repair', 'زنده | ترمیم جلدهای خالی'), ('live_stock', 'زنده | فقط موجودی'), ('live_price', 'زنده | فقط قیمت پشت جلد'), ('live_both', 'زنده | قیمت و موجودی')], max_length=12),
        ),
    ]
