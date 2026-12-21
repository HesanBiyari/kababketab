import json
import logging
import re
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings
from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from .utils import normalize_phone


logger = logging.getLogger(__name__)
ENDPOINT = "https://edge.ippanel.com/v1/api/send"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SMSDeliveryError(Exception):
    pass


def iranian_mobile(value):
    phone = normalize_phone(value)
    if re.fullmatch(r"09[0-9]{9}", phone):
        return "+98" + phone[1:]
    if re.fullmatch(r"(?:0098|98|\+98)9[0-9]{9}", phone):
        return "+98" + phone[-10:]
    return None


def configured(pattern):
    return bool(settings.IPPANEL_ENABLED and settings.IPPANEL_API_KEY and settings.IPPANEL_SENDER and pattern)


@sensitive_variables()
def send_pattern(pattern, phone, params):
    if not configured(pattern) or not phone:
        raise SMSDeliveryError("IPPanel sending is unavailable.")
    payload = {
        "sending_type": "pattern",
        "from_number": settings.IPPANEL_SENDER,
        "code": pattern,
        "recipients": [phone],
        "params": params,
    }
    request = Request(ENDPOINT, json.dumps(payload).encode("utf-8"), headers={
        "Authorization": settings.IPPANEL_API_KEY,
        "Content-Type": "application/json",
    })
    try:
        with build_opener(NoRedirect()).open(request, timeout=4) as response:
            raw = response.read(65537)
            if len(raw) > 65536:
                raise SMSDeliveryError("IPPanel response is too large.")
            result = json.loads(raw)
        if result["meta"]["status"] is True and result["data"]["message_outbox_ids"]:
            return
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise SMSDeliveryError("IPPanel did not confirm delivery to its outbox.")


def notify_order_status(order):
    shipped = order.status == "shipped"
    pattern = settings.IPPANEL_SHIPPED_PATTERN if shipped else settings.IPPANEL_ORDER_PATTERN
    phone = iranian_mobile(order.phone)
    if not configured(pattern) or not phone:
        return
    params = {"order_code": order.tracking_code}
    if shipped:
        params["postal_tracking_code"] = (order.postal_tracking_code or "").strip() or "ثبت نشده"
    else:
        params["order_status"] = order.get_status_display()

    def send():
        try:
            send_pattern(pattern, phone, params)
        except SMSDeliveryError:
            logger.warning("IPPanel order notification not confirmed for order %s.", order.pk)

    transaction.on_commit(send)
