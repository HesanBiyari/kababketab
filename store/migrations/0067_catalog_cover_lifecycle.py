from django.db import migrations, models


def install_cover_guard(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute("""
        CREATE FUNCTION store_catalog_cover_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            cover_name text;
            cover_state text;
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                IF NEW.cover_url = OLD.cover_url THEN RETURN NEW; END IF;
            END IF;
            cover_name := substring(NEW.cover_url FROM '(book-covers/catalog/[0-9a-f]{32}[.]jpg)$');
            IF cover_name IS NOT NULL THEN
                SELECT state INTO cover_state FROM store_catalogcoverfile
                    WHERE name = cover_name FOR SHARE;
                IF cover_state IS DISTINCT FROM 'active' THEN
                    RAISE EXCEPTION 'Catalog cover is not available' USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER store_catalog_cover_guard
            BEFORE INSERT OR UPDATE OF cover_url ON store_book
            FOR EACH ROW EXECUTE FUNCTION store_catalog_cover_guard();
    """)


def remove_cover_guard(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("DROP TRIGGER store_catalog_cover_guard ON store_book")
        schema_editor.execute("DROP FUNCTION store_catalog_cover_guard()")


class Migration(migrations.Migration):
    dependencies = [("store", "0066_book_bot_sync_lock")]
    operations = [
        migrations.AddField(
            model_name="book", name="iranketab_owned_values",
            field=models.JSONField(default=dict, db_default={}, editable=False),
        ),
        migrations.CreateModel(
            name="CatalogCoverFile",
            fields=[
                ("name", models.CharField(max_length=100, primary_key=True, serialize=False)),
                ("state", models.CharField(choices=[("staged", "Staged"), ("active", "Active"),
                                                   ("retired", "Retired")], max_length=8)),
                ("due_at", models.DateTimeField(db_index=True, null=True)),
                ("attempts", models.PositiveSmallIntegerField(default=0)),
            ],
        ),
        migrations.RunPython(install_cover_guard, remove_cover_guard),
    ]
