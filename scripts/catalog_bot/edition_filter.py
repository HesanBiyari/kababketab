import re
import unicodedata

SIGNED = re.compile(r"(?<!\w)(?:امضا(?:ء|ی)?\s*شده|با\s*امضا(?:ء|ی)?\s+(?:نویسنده|مولف|مؤلف|مترجم))(?!\w)")


def is_signed_edition(title):
    title = unicodedata.normalize("NFKC", title).translate(str.maketrans("يكى", "یکی"))
    title = "".join(c for c in title if unicodedata.category(c) != "Mn")
    title = re.sub(r"[\u200c\u200d\-–]+", " ", title)
    return bool(SIGNED.search(title))
