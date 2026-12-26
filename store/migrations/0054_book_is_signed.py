from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("store", "0053_home_cover_index")]
    operations = [
        migrations.AddField(
            model_name="book", name="is_signed",
            field=models.BooleanField("نسخهٔ امضاشده", default=False, db_default=False),
        ),
    ]
