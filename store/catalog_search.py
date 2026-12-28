import re

from django.db.models import Case, F, Q, Value, When
from django.db.models.functions import Replace, Upper

from .models import Author, Book, Publisher
from .utils import normalize_phone

PERSIAN_SOURCE = "يىك"
PERSIAN_TARGET = "ییک"
ISBN_DIGITS = "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩"
ASCII_DIGITS = "01234567890123456789"
ISBN_SEPARATORS = " -‐‑–—−\u200c\t\n\r"


def search_text(value):
    return " ".join(value[:1000].replace("\x00", "").split())[:240].translate(
        str.maketrans(PERSIAN_SOURCE, PERSIAN_TARGET)
    )


def persian_field(field):
    value = F(field)
    for source, target in zip(PERSIAN_SOURCE, PERSIAN_TARGET):
        value = Replace(value, Value(source), Value(target))
    return value


def normalized_name(field):
    return Upper(persian_field(field))


def normalized_isbn():
    isbn = F("isbn")
    for source, target in zip(ISBN_DIGITS, ASCII_DIGITS):
        isbn = Replace(isbn, Value(source), Value(target))
    for separator in ISBN_SEPARATORS:
        isbn = Replace(isbn, Value(separator), Value(""))
    return Upper(isbn)


def title_words(query):
    words = Q()
    for word in dict.fromkeys(re.findall(r"[^\W_]+", query)):
        word = word.removesuffix("های") if len(word) > 3 else word
        if word in {"داستایفسکی", "داستایوفسکی"}:
            match = Q(_title__contains="داستایفسکی") | Q(_title__contains="داستایوفسکی")
        else:
            match = Q(_title__contains=word)
        words &= match
    return words


def ranked_books(books, query):
    query = query.upper()
    isbn = query.translate(str.maketrans(ISBN_DIGITS, ASCII_DIGITS, ISBN_SEPARATORS))
    if re.fullmatch(r"[0-9]+X?", isbn):
        code = Q(code=normalize_phone(query))
        if re.fullmatch(r"[0-9]{9}[0-9X]|[0-9]{13}", isbn):
            books = books.alias(_isbn=normalized_isbn())
            code |= Q(_isbn=isbn)
        return books.filter(code).alias(search_rank=Value(0))

    public = Book.objects.using(books.db).public().order_by()
    words = title_words(query)
    matches = Q(_title__contains=query) | words
    titles = public.alias(_title=normalized_name("title")).filter(matches)
    publishers = Publisher.objects.using(books.db).order_by().alias(_name=normalized_name("name"))
    authors = Author.objects.using(books.db).order_by().alias(_name=normalized_name("name"))
    publisher_query = query.removeprefix("انتشارات ").removeprefix("نشر ")
    publisher_ids = publishers.filter(_name__contains=publisher_query).values("pk")
    people_ids = public.filter(author_id__in=authors.filter(_name__contains=query).values("pk"))
    publisher_matches = public.filter(publisher_id__in=publisher_ids)
    translators = public.alias(_translator=normalized_name("translator")).filter(_translator__contains=query)
    latin_titles = public.alias(_latin=Upper("title_latin")).filter(_latin__contains=query)
    codes = public.alias(_code=Upper("code")).filter(_code=query)

    # Each candidate branch can use its own index. The union prevents cross-table
    # ORs from forcing the search to read every book and its description.
    ids = titles.values("pk").union(
        publisher_matches.values("pk"), people_ids.values("pk"), translators.values("pk"),
        latin_titles.values("pk"), codes.values("pk"), all=True,
    )
    publisher_exact = publishers.filter(
        _name__in=(publisher_query, f"نشر {publisher_query}", f"انتشارات {publisher_query}"),
    ).values("pk")
    return books.filter(pk__in=ids).alias(
        _title=normalized_name("title"),
        search_rank=Case(
            When(Q(_title=query) | Q(code__iexact=query), then=0),
            When(_title__startswith=query, then=1),
            When(publisher_id__in=publisher_exact, then=2),
            When(matches, then=3),
            default=4,
        ),
    )
