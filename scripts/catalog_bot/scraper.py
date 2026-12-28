#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
اسکرپر کتاب‌های ایران‌کتاب
========================

این اسکریپت لیست انتشارات را از فایل publishers.json می‌خواند، صفحه هر ناشر را
(به‌همراه صفحه‌بندی) بررسی می‌کند، برای هر نسخه از کتاب صفحه جزئیات را می‌گیرد،
اطلاعات را در CSV ذخیره و عکس جلد را دانلود می‌کند.

قابلیت‌ها:
  * استفاده از مسیرهای داخلی سایت (صفحه‌بندی از طریق /brand/filter) بدون نیاز
    به مرورگر خودکار
  * تأخیر قابل تنظیم بین درخواست‌ها (پیش‌فرض ۲ ثانیه) و تلاش مجدد با backoff
  * از سرگیری خودکار: کتابی که کدش در CSV است دوباره دانلود نمی‌شود
    (مگر با سوئیچ --force)
  * ذخیره فایل CSV با encoding=utf-8-sig برای نمایش صحیح فارسی در اکسل ویندوز
  * نوار پیشرفت tqdm و ثبت کامل وقایع در log.txt

نمونه اجرا:
    python scraper.py
    python scraper.py --force --delay 3
    python scraper.py --only-publisher علم --max-publishers 2
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import random
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from tqdm import tqdm

# ─────────────────────────────────────────────────────────────────────────────
# تنظیمات و ثابت‌های کلی
# ─────────────────────────────────────────────────────────────────────────────

if __package__:
    from .publisher_catalog import PublisherNames, read_publishers
    from .edition_filter import is_signed_edition
else:
    from publisher_catalog import PublisherNames, read_publishers
    from edition_filter import is_signed_edition

BASE_URL = "https://www.iranketab.ir"
LOGGER_NAME = "iranketab"

def catalog_user_agent():
    contact = os.getenv("KABAB_IRANKETAB_CONTACT_EMAIL", "").strip()
    origin = os.getenv("KABAB_STORE_URL", "https://kababoketab.ir").rstrip("/")
    identify = f"KababoketabCatalog/2 (+{origin}/"
    return f"{identify}; {contact})" if contact else f"{identify})"


USER_AGENT = catalog_user_agent()

# ستون‌های خروجی CSV (نام‌ها فارسی هستند تا در اکسل خوانا باشند)
CSV_COLUMNS = [
    "کد کتاب",
    "کد اثر ایران‌کتاب",
    "نام کتاب",
    "نام لاتین",
    "نویسنده",
    "مترجم",
    "ناشر",
    "ژانر / دسته‌بندی",
    "معرفی کتاب",
    "قطع",
    "نوع جلد",
    "شابک",
    "تعداد صفحات",
    "سال انتشار شمسی",
    "سری چاپ",
    "وضعیت موجودی",
    "دلیل وضعیت موجودی",
    "قیمت پشت جلد (تومان)",
    "درصد تخفیف",
    "مسیر عکس",
]

# تعداد کتاب پردازش‌شده بین دو ذخیره خودکار CSV
SAVE_EVERY = 20

# کلماتی که نشان می‌دهند نسخه‌ای از کتاب موجود نیست
UNAVAILABLE_KEYWORDS = ("ناموجود", "اتمام موجودی", "به زودی", "منتشر نشده")


# ─────────────────────────────────────────────────────────────────────────────
# ابزارهای متنی و عددی
# ─────────────────────────────────────────────────────────────────────────────

_FA_DIGITS = "۰۱۲۳۴۵۶۷۸۹"
_AR_DIGITS = "٠١٢٣٤٥٦٧٨٩"
_DIGIT_MAP = {ord(ch): str(i) for i, ch in enumerate(_FA_DIGITS)}
_DIGIT_MAP.update({ord(ch): str(i) for i, ch in enumerate(_AR_DIGITS)})

# نویسه‌های نامرئی جهت‌دهی متن که در صفحات فارسی زیاد دیده می‌شوند
_INVISIBLE_RE = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


def fa_to_en_digits(text: str) -> str:
    """تبدیل ارقام فارسی/عربی به ارقام لاتین."""
    return (text or "").translate(_DIGIT_MAP)


def clean_text(text: str) -> str:
    """حذف نویسه‌های نامرئی و یکدست‌سازی فاصله‌ها."""
    text = _INVISIBLE_RE.sub("", text or "")
    return re.sub(r"\s+", " ", text).strip()


def to_int(text: str) -> Optional[int]:
    """استخراج اولین عدد صحیح از متن (برای قیمت و تعداد صفحه و ...)."""
    normalized = fa_to_en_digits(clean_text(text))
    digits = re.sub(r"[^\d]", "", normalized)
    return int(digits) if digits else None


# واژه‌های ابتدای نام ناشر که در تطبیق‌ها نادیده گرفته می‌شوند
_PUBLISHER_PREFIXES = ("انتشارات", "موسسه", "مؤسسه", "نشر")


def normalize_publisher_name(name: str) -> str:
    """
    نرمال‌سازی نام ناشر برای تطبیق با publishers.json.
    حروف عربی ی/ك به فارسی تبدیل و پیشوندهای رایج حذف می‌شوند.
    """
    text = clean_text(name).replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ")
    text = re.sub(r"[()\[\]«»\"'،,]", " ", text)
    tokens = [tok for tok in text.split() if tok]
    while tokens and tokens[0] in _PUBLISHER_PREFIXES:
        tokens.pop(0)
    return " ".join(tokens)


class DiscountIndex:
    """جستجوی درصد تخفیف هر ناشر از روی فایل publishers.json."""

    def __init__(self, publishers: list[dict[str, Any]]) -> None:
        self._exact: dict[str, float] = {}
        for item in publishers:
            norm = normalize_publisher_name(str(item.get("name") or ""))
            discount = item.get("discount")
            if not norm or discount is None:
                continue
            try:
                self._exact.setdefault(norm, float(discount))
            except (TypeError, ValueError):
                continue

    def lookup(self, publisher_name: str) -> Optional[float]:
        """
        ابتدا تطبیق دقیق؛ اگر نبود تطبیق مجموعه‌کلمات (مثلاً «علم» با «انتشارات علم»).
        در تطبیق غیردقیق، بلندترین نام انتخاب می‌شود تا خطای کمتری رخ دهد.
        """
        norm = normalize_publisher_name(publisher_name)
        if not norm:
            return None
        if norm in self._exact:
            return self._exact[norm]

        site_tokens = set(norm.split())
        best_discount: Optional[float] = None
        best_length = -1
        for key, discount in self._exact.items():
            key_tokens = set(key.split())
            if key_tokens <= site_tokens or site_tokens <= key_tokens:
                if len(key) > best_length:
                    best_discount, best_length = discount, len(key)
        return best_discount

    @staticmethod
    def format_discount(discount: Optional[float]) -> str:
        """نمایش تمیز درصد تخفیف (۱۹.۵ به‌جای ۱۹.۵۰۰۰)."""
        if discount is None:
            return ""
        return f"{discount:g}"


# ─────────────────────────────────────────────────────────────────────────────
# لایه شبکه (requests + تأخیر + تلاش مجدد)
# ─────────────────────────────────────────────────────────────────────────────

class HttpClient:
    """کلاینت HTTP با هدرهای مرورگر واقعی، تأخیر مؤدبانه و تلاش مجدد."""

    def __init__(
        self,
        base_url: str = BASE_URL,
        delay: float = 2.0,
        timeout: int = 30,
        retries: int = 3,
        logger: Optional[logging.Logger] = None,
        proxy: Optional[str] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.delay = max(0.0, delay)
        self.timeout = timeout
        self.retries = max(1, retries)
        self.log = logger or logging.getLogger(LOGGER_NAME)
        self.session = requests.Session()
        # به‌طور پیش‌فرض پروکسی سیستم/متغیرهای محیطی نادیده گرفته می‌شود؛
        # چون ممکن است روی سیستم تنظیم شده باشد ولی در دسترس نباشد.
        self.session.trust_env = False
        if proxy:
            self.session.proxies.update({"http": proxy, "https": proxy})
            self.log.debug("استفاده از پروکسی: %s", proxy)
        self.session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept": (
                    "text/html,application/xhtml+xml,application/xml;q=0.9,"
                    "image/avif,image/webp,*/*;q=0.8"
                ),
                "Accept-Language": "fa-IR,fa;q=0.9,en-US;q=0.7,en;q=0.6",
                "Connection": "keep-alive",
                "Upgrade-Insecure-Requests": "1",
            }
        )
        self._last_request_at = 0.0
        self.request_count = 0

    # ---------------------------------------------------------------- داخلی
    def _polite_wait(self) -> None:
        """رعایت فاصله زمانی بین دو درخواست متوالی."""
        if self.delay <= 0:
            return
        elapsed = time.monotonic() - self._last_request_at
        remaining = self.delay - elapsed
        if remaining > 0:
            # کمی جیتر تصادفی تا الگوی درخواست‌ها ثابت و قابل تشخیص نباشد
            time.sleep(remaining + random.uniform(0, min(0.5, self.delay * 0.1)))
        self._last_request_at = time.monotonic()

    def _fetch(self, url, params, headers, *, image=False):
        # Only the operator's configured origin and its IranKetab alias are trusted.
        base = urlsplit(self.base_url)
        hosts = {base.netloc}
        if base.netloc in {"www.iranketab.ir", "iranketab.ir"}:
            hosts.update({"www.iranketab.ir", "iranketab.ir"})
            if image:
                hosts.add("img.iranketab.ir")
        for _ in range(5):
            try:
                target = urlsplit(url)
            except ValueError as exc:
                raise requests.exceptions.InvalidURL("Malformed supplier URL") from exc
            if target.scheme != "https" or target.netloc not in hosts or target.username is not None:
                raise requests.exceptions.InvalidURL("Untrusted supplier URL")
            with self.session.get(url, params=params, timeout=self.timeout, headers=headers,
                                  stream=True, allow_redirects=False) as response:
                self.request_count += 1
                if response.is_redirect:
                    url = urljoin(url, response.headers["Location"])
                    params = None
                    continue
                if response.status_code >= 400:
                    return response
                body = bytearray()
                for chunk in response.iter_content(65536):
                    if len(body) + len(chunk) > 25 * 1024 * 1024:
                        raise requests.exceptions.ContentDecodingError("Supplier response too large")
                    body.extend(chunk)
                # Preserve requests' public text, content and json interfaces after closing.
                response._content = bytes(body)
                response._content_consumed = True
                return response
        raise requests.TooManyRedirects("Supplier redirect limit exceeded")

    # ----------------------------------------------------------------- عمومی
    def get(
        self,
        url: str,
        params: Optional[dict[str, Any]] = None,
        *,
        ajax: bool = False,
        image: bool = False,
        headers: Optional[dict[str, str]] = None,
    ) -> requests.Response:
        """GET با تلاش مجدد برای خطاهای موقت شبکه/سرور."""
        extra = dict(headers or {})
        if ajax:
            extra.setdefault("X-Requested-With", "XMLHttpRequest")
            extra.setdefault("Accept", "application/json, text/javascript, */*; q=0.01")

        last_error: Optional[Exception] = None
        for attempt in range(1, self.retries + 1):
            self._polite_wait()
            try:
                response = self._fetch(url, params, extra, image=image)
                if response.status_code in (429, 500, 502, 503, 504) and attempt < self.retries:
                    wait = min(60, 5 * (2 ** (attempt - 1)))
                    self.log.warning(
                        "پاسخ %s از %s؛ تلاش %d/%d پس از %d ثانیه",
                        response.status_code, url, attempt, self.retries, wait,
                    )
                    time.sleep(wait)
                    continue
                response.raise_for_status()
                return response
            except requests.RequestException as exc:  # خطای شبکه، تایم‌اوت و ...
                if isinstance(exc, (requests.exceptions.InvalidURL, requests.TooManyRedirects, requests.exceptions.ContentDecodingError)):
                    raise
                last_error = exc
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status is not None and 400 <= status < 500 and status != 429:
                    # خطای دائمی (۴۰۴ و مشابه)؛ تلاش مجدد بی‌فایده است
                    break
                if attempt >= self.retries:
                    break
                wait = min(30, 3 * attempt)
                self.log.warning(
                    "خطای شبکه در %s (%s)؛ تلاش %d/%d پس از %d ثانیه",
                    url, exc.__class__.__name__, attempt, self.retries, wait,
                )
                time.sleep(wait)

        assert last_error is not None
        raise last_error

    def get_html(self, url: str, params: Optional[dict[str, Any]] = None) -> str:
        """دریافت صفحه HTML با اجبار encoding=utf-8 در صورت نبود charset."""
        response = self.get(url, params=params)
        if not response.encoding or response.encoding.lower() in ("iso-8859-1", "ascii"):
            response.encoding = "utf-8"
        return response.text

    def normalize_image_bytes(self, data: bytes):
        """Validate by content; convert PNG/oversized to JPEG <= 5MB. None if invalid."""
        if data.startswith(b"\xff\xd8\xff"):
            kind = "JPEG"
        elif data.startswith(b"\x89PNG\r\n\x1a\n"):
            kind = "PNG"
        elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            kind = "WEBP"
        else:
            return None
        try:
            from io import BytesIO

            from PIL import Image, ImageOps
        except Exception:
            return None
        try:
            with Image.open(BytesIO(data)) as im:
                if (im.format or "").upper() not in {"JPEG", "PNG", "WEBP"}:
                    return None
                if im.width * im.height > 16_000_000 or min(im.size) < 40:
                    return None
                im.load()
                if kind in {"JPEG", "WEBP"} and len(data) <= 5 * 1024 * 1024:
                    return data
                image = ImageOps.exif_transpose(im).convert("RGB")
        except Exception:
            return None
        for _ in range(8):
            from io import BytesIO

            out = BytesIO()
            image.save(out, "JPEG", quality=91)
            if out.tell() <= 5 * 1024 * 1024:
                return out.getvalue()
            width, height = image.size
            if max(width, height) <= 80:
                break
            image = image.resize((max(1, width // 2), max(1, height // 2)))
        return None

    def download_image(self, url: str, destination: Path) -> bool:
        """دانلود یک فایل تصویری و ذخیره امن آن (نوشتن در فایل موقت + rename)."""
        try:
            response = self.get(
                url, image=True, headers={"Accept": "image/avif,image/webp,image/*,*/*;q=0.8"}
            )
        except requests.RequestException as exc:
            self.log.warning("دانلود عکس ناموفق بود: %s (%s)", url, exc)
            return False

        content_type = (response.headers.get("Content-Type") or "").lower()
        data = response.content
        if not data or "text/html" in content_type or (
            content_type and not content_type.startswith("image")
        ):
            self.log.warning(
                "محتوای دریافتی عکس نبود: %s (Content-Type=%s)", url, content_type or "?"
            )
            return False

        data = self.normalize_image_bytes(data)
        if data is None:
            self.log.warning("محتوای دریافتی جلد معتبر نبود: %s", url)
            return False

        destination.parent.mkdir(parents=True, exist_ok=True)
        temp_path = destination.with_suffix(destination.suffix + ".part")
        temp_path.write_bytes(data)
        os.replace(temp_path, destination)
        return True


# ─────────────────────────────────────────────────────────────────────────────
# پارس صفحات سایت
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class BookRow:
    """اطلاعات یک نسخه از کتاب."""

    code: str
    title: str = ""
    latin_title: str = ""
    author: str = ""
    translator: str = ""
    publisher: str = ""
    genres: str = ""
    description: str = ""
    source_work_code: str = ""
    cut: str = ""
    cover_type: str = ""
    isbn: str = ""
    pages: str = ""
    publish_year: str = ""
    print_series: str = ""
    stock_status: str = ""
    stock_reason: str = ""
    price: str = ""
    discount: str = ""
    image_path: str = ""
    image_url: str = field(default="", repr=False)
    publish_year_gregorian: str = ""
    volumes: str = ""
    publisher_links: tuple[tuple[str, str], ...] = ()

    def to_csv_row(self) -> dict[str, str]:
        return {
            "کد کتاب": self.code,
            "کد اثر ایران‌کتاب": self.source_work_code,
            "نام کتاب": self.title,
            "نام لاتین": self.latin_title,
            "نویسنده": self.author,
            "مترجم": self.translator,
            "ناشر": self.publisher,
            "ژانر / دسته‌بندی": self.genres,
            "معرفی کتاب": self.description,
            "قطع": self.cut,
            "نوع جلد": self.cover_type,
            "شابک": self.isbn,
            "تعداد صفحات": self.pages,
            "سال انتشار شمسی": self.publish_year,
            "سری چاپ": self.print_series,
            "وضعیت موجودی": self.stock_status,
            "دلیل وضعیت موجودی": self.stock_reason or ("explicit" if self.stock_status in {"موجود", "ناموجود"} else "unknown"),
            "قیمت پشت جلد (تومان)": self.price,
            "درصد تخفیف": self.discount,
            "مسیر عکس": self.image_path,
        }


def make_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or "", "html.parser")


def extract_site_path(href: str, marker: str = "/book/") -> Optional[str]:
    """
    استخراج مسیر واقعی سایت از href.
    این تابع هم با لینک‌های معمولی و هم با لینک‌های آرشیوی (Wayback) کار می‌کند.
    """
    if not href:
        return None
    index = href.find(marker)
    if index < 0:
        return None
    path = href[index:].split("#", 1)[0]
    return path or None


def parse_publisher_cards(soup: BeautifulSoup) -> list[dict[str, str]]:
    """استخراج کارت‌های کتاب از صفحه ناشر (یا قطعه HTML پاسخ /brand/filter)."""
    cards: list[dict[str, str]] = []
    seen: set[str] = set()
    for anchor in soup.select("a.product-card-simple"):
        path = extract_site_path(anchor.get("href", ""), "/book/")
        if not path:
            continue
        match = re.search(r"/book/(\d+)", path)
        url_id = match.group(1) if match else ""
        code = str(anchor.get("data-entity-id") or url_id).strip()
        if not code or code in seen:
            continue
        seen.add(code)
        title_el = anchor.select_one("h5")
        author_el = anchor.select_one("h6")
        cards.append(
            {
                "code": code,
                "url": path,
                "url_id": url_id,
                "title": clean_text(title_el.get_text()) if title_el else "",
                "author": clean_text(author_el.get_text()) if author_el else "",
            }
        )
    return cards


def parse_last_page(soup: BeautifulSoup) -> int:
    """بیشترین شماره صفحه از دکمه‌های صفحه‌بندی."""
    pages: list[int] = []
    for element in soup.select(".paging-item[data-page-index]"):
        try:
            pages.append(int(element.get("data-page-index")))
        except (TypeError, ValueError):
            continue
    return max(pages) if pages else 1


def find_label_span(container, label: str):
    """یافتن span برچسب (مثلاً «شابک:») داخل یک بخش از صفحه."""
    for span in container.find_all("span"):
        if clean_text(span.get_text()) == label:
            return span
    return None


def label_value(container, label: str) -> str:
    """مقدار مقابل یک برچسب ساده (شابک، قطع، تعداد صفحه و ...)."""
    span = find_label_span(container, label)
    if span is None:
        return ""
    sibling = span.find_next_sibling("span")
    if sibling is not None:
        return clean_text(sibling.get_text(" "))
    parent = span.parent
    if parent is None:
        return ""
    return clean_text(parent.get_text(" ").replace(label, "", 1))


def label_link_names(container, label: str) -> str:
    """نام‌های لینک‌شده مقابل یک برچسب (نویسنده، مترجم، ناشر)."""
    span = find_label_span(container, label)
    if span is None:
        return ""
    parent = span.parent
    names: list[str] = []
    if parent is not None:
        for anchor in parent.find_all("a"):
            name = clean_text(anchor.get_text(" "))
            if name:
                names.append(name)
    if not names and parent is not None:
        text = clean_text(parent.get_text(" ")).replace(label, "", 1).strip()
        if text:
            names.append(text)
    # حذف تکراری‌ها با حفظ ترتیب
    return "، ".join(dict.fromkeys(names))


def edition_publisher_links(block, publisher_label):
    label = find_label_span(block, publisher_label)
    if label is None:
        return ()
    linked = []
    for anchor in label.parent.select("a[href]"):
        try:
            url = urlsplit(anchor["href"])
        except ValueError:
            continue
        if url.hostname not in {None, "iranketab.ir", "www.iranketab.ir"}:
            continue
        match = re.fullmatch(r"/publisher/([0-9]{1,40})(?:-[^/]+)?/?", url.path)
        name = clean_text(anchor.get_text(" "))
        if match and name:
            linked.append((match[1], name))
    return tuple(dict.fromkeys(linked))


def detect_stock_with_reason(block, actions):
    """Return (status, reason): explicit from buttons/phrases, else unknown."""
    if actions is not None:
        if actions.select_one("button[data-product-reminder]"):
            return "ناموجود", "explicit"
        if actions.select_one(
            'button.update-cart[data-action="add"]:not([disabled]):not([hidden]):not([aria-disabled="true"])'
        ):
            return "موجود", "explicit"
    # Containment, not exact-node equality: "این کتاب ناموجود است" counts.
    if any(keyword in clean_text(node) for node in block.stripped_strings for keyword in UNAVAILABLE_KEYWORDS):
        return "ناموجود", "explicit"
    return "", "unknown"


def detect_stock(block, actions) -> str:
    return detect_stock_with_reason(block, actions)[0]


def extract_version(block, genres: str) -> BookRow:
    """استخراج فیلدهای یک نسخه از کتاب از بلوک HTML آن."""
    # کد کتاب: از id بلوک «p-{code}»
    code = ""
    match = re.match(r"^p-(\d+)$", block.get("id") or "")
    if match:
        code = match.group(1)
    if not code:
        code = label_value(block, "کد کتاب:")

    # عنوان فارسی و لاتین
    title_el = block.find("h2")
    title = clean_text(title_el.get_text(" ")) if title_el else ""
    title = re.sub(r"^کتاب\s+", "", title).strip()
    latin_el = block.select_one("div.ltr.text-end")
    latin_title = clean_text(latin_el.get_text()) if latin_el else ""

    actions = next(
        (node for node in block.select(".wrapper-product-acts[data-id]") if node["data-id"] == code),
        None,
    )
    # قیمت خط‌خورده اولویت دارد. در بلوک قیمت بدون تخفیف یک قیمت بیشتر نیست.
    price_box = actions.parent.find_previous_sibling("div") if actions is not None else None
    price_el = price_box.select_one("s.price") if price_box else None
    if price_el is None:
        price_el = block.select_one("s.price")
    if price_el is None and price_box:
        price_el = price_box.select_one("strong.toman")
    price = to_int(price_el.get_text()) if price_el else None

    # آدرس عکس جلد: اول عکس اصلی، بعد تصویر تامبنیل
    image_url = ""
    image_anchor = block.select_one('a[rel^="product_pics_lg_"]')
    if image_anchor and image_anchor.get("href"):
        image_url = image_anchor["href"].strip()
    def usable(src):
        return src and not re.search(r"logo|placeholder|no[-_]?image|default[-_]?cover|avatar|favicon|profileimages", src, re.I)

    if not usable(image_url):
        image_url = next((img["src"].strip() for img in block.select(
            'img[itemprop="image"][src], img[src*="/BookImages/"], img[src*="/bookimages/"]'
        ) if usable(img["src"].strip())), "")

    status, stock_reason = detect_stock_with_reason(block, actions)
    publisher_label = "انتشارات:" if find_label_span(block, "انتشارات:") else "تولید کننده:"

    return BookRow(
        code=code,
        title=title,
        latin_title=latin_title,
        author=label_link_names(block, "نویسنده:"),
        translator=label_link_names(block, "مترجم:"),
        publisher=label_link_names(block, publisher_label),
        publisher_links=edition_publisher_links(block, publisher_label),
        genres=genres,
        cut=label_value(block, "قطع:"),
        cover_type=label_value(block, "نوع جلد:"),
        isbn=label_value(block, "شابک:"),
        pages=label_value(block, "تعداد صفحه:"),
        publish_year=label_value(block, "سال انتشار شمسی:"),
        publish_year_gregorian=label_value(block, "سال انتشار میلادی:"),
        volumes=label_value(block, "تعداد جلد:"),
        print_series=label_value(block, "سری چاپ:"),
        stock_status=status,
        stock_reason=stock_reason,
        price=str(price) if price is not None else "",
        image_url=image_url,
    )


_INTRO_HEADING_PREFIXES = ("معرفی کتاب", "معرفی اثر", "درباره کتاب", "خلاصه کتاب", "خلاصه داستان", "معرفی")
_BIO_HEADING_BLOCKLIST = ("درباره نویسنده", "درباره مترجم", "نظرات", "دیدگاه", "سایر آثار", "مشخصات")


def _extract_clean_block_text(node) -> str:
    if node is None:
        return ""
    clone = make_soup(str(node))
    for unwanted in clone.select("script, style, iframe, button, noscript, img, figure"):
        unwanted.decompose()
    for tag in clone.select("p, div, li, br, blockquote, h2, h3, h4"):
        tag.insert_before("\n")
        tag.insert_after("\n")
    pieces = clone.get_text().splitlines()
    return "\n".join(piece for line in pieces if (piece := clean_text(line)))[:20000]


def _is_author_bio_section(section) -> bool:
    if section.select_one('img[src*="/ProfileImages/"]'):
        return True
    heading = section.find(re.compile(r"^h[1-6]$"))
    if heading is not None:
        label = clean_text(heading.get_text(" "))
        if any(label.startswith(bad) for bad in _BIO_HEADING_BLOCKLIST):
            return True
        if label.startswith("درباره ") and not label.startswith("درباره کتاب"):
            return True
    return False


def parse_book_intro(soup: BeautifulSoup) -> str:
    """Extract only the work introduction with multi-selector fallback; never author bio."""
    # Strategy 1: Explicit introduction heading inside #section_about
    about_sections = soup.select("#section_about .section")
    for section in about_sections:
        heading = section.find(re.compile(r"^h[1-6]$"))
        if heading is None:
            continue
        label = clean_text(heading.get_text(" "))
        if not any(label.startswith(prefix) for prefix in _INTRO_HEADING_PREFIXES):
            continue
        if _is_author_bio_section(section):
            continue
        body = section.select_one(".card")
        if not body and section.find("p"):
            text = "\n".join(filter(None, (_extract_clean_block_text(p) for p in section.find_all("p"))))[:20000]
        else:
            text = _extract_clean_block_text(body or section.select_one(".text-sm, .text-justify"))
        if text:
            return text

    # Strategy 2: Primary grid column inside #section_about (guarded against author bio)
    primary = soup.select_one("div#section_about > div.grid > div.section.flex:nth-of-type(1)")
    if primary is not None and not _is_author_bio_section(primary):
        body = primary.select_one(".card .text-sm, .card .text-justify, .card")
        text = _extract_clean_block_text(body)
        if len(text) >= 20:
            return text

    # Strategy 3: Semantic fallbacks outside #section_about
    for selector in ('#about-book', '.book-introduction', '[itemprop="description"]'):
        node = soup.select_one(selector)
        if node is None or _is_author_bio_section(node):
            continue
        text = _extract_clean_block_text(node)
        if len(text) >= 20:
            return text
    return ""


def parse_publisher_api_items(payload: dict) -> tuple[dict[str, BookRow], list[dict[str, str]], int | None, int | None]:
    """Parse structured JSON from /brand/filter?Id=<id>&page=<n>&pageSize=100.

    Returns (price_rows_by_code, cards, total_items, page_size).
    Never infers stock availability from priceOffer/discount/flag.
    """
    items = payload.get("items")
    if not isinstance(items, list):
        return {}, [], 0, 0
    total = payload.get("totalItems")
    page_size = payload.get("pageSize")
    if type(total) is not int or total < 0:
        total = None
    if type(page_size) is not int or page_size <= 0:
        page_size = None
    rows: dict[str, BookRow] = {}
    cards: list[dict[str, str]] = []
    seen_counts: dict[str, int] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_id = item.get("id")
        code = str(raw_id).strip() if raw_id is not None else ""
        if not re.fullmatch(r"[0-9]{1,40}", code):
            continue
        seen_counts[code] = seen_counts.get(code, 0) + 1
        title = clean_text(str(item.get("name") or ""))
        if not title:
            continue
        link = extract_site_path(str(item.get("link") or ""), "/book/") or f"/book/{code}"
        author = clean_text(str(item.get("fullName") or ""))
        latin_title = clean_text(str(item.get("englishName") or ""))
        image_url = clean_text(str(item.get("image") or ""))
        cards.append({"code": code, "url": link, "url_id": code, "title": title, "author": author})
        # Use list price ("price"), never discounted "priceOffer".
        raw_price = item.get("price")
        price_int = raw_price if type(raw_price) is int else to_int(str(raw_price or ""))
        price_str = str(price_int) if price_int is not None and 0 < price_int <= 2_147_483_647 else ""
        rows[code] = BookRow(
            code=code,
            title=title,
            latin_title=latin_title,
            author=author,
            price=price_str,
            stock_status="",
            stock_reason="unknown",
            image_url=image_url,
        )
    # Remove inconsistent duplicates within the same response page.
    for code, count in seen_counts.items():
        if count > 1:
            rows.pop(code, None)
    return rows, cards, total, page_size


def parse_book_page(html: str, *, include_description=True) -> list[BookRow]:
    """
    پارس صفحه کتاب.
    هر صفحه می‌تواند چند نسخه/چاپ داشته باشد؛ هر نسخه در یک div با id="p-{code}"
    قرار دارد و همه آن‌ها به‌عنوان ردیف‌های جداگانه برگردانده می‌شوند.
    """
    soup = make_soup(html)

    # دسته‌بندی‌ها/ژانرها در سطح کل صفحه هستند و برای همه نسخه‌ها یکسان‌اند
    genres = "، ".join(
        dict.fromkeys(
            text
            for anchor in soup.select('#section_categories a[href*="/tag/"]')
            if (text := clean_text(anchor.get_text(" ")))
        )
    )

    version_blocks = []
    for block in soup.find_all("div", id=re.compile(r"^p-\d+$")):
        # فقط بلوک‌هایی که واقعاً بخش یک نسخه هستند
        if block.find("h2") is None and block.select_one(".wrapper-product-acts") is None:
            continue
        version_blocks.append(block)

    rows: list[BookRow] = []
    for block in version_blocks:
        row = extract_version(block, genres)
        if row.code:
            rows.append(row)

    # حالت پشتیبان: اگر ساختار صفحه تغییر کرده باشد، کل صفحه را یک نسخه می‌گیریم
    if not rows:
        row = extract_version(soup, genres)
        if row.code:
            rows.append(row)

    description = parse_book_intro(soup) if include_description else ""
    canonical = soup.select_one('link[rel="canonical"][href]')
    work_code = ""
    if canonical:
        address = urlsplit(canonical.get("href", ""))
        match = re.fullmatch(r"/book/([0-9]{1,40})(?:-[^/]+)?/?", address.path)
        if address.hostname in {"www.iranketab.ir", "iranketab.ir"} and match:
            candidate = match.group(1)
            row_codes = {row.code for row in rows}
            if candidate in row_codes or (rows and soup.find("div", id=re.compile(r"^p-\d+$")) is not None):
                work_code = candidate
    for row in rows:
        row.description = description
        row.source_work_code = work_code
    return rows


# ─────────────────────────────────────────────────────────────────────────────
# ذخیره‌سازی CSV و وضعیت اجرا
# ─────────────────────────────────────────────────────────────────────────────

class CsvStore:
    """نگهداری ردیف‌ها در حافظه و ذخیره اتمیک دوره‌ای در فایل CSV."""

    def __init__(self, path: Path, logger: logging.Logger) -> None:
        self.path = path
        self.log = logger
        self.rows: dict[str, dict[str, str]] = {}
        self._dirty = 0
        self.pending = {}
        self.journal = path.with_suffix(".pending.jsonl")

    def load(self) -> None:
        self._read_snapshot()
        if self.journal.exists():
            with self.journal.open(encoding="utf-8") as handle:
                for line in handle:
                    if not line.endswith("\n"):
                        self.log.warning("آخرین ردیف ناقص بود و دوباره دریافت می‌شود.")
                        break
                    row = json.loads(line)
                    self.rows[row["کد کتاب"]] = row
            if self.rows:
                self.save(force=True)
            else:
                self.journal.unlink(missing_ok=True)

    def _read_snapshot(self) -> None:
        if not self.path.exists():
            return
        try:
            with self.path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                for raw in reader:
                    code = clean_text(raw.get("کد کتاب") or "")
                    if not code:
                        continue
                    # اطمینان از وجود همه ستون‌ها
                    row = {column: clean_text(raw.get(column) or "") for column in CSV_COLUMNS}
                    row["معرفی کتاب"] = (raw.get("معرفی کتاب") or "").strip()
                    row["کد کتاب"] = code
                    self.rows[code] = row
            self.log.info("CSV قبلی خوانده شد: %d ردیف", len(self.rows))
        except (OSError, csv.Error) as exc:
            self.log.error("خواندن CSV قبلی ناموفق بود (%s)؛ از صفر شروع می‌شود", exc)

    def __contains__(self, code: str) -> bool:
        return code in self.rows

    def get(self, code: str) -> Optional[dict[str, str]]:
        return self.rows.get(code)

    def upsert(self, row: dict[str, str]) -> None:
        # در dict پایتون، جایگزینی کلید موجود ترتیب قبلی را حفظ می‌کند
        self.rows[row["کد کتاب"]] = row
        self.pending[row["کد کتاب"]] = row
        self._dirty += 1

    def save(self, force: bool = False) -> None:
        if not force and self._dirty < SAVE_EVERY:
            return
        if not self.rows:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not force:
            with self.journal.open("a", encoding="utf-8") as handle:
                for item in self.pending.values():
                    handle.write(json.dumps(item, ensure_ascii=False) + "\n")
            self.pending.clear()
            self._dirty = 0
            return
        temp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        try:
            with temp_path.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.DictWriter(
                    handle, fieldnames=CSV_COLUMNS, extrasaction="ignore"
                )
                writer.writeheader()
                writer.writerows(self.rows.values())
            os.replace(temp_path, self.path)
            self.journal.unlink(missing_ok=True)
            self.pending.clear()
            self._dirty = 0
            self.log.debug("CSV ذخیره شد (%d ردیف)", len(self.rows))
        except OSError as exc:
            self.log.error("ذخیره CSV ناموفق بود: %s", exc)
            raise


class StateStore:
    """ثبت ناشرهای تکمیل‌شده برای ادامه سریع‌تر اجرای قطع‌شده."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.done: set[str] = set()

    def load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.done = set(data.get("done_publishers", []))
        except (OSError, ValueError):
            self.done = set()

    def mark_done(self, key: str) -> None:
        self.done.add(key)
        self.save()

    def save(self) -> None:
        payload = {
            "done_publishers": sorted(self.done),
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = self.path.with_suffix(self.path.suffix + ".tmp")
            temp_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.replace(temp_path, self.path)
        except OSError:
            pass


# ─────────────────────────────────────────────────────────────────────────────
# منطق اصلی اسکرپ
# ─────────────────────────────────────────────────────────────────────────────

class Scraper:
    """هماهنگ‌کننده اجرای اسکرپ: ناشرها ← صفحه‌بندی ← صفحه کتاب ← CSV و عکس."""

    def __init__(self, args: argparse.Namespace, logger: logging.Logger) -> None:
        self.args = args
        self.log = logger
        self.base_dir = Path(args.base_dir)

        # مسیرها (هر کدام نبود، از base_dir ساخته می‌شود)
        self.publishers_file = (
            Path(args.publishers_file) if args.publishers_file else self.base_dir / "publishers.json"
        )
        self.csv_file = Path(args.csv_file) if args.csv_file else self.base_dir / "csv" / "books.csv"
        self.images_dir = (
            Path(args.images_dir) if args.images_dir else self.base_dir / "images"
        )
        self.log_file = Path(args.log_file) if args.log_file else self.base_dir / "log.txt"
        self.state_file = (
            Path(args.state_file) if args.state_file else self.base_dir / "state.json"
        )

        self.client = HttpClient(
            base_url=args.base_url,
            delay=args.delay,
            timeout=args.timeout,
            retries=args.retries,
            logger=logger,
            proxy=args.proxy,
        )
        self.csv_store = CsvStore(self.csv_file, logger)
        self.state_store = StateStore(self.state_file)
        self.discounts: Optional[DiscountIndex] = None
        self.publishers: list[dict[str, Any]] = []
        # نسخه‌هایی که در همین اجرا پردازش شده‌اند تا کار تکراری انجام نشود
        self.processed_codes: set[str] = set()
        self.image_attempts: dict[str, int] = {}
        self.crawl_publishers: dict[str, dict[str, Any]] = {}
        self._current_seen_codes: set[str] = set()

        # آمار نهایی
        self.stats = {
            "new": 0,
            "updated": 0,
            "skipped": 0,
            "errors": 0,
            "images": 0,
        }

    # ------------------------------------------------------------- آماده‌سازی
    def load_inputs(self) -> None:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        if not self.publishers_file.exists():
            raise FileNotFoundError(f"فایل انتشارات پیدا نشد: {self.publishers_file}")

        data = read_publishers(self.publishers_file)
        if not isinstance(data, list):
            raise ValueError("ساختار publishers.json باید یک لیست باشد")

        self.publishers = [item for item in data if isinstance(item, dict)]
        self.log.info("تعداد انتشارات ورودی: %d", len(self.publishers))

        self.approved_publishers = {normalize_publisher_name(p["name"]) for p in self.publishers} - {""}
        self.discounts = DiscountIndex(self.publishers)
        self.publisher_names = PublisherNames(self.publishers)
        self.reported_publisher_names = set()
        self.csv_store.load()
        self.state_store.load()

        if self.args.only_publisher:
            queries = [query.casefold() for query in self.args.only_publisher]
            self.publishers = [
                item
                for item in self.publishers
                if any(
                    query in str(item.get("name") or "").casefold()
                    or query in str(item.get("slug") or "").casefold()
                    or query == str(item.get("number") or "")
                    for query in queries
                )
            ]
            self.log.info("پس از فیلتر --only-publisher: %d ناشر", len(self.publishers))

        if self.args.only_number:
            numbers = {str(number).strip() for number in self.args.only_number}
            self.publishers = [
                item
                for item in self.publishers
                if str(item.get("number") or "").strip() in numbers
            ]
            self.log.info("پس از فیلتر --only-number: %d ناشر", len(self.publishers))

    # ------------------------------------------------------------------- ناشر
    def publisher_url(self, publisher: dict[str, Any]) -> str:
        slug = str(publisher.get("slug") or "").strip()
        number = str(publisher.get("number") or "").strip()
        if slug and number and not slug.startswith(number + "-"):
            slug = f"{number}-{slug}"
        if not slug:
            slug = number
        return f"{self.client.base_url}/publisher/{quote(slug, safe='')}"

    def collect_cards(self, publisher: dict[str, Any]) -> tuple[list[dict[str, str]], bool]:
        """
        همه کارت‌های کتاب ناشر با عبور از صفحه‌بندی داخلی سایت.

        سایت فعلی پارامتر صفحه را «page» می‌فرستد، اما نسخه‌های قدیمی‌تر «p»
        بودند؛ هر دو امتحان می‌شوند تا تغییرات آینده هم پوشش داده شود.
        خروجی دوم مشخص می‌کند آیا همه صفحات با موفقیت پیمایش شدند یا نه.
        """
        url = self.publisher_url(publisher)
        number = str(publisher.get("number") or "").strip()
        html = self.client.get_html(url)
        soup = make_soup(html)

        cards = parse_publisher_cards(soup)
        last_page = parse_last_page(soup)
        self.log.debug(
            "ناشر %s: %d کارت در صفحه اول، %d صفحه",
            publisher.get("name"), len(cards), last_page,
        )

        complete = True
        page = 2
        # For bounded runs, stop paging once enough cards have been collected.
        max_books = self.args.max_books
        while page <= last_page and (max_books is None or len(cards) < max_books):
            known = {card["code"] for card in cards}
            fresh: list[dict[str, str]] = []

            # ۱) تلاش با API صفحه‌بندی؛ پارامتر جدید «page» و قدیمی «p»
            for param in ("page", "p"):
                try:
                    response = self.client.get(
                        f"{self.client.base_url}/brand/filter",
                        params={param: page, "Id": number},
                        ajax=True,
                    )
                    try:
                        payload = response.json()
                    except ValueError:
                        payload = {"html": response.text}
                    if isinstance(payload, dict) and payload.get("isSuccess") is False:
                        raise ValueError(payload.get("errorMessage") or "پاسخ ناموفق")
                    fragment = payload.get("html") if isinstance(payload, dict) else None
                    candidates = []
                    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
                        _, candidates, _, _ = parse_publisher_api_items(payload)
                    if not candidates and fragment:
                        candidates = parse_publisher_cards(make_soup(fragment))
                    if not candidates:
                        raise ValueError("پاسخ صفحه‌بندی خالی بود")
                except (requests.RequestException, ValueError) as exc:
                    self.log.debug(
                        "صفحه‌بندی AJAX با پارامتر %s صفحه %d ناموفق: %s", param, page, exc
                    )
                    continue

                fresh = [card for card in candidates if card["code"] not in known]
                if fresh:
                    if param != "page":
                        self.log.info(
                            "صفحه‌بندی ناشر %s با پارامتر قدیمی «%s» انجام شد",
                            publisher.get("name"), param,
                        )
                    break

            # ۲) پشتیبان: درخواست مستقیم صفحه ناشر با پارامتر صفحه
            if not fresh:
                for param in ("page", "p"):
                    try:
                        page_html = self.client.get_html(url, params={param: page})
                    except requests.RequestException as exc:
                        self.log.debug(
                            "دریافت مستقیم صفحه %d ناشر %s ناموفق: %s", page, publisher.get("name"), exc
                        )
                        continue
                    candidates = parse_publisher_cards(make_soup(page_html))
                    fresh = [card for card in candidates if card["code"] not in known]
                    if fresh:
                        break

            if not fresh:
                self.log.warning(
                    "صفحه %d ناشر %s کتاب جدیدی نداشت؛ صفحه‌بندی ناتمام ماند",
                    page, publisher.get("name"),
                )
                complete = False
                break

            cards.extend(fresh)
            page += 1

        # حذف تکراری‌ها با حفظ ترتیب
        unique: dict[str, dict[str, str]] = {}
        for card in cards:
            unique.setdefault(card["code"], card)
        return list(unique.values()), complete

    # -------------------------------------------------------------- کتاب‌ها
    def book_url(self, card: dict[str, str]) -> str:
        return urljoin(self.client.base_url + "/", card["url"].lstrip("/"))

    def is_done(self, code: str) -> bool:
        """آیا این نسخه قبلاً پردازش شده است؟ (با بررسی وجود عکس)"""
        if code not in self.csv_store:
            return False
        if self.args.no_images:
            return True
        row = self.csv_store.get(code) or {}
        saved_path = row.get("مسیر عکس") or ""
        if saved_path and Path(saved_path).exists():
            return True
        return (self.images_dir / f"{code}.jpg").exists()

    def process_book_page(self, url: str) -> list[BookRow]:
        html = self.client.get_html(url)
        rows = parse_book_page(html)
        if not rows:
            self.log.warning("هیچ نسخه‌ای در صفحه %s پیدا نشد (ساختار صفحه تغییر کرده؟)", url)
        return rows

    def handle_row(self, row: BookRow) -> None:
        """به‌روزرسانی CSV و دانلود عکس برای یک نسخه."""
        if not row.code:
            return
        for number, name in row.publisher_links:
            change = self.publisher_names.difference(number, name)
            if change and (number, *change) not in self.reported_publisher_names:
                self.reported_publisher_names.add((number, *change))
                self.log.warning("تغییر نام ناشر %s · نام فهرست «%s» · نام ایران‌کتاب «%s»", number, *change)
        if normalize_publisher_name(row.publisher) not in self.approved_publishers:
            self.stats["skipped"] += 1
            return
        if row.code in self.processed_codes:
            return
        if is_signed_edition(row.title, row.code):
            self.log.debug("نسخه امضاشده رد شد: %s", row.code)
            self.processed_codes.add(row.code)
            return

        existed = row.code in self.csv_store

        # درصد تخفیف بر اساس ناشر همان نسخه
        discount = self.discounts.lookup(row.publisher) if self.discounts else None
        row.discount = DiscountIndex.format_discount(discount)

        # Resumption: ردیف موجود با وضعیت/قیمت تازه به‌روزرسانی می‌شود و
        # اگر عکسش گم شده باشد تکمیل می‌شود (نه فقط کتاب‌های تازه).
        if existed and not self.args.force:
            self.ensure_image(row)
            stored = self.csv_store.get(row.code)
            if stored is not None:
                fresh = row.to_csv_row()
                if not fresh.get("مسیر عکس") and stored.get("مسیر عکس"):
                    fresh["مسیر عکس"] = stored["مسیر عکس"]
                changed = fresh != stored
                stored.update(fresh)
                self.csv_store.upsert(stored)
                self.stats["updated" if changed else "skipped"] += 1
            else:
                self.stats["skipped"] += 1
            if not self.args.no_images and not row.image_path:
                self.stats["missing_images"] = self.stats.get("missing_images", 0) + 1
            self.processed_codes.add(row.code)
            self._current_seen_codes.add(row.code)
            return

        self.ensure_image(row)
        if not self.args.no_images and not row.image_path:
            self.log.warning("جلد دریافت نشد: %s", row.code)
            self.stats["missing_images"] = self.stats.get("missing_images", 0) + 1

        existed = row.code in self.csv_store
        self.csv_store.upsert(row.to_csv_row())
        self.processed_codes.add(row.code)
        self._current_seen_codes.add(row.code)
        self.stats["updated" if existed else "new"] += 1

    def ensure_image(self, row: BookRow) -> bool:
        """دانلود عکس جلد فقط اگر فایل آن هنوز وجود نداشته باشد."""
        if self.args.no_images or not row.image_url:
            return False
        image_path = self.images_dir / f"{row.code}.jpg"
        if image_path.exists():
            row.image_path = str(image_path)
            return False
        ok = False
        url = urljoin(self.client.base_url + "/", row.image_url)
        while self.image_attempts.get(row.code, 0) < 3 and not ok:
            self.image_attempts[row.code] = self.image_attempts.get(row.code, 0) + 1
            ok = self.client.download_image(url, image_path)
            if not ok and self.image_attempts[row.code] < 3:
                time.sleep(min(30, max(2.0, self.client.delay) * 2 ** (self.image_attempts[row.code] - 1)))
        if ok:
            row.image_path = str(image_path)
            self.stats["images"] += 1
        return ok

    def run_publisher(self, publisher: dict[str, Any]) -> tuple[bool, int]:
        """پردازش یک ناشر؛ (آیا همه صفحات پیمایش شد، تعداد خطاها) برمی‌گرداند."""
        errors = 0
        self._current_seen_codes = set()
        try:
            cards, complete = self.collect_cards(publisher)
        except requests.RequestException as exc:
            self.log.error("دریافت صفحه ناشر %s ناموفق بود: %s", publisher.get("name"), exc)
            self.crawl_publishers[str(publisher.get("name") or "")] = {
                "complete": False, "seen_codes": [], "errors": 1,
            }
            return False, 1

        if self.args.max_books is not None and len(cards) > self.args.max_books:
            cards = cards[: max(0, self.args.max_books)]
            complete = False  # ناشر کامل پردازش نشده؛ در state ثبت نشود

        detail_cache: dict[str, list[BookRow]] = {}
        progress = tqdm(
            cards,
            desc=str(publisher.get("name") or "")[:30],
            unit="کتاب",
            leave=False,
            dynamic_ncols=True,
        )
        missing_before = self.stats.get("missing_images", 0)
        for card in progress:
            try:
                if not self.args.force and self.is_done(card["code"]):
                    self._current_seen_codes.add(card["code"])
                    self.stats["skipped"] += 1
                    continue

                url = self.book_url(card)
                if url not in detail_cache:
                    detail_cache[url] = self.process_book_page(url)

                # فقط نسخه‌ای را ثبت می‌کنیم که کارت به آن اشاره دارد؛ اما
                # نسخه‌های دیگر همان صفحه هم (اگر جدید باشند) ثبت می‌شوند.
                for row in detail_cache[url]:
                    self.handle_row(row)

                self.csv_store.save()
            except requests.RequestException as exc:
                errors += 1
                self.stats["errors"] += 1
                self.log.error(
                    "خطا در کتاب %s (%s): %s", card.get("code"), card.get("url"), exc
                )
            except Exception as exc:  # جلوگیری از توقف کل اجرا به‌خاطر یک کتاب
                errors += 1
                self.stats["errors"] += 1
                self.log.exception(
                    "خطای پیش‌بینی‌نشده در کتاب %s: %s", card.get("code"), exc
                )

        self.csv_store.save(force=True)
        missing_delta = self.stats.get("missing_images", 0) - missing_before
        self.crawl_publishers[str(publisher.get("name") or "")] = {
            "complete": bool(complete and errors == 0),
            "seen_codes": sorted(self._current_seen_codes),
            "errors": errors,
            "missing_images": missing_delta,
        }
        return complete, errors + missing_delta

    # ------------------------------------------------------------------- اجرا
    def run(self) -> None:
        self.load_inputs()
        started = time.monotonic()

        pending = [
            publisher
            for publisher in self.publishers
            if self.args.force
            or str(publisher.get("slug") or publisher.get("number")) not in self.state_store.done
        ]
        if self.args.max_publishers is not None:
            pending = pending[: max(0, self.args.max_publishers)]
        skipped_publishers = len(self.publishers) - len(pending)
        if skipped_publishers:
            self.log.info(
                "%d ناشر قبلاً کامل شده بود و رد شد (برای اجرای مجدد: --force)",
                skipped_publishers,
            )

        if self.args.count_only:
            self.run_count_only(pending)
            return

        bar = tqdm(pending, desc="ناشرها", unit="ناشر", dynamic_ncols=True)
        for publisher in bar:
            key = str(publisher.get("slug") or publisher.get("number"))
            bar.set_postfix_str(str(publisher.get("name") or "")[:30])
            complete, errors = self.run_publisher(publisher)
            if complete and errors == 0:
                self.state_store.mark_done(key)
            elif errors:
                self.log.warning(
                    "ناشر %s با %d خطا تمام شد؛ در اجرای بعدی دوباره تلاش می‌شود",
                    publisher.get("name"), errors,
                )
            else:
                self.log.warning(
                    "ناشر %s کامل پیمایش نشد و در state ثبت نمی‌شود؛ اجرای بعدی ادامه می‌دهد",
                    publisher.get("name"),
                )

        self.csv_store.save(force=True)
        self.write_crawl_report()
        elapsed = time.monotonic() - started
        self.print_summary(elapsed)

    def write_crawl_report(self) -> None:
        rows = list(self.csv_store.rows.values())
        unknown = sum(
            1 for row in rows if row.get("وضعیت موجودی") not in {"موجود", "ناموجود"}
        )
        payload = {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "publishers": self.crawl_publishers,
            "stats": {**self.stats, "total_rows": len(rows), "unknown_stock": unknown},
        }
        path = self.base_dir / "crawl-report.json"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            self.log.error("ذخیره گزارش پیمایش ناموفق بود (%s): %s", path, exc)

    def run_count_only(self, publishers: list[dict[str, Any]]) -> None:
        """فقط تعداد کتاب‌های هر ناشر را می‌شمارد؛ چیزی ذخیره یا دانلود نمی‌شود."""
        bar = tqdm(publishers, desc="شمارش", unit="ناشر", dynamic_ncols=True)
        total = 0
        for publisher in bar:
            name = str(publisher.get("name") or "")
            bar.set_postfix_str(name[:30])
            try:
                cards, complete = self.collect_cards(publisher)
            except requests.RequestException as exc:
                print(f"{name}: خطا -> {exc}")
                self.log.error("شمارش ناشر %s ناموفق بود: %s", name, exc)
                continue
            status = "کامل" if complete else "ناقص"
            total += len(cards)
            print(f"{name}: {len(cards)} کتاب ({status})")
            self.log.info("شمارش ناشر %s: %d کتاب (%s)", name, len(cards), status)
        print(f"جمع کل: {total} کتاب")

    def print_summary(self, elapsed: float) -> None:
        lines = [
            "─" * 60,
            "خلاصه اجرا",
            f"  کتاب‌های جدید       : {self.stats['new']}",
            f"  به‌روزرسانی‌شده      : {self.stats['updated']}",
            f"  ردشده (قبلاً موجود) : {self.stats['skipped']}",
            f"  خطاها               : {self.stats['errors']}",
            f"  عکس‌های دانلودشده    : {self.stats['images']}",
            f"  درخواست‌های HTTP     : {self.client.request_count}",
            f"  مدت اجرا            : {elapsed:,.0f} ثانیه",
            "─" * 60,
        ]
        for line in lines:
            print(line)
            self.log.info(line)


# ─────────────────────────────────────────────────────────────────────────────
# ورودی خط فرمان
# ─────────────────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="اسکرپر کتاب‌های انتشارات از سایت ایران‌کتاب",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--base-dir", default=r"C:\iranketab_data", help="پوشه اصلی داده‌ها")
    parser.add_argument("--publishers-file", default=None, help="مسیر publishers.json")
    parser.add_argument("--csv-file", default=None, help="مسیر فایل خروجی CSV")
    parser.add_argument("--images-dir", default=None, help="پوشه ذخیره عکس جلدها")
    parser.add_argument("--log-file", default=None, help="مسیر فایل لاگ")
    parser.add_argument("--state-file", default=None, help="مسیر فایل وضعیت (Resume)")
    parser.add_argument("--base-url", default=BASE_URL, help="آدرس پایه سایت")
    parser.add_argument(
        "--proxy", default=None, metavar="URL",
        help="پروکسی اختیاری (مثلاً http://127.0.0.1:8080)؛ پیش‌فرض بدون پروکسی",
    )
    parser.add_argument("--delay", type=float, default=2.0, help="تأخیر بین درخواست‌ها (ثانیه)")
    parser.add_argument("--timeout", type=int, default=30, help="تایم‌اوت هر درخواست (ثانیه)")
    parser.add_argument("--retries", type=int, default=3, help="تعداد تلاش برای هر درخواست")
    parser.add_argument(
        "--force", action="store_true",
        help="پردازش مجدد کتاب‌ها و ناشرهای موجود (به‌روزرسانی اجباری)",
    )
    parser.add_argument(
        "--only-publisher", action="append", default=None, metavar="NAME",
        help="فقط ناشرهایی که نام/اسلاگ/شماره‌شان شامل این مقدار است (قابل تکرار)",
    )
    parser.add_argument(
        "--only-number", action="append", default=None, metavar="NUM",
        help="فقط ناشرهایی با این شماره دقیق (قابل تکرار؛ جایگزین امن برای نام فارسی)",
    )
    parser.add_argument("--max-publishers", type=int, default=None, help="حداکثر تعداد ناشر")
    parser.add_argument(
        "--max-books", type=int, default=None,
        help="حداکثر تعداد کتاب در هر ناشر (برای تست سریع؛ ناشر کامل ثبت نمی‌شود)",
    )
    parser.add_argument("--no-images", action="store_true", help="دانلود عکس جلد انجام نشود")
    parser.add_argument(
        "--count-only", action="store_true",
        help="فقط تعداد کتاب‌های هر ناشر را بشمار و خارج شو (بدون ذخیره و دانلود)",
    )
    parser.add_argument("--verbose", action="store_true", help="نمایش جزئیات بیشتر در کنسول")
    return parser


def setup_logging(log_file: Path, verbose: bool) -> logging.Logger:
    """لاگ هم در فایل و هم در کنسول (کنسول فقط هشدارها/اطلاعات مهم)."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    logger.propagate = False

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(message)s", "%Y-%m-%d %H:%M:%S"
    )

    log_file.parent.mkdir(parents=True, exist_ok=True)
    file_handler = logging.FileHandler(log_file, encoding="utf-8-sig")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.INFO if verbose else logging.WARNING)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    return logger


def main(argv: Optional[list[str]] = None) -> int:
    # اطمینان از پشتیبانی کنسول ویندوز از فارسی
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass

    args = build_parser().parse_args(argv)
    base_dir = Path(args.base_dir)
    log_file = Path(args.log_file) if args.log_file else base_dir / "log.txt"
    logger = setup_logging(log_file, args.verbose)

    logger.info("شروع اجرا در %s", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    scraper = Scraper(args, logger)
    try:
        scraper.run()
        return 0
    except KeyboardInterrupt:
        scraper.csv_store.save(force=True)
        logger.warning("اجرا با Ctrl+C متوقف شد؛ داده‌های فعلی ذخیره شدند")
        return 130
    except Exception as exc:
        scraper.csv_store.save(force=True)
        logger.exception("خطای مرگبار: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

