import json
import re
import secrets
from datetime import timedelta
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.parse import urlencode

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import Order, SepPayment
from .sms import notify_order_status
from .wallet_services import settle_order_discounts


GATEWAY = "https://sep.shaparak.ir/OnlinePG/OnlinePG"
VERIFY = "https://sep.shaparak.ir/verifyTxnRandomSessionkey/ipg/VerifyTransaction"
RESERVATION_AGE = timedelta(minutes=60)
PAYMENT_GRACE = timedelta(minutes=55)
VERIFY_LEASE = timedelta(minutes=2)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def configured():
    return bool(
        re.fullmatch(r"[1-9][0-9]{0,17}", settings.SEP_TERMINAL_ID)
        and re.fullmatch(r"https://[a-zA-Z0-9.-]+", settings.SEP_PUBLIC_ORIGIN)
    )


def post_json(url, payload):
    request = Request(url, json.dumps(payload).encode(), {"Content-Type": "application/json"})
    with build_opener(NoRedirect()).open(request, timeout=5) as response:
        result = json.loads(response.read(65536))
    if not isinstance(result, dict):
        raise ValueError("Invalid SEP response")
    return result


def session_key(payment):
    return salted_hmac("store.sep.transaction", payment.reservation, algorithm="sha256").hexdigest()[:32]


@never_cache
@require_POST
def start(request):
    if not request.user.is_authenticated:
        return redirect(reverse("register") + "?" + urlencode({"next": reverse("order_confirmation")}))
    if not configured():
        return redirect("order_confirmation")
    with transaction.atomic():
        order = Order.objects.select_for_update().filter(
            pk=request.session.get("last_order_id"), sales_channel="web", status="pending", stock_released=False,
        ).first()
        if not order or order.user_id not in (None, request.user.pk) or not order.remaining_payment:
            return redirect("order_confirmation")
        previous = order.sep_payments.order_by("-pk").first()
        if (
            previous and previous.state == "issued"
            and previous.amount == order.remaining_payment * 10
            and previous.created_at > timezone.now() - timedelta(minutes=19)
        ):
            return gateway_page(request, previous.token)
        if previous and (
            previous.state in {"verifying", "review", "paid"}
            or (
                previous.state in {"starting", "issued"}
                and previous.created_at > timezone.now() - timedelta(minutes=51)
            )
        ):
            return result_page(request, "waiting")
        if order.checkout_key and order.created_at <= timezone.now() - RESERVATION_AGE:
            return result_page(request, "failed")
        payment = SepPayment.objects.create(
            order=order, reservation=secrets.token_hex(16),
            terminal=int(settings.SEP_TERMINAL_ID), amount=order.remaining_payment * 10,
        )
    callback_url = settings.SEP_PUBLIC_ORIGIN + reverse("sep_callback", args=[payment.reservation])
    try:
        reply = post_json(GATEWAY, {
            "Action": "Token", "TerminalId": str(payment.terminal), "Amount": payment.amount,
            "ResNum": payment.reservation, "RedirectUrl": callback_url, "TokenExpiryInMin": 20,
            "TxnRandomSessionKey": session_key(payment),
        })
    except (OSError, ValueError):
        # No token was exposed to the browser.
        payment.state = "failed"
        payment.save(update_fields=["state"])
        return result_page(request, "failed")
    token = reply.get("token")
    if reply.get("status") != 1 or not isinstance(token, str) or not 1 <= len(token) <= 128:
        payment.state = "failed"
        payment.save(update_fields=["state"])
        return result_page(request, "failed")
    payment.token = token
    payment.state = "issued"
    payment.save(update_fields=["token", "state"])
    return gateway_page(request, token)


def gateway_page(request, token):
    response = render(request, "store/sep_redirect.html", {"token": token, "gateway": GATEWAY})
    response["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


def result_page(request, state, rrn="", order_code=""):
    return render(request, "store/sep_result.html", {"state": state, "rrn": rrn, "order_code": order_code})


def verify(payment_id):
    started = timezone.now()
    claimed = SepPayment.objects.filter(pk=payment_id, state="verifying").filter(
        Q(verification_started_at__isnull=True) | Q(verification_started_at__lt=started - VERIFY_LEASE)
    ).update(verification_started_at=started)
    payment = SepPayment.objects.get(pk=payment_id)
    if not claimed:
        return payment
    try:
        reply = post_json(VERIFY, {
            "RefNum": payment.reference, "TerminalNumber": payment.terminal,
            "TxnRandomSessionKey": session_key(payment),
        })
    except (OSError, ValueError):
        SepPayment.objects.filter(pk=payment.pk, verification_started_at=started).update(verification_started_at=None)
        return payment
    return finish_verification(payment_id, started, reply)


@transaction.atomic
def finish_verification(payment_id, started, reply):
    payment = SepPayment.objects.select_for_update().get(pk=payment_id)
    if payment.state != "verifying" or payment.verification_started_at != started:
        return payment
    order = Order.objects.select_for_update().get(pk=payment.order_id)
    details = reply.get("TransactionDetail")
    if (
        reply.get("Success") is True
        and reply.get("ResultCode") == 0
        and isinstance(details, dict)
        and details.get("RefNum") == payment.reference
        and details.get("TerminalNumber") == payment.terminal
        and details.get("OrginalAmount") == payment.amount
        and details.get("AffectiveAmount") == payment.amount
        and order.status == "pending"
        and not order.stock_released
        and order.remaining_payment * 10 == payment.amount
    ):
        payment.state = "paid"
        payment.rrn = str(details.get("RRN") or "")[:32]
        order.status = "paid"
        order.save(update_fields=["status"])
        settle_order_discounts(order, "paid")
        notify_order_status(order)
    else:
        # A duplicate verification or inconsistent reply needs reconciliation.
        payment.state = "review"
    payment.save(update_fields=["state", "rrn"])
    return payment


@csrf_exempt
@never_cache
@require_POST
def callback(request, key):
    if not re.fullmatch(r"[a-f0-9]{32}", key) or request.POST.get("ResNum") != key:
        return result_page(request, "failed")
    try:
        with transaction.atomic():
            payment = SepPayment.objects.select_for_update().filter(reservation=key).first()
            if not payment:
                return result_page(request, "failed")
            ref = request.POST.get("RefNum", "")
            if payment.state == "issued":
                if (
                    request.POST.get("State") != "OK"
                    or request.POST.get("Status") != "2"
                    or request.POST.get("TerminalId", request.POST.get("MID")) != str(payment.terminal)
                    or request.POST.get("Amount") != str(payment.amount)
                    or (request.POST.get("Token") and request.POST["Token"] != payment.token)
                    or not 1 <= len(ref) <= 50
                ):
                    return result_page(request, "failed")
                payment.reference = ref
                order = Order.objects.select_for_update().get(pk=payment.order_id)
                payment.state = "verifying" if order.status == "pending" and not order.stock_released else "review"
                payment.save(update_fields=["reference", "state"])
            elif not payment.reference or payment.reference != ref:
                return result_page(request, "failed")
    except IntegrityError:
        return result_page(request, "failed")
    payment = verify(payment.pk)
    return result_page(request, payment.state, payment.rrn, payment.order.tracking_code)
