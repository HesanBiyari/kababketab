from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from store.models import Order, RequestQuota
from store.sep import PAYMENT_GRACE, RESERVATION_AGE
from store.wallet_services import settle_order_discounts


@transaction.atomic
def expire_order(order_id, now):
    order = Order.objects.select_for_update().filter(
        pk=order_id, status="pending", stock_released=False,
        sales_channel="web", checkout_key__isnull=False, created_at__lte=now - RESERVATION_AGE,
    ).first()
    if not order or order.sep_payments.filter(
        Q(state__in=("verifying", "review", "paid"))
        | Q(state__in=("starting", "issued"), created_at__gt=now - PAYMENT_GRACE)
    ).exists():
        return False
    order.status = "cancelled"
    order.save(update_fields=["status"])
    settle_order_discounts(order, "cancelled")
    return True


class Command(BaseCommand):
    help = "Expire abandoned web orders and prune expired sessions and request counters."

    def handle(self, *args, **options):
        now = timezone.now()
        eligible = Order.objects.filter(
            status="pending", stock_released=False, sales_channel="web",
            created_at__lte=now - RESERVATION_AGE,
        ).exclude(sep_payments__state__in=("verifying", "review", "paid"))
        expired = sum(expire_order(pk, now) for pk in eligible.values_list("pk", flat=True).iterator())
        RequestQuota.objects.filter(expires_at__lte=now).delete()
        call_command("clearsessions")
        self.stdout.write(f"Expired {expired} abandoned orders.")
