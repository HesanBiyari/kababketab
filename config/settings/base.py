import json
import os
from pathlib import Path

from dotenv import load_dotenv
from django.utils.csp import CSP


BASE_DIR = Path(__file__).resolve().parents[2]
load_dotenv(BASE_DIR / ".env", override=False)


def env_bool(name, default=False):
    value = os.environ.get(name)
    return default if value is None else value.strip().lower() in {"1", "true", "yes", "on"}


SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    from django.core.exceptions import ImproperlyConfigured

    raise ImproperlyConfigured("DJANGO_SECRET_KEY را در محیط یا فایل محلی .env تنظیم کنید.")
SECRET_KEY_FALLBACKS = [value.strip() for value in os.environ.get("DJANGO_SECRET_KEY_FALLBACKS", "").split(",") if value.strip()]
DEBUG = False
ADMIN_URL_PREFIX = "ehsan/"
ADMIN_RECAPTCHA_ENABLED = env_bool("ADMIN_RECAPTCHA_ENABLED", False)
ADMIN_RECAPTCHA_SITE_KEY = os.environ.get("ADMIN_RECAPTCHA_SITE_KEY", "").strip()
ADMIN_RECAPTCHA_SECRET_KEY = os.environ.get("ADMIN_RECAPTCHA_SECRET_KEY", "").strip()
ADMIN_RECAPTCHA_ORIGIN = (
    "https://www.recaptcha.net"
    if env_bool("ADMIN_RECAPTCHA_USE_RECAPTCHA_NET", False)
    else "https://www.google.com"
)
# Individual product pages remain authoritative unless explicitly enabled.
BOOK_WORK_GROUPING_ENABLED = env_bool("BOOK_WORK_GROUPING_ENABLED", False)
MELLAT_ENABLED = env_bool("MELLAT_ENABLED", False)
MELLAT_TERMINAL_ID = os.environ.get("MELLAT_TERMINAL_ID", "").strip()
MELLAT_USERNAME = os.environ.get("MELLAT_USERNAME", "")
MELLAT_PASSWORD = os.environ.get("MELLAT_PASSWORD", "")
MELLAT_PUBLIC_ORIGIN = os.environ.get("MELLAT_PUBLIC_ORIGIN", "").strip().rstrip("/")
SEP_TERMINAL_ID = os.environ.get("SEP_TERMINAL_ID", "").strip()
IPPANEL_ENABLED = env_bool("IPPANEL_ENABLED", False)
IPPANEL_API_KEY = os.environ.get("IPPANEL_API_KEY", "").strip()
IPPANEL_SENDER = os.environ.get("IPPANEL_SENDER", "").strip()
IPPANEL_LOGIN_PATTERN = os.environ.get("IPPANEL_LOGIN_PATTERN", "").strip() or "0izukgrnei"
IPPANEL_NAMED_LOGIN_PATTERN = os.environ.get("IPPANEL_NAMED_LOGIN_PATTERN", "").strip()
IPPANEL_SUPPORT_REPLY_PATTERN = os.environ.get("IPPANEL_SUPPORT_REPLY_PATTERN", "").strip()
IPPANEL_ORDER_PATTERN = os.environ.get("IPPANEL_ORDER_PATTERN", "").strip() or "x5dsx5ai6ouogug"
IPPANEL_SHIPPED_PATTERN = os.environ.get("IPPANEL_SHIPPED_PATTERN", "").strip() or "gcn2psklvkfp5co"
SEP_PUBLIC_ORIGIN = os.environ.get("SEP_PUBLIC_ORIGIN", "").strip().rstrip("/")
ALLOWED_HOSTS = [host.strip() for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",") if host.strip()]
CSRF_TRUSTED_ORIGINS = [origin.strip() for origin in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if origin.strip()]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.sitemaps",
    "django.contrib.humanize",
    "store",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    "store.middleware.PermissionsPolicyMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "store.middleware.MaintenanceMiddleware",
    "store.middleware.RateLimitMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
SECURE_CSP = {
    "base-uri": [CSP.SELF],
    "object-src": [CSP.NONE],
    "frame-ancestors": [CSP.NONE],
}
SECURE_CSP_REPORT_ONLY = {
    **SECURE_CSP,
    "default-src": [CSP.SELF],
    "script-src": [CSP.SELF, ADMIN_RECAPTCHA_ORIGIN, "https://www.gstatic.com"],
    "style-src": [CSP.SELF, CSP.UNSAFE_INLINE],
    "img-src": [CSP.SELF, "https:", "data:"],
    "frame-src": [CSP.SELF, ADMIN_RECAPTCHA_ORIGIN],
    "connect-src": [CSP.SELF, ADMIN_RECAPTCHA_ORIGIN],
}

ROOT_URLCONF = "config.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
        "store.context_processors.cart_summary",
        "store.context_processors.site_context",
    ]},
}]
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DATABASES = {"default": {
    "ENGINE": "django.db.backends.postgresql",
    "NAME": os.environ.get("DB_NAME", "kababoketab"),
    "USER": os.environ.get("DB_USER", "kababoketab"),
    "PASSWORD": os.environ.get("DB_PASSWORD", ""),
    "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
    "PORT": os.environ.get("DB_PORT", "5432"),
    "CONN_MAX_AGE": int(os.environ.get("DB_CONN_MAX_AGE", "60")),
    "CONN_HEALTH_CHECKS": True,
}}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LANGUAGE_CODE = "fa-ir"
TIME_ZONE = "Asia/Tehran"
USE_I18N = True
USE_TZ = True
NUMBER_GROUPING = 3
THOUSAND_SEPARATOR = "٬"

CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "kabab-store"},
    "catalog_search": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "kabab-catalog-suggestions",
        "TIMEOUT": 30,
        "OPTIONS": {"MAX_ENTRIES": 128},
    },
}
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
X_FRAME_OPTIONS = "DENY"
SESSION_COOKIE_AGE = 24 * 60 * 60
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Lax"
# Rules are keyed by URL name and HTTP method. Limits are per IP and per signed-in account.
RATELIMIT_RULES = {
    "login": {"POST": (15, 300)},
    "admin:login": {"POST": (10, 300)},
    "mobile_login": {"POST": (20, 300)},
    "register": {"POST": (10, 3600)},
    "order_lookup": {"POST": (40, 300)},
    "postal_dispatch_image": {"GET": (90, 300)},
    "postal_tracking": {"GET": (40, 300)},
    "return_request": {"POST": (10, 3600)},
    "checkout": {"POST": (12, 600)},
    "cart_add": {"POST": (90, 300)},
    "cart_update": {"POST": (90, 300)},
    "cart_remove": {"POST": (90, 300)},
    "cart": {"GET": (120, 300)},
    "wallet": {"POST": (6, 3600)},
    "tickets": {"POST": (10, 3600)},
    "book_suggestions": {"GET": (180, 300)},
    "publisher_list": {"GET": (120, 300)},
    "book_detail": {"POST": (15, 3600)},
    "book_list": {"GET": (120, 300)},
    "shop": {"GET": (120, 300)},
    "mellat_start": {"POST": (12, 300)},
    "mellat_callback": {"POST": (120, 60)},
    "sep_start": {"POST": (12, 300)},
    "sep_callback": {"POST": (120, 60)},
}
TRUSTED_PROXY_IPS = frozenset(os.environ.get("DJANGO_TRUSTED_PROXY_IPS", "").split())
OTP_GLOBAL_HOURLY_LIMIT = int(os.environ.get("OTP_GLOBAL_HOURLY_LIMIT", "100"))

STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 6 * 1024 * 1024
FILE_UPLOAD_PERMISSIONS = 0o644
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "home"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"safe": {"format": "{levelname} {asctime} {name}: {message}", "style": "{"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "safe"}},
    "root": {"handlers": ["console"], "level": os.environ.get("DJANGO_LOG_LEVEL", "INFO")},
    "loggers": {"django.request": {"handlers": ["console"], "level": "ERROR", "propagate": False}},
}

SUPPLIER_FEED_HOSTS = frozenset(os.environ.get("SUPPLIER_FEED_HOSTS", "").split())
SUPPLIER_FEED_TOKENS = json.loads(os.environ.get("SUPPLIER_FEED_TOKENS", "{}"))
