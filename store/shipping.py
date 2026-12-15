from decimal import Decimal, ROUND_HALF_UP


TEHRAN_ONLY = {"tehran_express", "tehran_courier", "pickup"}
POSTAL = {"post_insured", "post_standard"}
METHODS = (
    "tehran_express", "tehran_courier", "pickup", "post_insured", "post_standard", "freight",
)
DESCRIPTIONS = {
    "tehran_express": "آماده ارسال در ۱ تا ۲ روز کاری، با بیمه سلامت کالا توسط کباب و کتاب. پیش از ارسال برای هماهنگی زمان تحویل تماس می‌گیریم.",
    "tehran_courier": "آماده ارسال بعد از ۲ روز کاری. الوپیک در روز ارسال پیامک می‌دهد و سفارش را همان روز بین ساعت ۱۵ تا ۲۱ تحویل می‌دهد.",
    "pickup": "آماده تحویل در ۱ تا ۲ روز کاری. هزینه بابت تأمین کتاب از مراکز پخش و آماده‌سازی است. پس از آماده‌شدن تماس می‌گیریم.",
    "post_insured": "بسته‌بندی ویژه با محافظ ضربه و رطوبت و بیمه سلامت کالا توسط کباب و کتاب. تحویل به پست در ۱ تا ۲ روز کاری.",
    "post_standard": "بسته‌بندی معمولی. تحویل به پست در ۱ تا ۲ روز کاری.",
    "freight": "تحویل به باربری تا ۳ روز کاری. دریافت بسته از باربری شهر مقصد است. هزینه انبارداری را مشتری در مقصد می‌پردازد.",
}


def is_tehran_city(province, city):
    province = province.strip().removeprefix("استان ").strip()
    city = city.strip().removeprefix("شهر ").strip()
    return province == city == "تهران"


def shipping_available(code, tehran):
    return code in POSTAL or (code in TEHRAN_ONLY if tehran else code == "freight")


def shipping_cost(rate, subtotal, book_count):
    if rate.code not in POSTAL:
        return rate.price
    percentage = rate.postal_percent + rate.postal_increment * max(0, book_count - 1)
    surcharge = (Decimal(subtotal) * percentage / 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return rate.price + int(surcharge)
