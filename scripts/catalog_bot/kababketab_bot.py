import argparse
import csv
from publisher_catalog import read_publishers
from edition_filter import is_signed_edition
from admin_upload import upload
from catalog_delta import price_or_status_changed, read_baseline
from requests import RequestException
import re
import subprocess
import sys
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile


SOURCE = Path(__file__).resolve().parent
PRICE_COLUMNS = ["کد کتاب", "شابک", "قیمت پشت جلد (تومان)", "وضعیت موجودی"]


def package(run, destination, price_only=False, *, preserve_store_stock=False, baseline=None):
    known = read_baseline(baseline) if baseline else None
    destination.mkdir(parents=True, exist_ok=False)
    with (run / "csv/books.csv").open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        columns = PRICE_COLUMNS.copy() if price_only else [field for field in reader.fieldnames if field not in {"مسیر عکس", "قیمت با تخفیف", "sale_price"}]
        if preserve_store_stock:
            columns = [field for field in columns if field != "وضعیت موجودی"]
        rows = list(reader)
    eligible = [row for row in rows if not is_signed_edition(row.get("نام کتاب", ""))]
    if len(eligible) != len(rows):
        print(f"نسخهٔ امضاشده حذف‌شده از بسته: {len(rows) - len(eligible)}")
    rows = eligible
    if not price_only:
        skipped = [row for row in rows if not (row.get(PRICE_COLUMNS[2]) or "").strip().isdecimal()
                   or int(row[PRICE_COLUMNS[2]]) == 0]
        if skipped:
            (destination / "missing-prices.txt").write_text(
                "\n".join(row.get("کد کتاب", "") for row in skipped), encoding="utf-8"
            )
            print(f"ردیف بدون قیمت معتبر: {len(skipped)}")
            rows = [row for row in rows if (row.get(PRICE_COLUMNS[2]) or "").strip().isdecimal()
                    and int(row[PRICE_COLUMNS[2]]) > 0]
    for row in rows:
        price = (row.get(PRICE_COLUMNS[2]) or "").strip()
        if not price.isdecimal() or int(price) == 0:
            row[PRICE_COLUMNS[2]] = ""
            if row.get(PRICE_COLUMNS[3]) == "موجود":
                row[PRICE_COLUMNS[3]] = ""

    for row in rows:
        row.pop("قیمت با تخفیف", None)
    if known is not None and price_only:
        original_count = len(rows)
        rows = [row for row in rows if row["کد کتاب"] in known
                and price_or_status_changed(row, known[row["کد کتاب"]])]
        print(f"ردیف‌های دارای تغییر قیمت یا وضعیت: {len(rows)} از {original_count}")
        if not rows:
            print("تغییری برای ارسال وجود ندارد.")
            return
    if not rows:
        raise ValueError("CSV هیچ ردیف کتابی ندارد.")

    batch = []
    batch_bytes = 0
    part = 0
    image_count = 0
    missing_covers = []
    for row in [*rows, None]:
        image = None
        if row and not price_only and (known is None or row["کد کتاب"] not in known) and re.fullmatch(r"[0-9]{1,40}", row["کد کتاب"]):
            candidate = run / "images" / (row["کد کتاب"] + ".jpg")
            if candidate.is_file() and candidate.stat().st_size <= 5 * 1024 * 1024:
                image = candidate
        if row and not price_only and image is None and (known is None or row["کد کتاب"] not in known):
            missing_covers.append(row.get("کد کتاب", ""))
        size = image.stat().st_size if image else 0
        if batch and (row is None or len(batch) == 400 or batch_bytes + size > 90 * 1024 * 1024):
            part += 1
            prefix = f"part-{part:03}"
            with (destination / f"{prefix}.csv").open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(book for book, _ in batch)
            if batch_bytes:
                with ZipFile(destination / f"{prefix}-covers.zip", "w", ZIP_STORED) as archive:
                    for _, cover in batch:
                        if cover:
                            archive.write(cover, cover.name)
                            image_count += 1
            batch, batch_bytes = [], 0
        if row is not None:
            batch.append((row, image))
            batch_bytes += size
    print(f"ردیف: {len(rows)} | جلد: {image_count} | بسته: {part}")
    if missing_covers:
        (destination / "missing-covers.txt").write_text("\n".join(missing_covers), encoding="utf-8")
        print(f"جلد جاافتاده: {len(missing_covers)}")
    print(destination)


def run_menu():
    from datetime import datetime

    print("1. بسته‌بندی خروجی فعلی\n2. دریافت کامل مشخصات و عکس\n3. دریافت قیمت و موجودی\n4. فرستادن بسته‌ها به پنل سایت اصلی")
    mode = input("شمارهٔ گزینه: ").strip()
    if mode == "4":
        directory = input("مسیر پوشهٔ بسته‌های CSV و ZIP: ").strip().strip(chr(34))
        if not directory:
            raise ValueError("مسیر پوشهٔ بسته‌ها لازم است.")
        task = input("۱ / 1 اطلاعات کامل و جلد | ۲ / 2 فقط قیمت و موجودی: ").strip()
        if task not in {"1", "2", "۱", "۲"}:
            raise ValueError("نوع ارسال را مشخص کنید.")
        upload(Path(directory), mode="price_stock" if task in {"2", "۲"} else "full")
        return
    if mode not in {"1", "2", "3"}:
        raise ValueError("گزینهٔ نامعتبر")
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    jobs = SOURCE / "jobs"
    if mode == "1":
        package(SOURCE, jobs / f"upload-{timestamp}")
        return

    publisher_csv = SOURCE / "publishers.csv"
    default_file = publisher_csv if publisher_csv.is_file() else SOURCE / "publishers.json"
    supplied = input(f"مسیر فهرست ناشران [{default_file.name}]: ").strip().strip(chr(34))
    publisher_file = Path(supplied).resolve() if supplied else default_file
    publishers = read_publishers(publisher_file)
    query = input("برای جست‌وجوی شمارهٔ ناشر، بخشی از نام ناشر را بنویس (اختیاری): ").strip()
    if query:
        for publisher in publishers:
            if query in publisher["name"]:
                print(publisher["number"], publisher["name"])
    selection = input("شمارهٔ ناشرها یا all برای همهٔ ناشران فهرست: ").strip()
    numbers = [] if selection.lower() in {"all", "همه"} else re.split(r"[,،\s]+", selection)
    valid = {str(publisher["number"]) for publisher in publishers}
    if not all(number in valid for number in numbers):
        raise ValueError("همهٔ شماره‌ها باید در فهرست باشند.")
    label = input(f"نام پوشهٔ اجرا برای ادامهٔ قبلی، یا Enter برای اجرای تازه [{timestamp}]: ").strip() or timestamp
    if not re.fullmatch(r"[A-Za-z0-9_-]+", label):
        raise ValueError("نام پوشه باید فقط شامل حروف انگلیسی، عدد، خط تیره یا زیرخط باشد.")
    baseline_input = input("مسیر آخرین CSV یا پوشهٔ بسته‌های ثبت‌شده (اختیاری): ").strip().strip(chr(34))
    baseline = Path(baseline_input) if baseline_input else None
    price_only = mode == "3"
    run = jobs / (("price-" if price_only else "full-") + label)
    command = [sys.executable, str(SOURCE / "scraper.py"), "--base-dir", str(run),
               "--publishers-file", str(publisher_file), "--verbose"]
    for number in dict.fromkeys(numbers):
        command.extend(["--only-number", number])
    if price_only:
        command.extend(["--no-images", "--force"])
    result = subprocess.run(command, check=False)
    if (run / "csv/books.csv").is_file():
        package(run, run / ("upload-" + timestamp), price_only, baseline=baseline)
    if result.returncode:
        print("بات متوقف شد یا خطا داشت. قبل از آپلود خروجی جزئی، گزارش log.txt را بررسی کن.")
    else:
        print("گزارش log.txt را برای خطاها یا ناشرهای ناقص بررسی کن.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--package", nargs=2, type=Path, metavar=("SOURCE", "DESTINATION"))
    parser.add_argument("--preserve-store-stock", action="store_true")
    parser.add_argument("--upload", type=Path, metavar="PACKAGE_DIR")
    parser.add_argument("--check-upload", type=Path, metavar="PACKAGE_DIR")
    parser.add_argument("--mode", choices=("full", "price_stock"), default="full")
    parser.add_argument("--baseline", type=Path, help="آخرین CSV یا پوشهٔ خروجی موفق")
    args = parser.parse_args()
    try:
        if args.upload or args.check_upload:
            upload(args.upload or args.check_upload, only_check=bool(args.check_upload), mode=args.mode)
        elif args.package:
            package(*args.package, price_only=args.mode=="price_stock",
                    preserve_store_stock=args.preserve_store_stock, baseline=args.baseline)
        else:
            run_menu()
    except (OSError, ValueError, KeyError, RequestException) as error:
        print(f"خطا: {error}", file=sys.stderr)
        sys.exit(1)
