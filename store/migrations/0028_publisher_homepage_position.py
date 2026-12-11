from django.db import migrations, models


def select_initial_publishers(apps, schema_editor):
    publisher = apps.get_model("store", "Publisher")
    publishers = publisher.objects.using(schema_editor.connection.alias)
    for position, names in enumerate((
        ("چشمه", "نشر چشمه", "انتشارات چشمه"),
        ("ققنوس", "نشر ققنوس", "انتشارات ققنوس"),
        ("کانون پرورش فکری کودکان و نوجوانان", "انتشارات کانون پرورش فکری کودکان و نوجوانان"),
    ), start=1):
        chosen = publishers.filter(name__in=names).order_by("pk").first()
        if chosen:
            publishers.filter(pk=chosen.pk).update(homepage_position=position)


class Migration(migrations.Migration):
    dependencies = [("store", "0027_sep_wallet_topup")]

    operations = [
        migrations.AddField(
            model_name="publisher",
            name="homepage_position",
            field=models.PositiveSmallIntegerField(
                "ترتیب نمایش در صفحهٔ اصلی", null=True, blank=True,
                help_text="برای پنهان کردن این ردیف، مقدار را خالی بگذارید.",
            ),
        ),
        migrations.RunPython(select_initial_publishers, migrations.RunPython.noop),
    ]
