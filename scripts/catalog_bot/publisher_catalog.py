import csv
import json
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import unquote, urlsplit

ALIASES = {
    "name": ("name", "نام ناشر", "نام انتشارات", "انتشارات"),
    "slug": ("slug", "url", "link", "لینک", "لینک انتشارات", "لینک صفحه انتشارات"),
    "number": ("number", "id", "شماره", "شماره ناشر"),
    "discount": ("discount", "تخفیف", "درصد تخفیف"),
}


def read_publishers(path):
    if path.suffix.lower() == ".json":
        return json.loads(path.read_text(encoding="utf-8-sig"))
    if path.suffix.lower() != ".csv":
        raise ValueError("فهرست ناشران باید CSV یا JSON باشد.")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        headers = {(value or "").strip().casefold(): value for value in rows.fieldnames or []}
        fields = {key: next((headers[a] for a in aliases if a in headers), None)
                  for key, aliases in ALIASES.items()}
        if not all(fields.values()):
            raise ValueError("CSV ناشران باید چهار ستون name, link (یا slug), number, discount داشته باشد.")
        publishers = []
        seen = set()
        for line, row in enumerate(rows, 2):
            values = {key: (row.get(column) or "").strip() for key, column in fields.items()}
            if not any(values.values()):
                continue
            number = values["number"]
            slug = values["slug"]
            if slug.startswith(("https://", "http://")):
                url = urlsplit(slug)
                if url.hostname not in {"iranketab.ir", "www.iranketab.ir"} or not re.fullmatch(r"/publisher/[^/]+/?", url.path):
                    raise ValueError(f"ردیف {line}: لینک باید صفحهٔ ناشر در ایران‌کتاب باشد.")
                slug = unquote(url.path.rstrip("/").rsplit("/", 1)[-1])
                if slug != number and not slug.startswith(number + "-"):
                    raise ValueError(f"ردیف {line}: شماره با لینک ناشر تطابق ندارد.")
            if not values["name"] or not slug or "/" in slug or not re.fullmatch(r"[0-9]+", number) or number in seen:
                raise ValueError(f"ردیف {line}: نام، شناسه و شمارهٔ یکتای ناشر را بررسی کنید.")
            try:
                discount = Decimal(values["discount"].rstrip("%٪").replace("٫", "."))
                if not discount.is_finite() or not 0 <= discount <= 100:
                    raise InvalidOperation
            except InvalidOperation as error:
                raise ValueError(f"ردیف {line}: تخفیف باید بین صفر و صد باشد.") from error
            seen.add(number)
            publishers.append({**values, "slug": slug, "discount": float(discount)})
    if not publishers:
        raise ValueError("فهرست ناشران خالی است.")
    return publishers
