from base64 import b64encode
from io import BytesIO

import qrcode
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404
from django.template.response import TemplateResponse
from django.utils import timezone

from .models import OrderItem


def invoice_response(request, orders, order_id, back_url):
    items = OrderItem.objects.select_related("book__publisher").order_by("pk")
    order = get_object_or_404(orders.prefetch_related(Prefetch("items", queryset=items)), pk=order_id)
    qr_image = BytesIO()
    qrcode.make(order.tracking_code).save(qr_image, format="PNG")
    return TemplateResponse(request, "store/order_invoice.html", {
        "order": order,
        "print_date": timezone.now(),
        "quantity": sum(item.quantity for item in order.items.all()),
        "tracking_qr": b64encode(qr_image.getvalue()).decode("ascii"),
        "back_url": back_url,
    })
