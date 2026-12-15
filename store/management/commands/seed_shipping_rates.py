from django.core.management.base import BaseCommand
from store.models import ShippingRate

RATES = {
    "tehran_express": 500_000,
    "tehran_courier": 180_000,
    "post_insured": 240_000,
    "post_standard": 190_000,
    "freight": 500_000,
    "pickup": 50_000,
}


class Command(BaseCommand):
    help = "Create missing shipping rates without overwriting prices set in admin."

    def handle(self, *args, **options):
        for code, price in RATES.items():
            ShippingRate.objects.get_or_create(code=code, defaults={"price": price, "active": True})
        self.stdout.write(self.style.SUCCESS("Six shipping methods and published base fees are ready."))
