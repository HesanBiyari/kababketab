from django.db import migrations

from store.book_urls import collision_slug, edition_slug


def backfill_public_slugs(apps, schema_editor):
    Book = apps.get_model("store", "Book")
    books = Book.objects.using(schema_editor.connection.alias)
    used = set(books.filter(public_slug__isnull=False).values_list("public_slug", flat=True).iterator())
    last_pk = 0
    while True:
        batch = list(books.filter(pk__gt=last_pk, public_slug__isnull=True)
                     .order_by("pk").only("code", "title_latin", "slug", "public_slug")[:500])
        if not batch:
            break
        for book in batch:
            base = edition_slug(book)
            book.public_slug = collision_slug(base, book.pk) if base in used else base
            used.add(book.public_slug)
        books.bulk_update(batch, ["public_slug"], batch_size=500)
        last_pk = batch[-1].pk


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("store", "0051_book_public_slug")]
    operations = [migrations.RunPython(backfill_public_slugs, migrations.RunPython.noop)]
