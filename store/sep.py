import json
import logging
import re
import secrets
from datetime import timedelta
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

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

from .models import Order, SepPayment, WalletAccount, WalletTransaction
from .sms import notify_order_status
from .wallet_services import settle_order_discounts


GATEWAY = "https://sep.shaparak.ir/OnlinePG/OnlinePG"
VERIFY = "https://sep.shaparak.ir/verifyTxnRandomSessionkey/ipg/VerifyTransaction"
RESERVATION_AGE = timedelta(minutes=60)
PAYMENT_GRACE = timedelta(minutes=55)
VERIFY_LEASE = timedelta(minutes=2)
logger = logging.getLogger(__name__)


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


def new_reservation():
    # The prefix preserves the request format of tokens issued before the Int64 fix.
    return "s" + secrets.token_hex(16)[1:]


def session_key(payment):
    digest = salted_hmac("store.sep.transaction", payment.reservation, algorithm="sha256").hexdigest()
    if payment.reservation.startswith("s"):
        return int(digest[:16], 16) & (2**63 - 1) or 1
    return digest[:32]


@never_cache
@require_POST
def start(request):
    if not request.user.is_authenticated:
        return redirect(reverse("register") + "?" + urlencode({"next": reverse("order_confirmation")}))
    return start_order_payment(request, request.session.get("last_order_id"))


def active_payment():
    return Q(state__in=("verifying", "review", "paid")) | Q(
        state__in=("starting", "issued"), created_at__gt=timezone.now() - PAYMENT_GRACE,
    )


def start_order_payment(request, order_id):
    if not configured():
        return redirect("order_confirmation")
    with transaction.atomic():
        order = Order.objects.select_for_update().filter(
            pk=order_id, sales_channel="web", status="pending", stock_released=False,
        ).first()
        if not order or order.user_id not in (None, request.user.pk) or not order.remaining_payment:
            return redirect("order_confirmation")
        if order.sep_payments.filter(provider="mellat").filter(active_payment()).exists():
            return result_page(request, "waiting")
        previous = order.sep_payments.filter(provider="sep").order_by("-pk").first()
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
            order=order, reservation=new_reservation(),
            terminal=int(settings.SEP_TERMINAL_ID), amount=order.remaining_payment * 10,
        )
    return issue_token(request, payment)


def start_wallet_topup(request, wallet, amount):
    with transaction.atomic():
        WalletAccount.objects.select_for_update().get(pk=wallet.pk)
        previous = SepPayment.objects.filter(
            topup_user=request.user, amount=amount * 10,
            created_at__gt=timezone.now() - timedelta(minutes=20),
        ).order_by("-pk").first()
        if previous and previous.state == "issued":
            return gateway_page(request, previous.token)
        if previous and previous.state in {"starting", "verifying", "review"}:
            return result_page(request, "waiting", wallet_topup=True)
        payment = SepPayment.objects.create(
            topup_user=request.user, reservation=new_reservation(),
            terminal=int(settings.SEP_TERMINAL_ID), amount=amount * 10,
        )
    return issue_token(request, payment)


def issue_token(request, payment):
    callback_url = settings.SEP_PUBLIC_ORIGIN + reverse("sep_callback", args=[payment.reservation])
    try:
        reply = post_json(GATEWAY, {
            "Action": "Token", "TerminalId": str(payment.terminal), "Amount": payment.amount,
            "ResNum": payment.reservation, "RedirectUrl": callback_url, "TokenExpiryInMin": 20,
            "TxnRandomSessionKey": session_key(payment),
        })
    except (OSError, ValueError) as error:
        log_request_error("token", payment.pk, error)
        # No token was exposed to the browser.
        payment.state = "failed"
        payment.save(update_fields=["state"])
        return result_page(request, "failed", wallet_topup=bool(payment.topup_user_id))
    token = reply.get("token")
    if reply.get("status") != 1 or not isinstance(token, str) or not 1 <= len(token) <= 128:
        payment.state = "failed"
        payment.save(update_fields=["state"])
        return result_page(request, "failed", wallet_topup=bool(payment.topup_user_id))
    payment.token = token
    payment.state = "issued"
    payment.save(update_fields=["token", "state"])
    return gateway_page(request, token)


def log_request_error(operation, payment_id, error):
    reason = f"HTTP {error.code}" if isinstance(error, HTTPError) else type(error).__name__
    logger.warning("SEP %s request failed for payment %s (%s).", operation, payment_id, reason)


def gateway_page(request, token):
    response = render(request, "store/sep_redirect.html", {
        "token": token, "gateway": GATEWAY,
        "auto_submit": request.resolver_match.url_name == "checkout",
    })
    response["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


def result_page(request, state, rrn="", *, order=None, wallet_topup=False):
    return render(request, "store/sep_result.html", {
        "state": state, "rrn": rrn, "wallet_topup": wallet_topup,
        "order_code": order.tracking_code if order else "",
        "invoice_url": reverse("order_invoice", args=[order.pk]) if order and state == "paid" else "",
        "order_url": reverse("checkout", query={"order": order.pk}) if order else reverse("order_confirmation"),
    })


def verify(payment_id):
    started = timezone.now()
    claimed = SepPayment.objects.filter(pk=payment_id, provider="sep", state="verifying").filter(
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
    except (OSError, ValueError) as error:
        log_request_error("verify", payment.pk, error)
        SepPayment.objects.filter(pk=payment.pk, verification_started_at=started).update(verification_started_at=None)
        return payment
    return finish_verification(payment_id, started, reply)


@transaction.atomic
def finish_verification(payment_id, started, reply):
    payment = SepPayment.objects.select_for_update().get(pk=payment_id)
    if payment.state != "verifying" or payment.verification_started_at != started:
        return payment
    order = Order.objects.select_for_update().get(pk=payment.order_id) if payment.order_id else None
    details = reply.get("TransactionDetail")
    if (
        reply.get("Success") is True
        and reply.get("ResultCode") == 0
        and isinstance(details, dict)
        and details.get("RefNum") == payment.reference
        and details.get("TerminalNumber") == payment.terminal
        and details.get("OrginalAmount") == payment.amount
        and details.get("AffectiveAmount") == payment.amount
        and (
            (order and order.status == "pending" and not order.stock_released
             and order.remaining_payment * 10 == payment.amount)
            or (payment.topup_user_id and payment.amount > 0 and payment.amount % 10 == 0)
        )
    ):
        payment.state = "paid"
        payment.rrn = str(details.get("RRN") or "")[:32]
        if order:
            order.status = "paid"
            order.save(update_fields=["status"])
            settle_order_discounts(order, "paid")
            notify_order_status(order)
        else:
            amount = payment.amount // 10
            wallet, _ = WalletAccount.objects.select_for_update().get_or_create(user_id=payment.topup_user_id)
            wallet.balance += amount
            wallet.save(update_fields=["balance", "updated_at"])
            WalletTransaction.objects.create(
                user_id=payment.topup_user_id, kind="gateway_topup", direction="credit",
                amount=amount, status="posted", processed_at=timezone.now(),
                note=f"پرداخت سامان {payment.reservation}",
            )
    else:
        payment.state = "review"
        result_code = reply.get("ResultCode")
        logger.warning(
            "SEP verification requires review for payment %s (result code %s).",
            payment.pk, result_code if type(result_code) is int else "unavailable",
        )
    payment.save(update_fields=["state", "rrn"])
    return payment


@csrf_exempt
@never_cache
@require_POST
def callback(request, key):
    if not re.fullmatch(r"(?:[a-f0-9]{32}|s[a-f0-9]{31})", key) or request.POST.get("ResNum") != key:
        return result_page(request, "failed")
    try:
        with transaction.atomic():
            payment = SepPayment.objects.select_for_update().filter(reservation=key, provider="sep").first()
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
                    return result_page(request, "failed", wallet_topup=bool(payment.topup_user_id))
                payment.reference = ref
                order = Order.objects.select_for_update().get(pk=payment.order_id) if payment.order_id else None
                eligible = payment.topup_user_id or (order.status == "pending" and not order.stock_released)
                if order and order.sep_payments.filter(provider="mellat", pk__gt=payment.pk).filter(active_payment()).exists():
                    eligible = False
                payment.state = "verifying" if eligible else "review"
                if not eligible:
                    logger.warning("SEP callback requires review for payment %s (order ineligible).", payment.pk)
                payment.save(update_fields=["reference", "state"])
            elif not payment.reference or payment.reference != ref:
                return result_page(request, "failed")
    except IntegrityError:
        return result_page(request, "failed")
    payment = verify(payment.pk)
    return result_page(
        request, payment.state, payment.rrn,
        order=payment.order if payment.order_id else None,
        wallet_topup=bool(payment.topup_user_id),
    )
