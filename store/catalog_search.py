import re

from django.contrib.postgres.search import Lexeme, SearchQuery, SearchVector
from django.db import connections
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


def tokens(query):
    return tuple(dict.fromkeys(re.findall(r"[^\W_]+", query)))


def title_word_variants(word):
    if word.endswith("های") and len(word) > 3:
        word = word[:-3]
    if word in {"داستایفسکی", "داستایوفسکی", "داستایوسکی"}:
        return ("داستایفسکی", "داستایوفسکی", "داستایوسکی")
    return (word,)


def title_words(query):
    words = Q()
    for word in tokens(query):
        alternatives = Q()
        for spelling in title_word_variants(word):
            alternatives |= Q(_title__contains=spelling)
        words &= alternatives
    return words


def full_text_query(words, *, title=False):
    search = None
    for word in words:
        variants = title_word_variants(word) if title else (word,)
        match = Lexeme(variants[0], prefix=True)
        for alternative in variants[1:]:
            match |= Lexeme(alternative, prefix=True)
        search = match if search is None else search & match
    return SearchQuery(search, config="simple") if search is not None else None


def matching_text(objects, field, query, *, postgres, title=False):
    if postgres and (full_query := full_text_query(tokens(query), title=title)) is not None:
        return objects.alias(_search_vector=SearchVector(persian_field(field), config="simple")).filter(
            _search_vector=full_query,
        )
    matches = Q(_title__contains=query) | (title_words(query) if title else Q())
    return objects.alias(_title=normalized_name(field)).filter(matches)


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
    postgres = connections[books.db].vendor == "postgresql"
    titles = matching_text(public, "title", query, postgres=postgres, title=True)
    publishers = Publisher.objects.using(books.db).order_by()
    authors = Author.objects.using(books.db).order_by()
    publisher_query = query.removeprefix("انتشارات ").removeprefix("نشر ")
    publisher_ids = matching_text(publishers, "name", publisher_query, postgres=postgres).values("pk")
    people_ids = public.filter(author_id__in=matching_text(authors, "name", query, postgres=postgres).values("pk"))
    publisher_matches = public.filter(publisher_id__in=publisher_ids)
    translators = matching_text(public, "translator", query, postgres=postgres)
    latin_titles = matching_text(public, "title_latin", query, postgres=postgres)
    codes = public.alias(_code=Upper("code")).filter(_code=query)

    # Each candidate branch can use its own index. The union prevents cross-table
    # ORs from forcing the search to read every book and its description.
    ids = titles.values("pk").union(
        publisher_matches.values("pk"), people_ids.values("pk"), translators.values("pk"),
        latin_titles.values("pk"), codes.values("pk"), all=True,
    )
    publisher_exact = publishers.alias(_name=normalized_name("name")).filter(
        _name__in=(publisher_query, f"نشر {publisher_query}", f"انتشارات {publisher_query}"),
    ).values("pk")
    return books.filter(pk__in=ids).alias(
        _title=normalized_name("title"),
        search_rank=Case(
            When(Q(_title=query) | Q(code__iexact=query), then=0),
            When(_title__startswith=query, then=1),
            When(publisher_id__in=publisher_exact, then=2),
            When(Q(_title__contains=query) | title_words(query), then=3),
            default=4,
        ),
    )
