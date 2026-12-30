from datetime import timedelta

from django.apps import AppConfig
from django.conf import settings
from django.contrib.auth.signals import user_logged_in
from django.utils import timezone


def set_login_session_expiry(sender, request, user, **kwargs):
    lifetime = settings.SESSION_COOKIE_AGE if user.is_staff or user.is_superuser else settings.CUSTOMER_SESSION_AGE
    request.session.set_expiry(timezone.now() + timedelta(seconds=lifetime))


class StoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "store"

    def ready(self):
        user_logged_in.connect(set_login_session_expiry, dispatch_uid="store.set_login_session_expiry")
