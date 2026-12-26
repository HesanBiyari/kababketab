import re
import unicodedata

from django.db import migrations


SIGNED_CODES = (
    "82673", "137297", "141064", "142212", "144954", "145196", "146092", "153054",
    "155536", "167005", "173214", "178234", "184397", "191135", "212982", "213696",
    "218154", "220564",
)
SIGNED_TITLE = re.compile(
    r"(?<!\w)(?:امضا(?:ء|ی)?\s*شده|با\s*امضا(?:ء|ی)?\s+(?:نویسنده|مولف|مؤلف|مترجم))(?!\w)"
)


def hide_existing_signed_editions(apps, schema_editor):
    books = apps.get_model("store", "Book").objects.using(schema_editor.connection.alias)
    ids = []
    for pk, code, title in books.order_by().values_list("pk", "code", "title").iterator(chunk_size=2000):
        title = unicodedata.normalize("NFKC", title).translate(str.maketrans("يكى", "یکی"))
        title = "".join(char for char in title if unicodedata.category(char) != "Mn")
        title = re.sub(r"[\u200c\u200d\-–]+", " ", title)
        if code in SIGNED_CODES or SIGNED_TITLE.search(title):
            ids.append(pk)
    for start in range(0, len(ids), 500):
        books.filter(pk__in=ids[start:start + 500]).update(is_signed=True)


class Migration(migrations.Migration):
    dependencies = [("store", "0054_book_is_signed")]
    operations = [
        migrations.RunPython(hide_existing_signed_editions, migrations.RunPython.noop),
    ]
