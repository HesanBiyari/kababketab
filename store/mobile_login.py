import re
import secrets
from datetime import timedelta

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
from .models import MobileChallenge, VerifiedMobile
from .sms import SMSDeliveryError, configured, customer_sms_name, iranian_mobile, send_pattern
from .utils import normalize_phone


SESSION_KEY = "store_mobile_challenge"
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


@sensitive_variables("phone", "code", "nonce")
def _issue(request, phone, owner, binding):
    now = timezone.now()
    nonce = secrets.token_hex(24)
    code = f"{secrets.randbelow(1_000_000):06d}"
    with transaction.atomic():
        challenge, _ = MobileChallenge.objects.select_for_update().get_or_create(
            phone=phone,
            defaults={"nonce": "", "digest": "", "expires_at": now, "resend_after": now, "attempts_left": 0},
        )
        if challenge.resend_after > now:
            return "برای دریافت کد تازه حداقل دو دقیقه صبر کنید."
        cutoff = (now - timedelta(hours=24)).timestamp()
        recent = [sent for sent in challenge.send_attempts if sent > cutoff]
        if len(recent) >= 10:
            return "سقف ۱۰ درخواست پیامک در ۲۴ ساعت برای این شماره پر شده است."
        state = request.session.get(SESSION_KEY, {})
        if challenge.attempts_left and challenge.expires_at > now and state.get("nonce") != challenge.nonce:
            return "برای دریافت کد تازه حداقل دو دقیقه صبر کنید."
        allowed, _ = reserve_quota("otp-send-ip", client_ip(request), 6, 600)
        if not allowed:
            return "درخواست‌های پیامک از این اتصال زیاد بوده است. چند دقیقه دیگر دوباره تلاش کنید."
        allowed, _ = reserve_quota("otp", "global", settings.OTP_GLOBAL_HOURLY_LIMIT, 3600)
        if not allowed:
            return "ارسال پیامک فعلاً ممکن نیست. کمی بعد دوباره تلاش کنید."
        challenge.nonce = nonce
        challenge.digest = _digest(nonce, code)
        challenge.expires_at = now + timedelta(minutes=5)
        challenge.resend_after = now + timedelta(minutes=2)
        challenge.attempts_left = 5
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
def _consume_code(request, binding):
    state = request.session.get(SESSION_KEY)
    code = normalize_phone(request.POST.get("code", ""))
    if not state or state["binding"] != binding or not re.fullmatch(r"[0-9]{6}", code):
        return None
    with transaction.atomic():
        challenge = MobileChallenge.objects.select_for_update().filter(phone=state["phone"]).first()
        if not challenge or challenge.nonce != state["nonce"] or not challenge.attempts_left or challenge.expires_at <= timezone.now():
            return None
        allowed, _ = reserve_quota("otp-verify-phone", challenge.phone, 12, 3600)
        if not allowed:
            return None
        if not constant_time_compare(challenge.digest, _digest(state["nonce"], code)):
            challenge.attempts_left -= 1
            challenge.save(update_fields=["attempts_left"])
            return None
        challenge.attempts_left = 0
        challenge.save(update_fields=["attempts_left"])
        request.session.pop(SESSION_KEY, None)
        return state


@transaction.atomic
def _verify(request, binding):
    state = _consume_code(request, binding)
    if not state:
        return None
    if binding:
        if request.user.pk != state["owner"]:
            return None
        try:
            with transaction.atomic():
                mobile, _ = VerifiedMobile.objects.get_or_create(user=request.user, defaults={"phone": state["phone"]})
        except IntegrityError:
            return None
        return request.user if mobile.phone == state["phone"] else None
    verified = VerifiedMobile.objects.select_related("user").filter(phone=state["phone"]).first()
    if state.get("owner") is not None and (not verified or verified.user_id != state["owner"]):
        return None
    if verified:
        user = verified.user
        if user.is_active and not user.is_staff and not user.is_superuser:
            return user
        return None

    user = get_user_model().objects.create_user(username=f"customer-{secrets.token_hex(16)}")
    VerifiedMobile.objects.create(user=user, phone=state["phone"])
    return user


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
    if available and request.method == "POST":
        if action == "verify":
            user = _verify(request, binding)
            if user:
                if not binding:
                    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
                name = customer_sms_name(user)
                confirmation = f"{name}، خوش آمدید." if name and not binding else "شماره موبایل تأیید شد."
                messages.success(request, confirmation, extra_tags="phone-auth-confirmed")
                if url_has_allowed_host_and_scheme(next_url, {request.get_host()}, require_https=request.is_secure()):
                    return redirect(next_url)
                return redirect("account" if binding else "home")
            error = INVALID_CODE
        elif action == "restart":
            request.session.pop(SESSION_KEY, None)
            pending_phone = None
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
    return render(request, "registration/mobile_login.html", {
        "available": available, "binding": binding, "pending_phone": pending_phone,
        "display_phone": pending_phone.replace("+98", "0", 1) if pending_phone else "",
        "error": error, "next": next_url, "action": action,
    })
