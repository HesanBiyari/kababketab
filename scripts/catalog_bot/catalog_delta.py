import csv
from pathlib import Path

PRICE_AND_STATUS = ("قیمت پشت جلد (تومان)", "قیمت با تخفیف", "وضعیت موجودی")


def read_baseline(path):
    files = sorted(path.glob("part-*.csv")) if path.is_dir() else [path]
    if not files:
        raise ValueError("در پوشهٔ مبنا هیچ بستهٔ CSV پیدا نشد.")
    known = {}
    for file in files:
        with file.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if "کد کتاب" not in (reader.fieldnames or []):
                raise ValueError(f"ستون کد کتاب در فایل مبنا نیست: {file.name}")
            for row in reader:
                code = (row.get("کد کتاب") or "").strip()
                if not code:
                    continue
                previous = known.setdefault(code, {})
                for field in PRICE_AND_STATUS:
                    value = (row.get(field) or "").strip()
                    if value:
                        previous[field] = value
    return known


def price_or_status_changed(row, previous):
    return any(
        (value := (row.get(field) or "").strip()) not in {"", "نامشخص"}
        and value != previous.get(field)
        for field in PRICE_AND_STATUS
    )
