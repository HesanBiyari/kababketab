import json
from urllib.error import URLError
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.cache import cache


POSTAL_TRACKING_URL = "https://s.api.ir/api/sw1/PostalTracking"
LOOKUP_PRICE = 1700
CHECKOUT_CREDIT = 5 * LOOKUP_PRICE


def fetch_postal_events(code):
    """Return public events, or None when the provider is unavailable."""
    if not settings.APIIR_TOKEN:
        return None

    cache_key = f"postal-events:{code}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    request = Request(
        POSTAL_TRACKING_URL,
        data=json.dumps({"trackingCode": code}).encode(),
        headers={
            "Authorization": f"Bearer {settings.APIIR_TOKEN}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=5) as response:
            result = json.load(response)
    except (URLError, TimeoutError, ValueError):
        return None

    if not isinstance(result, dict) or result.get("success") is not True:
        return None
    data = result.get("data")
    details = data.get("details") if isinstance(data, dict) else None
    if not isinstance(details, list):
        return None

    events = [
        {field: row[field] for field in ("event", "date", "time") if isinstance(row.get(field), str)}
        for row in details
        if isinstance(row, dict) and isinstance(row.get("event"), str) and row["event"].strip()
    ]
    cache.set(cache_key, events, timeout=300)
    return events
