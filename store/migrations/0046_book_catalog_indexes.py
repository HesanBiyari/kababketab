from django.db import migrations, models
from django.contrib.postgres.operations import AddIndexConcurrently


class OnlineIndex(AddIndexConcurrently):
    """Build indexes without blocking storefront writes on PostgreSQL."""
    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "postgresql":
            return super().database_forwards(app_label, schema_editor, from_state, to_state)
        return migrations.AddIndex.database_forwards(self, app_label, schema_editor, from_state, to_state)

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "postgresql":
            return super().database_backwards(app_label, schema_editor, from_state, to_state)
        return migrations.AddIndex.database_backwards(self, app_label, schema_editor, from_state, to_state)


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("store", "0045_catalog_live_import")]
    operations = [
        OnlineIndex(
            model_name="book",
            index=models.Index(models.Case(models.When(stock__gt=0, then=0), default=1), models.F("created_at").desc(), models.F("id").desc(), name="book_avail_recent_idx"),
        ),
        OnlineIndex(
            model_name="book",
            index=models.Index(models.F("publisher"), models.Case(models.When(stock__gt=0, then=0), default=1), models.F("created_at").desc(), models.F("id").desc(), name="book_pub_avail_recent_idx"),
        ),
        OnlineIndex(
            model_name="book",
            index=models.Index(fields=["-created_at", "-id"], condition=models.Q(stock__gt=0), name="book_instock_recent_idx"),
        ),
    ]
