from django.conf import settings
from django.contrib.admin.forms import AdminAuthenticationForm
from django.core.exceptions import ValidationError

import requests


ADMIN_CAPTCHA_SESSION_KEY = "admin_captcha_user"
ADMIN_PANEL_SESSION_KEY = "admin_panel_user"


class CaptchaAdminAuthenticationForm(AdminAuthenticationForm):
    def clean(self):
        if settings.ADMIN_RECAPTCHA_ENABLED:
            self.verify_captcha()
        user_data = super().clean()
        if settings.ADMIN_RECAPTCHA_ENABLED and self.get_user() is not None:
            self.request.admin_captcha_user = str(self.get_user().pk)
        return user_data

    def verify_captcha(self):
        if not (settings.ADMIN_RECAPTCHA_SITE_KEY and settings.ADMIN_RECAPTCHA_SECRET_KEY):
            raise ValidationError("تنظیمات کپچای مدیریت کامل نیست. با مسئول سایت تماس بگیرید.")

        token = self.data.get("g-recaptcha-response", "")
        if not token or len(token) > 4096:
            raise ValidationError("لطفاً کادر «من ربات نیستم» را تکمیل کنید.")

        try:
            response = requests.post(
                f"{settings.ADMIN_RECAPTCHA_ORIGIN}/recaptcha/api/siteverify",
                data={"secret": settings.ADMIN_RECAPTCHA_SECRET_KEY, "response": token},
                timeout=(3, 5),
                allow_redirects=False,
            )
            response.raise_for_status()
            result = response.json() if response.status_code == 200 else None
        except (requests.RequestException, ValueError):
            result = None

        if not isinstance(result, dict):
            raise ValidationError("سرویس کپچا موقتاً در دسترس نیست. دوباره تلاش کنید.")
        errors = result.get("error-codes")
        if isinstance(errors, list) and "timeout-or-duplicate" in errors:
            raise ValidationError("اعتبار کپچا تمام شده یا قبلاً استفاده شده است. دوباره آن را تکمیل کنید.")
        hostname = self.request.get_host().partition(":")[0].lower().rstrip(".")
        if result.get("success") is not True or result.get("hostname") != hostname:
            raise ValidationError("پاسخ کپچا معتبر نیست. دوباره آن را تکمیل کنید.")
