from copy import copy
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit
import re

from django.conf import settings
from django.core.files.storage import default_storage
from openpyxl import load_workbook
from openpyxl.drawing.image import Image as SheetImage
from PIL import Image, ImageOps


ORDER_TEMPLATE = Path(__file__).with_name("export_templates") / "orders.xlsx"


def cover_bytes(book):
    prefix = settings.MEDIA_URL.rstrip("/") + "/"
    if not book or not book.cover_url:
        return None
    url = urlsplit(book.cover_url)
    if url.netloc and url.netloc.lower() not in {"kababoketab.ir", "www.kababoketab.ir"}:
        return None
    if not url.path.startswith(prefix):
        return None
    name = url.path[len(prefix):]
    if not re.fullmatch(r"book-covers/[a-f0-9]{64}(?:_[A-Za-z0-9]{7})?\.(?:jpg|webp)", name):
        return None
    try:
        with default_storage.open(name, "rb") as source, Image.open(source) as image:
            if image.width * image.height > 16_000_000:
                return None
            image = ImageOps.exif_transpose(image)
            image.thumbnail((44, 60))
            output = BytesIO()
            image.convert("RGB").save(output, format="JPEG", quality=78)
            return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def insert_cover(sheet, row, book, cache):
    if not book or not book.cover_url:
        sheet.cell(row, 3, "بدون جلد")
        return
    if book.cover_url not in cache:
        cache[book.cover_url] = cover_bytes(book)
    data = cache[book.cover_url]
    if data:
        sheet.add_image(SheetImage(BytesIO(data)), f"C{row}")
    elif book.cover_url.startswith(("https://", "http://")):
        # Keep legacy externally hosted covers accessible without making server-side requests.
        cell = sheet.cell(row, 3, "مشاهدهٔ جلد")
        cell.hyperlink = book.cover_url
        cell.style = "Hyperlink"
    else:
        sheet.cell(row, 3, "جلد در دسترس نیست")


def build_order_workbook(orders):
    workbook = load_workbook(ORDER_TEMPLATE)
    sheet = workbook["Orders"]
    row_styles = [copy(cell._style) for cell in sheet[2]]
    cache = {}
    row = 1
    for order in orders:
        name_parts = order.customer_name.split(maxsplit=1)
        first_name = name_parts[0] if name_parts else ""
        last_name = name_parts[1] if len(name_parts) > 1 else ""
        for item in list(order.items.all()) or [None]:
            row += 1
            sheet.row_dimensions[row].height = 50
            for column, style in enumerate(row_styles, start=1):
                sheet.cell(row, column)._style = style
            values = {
                "I": first_name,
                "J": last_name,
                "K": order.phone,
                "L": order.get_shipping_method_display(),
                "M": order.shipping_cost,
            }
            if item is not None:
                values.update({
                    "D": item.title_snapshot,
                    "E": item.quantity,
                    "F": item.list_price_snapshot,
                    "G": item.discount_snapshot / 100 if item.discount_snapshot is not None else None,
                    "H": item.unit_price,
                })
                insert_cover(sheet, row, item.book, cache)
                sheet[f"G{row}"].number_format = "0.##%"
                sheet[f"N{row}"] = f'=IF(COUNT(F{row}:H{row})<3,1,IF(ROUND(F{row}*(1-G{row}),0)=H{row},0,1))'
            for column, value in values.items():
                cell = sheet[f"{column}{row}"]
                cell.value = value
                if isinstance(value, str):
                    cell.data_type = "s"
    sheet.auto_filter.ref = f"A1:N{row}"
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output
