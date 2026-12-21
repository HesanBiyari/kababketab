import csv
import getpass
import hashlib
import json
from contextlib import ExitStack
from pathlib import Path
from zipfile import ZipFile

import requests
from bs4 import BeautifulSoup

from edition_filter import is_signed_edition

import os
BASE = os.environ.get("KABAB_STORE_URL", "https://kababoketab.com").rstrip("/")
if not BASE.startswith("https://"):
    raise ValueError("نشانی پنل باید HTTPS باشد.")
IMPORT = BASE + "/ehsan/store/books/import-csv/"
LOGIN = BASE + "/ehsan/login/"


def form(session, url, field):
    response = session.get(url, timeout=30, allow_redirects=False)
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError(f"فرم قابل دسترسی نیست: HTTP {response.status_code}")
    return locate_form(response, field)


def locate_form(response, field):
    soup = BeautifulSoup(response.content, "html.parser")
    control = soup.find("input", attrs={"name": field})
    return control.find_parent("form") if control else None


def csrf(node):
    control = node.find("input", attrs={"name": "csrfmiddlewaretoken"}) if node else None
    if not control or not control.get("value"):
        raise ValueError("فرم معتبر جنگو پیدا نشد.")
    return control["value"]


def prepared_batches(directory, mode):
    batches = []
    for path in sorted(directory.glob("part-*.csv")):
        if path.stat().st_size > 20 * 1024**2:
            raise ValueError(f"CSV از سقف حجم بزرگ‌تر است: {path.name}")
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            fields = set(reader.fieldnames or [])
            if fields & {"موجودی", "stock", "قیمت با تخفیف", "sale_price", "قیمت تخفیف خورده"}:
                raise ValueError("بسته را دوباره از بات بسازید؛ فقط وضعیت و قیمت پشت جلد از منبع وارد می‌شوند.")
            if mode == "price_stock" and not {"کد کتاب", "قیمت پشت جلد (تومان)", "وضعیت موجودی"} <= fields:
                raise ValueError("برای قیمت و موجودی، از خروجی گزینهٔ ۳ استفاده کنید.")
            rows = list(reader)
        if not rows or any(is_signed_edition(row.get("نام کتاب", "")) for row in rows):
            raise ValueError(f"بستهٔ خالی یا حاوی نسخهٔ امضاشده: {path.name}")
        covers = path.with_name(path.stem + "-covers.zip")
        count = 0
        if covers.is_file():
            if mode == "price_stock":
                raise ValueError("حالت قیمت و موجودی فایل ZIP نمی‌پذیرد.")
            if covers.stat().st_size > 100 * 1024**2:
                raise ValueError(f"ZIP از سقف حجم بزرگ‌تر است: {covers.name}")
            with ZipFile(covers) as archive:
                files = [member for member in archive.infolist() if not member.is_dir()]
                stems = {Path(member.filename).stem for member in files}
                if len(stems) != len(files) or not stems <= {row["کد کتاب"] for row in rows}:
                    raise ValueError(f"کد جلدها با CSV تطابق ندارد: {covers.name}")
                count = len(files)
        batches.append((path, covers if covers.is_file() else None, count))
    if not batches:
        raise ValueError("هیچ فایل part-*.csv پیدا نشد.")
    return batches


def batch_digest(path, covers):
    parts = []
    for file in (path, covers):
        if file:
            with file.open("rb") as stream:
                parts.append(hashlib.file_digest(stream, "sha256").hexdigest())
    return ":".join(parts)


def upload(directory, *, only_check=False, mode="full"):
    batches = prepared_batches(directory, mode)
    print(f"بسته معتبر: {len(batches)} | جلد: {sum(item[2] for item in batches)}")
    if only_check:
        return
    ledger = directory / "upload-results.jsonl"
    completed = set()
    if ledger.exists():
        completed = {json.loads(line)["digest"] for line in ledger.read_text(encoding="utf-8").splitlines() if line}
    with requests.Session() as session:
        login_page = session.get(LOGIN, timeout=30, allow_redirects=False)
        login_page.raise_for_status()
        soup = BeautifulSoup(login_page.content, "html.parser")
        if soup.select_one("[data-admin-captcha]"):
            raise ValueError("ورود خودکار با کپچای مدیریت در دسترس نیست. بسته را پس از ورود در مرورگر از بخش ورود CSV بارگذاری کنید.")
        token = csrf(locate_form(login_page, "username"))
        username = input("نام کاربری ادمین سایت: ").strip()
        password = getpass.getpass("رمز ادمین سایت: ")
        response = session.post(LOGIN, data={"csrfmiddlewaretoken": token,
                                "username": username, "password": password, "next": "/ehsan/"},
                                headers={"Referer": LOGIN}, timeout=30, allow_redirects=False)
        del password
        response.raise_for_status()
        for path, covers, count in batches:
            digest = mode + ":" + batch_digest(path, covers)
            if digest in completed or (mode == "full" and digest.removeprefix("full:") in completed):
                print(f"قبلاً ثبت شده: {path.name}")
                continue
            token = csrf(form(session, IMPORT, "csv_file"))
            with ExitStack() as stack:
                files = {"csv_file": (path.name, stack.enter_context(path.open("rb")), "text/csv")}
                if covers:
                    files["cover_zip"] = (covers.name, stack.enter_context(covers.open("rb")), "application/zip")
                response = session.post(IMPORT, data={"csrfmiddlewaretoken": token, "import_mode": mode},
                                        files=files, headers={"Referer": IMPORT}, timeout=(15, 150),
                                        allow_redirects=False)
            if response.is_redirect:
                from urllib.parse import urljoin
                if urljoin(IMPORT, response.headers.get("Location", "")) != IMPORT:
                    raise ValueError(f"پاسخ غیرمنتظره پس از ارسال {path.name}. نتیجه را در پنل بررسی کنید.")
                response = session.get(IMPORT, timeout=30, allow_redirects=False)
            response.raise_for_status()
            messages = BeautifulSoup(response.content, "html.parser").select(".messagelist li")
            success = any("ورود CSV انجام شد" in m.get_text(" ", strip=True) for m in messages)
            cover_ok = not covers or any(f"{count} جلد به کتاب" in m.get_text(" ", strip=True)
                                        and "0 عکس کد منطبق نداشت" in m.get_text(" ", strip=True) for m in messages)
            if not success or not cover_ok or any("error" in m.get("class", []) for m in messages):
                raise ValueError(f"ثبت کامل {path.name} تأیید نشد. پیش از تلاش مجدد نتیجه را در پنل بررسی کنید.")
            with ledger.open("a", encoding="utf-8") as log:
                print(json.dumps({"digest": digest, "file": path.name, "covers": count}), file=log)
            print(f"ثبت شد: {path.name} | جلد: {count}")
