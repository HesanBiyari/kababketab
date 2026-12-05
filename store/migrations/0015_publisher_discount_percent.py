import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("store", "0014_curated_bookshelves"),
    ]

    operations = [
        migrations.AddField(
            model_name="publisher",
            name="discount_percent",
            field=models.DecimalField(
                decimal_places=2,
                default=0,
                max_digits=5,
                validators=[
                    django.core.validators.MinValueValidator(0),
                    django.core.validators.MaxValueValidator(100),
                ],
                verbose_name="درصد تخفیف کتاب‌های این ناشر",
            ),
        ),
    ]
