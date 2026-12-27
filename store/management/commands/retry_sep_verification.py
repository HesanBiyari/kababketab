from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from store import mellat
from store.models import SepPayment
from store.sep import VERIFY_LEASE, verify


class Command(BaseCommand):
    help = "Retry payment verifications that did not receive a response."

    def handle(self, *args, **options):
        cutoff = timezone.now() - timedelta(minutes=51)
        SepPayment.objects.filter(state="verifying", created_at__lt=cutoff).filter(
            Q(verification_started_at__isnull=True)
            | Q(verification_started_at__lt=timezone.now() - VERIFY_LEASE)
        ).update(state="review")
        pending = SepPayment.objects.filter(state="verifying").values_list("pk", "provider")
        for payment_id, provider in pending.iterator():
            (mellat.verify if provider == "mellat" else verify)(payment_id)
