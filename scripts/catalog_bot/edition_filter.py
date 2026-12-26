import re
import unicodedata

SIGNED = re.compile(r"(?<!\w)(?:امضا(?:ء|ی)?\s*شده|با\s*امضا(?:ء|ی)?\s+(?:نویسنده|مولف|مؤلف|مترجم))(?!\w)")

# Edition IDs verified against the signed titles in the IranKetab signed-books tag
# and in the individual edition blocks. A work or ISBN may also have regular copies.
SIGNED_IRANKETAB_CODES = frozenset({
    "82673", "137297", "141064", "142212", "144954", "145196", "146092", "153054",
    "155536", "167005", "173214", "178234", "184397", "191135", "212982", "213696",
    "218154", "220564",
})


def is_signed_edition(title, code=""):
    if code in SIGNED_IRANKETAB_CODES:
        return True
    title = unicodedata.normalize("NFKC", title).translate(str.maketrans("يكى", "یکی"))
    title = "".join(c for c in title if unicodedata.category(c) != "Mn")
    title = re.sub(r"[\u200c\u200d\-–]+", " ", title)
    return bool(SIGNED.search(title))
