from django.core.management.base import BaseCommand
from store.models import Book
from store.templatetags.book_media import generate_thumbnail, local_cover_name


class Command(BaseCommand):
    help = "Generate card thumbnails for existing locally stored book covers."

    def handle(self, *args, **options):
        processed = failed = 0
        urls = Book.objects.order_by().values_list("cover_url", flat=True).distinct()
        for url in urls.iterator():
            name = local_cover_name(url)
            if name:
                if generate_thumbnail(name):
                    processed += 1
                else:
                    failed += 1
        self.stdout.write(f"Ready: {processed}; failed: {failed}")
