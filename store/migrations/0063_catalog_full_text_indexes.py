from importlib import import_module

from django.db import migrations


indexes = import_module("store.migrations.0061_catalog_search_indexes")
FIELDS = (
    ("book_fts_title_gin", "store_book", "title"),
    ("book_fts_latin_gin", "store_book", "title_latin"),
    ("book_fts_translator_gin", "store_book", "translator"),
    ("publisher_fts_name_gin", "store_publisher", "name"),
    ("author_fts_name_gin", "store_author", "name"),
)


def create_fts_indexes(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        for index_name, table, column in FIELDS:
            expression = f"COALESCE(REPLACE(REPLACE(REPLACE({column}, 'ي', 'ی'), 'ى', 'ی'), 'ك', 'ک'), '')"
            predicate = " WHERE NOT is_signed" if table == "store_book" else ""
            indexes.create_index(cursor, index_name, table, f"USING gin (to_tsvector('simple', {expression})){predicate}")


def drop_fts_indexes(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        for index_name, _, _ in FIELDS:
            cursor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {index_name}")


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("store", "0062_mobile_challenge_lock")]
    operations = [migrations.RunPython(create_fts_indexes, drop_fts_indexes)]
