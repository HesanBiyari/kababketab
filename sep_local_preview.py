"""Loopback-only SEP preview. Uses a disposable copy of the development database."""
import os
import shutil
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

os.environ.update(DJANGO_SETTINGS_MODULE="config.settings.development", DJANGO_DATABASE="sqlite",
                  SEP_TERMINAL_ID="123", SEP_PUBLIC_ORIGIN="https://preview.invalid",
                  DJANGO_ALLOWED_HOSTS="127.0.0.1")

import django
from django.conf import settings

directory = tempfile.TemporaryDirectory(prefix="kabab-sep-preview-")
database = Path(directory.name) / "preview.sqlite3"
shutil.copy2(Path(__file__).with_name("db.sqlite3"), database)
settings.DATABASES["default"]["NAME"] = database
django.setup()

from django.core.management import call_command
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect
from django.urls import get_resolver, path
from django.utils.html import format_html
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from store import sep
from store.models import Book, SepPayment, ShippingRate

call_command("migrate", interactive=False, verbosity=0)
ShippingRate.objects.get_or_create(code="pickup", defaults={"price": 0})
Book.objects.get_or_create(slug="sep-preview-book", defaults={
    "title": "کتاب نمونه برای تست درگاه", "price": 120000, "stock": 100,
})


def demo_checkout(request):
    book = Book.objects.filter(stock__gt=0, price__gt=0).first()
    if book:
        request.session["cart"] = {str(book.pk): 1}
    return redirect("checkout")


def fake_api(url, data):
    if data.get("Action") == "Token":
        return {"status": 1, "token": "preview-" + data["ResNum"]}
    payment = SepPayment.objects.get(reference=data["RefNum"])
    return {"Success": True, "ResultCode": 0, "TransactionDetail": {
        "RefNum": payment.reference, "TerminalNumber": payment.terminal,
        "OrginalAmount": payment.amount, "AffectiveAmount": payment.amount, "RRN": f"900{payment.pk}",
    }}


@csrf_exempt
@require_POST
def demo_bank(request):
    payment = SepPayment.objects.filter(token=request.POST.get("Token", ""), state="issued").first()
    if not payment:
        return HttpResponseBadRequest("توکن آزمایشی معتبر نیست.")
    return HttpResponse(format_html(
        '<!doctype html><meta charset="utf-8"><title>درگاه آزمایشی سپ</title>'
        '<main dir="rtl" style="max-width:560px;margin:12vh auto;font:18px Tahoma;line-height:2">'
        '<h1>درگاه آزمایشی سپ</h1><p>مبلغ سفارش: {} ریال</p><p>هیچ وجهی جابه‌جا نمی‌شود.</p>'
        '<form method="post" action="/payment/sep/callback/{}/">'
        '<input type="hidden" name="ResNum" value="{}"><input type="hidden" name="Token" value="{}">'
        '<input type="hidden" name="Status" value="2"><input type="hidden" name="RefNum" value="preview-{}">'
        '<input type="hidden" name="TerminalId" value="{}"><input type="hidden" name="Amount" value="{}">'
        '<button name="State" value="OK">شبیه‌سازی پرداخت موفق</button> '
        '<button name="State" value="CanceledByUser">انصراف</button></form></main>',
        f"{payment.amount:,}", payment.reservation, payment.reservation, payment.token,
        payment.reservation, payment.terminal, payment.amount,
    ))


sep.post_json = fake_api
sep.GATEWAY = "/demo/sep/bank/"
get_resolver().url_patterns.extend([
    path("demo/sep/", demo_checkout), path("demo/sep/bank/", demo_bank),
])
call_command("runserver", "127.0.0.1:8017", use_reloader=False)
