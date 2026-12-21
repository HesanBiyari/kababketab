"""Non-destructive checks. Source identifiers and edition codes stay untouched."""
import re

DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def checked_isbn(value):
    number = re.sub(r"[\s‐–‌-]", "", value.translate(DIGITS)).upper()
    if re.fullmatch(r"[0-9]{9}[0-9X]", number):
        checksum = sum((10 - i) * (10 if ch == "X" else int(ch)) for i, ch in enumerate(number))
        return number if checksum % 11 == 0 else None
    if re.fullmatch(r"97[89][0-9]{10}", number):
        checksum = sum(int(ch) * (3 if i % 2 else 1) for i, ch in enumerate(number))
        return number if checksum % 10 == 0 else None
    return None
