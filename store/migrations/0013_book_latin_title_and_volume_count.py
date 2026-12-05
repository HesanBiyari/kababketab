from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("store", "0012_order_stock_released"),
    ]

    operations = [
        migrations.AddField(
            model_name="book",
            name="title_latin",
            field=models.CharField(blank=True, max_length=240, verbose_name="عنوان لاتین"),
        ),
        migrations.AddField(
            model_name="book",
            name="volume_count",
            field=models.PositiveSmallIntegerField(blank=True, null=True, verbose_name="تعداد جلد"),
        ),
    ]
