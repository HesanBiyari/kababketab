"""Read verified publisher-card prices and reuse edition detail pages.

Card availability is deliberately never inferred from price; real stock requires
a verified edition on a detail page.  Caches are process-local and job-scoped.
"""
import json
import re
import threading
import time
from collections import Counter, OrderedDict
from pathlib import Path
from urllib.parse import quote, urlencode

import requests

from scripts.catalog_bot.edition_filter import is_signed_edition
from scripts.catalog_bot.publisher_catalog import read_publishers
from scripts.catalog_bot.scraper import (
    BASE_URL, BookRow, clean_text, fa_to_en_digits, make_soup,
    parse_last_page,
)

CACHE_TTL = 900
MAX_DETAIL_ROWS = 12000
MAX_CARD_PAGES = 128
MIN_PUBLISHER_BOOKS = 36


def card_prices(soup):
    """Match the actual card edition ID, not a work URL or a discounted price."""
    result = {}
    seen = set()
    for card in soup.select("a.product-card-simple[data-entity-id]"):
        code = str(card.get("data-entity-id", "")).strip()
        heading = card.select_one("h5")
        if not re.fullmatch(r"[0-9]{1,40}", code) or heading is None:
            continue
        if code in seen:
            result.pop(code, None)
            continue
        seen.add(code)
        title = clean_text(heading.get_text(" "))
        if not title or is_signed_edition(title):
            continue
        strike = card.select_one("s.price")
        price = strike or card.select_one(".primary-price .toman")
        if price is None or (strike is None and card.select_one(".bg-danger")):
            continue
        raw = fa_to_en_digits(price.get_text(strip=True)).replace("٬", "،")
        if not re.fullmatch(r"[0-9]+(?:[،,][0-9]{3})*", raw):
            continue
        amount = int(raw.replace("،", "").replace(",", ""))
        if 0 < amount <= 2147483647:
            result[code] = BookRow(code=code, title=title, price=str(amount))
    return result


def publisher_sources(normalize):
    """Map unique normalized names from the bot's bundled publisher catalog."""
    path = Path(__file__).resolve().parents[1] / "scripts/catalog_bot/publishers.json"
    values = {}
    duplicates = set()
    for item in read_publishers(path):
        name = normalize(str(item.get("name") or ""))
        number = str(item.get("number") or "")
        slug = str(item.get("slug") or number)
        if not name or not re.fullmatch(r"[0-9]+", number):
            continue
        if name in values:
            duplicates.add(name)
        if slug != number and not slug.startswith(number + "-"):
            slug = number + "-" + slug
        values[name] = (number, slug)
    return {name: value for name, value in values.items() if name not in duplicates}


def fetch_publisher_prices(client, source, book_count):
    """Crawl bounded publisher pages. Partial results remain usable Prices only."""
    number, slug = source
    url = BASE_URL + "/publisher/" + quote(slug, safe="")
    soup = make_soup(client.get(url, 4_000_000).decode("utf-8"))
    grid = soup.select_one("#lv_brand_products")
    if grid is None:
        return {}
    prices = card_prices(grid)
    last = parse_last_page(soup)
    # A sparse subset may be cheaper via detail pages; never scan more pages
    # than can plausibly reduce the number of individual requests.
    if last > min(MAX_CARD_PAGES, max(1, book_count // 2)):
        return prices
    for page in range(2, last + 1):
        fresh = {}
        for param in ("page", "p"):
            if client.blocked.is_set():
                return prices
            try:
                query = urlencode({param: page, "Id": number})
                raw = client.get(BASE_URL + "/brand/filter?" + query, 4_000_000, ajax=True).decode("utf-8")
                try:
                    payload = json.loads(raw)
                except ValueError:
                    payload = {"html": raw}
                if not isinstance(payload, dict) or payload.get("isSuccess") is False:
                    continue
                fragment = payload.get("html")
                if not isinstance(fragment, str):
                    continue
                page_soup = make_soup(fragment)
                active = page_soup.select_one(".paging-item.active[data-page-index]")
                if active is not None and active.get("data-page-index") != str(page):
                    continue
                fresh = card_prices(page_soup.select_one("#lv_brand_products") or page_soup)
            except (ValueError, OSError, requests.RequestException):
                continue
            if set(fresh) - set(prices):
                break
        if not set(fresh) - set(prices) and not client.blocked.is_set():
            # The live publisher UI also exposes a normal ?page=N URL.
            try:
                direct = make_soup(client.get(url + "?" + urlencode({"page": page}), 4_000_000).decode("utf-8"))
                active = direct.select_one(".paging-item.active[data-page-index]")
                grid = direct.select_one("#lv_brand_products")
                if active is not None and active.get("data-page-index") == str(page) and grid is not None:
                    fresh = card_prices(grid)
            except (ValueError, OSError, requests.RequestException):
                pass
        if not set(fresh) - set(prices):
            break
        # An inconsistent duplicate is not reliable. Use the first known
        # price within this short crawl; detail fallback remains available.
        for code, row in fresh.items():
            prices.setdefault(code, row)
    return prices


class JobReadCache:
    def __init__(self):
        self.lock = threading.Lock()
        self.rows = OrderedDict()
        self.cards = OrderedDict()
        self.attempted = set()
        self.sources = None

    def detail(self, code):
        with self.lock:
            item = self.rows.get(code)
            if item is not None:
                stamp, row = item
                if time.monotonic() - stamp <= CACHE_TTL:
                    self.rows.move_to_end(code)
                    return row
                self.rows.pop(code, None)
        return None

    def remember_details(self, rows):
        counts = Counter(row.code for row in rows)
        with self.lock:
            for row in rows:
                if counts[row.code] == 1 and row.title:
                    self.rows[row.code] = (time.monotonic(), row)
                    self.rows.move_to_end(row.code)
            while len(self.rows) > MAX_DETAIL_ROWS:
                self.rows.popitem(last=False)

    def card(self, publisher_id, code):
        with self.lock:
            item = self.cards.get(publisher_id)
            if item and time.monotonic() - item[0] <= CACHE_TTL:
                return item[1].get(code)
        return None

    def remember_cards(self, publisher_id, rows):
        with self.lock:
            self.cards[publisher_id] = (time.monotonic(), rows)
            self.cards.move_to_end(publisher_id)
            while len(self.cards) > 8:
                self.cards.popitem(last=False)

