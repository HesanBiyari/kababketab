from datetime import timedelta

from django.apps import AppConfig
from django.conf import settings
from django.contrib.auth.signals import user_logged_in
from django.db.backends.signals import connection_created
from django.utils import timezone


def set_login_session_expiry(sender, request, **kwargs):
    request.session.set_expiry(timezone.now() + timedelta(seconds=settings.SESSION_COOKIE_AGE))


def register_search_normalization(sender, connection, **kwargs):
    if connection.vendor == "sqlite":
        from .catalog_search import normalize_search_text

        connection.connection.create_function(
            "kabab_search_normalize", 1,
            lambda value: normalize_search_text(value) if value is not None else None,
            deterministic=True,
        )


class StoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "store"

    def ready(self):
        user_logged_in.connect(set_login_session_expiry, dispatch_uid="store.set_login_session_expiry")
        connection_created.connect(register_search_normalization, dispatch_uid="store.search_normalization")
