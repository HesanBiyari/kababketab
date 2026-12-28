from django.db import migrations


def replacing(field, mapping):
    for source, target in mapping:
        field = "REPLACE(" + field + ", " + sql_text(source) + ", " + sql_text(target) + ")"
    return "UPPER(" + field + ")"


def sql_text(text):
    return "'" + text.replace("'", "''") + "'"


PERSIAN = tuple(zip("يىك", "ییک"))
ISBN = tuple(zip("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
ISBN += tuple((separator, "") for separator in " -‐‑–—−\u200c\t\n\r")
TRIGRAMS = (
    ("book_search_title_gin", "store_book", replacing("title", PERSIAN)),
    ("book_search_latin_gin", "store_book", "UPPER(title_latin)"),
    ("book_search_translator_gin", "store_book", replacing("translator", PERSIAN)),
    ("publisher_search_name_gin", "store_publisher", replacing("name", PERSIAN)),
    ("author_search_name_gin", "store_author", replacing("name", PERSIAN)),
)
ISBN_INDEX = "book_search_isbn_idx"
CODE_INDEX = "book_search_code_idx"


def create_indexes(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        for name, table, expression in TRIGRAMS:
            predicate = " WHERE NOT is_signed" if table == "store_book" else ""
            create_index(cursor, name, table, f"USING gin ({expression} gin_trgm_ops){predicate}")
        create_index(cursor, ISBN_INDEX, "store_book", f"(({replacing('isbn', ISBN)})) WHERE NOT is_signed")
        create_index(cursor, CODE_INDEX, "store_book", "(UPPER(code)) WHERE NOT is_signed")


def create_index(cursor, name, table, definition):
    cursor.execute(
        "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)", [name],
    )
    if cursor.fetchone() == (False,):
        cursor.execute(f"DROP INDEX CONCURRENTLY {name}")
    cursor.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {table} {definition}")


def drop_indexes(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        for name in [ISBN_INDEX, CODE_INDEX, *(index[0] for index in TRIGRAMS)]:
            cursor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("store", "0060_seppayment_provider")]
    operations = [migrations.RunPython(create_indexes, drop_indexes)]
