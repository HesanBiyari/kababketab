"""Read verified publisher-card/API prices and reuse edition detail pages.

Priority order for publisher listings:
1. Structured JSON API: /brand/filter?Id=<id>&page=<n>&pageSize=100 (5.5x fewer requests)
2. HTML fragment from /brand/filter payload["html"]
3. Direct HTML publisher page /publisher/<slug>?page=<n>

Card/API availability is deliberately never inferred from price, discount, or priceOffer;
real stock requires an explicit card signal or a verified edition on a work detail page.
Caches are process-local, bounded (LRU), TTL-scoped, and job-scoped.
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
    BASE_URL,
    BookRow,
    clean_text,
    fa_to_en_digits,
    make_soup,
    parse_last_page,
    parse_publisher_api_items,
)

CACHE_TTL = 900
MAX_DETAIL_ROWS = 1200
MAX_CARD_PAGES = 128
MIN_PUBLISHER_BOOKS = 36
PUBLISHER_API_PAGE_SIZE = 100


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


def _extract_api_page(raw_text, page):
    """Extract (prices_dict, total_items, page_size, has_items_api) from /brand/filter response."""
    try:
        payload = json.loads(raw_text)
    except ValueError:
        payload = {"html": raw_text}
    if not isinstance(payload, dict) or payload.get("isSuccess") is False:
        return {}, None, None, False
    # Priority 1: Structured JSON items (verified live on iranketab.ir with pageSize=100)
    if isinstance(payload.get("items"), list):
        page_index = payload.get("pageIndex")
        if page_index is not None and page_index != page:
            return {}, None, None, True
        api_rows, _cards, total, page_size = parse_publisher_api_items(payload)
        valid = {
            code: row for code, row in api_rows.items()
            if row.price and not is_signed_edition(row.title, row.code)
        }
        return valid, total, page_size, True
    # Priority 2: HTML fragment inside JSON payload["html"]
    fragment = payload.get("html")
    if not isinstance(fragment, str):
        return {}, None, None, False
    page_soup = make_soup(fragment)
    active = page_soup.select_one(".paging-item.active[data-page-index]")
    if active is not None and active.get("data-page-index") != str(page):
        return {}, None, None, False
    fresh = card_prices(page_soup.select_one("#lv_brand_products") or page_soup)
    total = payload.get("totalItems") if type(payload.get("totalItems")) is int else None
    page_size = payload.get("pageSize") if type(payload.get("pageSize")) is int else None
    return fresh, total, page_size, False


def fetch_publisher_prices(client, source, book_count, *, prefer_api=False):
    """Crawl bounded publisher pages; prefer_api=True uses structured JSON pageSize=100 first."""
    number, slug = source
    prices = {}

    # Priority 1: Try structured JSON API page 1 with pageSize=100 when enabled.
    if prefer_api and not client.blocked.is_set():
        try:
            query = urlencode({"Id": number, "page": 1, "pageSize": PUBLISHER_API_PAGE_SIZE})
            raw = client.get(BASE_URL + "/brand/filter?" + query, 4_000_000, ajax=True).decode("utf-8")
            fresh, total, page_size, used_items = _extract_api_page(raw, 1)
            if used_items and (fresh or total is not None):
                prices.update(fresh)
                last = max(1, (total + page_size - 1) // page_size) if total is not None and page_size else MAX_CARD_PAGES
                last = min(last, MAX_CARD_PAGES)
                for page in range(2, last + 1):
                    if client.blocked.is_set():
                        return prices
                    try:
                        q = urlencode({"Id": number, "page": page, "pageSize": PUBLISHER_API_PAGE_SIZE})
                        raw_p = client.get(BASE_URL + "/brand/filter?" + q, 4_000_000, ajax=True).decode("utf-8")
                        p_fresh, _t, _ps, _ok = _extract_api_page(raw_p, page)
                    except (ValueError, OSError, requests.RequestException):
                        if client.blocked.is_set():
                            raise
                        continue
                    if not _ok and not p_fresh:
                        continue
                    if total is None and _ok and not p_fresh:
                        continue
                    for code, row in p_fresh.items():
                        prices.setdefault(code, row)
                return prices
        except (ValueError, OSError, requests.RequestException):
            if client.blocked.is_set():
                return prices

    # Priority 2 & 3: HTML publisher listing + AJAX fragment / direct ?page=N fallback.
    url = BASE_URL + "/publisher/" + quote(slug, safe="")
    soup = make_soup(client.get(url, 4_000_000).decode("utf-8"))
    grid = soup.select_one("#lv_brand_products")
    if grid is None:
        return {}
    prices = card_prices(grid)
    last = parse_last_page(soup)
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
                fresh, _total, _ps, _used = _extract_api_page(raw, page)
            except (ValueError, OSError, requests.RequestException):
                continue
            if set(fresh) - set(prices):
                break
        if not set(fresh) - set(prices) and not client.blocked.is_set():
            try:
                direct = make_soup(client.get(url + "?" + urlencode({"page": page}), 4_000_000).decode("utf-8"))
                active = direct.select_one(".paging-item.active[data-page-index]")
                grid = direct.select_one("#lv_brand_products")
                if active is not None and active.get("data-page-index") == str(page) and grid is not None:
                    fresh = card_prices(grid)
            except (ValueError, OSError, requests.RequestException):
                pass
        if not set(fresh) - set(prices):
            continue
        for code, row in fresh.items():
            prices.setdefault(code, row)
    return prices


class JobReadCache:
    """Bounded thread-safe LRU cache for work detail editions and publisher card prices."""

    def __init__(self):
        self.lock = threading.Lock()
        self.work_locks = tuple(threading.Lock() for _ in range(32))
        self.works = OrderedDict()
        self.rows = OrderedDict()
        self.cards = OrderedDict()
        self.attempted = set()
        self.sources = None

    def work_lock(self, code):
        return self.work_locks[hash(code) % len(self.work_locks)]

    def work_checked(self, code):
        with self.lock:
            return time.monotonic() - self.works.get(code, -float("inf")) <= CACHE_TTL

    def mark_work_checked(self, code):
        with self.lock:
            self.works[code] = time.monotonic()
            self.works.move_to_end(code)
            if len(self.works) > MAX_DETAIL_ROWS:
                self.works.popitem(last=False)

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
            while len(self.cards) > 2:
                self.cards.popitem(last=False)
