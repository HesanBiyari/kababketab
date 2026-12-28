from functools import lru_cache

from scripts.catalog_bot.publisher_catalog import DEFAULT_PUBLISHERS, PublisherNames, read_publishers

from .catalog_bot import approved_edition, publisher_key
from .models import PublisherNameReport


@lru_cache(maxsize=1)
def configured_publisher_names():
    return PublisherNames(read_publishers(DEFAULT_PUBLISHERS))


def approved_edition_publisher(row, *, listing=None):
    """Resolve the configured publisher for a new edition within its source scope."""
    numbers = {number for number, _ in row.publisher_links}
    if numbers:
        if len(numbers) != 1:
            return ""
        number = next(iter(numbers))
        if listing and number != str(listing["number"]):
            return ""
        name, _ = configured_publisher_names().expected.get(number, ("", ()))
    else:
        name = row.publisher
        if listing and publisher_key(name) != publisher_key(listing["name"]):
            return ""
    return name if approved_edition(row.code, name) else ""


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
