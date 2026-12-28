import logging
import re
import secrets
from datetime import timedelta
from urllib.parse import urlencode
from urllib.request import Request, build_opener
from xml.etree import ElementTree as XML
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import sep
from .models import Order, SepPayment
from .sms import notify_order_status
from .wallet_services import settle_order_discounts

logger = logging.getLogger(__name__)
SERVICE = "https://bpm.shaparak.ir/pgwchannel/services/pgw"
GATEWAY = "https://bpm.shaparak.ir/pgwchannel/startpay.mellat"
SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
NAMESPACE = "http://interfaces.core.sw.bps.com/"
MAX_RESPONSE = 65536


def configured():
    return settings.MELLAT_ENABLED and credentials_configured()


def credentials_configured():
    return bool(
        re.fullmatch(r"[1-9][0-9]{0,17}", settings.MELLAT_TERMINAL_ID)
        and settings.MELLAT_USERNAME and settings.MELLAT_PASSWORD
        and re.fullmatch(r"https://[a-zA-Z0-9.-]+", settings.MELLAT_PUBLIC_ORIGIN)
    )


def call_bank(method, payment, fields):
    envelope = XML.Element(f"{{{SOAP}}}Envelope")
    body = XML.SubElement(envelope, f"{{{SOAP}}}Body")
    operation = XML.SubElement(body, f"{{{NAMESPACE}}}{method}")
    parameters = {
        "terminalId": payment.terminal,
        "userName": settings.MELLAT_USERNAME,
        "userPassword": settings.MELLAT_PASSWORD,
        **fields,
    }
    for key, value in parameters.items():
        XML.SubElement(operation, key).text = str(value)
    request = Request(SERVICE, XML.tostring(envelope, encoding="utf-8"), {
        "Content-Type": "text/xml; charset=utf-8", "SOAPAction": '""',
    })
    with build_opener(sep.NoRedirect()).open(request, timeout=7) as response:
        payload = response.read(MAX_RESPONSE + 1)
    if len(payload) > MAX_RESPONSE or b"<!DOCTYPE" in payload.upper() or b"\x00" in payload:
        raise ValueError("Invalid SOAP response")
    try:
        root = XML.fromstring(payload)
    except XML.ParseError as error:
        raise ValueError("Malformed SOAP response") from error
    result = root.find(f"./{{{SOAP}}}Body/{{{NAMESPACE}}}{method}Response/return")
    if result is None or not result.text:
        raise ValueError("Missing SOAP response value")
    return result.text.strip()


def bank_order_id(payment):
    # Unique across attempts in this application, with a separate range from legacy WooCommerce orders.
    return 4_000_000_000_000_000_000 + payment.pk


@never_cache
@require_POST
def start(request):
    if not request.user.is_authenticated:
        return redirect(reverse("register") + "?" + urlencode({"next": reverse("order_confirmation")}))
    return start_order_payment(request, request.session.get("last_order_id"))


def start_order_payment(request, order_id):
    if not configured():
        return redirect("order_confirmation")
    with transaction.atomic():
        order = Order.objects.select_for_update().filter(
            pk=order_id, user=request.user,
            sales_channel="web", status="pending", stock_released=False,
        ).first()
        if not order or not order.remaining_payment:
            return redirect("order_confirmation")
        active = order.sep_payments.filter(sep.active_payment()).order_by("-pk").first()
        if active:
            if (
                active.provider == "mellat" and active.state == "issued"
                and active.amount == order.remaining_payment * 10
                and active.created_at > timezone.now() - timedelta(minutes=19)
            ):
                return gateway_page(request, active)
            return sep.result_page(request, "waiting")
        if order.checkout_key and order.created_at <= timezone.now() - sep.RESERVATION_AGE:
            return sep.result_page(request, "failed")
        payment = SepPayment.objects.create(
            provider="mellat", order=order, reservation=secrets.token_hex(16),
            terminal=int(settings.MELLAT_TERMINAL_ID), amount=order.remaining_payment * 10,
        )
    local = timezone.localtime(timezone.now(), ZoneInfo("Asia/Tehran"))
    callback_url = settings.MELLAT_PUBLIC_ORIGIN + reverse("mellat_callback", args=[payment.reservation])
    try:
        reply = call_bank("bpPayRequest", payment, {
            "orderId": bank_order_id(payment), "amount": payment.amount,
            "localDate": local.strftime("%Y%m%d"), "localTime": local.strftime("%H%M%S"),
            "additionalData": "", "callBackUrl": callback_url, "payerId": 0,
        })
    except (OSError, ValueError) as error:
        logger.warning("Mellat token failed for payment %s (%s).", payment.pk, type(error).__name__)
        reply = ""
    if not re.fullmatch(r"0,[A-Za-z0-9]{1,128}", reply):
        payment.state = "failed"
        payment.save(update_fields=["state"])
        return sep.result_page(request, "failed")
    payment.state = "issued"
    payment.token = reply.split(",", 1)[1]
    payment.save(update_fields=["state", "token"])
    return gateway_page(request, payment)


def gateway_page(request, payment):
    response = render(request, "store/mellat_redirect.html", {
        "gateway": GATEWAY, "token": payment.token,
        "auto_submit": request.resolver_match.url_name == "checkout",
    })
    response["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


@csrf_exempt
@never_cache
@require_POST
def callback(request, key):
    if not re.fullmatch(r"[a-f0-9]{32}", key):
        return sep.result_page(request, "failed")
    ref = request.POST.get("SaleReferenceId", "")
    try:
        with transaction.atomic():
            payment = SepPayment.objects.select_for_update().filter(
                reservation=key, provider="mellat",
            ).first()
            if (
                not payment or not payment.token or request.POST.get("RefId") != payment.token
                or request.POST.get("SaleOrderId") != str(bank_order_id(payment))
                or request.POST.get("ResCode") != "0"
                or not re.fullmatch(r"[1-9][0-9]{0,18}", ref)
                or int(ref) > 2**63 - 1
            ):
                return sep.result_page(request, "failed")
            if payment.state == "issued":
                order = Order.objects.select_for_update().get(pk=payment.order_id)
                eligible = (
                    order.status == "pending" and not order.stock_released
                    and order.remaining_payment * 10 == payment.amount
                    and not order.sep_payments.filter(pk__gt=payment.pk).filter(sep.active_payment()).exists()
                )
                payment.reference = "m:" + ref
                payment.state = "verifying" if eligible else "review"
                payment.save(update_fields=["reference", "state"])
            elif payment.reference != "m:" + ref:
                return sep.result_page(request, "failed")
    except IntegrityError:
        return sep.result_page(request, "failed")
    payment = verify(payment.pk)
    return sep.result_page(request, payment.state, payment.rrn, order=payment.order)


def verify(payment_id):
    started = timezone.now()
    rows = SepPayment.objects.filter(pk=payment_id, provider="mellat")
    if not credentials_configured():
        return rows.get()
    claimed = rows.filter(state="verifying").filter(
        Q(verification_started_at__isnull=True)
        | Q(verification_started_at__lt=started - sep.VERIFY_LEASE)
    ).update(verification_started_at=started)
    payment = rows.get()
    if not claimed:
        return payment
    order_id = bank_order_id(payment)
    fields = {"orderId": order_id, "saleOrderId": order_id, "saleReferenceId": payment.reference[2:]}
    try:
        verified = call_bank("bpVerifyRequest", payment, fields)
        # 43 indicates an earlier successful verification.
        settled = call_bank("bpSettleRequest", payment, fields) if verified in {"0", "43"} else None
    except (OSError, ValueError) as error:
        logger.warning("Mellat verification failed for payment %s (%s).", payment.pk, type(error).__name__)
        rows.filter(verification_started_at=started).update(verification_started_at=None)
        return payment
    # 45 indicates an earlier successful settlement of the same sale.
    return finish(payment.pk, started, settled in {"0", "45"})


@transaction.atomic
def finish(payment_id, started, settled):
    payment = SepPayment.objects.select_for_update().get(pk=payment_id, provider="mellat")
    if payment.state != "verifying" or payment.verification_started_at != started:
        return payment
    order = Order.objects.select_for_update().get(pk=payment.order_id)
    if settled and order.status == "pending" and not order.stock_released and order.remaining_payment * 10 == payment.amount:
        payment.state = "paid"
        payment.rrn = payment.reference[2:]
        order.status = "paid"
        order.save(update_fields=["status"])
        settle_order_discounts(order, "paid")
        notify_order_status(order)
    else:
        payment.state = "review"
        logger.warning("Mellat payment %s needs reconciliation.", payment.pk)
    payment.save(update_fields=["state", "rrn"])
    return payment
