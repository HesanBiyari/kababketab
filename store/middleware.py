from datetime import datetime, timezone
from hashlib import sha256
from ipaddress import ip_address
from time import time

from django.conf import settings
from django.db.models import F
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import redirect
from django.template.loader import get_template
from django.utils.cache import add_never_cache_headers, patch_vary_headers
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.http import escape_leading_slashes

from .models import RequestQuota, StoreSetting


def maintenance_key_signature(key):
    return salted_hmac("store.maintenance.bypass", key).hexdigest()


class PermissionsPolicyMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        return response


class MaintenanceMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path_info
        if path.startswith((settings.STATIC_URL, settings.MEDIA_URL)):
            return self.get_response(request)
        config = StoreSetting.objects.filter(pk=1).first()
        request.maintenance_settings = config
        catalog_enabled = bool(config and config.catalog_mode)
        staff_storefront = catalog_enabled and request.user.is_active and request.user.is_staff
        request.catalog_mode = catalog_enabled and not staff_storefront

        def storefront_response():
            response = self.get_response(request)
            if catalog_enabled:
                patch_vary_headers(response, ["Cookie"])
            if staff_storefront or (request.user.is_authenticated and response.get("Content-Type", "").startswith("text/html")):
                # Storefront headers contain the current customer's balance.
                add_never_cache_headers(response)
            return response

        if config is not None and config.work_grouping_enabled is not None:
            request.work_grouping_enabled = bool(config.work_grouping_enabled)
        else:
            request.work_grouping_enabled = bool(settings.BOOK_WORK_GROUPING_ENABLED)
        if path.startswith(f"/{settings.ADMIN_URL_PREFIX}") or path == f"/{settings.ADMIN_URL_PREFIX.rstrip('/')}":
            response = self.get_response(request)
            response["X-Robots-Tag"] = "noindex, nofollow"
            return response

        if not config or not config.maintenance_enabled:
            return storefront_response()

        if path.startswith(("/payment/sep/callback/", "/payment/mellat/callback/")):
            return self.get_response(request)
        user = request.user
        if user.is_authenticated and user.is_active:
            if user.is_staff or user.groups.filter(pk__in=config.maintenance_roles.values("pk")).exists():
                return storefront_response()

        key = config.maintenance_bypass_key
        if key:
            signature = maintenance_key_signature(key)
            saved = request.session.get("maintenance_bypass", "")
            if saved and constant_time_compare(saved, signature):
                return storefront_response()
            query = request.META.get("QUERY_STRING", "")
            if request.method == "GET" and query and constant_time_compare(query, key):
                request.session["maintenance_bypass"] = signature
                return HttpResponseRedirect(escape_leading_slashes(path))

        page = config.maintenance_page
        if page and not page.is_published:
            page = None
        body = get_template("store/maintenance.html").render({
            "message": config.maintenance_message,
            "logo": config.maintenance_logo,
            "custom_page": page,
        })
        response = HttpResponse(body, status=503, content_type="text/html; charset=utf-8")
        response["Retry-After"] = "3600"
        response["Cache-Control"] = "no-store"
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not getattr(request, "catalog_mode", False):
            return None

        name = request.resolver_match.url_name
        if name in {"cart", "cart_add", "cart_update", "checkout", "sep_start", "mellat_start"} or (
            name == "wallet" and request.method == "POST"
        ):
            response = redirect("book_list")
            response["Cache-Control"] = "no-store"
            return response
        return None


def reserve_quota(scope, identity, limit, window):
    now = int(time())
    reset = (now // window + 1) * window
    key = sha256(f"{scope}:{identity}:{reset}".encode()).hexdigest()
    RequestQuota.objects.get_or_create(
        key=key, defaults={"expires_at": datetime.fromtimestamp(reset, tz=timezone.utc)},
    )
    accepted = RequestQuota.objects.filter(pk=key, count__lt=limit).update(count=F("count") + 1)
    return bool(accepted), reset - now


def client_ip(request):
    remote = request.META.get("REMOTE_ADDR") or "unix"
    if remote in settings.TRUSTED_PROXY_IPS:
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded:
            remote = forwarded.rsplit(",", 1)[-1].strip()
    try:
        return str(ip_address(remote))
    except ValueError:
        return "unknown"


class RateLimitMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        name = request.resolver_match.view_name
        scope = {
            "support_messages": "tickets", "shop": "book_list", "register": "login",
            "mobile_login": "login", "verify_existing_account": "login",
            "book_permalink": "book_detail", "book_permalink_pending": "book_detail",
            "work_detail": "book_detail",
        }.get(name, name)
        rule = settings.RATELIMIT_RULES.get(scope, {}).get("GET" if request.method == "HEAD" else request.method)
        if not rule:
            return None
        limit, window = rule
        identities = [f"ip:{client_ip(request)}"]
        if request.user.is_authenticated:
            identities.append(f"user:{request.user.pk}")
        elif name in {"admin:login", "verify_existing_account"}:
            username = request.POST.get("username", "").strip().casefold()[:150]
            if username:
                identities.append(f"username:{username}")
        for identity in identities:
            accepted, retry_after = reserve_quota(scope, identity, limit, window)
            if not accepted:
                return HttpResponse(
                    "درخواست‌های شما بیش از حد مجاز است. لطفاً کمی صبر کنید.",
                    status=429, headers={"Retry-After": str(retry_after)},
                    content_type="text/plain; charset=utf-8",
                )
        return None
