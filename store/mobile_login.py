import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .middleware import reserve_quota
from .models import MobileChallenge, VerifiedMobile
from .forms import RegisterForm
from .sms import SMSDeliveryError, configured, iranian_mobile, send_pattern
from .utils import normalize_phone


SESSION_KEY = "store_mobile_challenge"
INVALID_CODE = "کد معتبر نیست یا منقضی شده است. در صورت نیاز کد تازه بگیرید."


def _digest(nonce, code):
    return salted_hmac("store.mobile-login", nonce + code, algorithm="sha256").hexdigest()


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

    try:
        send_pattern(settings.IPPANEL_LOGIN_PATTERN, phone, {"code": code})
    except SMSDeliveryError:
        MobileChallenge.objects.filter(phone=phone, digest=challenge.digest).update(attempts_left=0)
        return "ارسال پیامک فعلاً ممکن نیست. کمی بعد دوباره تلاش کنید."
    request.session[SESSION_KEY] = {"phone": phone, "nonce": nonce, "owner": owner, "binding": binding}


def _consume_code(request, binding):
    state = request.session.get(SESSION_KEY)
    code = normalize_phone(request.POST.get("code", ""))
    if not state or state["binding"] != binding or not re.fullmatch(r"[0-9]{6}", code):
        return None
    with transaction.atomic():
        challenge = MobileChallenge.objects.select_for_update().filter(phone=state["phone"]).first()
        if not challenge or challenge.nonce != state["nonce"] or not challenge.attempts_left or challenge.expires_at <= timezone.now():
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
                VerifiedMobile.objects.update_or_create(user=request.user, defaults={"phone": state["phone"]})
        except IntegrityError:
            return None
        return request.user
    return get_user_model().objects.filter(
        pk=state["owner"], verifiedmobile__phone=state["phone"], is_active=True,
        is_staff=False, is_superuser=False,
    ).first()


@never_cache
@require_http_methods(["GET", "POST"])
def register(request):
    if request.user.is_authenticated:
        return redirect("account")
    available = configured(settings.IPPANEL_LOGIN_PATTERN)
    next_url = request.POST.get("next") or request.GET.get("next", "")
    pending = request.session.get("mobile_registration")
    action = request.POST.get("action")
    form = RegisterForm(request.POST if request.method == "POST" and not action else None)
    error = None
    if available and request.method == "POST":
        if action == "verify" and pending:
            with transaction.atomic():
                state = _consume_code(request, "register")
                if state:
                    request.session.pop("mobile_registration", None)
                    pending = None
                    try:
                        with transaction.atomic():
                            user = get_user_model().objects.create(**state["owner"])
                            VerifiedMobile.objects.create(user=user, phone=state["phone"])
                    except IntegrityError:
                        error = "نام کاربری یا شماره موبایل قبلاً ثبت شده است."
                    else:
                        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
                        messages.success(request, "حساب شما ساخته شد.")
                        if url_has_allowed_host_and_scheme(next_url, {request.get_host()}, require_https=request.is_secure()):
                            return redirect(next_url)
                        return redirect("home")
                else:
                    error = INVALID_CODE
        elif action == "resend" and pending:
            error = _issue(request, pending["phone"], pending["owner"], binding="register")
        elif action == "restart":
            request.session.pop("mobile_registration", None)
            pending = None
        elif not action and form.is_valid():
            phone = form.cleaned_data["phone"]
            if VerifiedMobile.objects.filter(phone=phone).exists():
                form.add_error("phone", "این شماره قبلاً تأیید شده است. از بخش ورود استفاده کنید.")
            else:
                user = form.save(commit=False)
                owner = {"username": user.username, "password": user.password}
                error = _issue(request, phone, owner, binding="register")
                if not error:
                    pending = {"phone": phone, "owner": owner}
                    request.session["mobile_registration"] = pending
    return render(request, "registration/register.html", {
        "available": available, "form": form, "next": next_url, "pending_phone": pending and pending["phone"],
        "error": error,
    })


@never_cache
@require_http_methods(["GET", "POST"])
def mobile_login(request):
    binding = request.user.is_authenticated
    available = configured(settings.IPPANEL_LOGIN_PATTERN) and not (
        binding and (request.user.is_staff or request.user.is_superuser)
    )
    next_url = request.POST.get("next") or request.GET.get("next", "")
    submitted = False
    error = None
    if available and request.method == "POST":
        if request.POST.get("action") == "verify":
            submitted = True
            user = _verify(request, binding)
            if user:
                if not binding:
                    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
                if url_has_allowed_host_and_scheme(next_url, {request.get_host()}, require_https=request.is_secure()):
                    return redirect(next_url)
                return redirect("account" if binding else "home")
            error = INVALID_CODE
        else:
            phone = iranian_mobile(request.POST.get("phone"))
            if not phone:
                error = "شماره موبایل ایران را وارد کنید."
            elif binding and not request.user.check_password(request.POST.get("password", "")):
                error = "رمز فعلی حساب درست نیست."
            else:
                submitted = True
                if binding:
                    if VerifiedMobile.objects.filter(phone=phone).exclude(user=request.user).exists():
                        error = "این شماره قبلاً برای حساب دیگری تأیید شده است."
                    else:
                        error = _issue(request, phone, request.user.pk, binding=True)
                    submitted = not error
                else:
                    owner = VerifiedMobile.objects.filter(
                        phone=phone, user__is_active=True, user__is_staff=False, user__is_superuser=False,
                    ).values_list("user_id", flat=True).first()
                    if owner:
                        _issue(request, phone, owner, binding=False)
    return render(request, "registration/mobile_login.html", {
        "available": available, "binding": binding, "submitted": submitted, "error": error, "next": next_url,
    })
