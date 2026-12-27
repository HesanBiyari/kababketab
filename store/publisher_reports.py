from functools import lru_cache

from scripts.catalog_bot.publisher_catalog import DEFAULT_PUBLISHERS, PublisherNames, read_publishers

from .models import PublisherNameReport


@lru_cache(maxsize=1)
def configured_publisher_names():
    return PublisherNames(read_publishers(DEFAULT_PUBLISHERS))


def record_publisher_names(rows):
    names = configured_publisher_names()
    changes = {
        (number, *difference)
        for row in rows if row is not None
        for number, name in row.publisher_links
        if len(name) <= 160 and (difference := names.difference(number, name))
    }
    if changes:
        PublisherNameReport.objects.bulk_create(
            [
                PublisherNameReport(source_number=number, configured_name=expected, observed_name=observed)
                for number, expected, observed in sorted(changes)
            ],
            ignore_conflicts=True,
        )
