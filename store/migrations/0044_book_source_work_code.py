from django.db import migrations, models
from django.core.validators import RegexValidator


class Migration(migrations.Migration):
    dependencies = [("store", "0043_alter_catalogbotjob_mode")]
    operations = [
        migrations.AddField(
            model_name="book",
            name="source_work_code",
            field=models.CharField(blank=True, db_index=True, max_length=40, validators=[RegexValidator(r"^[0-9]{1,40}$")], verbose_name="کد اثر ایران‌کتاب"),
        ),
    ]

