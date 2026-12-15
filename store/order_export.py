from datetime import datetime
from io import BytesIO
import re

from django.conf import settings
from django.core.files.storage import default_storage
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.drawing.image import Image as SheetImage
from openpyxl.styles import Alignment, Font
from openpyxl.utils.cell import column_index_from_string, get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from PIL import Image, ImageOps


PROCUREMENT_CHOICES = (
    "ققنوس", "چشمه", "گسترش", "ناموجود", "ناقص", "آثار", "سفارش داده نشده",
)
LEGACY_HEADERS = (
    'ID سفارش',
    'شماره سفارش',
    'وضعیت سفارش',
    'تاریخ سفارش',
    'تاریخ تکمیل شده',
    'تاریخ پرداخت',
    'یادداشت مشتری',
    'یادداشت\u200cهای سفارش',
    'شناسه کاربر مشتری',
    'نام کاربری مشتری',
    'ایمیل کاربر مشتری',
    'تاریخ سفارش مشتری',
    'تاریخ آخرین سفارش مشتری',
    'نام (صورتحساب)',
    'نام خانوادگی (صورتحساب)',
    'نام کامل (صورتحساب)',
    'شرکت (صورتحساب)',
    'آدرس 1 و 2 (صورتحساب)',
    'آدرس 1 (صورتحساب)',
    'آدرس 2 (صورتحساب)',
    'شهر (صورتحساب)',
    'کد ایالتی (صورتحساب)',
    'شهر، استان، کد پستی (صورتحساب)',
    'شهر، کد پستی (صورتحساب)',
    'نام استان (صورتحساب)',
    'کد پستی (صورتحساب)',
    'کد کشور (صورتحساب)',
    'نام کشور (صورتحساب)',
    'ایمیل (صورتحساب)',
    'تلفن (صورتحساب)',
    'Full Adress (Billing)',
    'نام (حمل و نقل)',
    'نام خانوادگی (حمل و نقل)',
    'نام کامل (حمل و نقل)',
    'شرکت (حمل و نقل)',
    'آدرس 1 و 2 (حمل و نقل)',
    'آدرس 1 (حمل و نقل)',
    'آدرس 2 (حمل و نقل)',
    'شهر (حمل و نقل)',
    'کد ایالتی (حمل و نقل)',
    'شهر، استان، کد پستی (حمل و نقل)',
    'شهر، کد پستی (حمل و نقل)',
    'نام استان (حمل و نقل)',
    'کد پستی (حمل و نقل)',
    'کد کشور (حمل و نقل)',
    'نام کشور (حمل و نقل)',
    'تلفن (حمل و نقل)',
    'Full Address (Shipping)',
    'SKU',
    'SKU (parent)',
    'شناسه محصول',
    'GTIN&#x2F;EAN',
    'نام محصول',
    'نام محصول (اصلی)',
    'محصول متغیر',
    'شناسه تغییرات',
    'فروشنده محصول',
    'قیمت فعلی محصول',
    'Cost of goods',
    'نوع',
    'فروشنده محصول',
    'قیمت فعلی محصول',
    'Cost of goods',
    'وضعیت موجودی',
    'موجودی انبار',
    'کلاس حمل و نقل کالا',
    'شناسه آیتم',
    'آیتم #',
    'نام آیتم',
    'تعداد',
    'Quantity (Refunded)',
    'هزینه آیتم',
    'قیمت موارد',
    'هزینه کالا قبل از تخفیف',
    'Item Cost Before Discount (inc. tax)',
    'مجموع خط سفارش',
    'تعداد خط سفارش',
    'مقدار تخفیف آیتم',
    'Order Item Metadata',
    'وزن کل',
    'کل موارد',
    'موارد صادر شده',
    'کل محصولات',
    'Total volume',
    'عنوان روش پرداخت',
    'روش پرداخت',
    'مقدار تخفیف سبد خرید',
    'مجموع مبلغ',
    'مجموع سفارش - تخفیف در سبد خرید',
    'عنوان روش حمل و نقل',
    'روش حمل و نقل',
    'روش حمل و نقل (بدون شناسه)',
    'منطقه حمل و نقل',
    'مبلغ حمل و نقل',
    'هزینه کل سفارش',
    'مقدار کل سفارش',
)
HEADERS = ("عکس جلد کتاب", "مرکز پخش / وضعیت تهیه", "توضیحات", *LEGACY_HEADERS, "درصد تخفیف")
OFFSET = 3


def column(old):
    return column_index_from_string(old) + OFFSET


def date_cell(value):
    return timezone.localtime(value).replace(tzinfo=None) if value else None


def joined(*values):
    return "، ".join(value for value in values if value)


def export_values(order, item, position):
    user = order.user
    book = item.book if item else None
    address = joined(order.province, order.city, order.address, order.postal_code)
    paid = next((payment for payment in order.verified_payments), None)
    if paid:
        payment_label, payment_code = "بانک سامان", "sep"
    elif order.wallet_amount and order.remaining_payment == 0:
        payment_label, payment_code = "کیف پول", "wallet"
    else:
        payment_label = payment_code = None
    values = {
        "A": order.pk, "B": order.tracking_code, "C": order.get_status_display(),
        "D": date_cell(order.created_at), "E": date_cell(order.received_at),
        "G": order.customer_note, "I": order.user_id,
        "J": user.username if user else None, "K": user.email if user else None,
        "P": order.customer_name, "R": order.address, "S": order.address,
        "U": order.city, "W": joined(order.city, order.province, order.postal_code),
        "X": joined(order.city, order.postal_code), "Y": order.province, "Z": order.postal_code,
        "AC": order.email, "AD": order.phone, "AE": address,
        "AH": order.customer_name, "AJ": order.address, "AK": order.address,
        "AM": order.city, "AO": joined(order.city, order.province, order.postal_code),
        "AP": joined(order.city, order.postal_code), "AQ": order.province, "AR": order.postal_code,
        "AU": order.phone, "AV": address,
        "CC": order.export_quantity, "CE": order.export_item_count,
        "CG": payment_label, "CH": payment_code,
        "CI": order.coupon_discount, "CJ": order.total, "CK": order.subtotal - order.coupon_discount,
        "CL": order.get_shipping_method_display(), "CM": order.shipping_method,
        "CN": order.shipping_method, "CP": order.shipping_cost, "CR": order.total,
    }
    if item is not None:
        title = item.title_snapshot
        publisher = item.publisher_snapshot or (book.publisher.name if book and book.publisher else "")
        display_title = f"کتاب {title.removeprefix('کتاب ')} | انتشارات {publisher}" if publisher else title
        list_price = item.list_price_snapshot
        values.update({
            "AW": book.code if book else None, "AX": book.code if book else None,
            "AY": item.book_id, "AZ": book.isbn if book else None,
            "BA": display_title, "BB": title,
            "BF": book.current_price if book else None, "BJ": book.current_price if book else None,
            "BL": ("موجود" if book.stock else "ناموجود") if book else None,
            "BO": item.pk, "BP": position, "BQ": display_title, "BR": item.quantity,
            "BT": item.line_total, "BU": item.unit_price, "BV": list_price,
            "BX": item.line_total, "BY": item.quantity,
            "BZ": (list_price - item.unit_price) * item.quantity if list_price is not None else None,
        })
    return values


def write_value(sheet, row, col, value):
    if value is None:
        return
    cell = sheet.cell(row, col, value)
    if isinstance(value, str):
        cell.data_type = "s"
    elif isinstance(value, datetime):
        cell.number_format = "yyyy-mm-dd hh:mm"


def cover_bytes(book):
    prefix = settings.MEDIA_URL.rstrip("/") + "/"
    if not book or not book.cover_url.startswith(prefix):
        return None
    name = book.cover_url[len(prefix):]
    if not re.fullmatch(r"book-covers/[a-f0-9]{64}(?:_[A-Za-z0-9]{7})?\.(?:jpg|webp)", name):
        return None
    try:
        with default_storage.open(name, "rb") as source, Image.open(source) as image:
            if image.width * image.height > 16_000_000:
                return None
            image = ImageOps.exif_transpose(image)
            image.thumbnail((65, 87))
            output = BytesIO()
            image.convert("RGB").save(output, format="JPEG", quality=78)
            return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def insert_cover(sheet, row, book, cache):
    if not book or not book.cover_url:
        return
    if book.cover_url not in cache:
        cache[book.cover_url] = cover_bytes(book)
    data = cache[book.cover_url]
    if data:
        sheet.add_image(SheetImage(BytesIO(data)), f"A{row}")
        sheet.row_dimensions[row].height = 68
    elif book.cover_url.startswith(("https://", "http://")):
        # Keep legacy externally hosted covers accessible without making server-side requests.
        cell = sheet.cell(row, 1, "مشاهدهٔ جلد")
        cell.hyperlink = book.cover_url
        cell.style = "Hyperlink"


def build_order_workbook(orders):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "سفارش‌ها"
    sheet.sheet_view.rightToLeft = False
    sheet.append(HEADERS)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="right", wrap_text=True)
        sheet.column_dimensions[cell.column_letter].width = 17
    sheet.row_dimensions[1].height = 31
    sheet.column_dimensions["A"].width = 12
    sheet.column_dimensions["B"].width = 25
    sheet.column_dimensions["C"].width = 35
    sheet.freeze_panes = "D2"

    validation = DataValidation(type="list", formula1='"' + ",".join(PROCUREMENT_CHOICES) + '"', allow_blank=True)
    validation.showErrorMessage = True
    sheet.add_data_validation(validation)
    row = 1
    cache = {}
    discount_col = get_column_letter(len(HEADERS))
    amount_col = get_column_letter(column("BU"))
    list_col = get_column_letter(column("BV"))
    for order in orders:
        items = list(order.items.all())
        received_rials = order.wallet_amount * 10 + sum(payment.amount for payment in order.verified_payments)
        order_mismatch = (
            received_rials != order.total * 10
            or sum(item.line_total for item in items) != order.subtotal
        )
        for position, item in enumerate(items or [None], start=1):
            row += 1
            for key, value in export_values(order, item, position).items():
                write_value(sheet, row, column(key), value)
            if item is not None:
                insert_cover(sheet, row, item.book, cache)
                if item.discount_snapshot is not None and item.list_price_snapshot is not None:
                    discount = sheet.cell(row, len(HEADERS), item.discount_snapshot / 100)
                    discount.number_format = "0.##%"
                    if not order_mismatch:
                        sheet.cell(row, column("CQ"),
                                   f"=IF(ROUND({list_col}{row}*(1-{discount_col}{row}),0)={amount_col}{row},0,1)")
                        continue
            sheet.cell(row, column("CQ"), 1)
    if row > 1:
        validation.add(f"B2:B{row}")
    sheet.auto_filter.ref = sheet.dimensions
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output
