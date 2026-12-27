from django.core.management.base import BaseCommand
from django.db import transaction

from store.catalog_bot import configured_publisher_discount
from store.models import Publisher


class Command(BaseCommand):
    help = "اعمال درصدهای فهرست بات برای ناشران موجود فروشگاه"

    @transaction.atomic
    def handle(self, *args, **options):
        changed = []
        matched = 0
        for publisher in Publisher.objects.select_for_update().order_by("pk"):
            rate = configured_publisher_discount(publisher.name)
            if rate is None:
                continue
            matched += 1
            if publisher.discount_percent != rate:
                publisher.discount_percent = rate
                changed.append(publisher)
        if changed:
            Publisher.objects.bulk_update(changed, ["discount_percent"], batch_size=200)
        self.stdout.write(f"matched={matched} updated={len(changed)}")
