from datetime import datetime, timezone
from hashlib import sha256
from ipaddress import ip_address
from time import time

from django.conf import settings
from django.db.models import F
from django.http import HttpResponse

from .models import RequestQuota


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
        scope = {"my_tickets": "tickets", "shop": "book_list", "register": "login", "mobile_login": "login", "verify_existing_account": "login"}.get(name, name)
        rule = settings.RATELIMIT_RULES.get(scope, {}).get(request.method)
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
