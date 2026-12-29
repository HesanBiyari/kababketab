from importlib import import_module

from django.db import migrations


legacy_fts = import_module("store.migrations.0063_catalog_full_text_indexes")
search_indexes = import_module("store.migrations.0061_catalog_search_indexes")

# Frozen alongside the expression indexes. Keep in sync with catalog_search.py.
SOURCE = "يىك۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩\u200c\u200d\u00a0\t\n\r\v\f"
TARGET = "ییک01234567890123456789" + " " * 8
MARKS = "ـٰ" + "".join(chr(i) for i in range(0x64B, 0x660))


def install_normalized_indexes(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("""
            CREATE OR REPLACE FUNCTION kabab_search_normalize(text) RETURNS text
            LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $normalize$
                SELECT btrim(regexp_replace(translate($1, %s, %s), ' {2,}', ' ', 'g'))
            $normalize$
        """, [SOURCE + MARKS, TARGET])
        cursor.execute("SHOW lock_timeout")
        previous_timeout = cursor.fetchone()[0]
        cursor.execute("SET lock_timeout = '4s'")
        try:
            for legacy, table, column in legacy_fts.FIELDS:
                predicate = " WHERE NOT is_signed" if table == "store_book" else ""
                expression = f"COALESCE(kabab_search_normalize({column}), '')"
                search_indexes.create_index(
                    cursor, legacy + "_norm", table, f"USING gin (to_tsvector('simple', {expression})){predicate}",
                )
        finally:
            cursor.execute("SELECT set_config('lock_timeout', %s, false)", [previous_timeout])


def drop_normalized_indexes(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        for legacy, _, _ in legacy_fts.FIELDS:
            cursor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {legacy}_norm")
        cursor.execute("DROP FUNCTION IF EXISTS kabab_search_normalize(text)")


def install_suggestion_revision(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout = '4s'")
        cursor.execute("""
            CREATE TABLE kabab_search_revision (
                id integer PRIMARY KEY CHECK (id = 1),
                version bigint NOT NULL
            )
        """)
        cursor.execute("INSERT INTO kabab_search_revision VALUES (1, 0)")
        cursor.execute("""
            CREATE FUNCTION kabab_search_bump_revision() RETURNS trigger
            LANGUAGE plpgsql AS $bump$
            BEGIN
                UPDATE kabab_search_revision SET version = version + 1 WHERE id = 1;
                RETURN NULL;
            END
            $bump$
        """)
        for table, columns in (
            ("store_author", "name"),
            ("store_publisher", "name"),
            ("store_book", "title, title_latin, translator, author_id, publisher_id, "
                           "code, isbn, is_signed, created_at, public_slug, slug"),
        ):
            cursor.execute(f"""
                CREATE TRIGGER kabab_search_invalidate
                AFTER INSERT OR DELETE OR TRUNCATE OR UPDATE OF {columns} ON {table}
                FOR EACH STATEMENT EXECUTE FUNCTION kabab_search_bump_revision()
            """)


def drop_suggestion_revision(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout = '4s'")
        for table in ("store_book", "store_publisher", "store_author"):
            cursor.execute(f"DROP TRIGGER IF EXISTS kabab_search_invalidate ON {table}")
        cursor.execute("DROP FUNCTION IF EXISTS kabab_search_bump_revision()")
        cursor.execute("DROP TABLE IF EXISTS kabab_search_revision")


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("store", "0065_review_approval")]
    operations = [
        migrations.RunPython(install_normalized_indexes, drop_normalized_indexes),
        migrations.RunPython(install_suggestion_revision, drop_suggestion_revision, atomic=True),
    ]
