from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from store.models import SepPayment
from store.sep import VERIFY_LEASE, verify


class Command(BaseCommand):
    help = "Retry SEP verifications that did not receive a response."

    def handle(self, *args, **options):
        cutoff = timezone.now() - timedelta(minutes=51)
        SepPayment.objects.filter(state="verifying", created_at__lt=cutoff).filter(
            Q(verification_started_at__isnull=True)
            | Q(verification_started_at__lt=timezone.now() - VERIFY_LEASE)
        ).update(state="review")
        for payment_id in SepPayment.objects.filter(state="verifying").values_list("pk", flat=True).iterator():
            verify(payment_id)
