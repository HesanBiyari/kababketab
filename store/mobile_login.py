import re
import secrets
from datetime import timedelta
from math import ceil

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.views import LoginView
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from .middleware import client_ip, reserve_quota
from .models import MobileChallenge, RequestQuota, VerifiedMobile
from .sms import SMSDeliveryError, configured, customer_sms_name, iranian_mobile, send_pattern
from .utils import normalize_phone
from .templatetags.fa import fa_num


SESSION_KEY = "store_mobile_challenge"
MAX_FAILURES = 5
LOCK_DURATION = timedelta(minutes=20)
RESEND_DELAY = timedelta(seconds=60)
LOCKED = "۵ بار کد اشتباه وارد کردید. تا پایان زمان قفل امکان دریافت یا تأیید کد وجود ندارد."
COOLDOWN = "پس از پایان شمارش معکوس می‌توانید کد تازه بگیرید."
INVALID_CODE = "کد معتبر نیست یا منقضی شده است. در صورت نیاز کد تازه بگیرید."
PHONE_DIRECTION_MARKS = str.maketrans("", "", "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


class LegacyAccountAuthenticationForm(AuthenticationForm):
    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if user.is_staff or user.is_superuser or VerifiedMobile.objects.filter(user=user).exists():
            raise ValidationError("برای ورود به این حساب از روش اصلی ورود استفاده کنید.")


class LegacyAccountLogin(LoginView):
    authentication_form = LegacyAccountAuthenticationForm

    def get_success_url(self):
        return self.get_default_redirect_url()


def _digest(nonce, code):
    return salted_hmac("store.mobile-login", nonce + code, algorithm="sha256").hexdigest()


def _clear_expired_lock(challenge, now):
    if challenge.locked_until and challenge.locked_until <= now:
        challenge.failed_attempts = 0
        challenge.locked_until = None
        challenge.save(update_fields=["failed_attempts", "locked_until"])


def _seconds_remaining(until, now):
    return max(0, ceil((until - now).total_seconds())) if until else 0


@sensitive_variables("phone", "code", "nonce")
def _issue(request, phone, owner, binding):
    now = timezone.now()
    nonce = secrets.token_hex(24)
    code = f"{secrets.randbelow(10_000):04d}"
    with transaction.atomic():
        challenge, _ = MobileChallenge.objects.select_for_update().get_or_create(
            phone=phone,
            defaults={"nonce": "", "digest": "", "expires_at": now, "resend_after": now, "attempts_left": 0},
        )
        now = timezone.now()
        _clear_expired_lock(challenge, now)
        if challenge.locked_until:
            return LOCKED
        if challenge.resend_after > now:
            return COOLDOWN
        cutoff = (now - timedelta(hours=24)).timestamp()
        recent = [sent for sent in challenge.send_attempts if sent > cutoff]
        if len(recent) >= 10:
            return "سقف ۱۰ درخواست پیامک در ۲۴ ساعت برای این شماره پر شده است."
        allowed, _ = reserve_quota("otp-send-ip", client_ip(request), 6, 600)
        if not allowed:
            return "درخواست‌های پیامک از این اتصال زیاد بوده است. چند دقیقه دیگر دوباره تلاش کنید."
        allowed, _ = reserve_quota("otp", "global", settings.OTP_GLOBAL_HOURLY_LIMIT, 3600)
        if not allowed:
            return "ارسال پیامک فعلاً ممکن نیست. کمی بعد دوباره تلاش کنید."
        challenge.nonce = nonce
        challenge.digest = _digest(nonce, code)
        challenge.expires_at = now + timedelta(minutes=5)
        challenge.resend_after = now + RESEND_DELAY
        challenge.attempts_left = MAX_FAILURES - challenge.failed_attempts
        challenge.send_attempts = [*recent, now.timestamp()]
        challenge.save(update_fields=["nonce", "digest", "expires_at", "resend_after", "attempts_left", "send_attempts"])

    pattern = settings.IPPANEL_LOGIN_PATTERN
    params = {"code": code}
    if configured(settings.IPPANEL_NAMED_LOGIN_PATTERN):
        mobile = VerifiedMobile.objects.select_related("user").filter(
            phone=phone, user__is_active=True, user__is_staff=False, user__is_superuser=False,
        ).first()
        if mobile and (not binding or mobile.user_id == owner):
            name = customer_sms_name(mobile.user)
            if name:
                pattern = settings.IPPANEL_NAMED_LOGIN_PATTERN
                params["name"] = name
    try:
        send_pattern(pattern, phone, params)
    except SMSDeliveryError:
        MobileChallenge.objects.filter(phone=phone, digest=challenge.digest).update(attempts_left=0)
        return "ارسال پیامک فعلاً ممکن نیست. کمی بعد دوباره تلاش کنید."
    request.session[SESSION_KEY] = {"phone": phone, "nonce": nonce, "owner": owner, "binding": binding}


@sensitive_variables("state", "code")
def _consume_code(request, binding, quota):
    state = request.session.get(SESSION_KEY)
    if not state or state["binding"] != binding:
        return None, INVALID_CODE
    code = normalize_phone(request.POST.get("code", ""))
    challenge = MobileChallenge.objects.select_for_update().filter(phone=state["phone"]).first()
    if challenge is None:
        return None, INVALID_CODE
    now = timezone.now()
    _clear_expired_lock(challenge, now)
    if challenge.locked_until:
        if challenge.nonce == state["nonce"] and code and not constant_time_compare(
                challenge.digest, _digest(state["nonce"], code)):
            _record_failure(quota, now)
        return None, LOCKED
    if (challenge.nonce != state["nonce"] or not challenge.attempts_left
            or challenge.expires_at <= now or not re.fullmatch(r"[0-9]{4}", code)):
        return None, INVALID_CODE
    allowed, _ = reserve_quota("otp-verify-ip", client_ip(request), 40, 3600)
    if not allowed:
        return None, "تعداد تلاش‌ها از این اتصال زیاد بوده است. بعداً دوباره تلاش کنید."
    if not constant_time_compare(challenge.digest, _digest(state["nonce"], code)):
        _record_failure(quota, now)
        challenge.failed_attempts += 1
        challenge.attempts_left = MAX_FAILURES - challenge.failed_attempts
        if not challenge.attempts_left:
            challenge.locked_until = now + LOCK_DURATION
        challenge.save(update_fields=["failed_attempts", "attempts_left", "locked_until"])
        if challenge.locked_until:
            return None, LOCKED
        return None, f"کد اشتباه است. {fa_num(challenge.attempts_left)} تلاش دیگر باقی مانده است."

    challenge.attempts_left = 0
    challenge.failed_attempts = 0
    challenge.locked_until = None
    challenge.save(update_fields=["attempts_left", "failed_attempts", "locked_until"])
    request.session.pop(SESSION_KEY, None)
    return state, None


IP_FAILURE_LIMIT = 6
IP_LOCK = timedelta(hours=1)


def _record_failure(quota, now):
    quota.count += 1
    quota.expires_at = now + IP_LOCK
    quota.save(update_fields=["count", "expires_at"])


def _ip_key(request):
    return salted_hmac("store.login-failures", client_ip(request), algorithm="sha256").hexdigest()


def _blocked_seconds(request):
    row = RequestQuota.objects.filter(key=_ip_key(request), count__gte=IP_FAILURE_LIMIT).first()
    return _seconds_remaining(row.expires_at, timezone.now()) if row else 0


@transaction.atomic
def _verify(request, binding):
    quota, _ = RequestQuota.objects.select_for_update().get_or_create(
        key=_ip_key(request), defaults={"expires_at": timezone.now()},
    )
    now = timezone.now()
    if quota.expires_at <= now:
        quota.count = 0
    if quota.count >= IP_FAILURE_LIMIT:
        return None, INVALID_CODE
    state, error = _consume_code(request, binding, quota)
    if error:
        return None, error
    if binding:
        if request.user.pk != state["owner"]:
            return None, INVALID_CODE
        try:
            with transaction.atomic():
                mobile, _ = VerifiedMobile.objects.get_or_create(user=request.user, defaults={"phone": state["phone"]})
        except IntegrityError:
            return None, INVALID_CODE
        return (request.user, None) if mobile.phone == state["phone"] else (None, INVALID_CODE)
    verified = VerifiedMobile.objects.select_related("user").filter(phone=state["phone"]).first()
    if state.get("owner") is not None and (not verified or verified.user_id != state["owner"]):
        return None, INVALID_CODE
    if verified:
        user = verified.user
        if user.is_active and not user.is_staff and not user.is_superuser:
            return user, None
        return None, INVALID_CODE

    user = get_user_model().objects.create_user(username=f"customer-{secrets.token_hex(16)}")
    VerifiedMobile.objects.create(user=user, phone=state["phone"])
    return user, None


@sensitive_post_parameters("phone", "code")
@sensitive_variables("state", "pending_phone", "submitted_phone", "phone")
@never_cache
@require_http_methods(["GET", "POST"])
def mobile_login(request):
    binding = request.user.is_authenticated
    if binding and (request.user.is_staff or request.user.is_superuser or
                    VerifiedMobile.objects.filter(user=request.user).exists()):
        return redirect("account")

    available = configured(settings.IPPANEL_LOGIN_PATTERN)
    next_url = request.POST.get("next") or request.GET.get("next", "")
    state = request.session.get(SESSION_KEY) or {}
    pending_phone = state.get("phone") if state.get("binding") is binding else None
    action = request.POST.get("action")
    error = None
    phone = pending_phone
    blocked = _blocked_seconds(request) if available else 0
    if available and not blocked and request.method == "POST":
        if action == "verify":
            user, error = _verify(request, binding)
            if error:
                blocked = _blocked_seconds(request)
            if user:
                if not binding:
                    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
                name = customer_sms_name(user)
                confirmation = f"{name}، خوش آمدید." if name and not binding else "شماره موبایل تأیید شد."
                messages.success(request, confirmation, extra_tags="phone-auth-confirmed")
                if url_has_allowed_host_and_scheme(next_url, {request.get_host()}, require_https=request.is_secure()):
                    return redirect(next_url)
                return redirect("account" if binding else "home")
        elif action == "restart":
            request.session.pop(SESSION_KEY, None)
            phone = pending_phone = None
        else:
            submitted_phone = request.POST.get("phone", "").translate(PHONE_DIRECTION_MARKS)
            phone = pending_phone if action == "resend" else iranian_mobile(submitted_phone)
            if not phone:
                error = "شماره موبایل ایران را وارد کنید."
            elif binding and VerifiedMobile.objects.filter(phone=phone).exclude(user=request.user).exists():
                error = "این شماره برای حساب دیگری تأیید شده است."
            else:
                error = _issue(request, phone, request.user.pk if binding else None, binding)
                if not error:
                    pending_phone = phone
    lock_seconds = resend_seconds = 0
    if available and phone:
        challenge = MobileChallenge.objects.filter(phone=phone).only("locked_until", "resend_after").first()
        if challenge:
            now = timezone.now()
            lock_seconds = _seconds_remaining(challenge.locked_until, now)
            resend_seconds = _seconds_remaining(challenge.resend_after, now)
    if blocked:
        lock_seconds = blocked
        error = "بیش از پنج تلاش ناموفق از این اتصال ثبت شد. ورود پیامکی به مدت یک ساعت مسدود است."
    timer_seconds = lock_seconds or resend_seconds
    minutes, seconds = divmod(timer_seconds, 60)
    response = render(request, "registration/mobile_login.html", {
        "available": available, "binding": binding, "pending_phone": pending_phone,
        "display_phone": pending_phone.replace("+98", "0", 1) if pending_phone else "",
        "input_phone": phone.replace("+98", "0", 1) if phone else "",
        "error": error, "next": next_url, "action": action,
        "lock_seconds": lock_seconds, "resend_seconds": resend_seconds,
        "timer_seconds": timer_seconds,
        "timer_text": f"{minutes:02d}:{seconds:02d}".translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")),
    }, status=429 if blocked else 200)
    if blocked:
        response["Retry-After"] = str(blocked)
    return response
