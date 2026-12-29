import re
from hashlib import sha256

from django.core.cache import caches
from django.contrib.postgres.search import Lexeme, SearchQuery, SearchVector
from django.db import connections
from django.db.models import Case, CharField, F, Func, Q, Value, When
from django.db.models.functions import Replace, Trim, Upper

from .book_titles import catalog_title
from .models import Author, Book, Publisher

PERSIAN_SOURCE = "يىك"
PERSIAN_TARGET = "ییک"
ISBN_DIGITS = "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩"
ASCII_DIGITS = "01234567890123456789"
ISBN_SEPARATORS = " -‐‑–—−\u200c\t\n\r"


ARABIC_MARKS = "ـٰ" + "".join(chr(i) for i in range(0x64B, 0x660))
SEARCH_SPACES = "\u200c\u200d\u00a0\t\n\r\v\f"
SEARCH_TRANSLATION = str.maketrans(
    PERSIAN_SOURCE + ISBN_DIGITS + SEARCH_SPACES,
    PERSIAN_TARGET + ASCII_DIGITS + " " * len(SEARCH_SPACES),
    ARABIC_MARKS,
)
MAX_SEARCH_TERMS = 16


def normalize_search_text(value):
    return re.sub(" {2,}", " ", value.translate(SEARCH_TRANSLATION)).strip(" ")


def search_text(value):
    return normalize_search_text(value[:1000].replace("\x00", ""))[:240].rstrip()


def persian_field(field):
    return Func(F(field), function="kabab_search_normalize", output_field=CharField())


def normalized_name(field, *, single_word=False):
    if single_word:
        # Internal space runs cannot affect a one-word rank comparison.
        source = PERSIAN_SOURCE + ISBN_DIGITS + SEARCH_SPACES + ARABIC_MARKS
        target = PERSIAN_TARGET + ASCII_DIGITS + " " * len(SEARCH_SPACES)
        return Upper(Trim(Func(F(field), Value(source), Value(target), function="TRANSLATE",
                               output_field=CharField())))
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
    if word in {"داستایفسکی", "داستایوفسکی"}:
        return ("داستایفسکی", "داستایوفسکی")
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
    if postgres:
        return objects.alias(_search_vector=SearchVector(persian_field(field), config="simple")).filter(
            _search_vector=full_text_query(tokens(query), title=title),
        )
    matches = Q(_title__contains=query) | (title_words(query) if title else Q())
    return objects.alias(_title=normalized_name(field)).filter(matches)


def ranked_books(books, query):
    query = query.upper()
    isbn = query.translate(str.maketrans(ISBN_DIGITS, ASCII_DIGITS, ISBN_SEPARATORS))
    if re.fullmatch(r"[0-9]+X?", isbn):
        code = Q(code=isbn)
        if re.fullmatch(r"[0-9]{9}[0-9X]|[0-9]{13}", isbn):
            books = books.alias(_isbn=normalized_isbn())
            code |= Q(_isbn=isbn)
        return books.filter(code).alias(search_rank=Value(0))

    words = tokens(query)
    if len(words) > MAX_SEARCH_TERMS:
        return books.none().alias(search_rank=Value(0))
    if not words:
        return books.alias(_code=Upper("code"), search_rank=Value(0)).filter(_code=query)

    public = Book.objects.using(books.db).public().order_by().alias(_code=Upper("code"))
    postgres = connections[books.db].vendor == "postgresql"
    publishers = Publisher.objects.using(books.db).order_by()
    authors = Author.objects.using(books.db).order_by()
    publisher_query = query.removeprefix("انتشارات ").removeprefix("نشر ") or query
    publisher_ids = matching_text(publishers, "name", publisher_query, postgres=postgres).values("pk")
    people_ids = public.filter(author_id__in=matching_text(authors, "name", query, postgres=postgres).values("pk"))
    publisher_matches = public.filter(publisher_id__in=publisher_ids)
    if postgres:
        book_fields = ("title", "translator", "title_latin")
        vectors = {field: SearchVector(persian_field(field), config="simple") for field in book_fields}
        name_query = full_text_query(words)
        text_matches = public.alias(**{f"_fts_{field}": vector for field, vector in vectors.items()}).filter(
            Q(_fts_title=full_text_query(words, title=True)) | Q(_fts_translator=name_query)
            | Q(_fts_title_latin=name_query) | Q(_code=query),
        )
        branches = [text_matches, publisher_matches, people_ids]
    else:
        branches = [
            matching_text(public, "title", query, postgres=False, title=True),
            publisher_matches, people_ids,
            matching_text(public, "translator", query, postgres=False),
            matching_text(public, "title_latin", query, postgres=False),
            public.filter(_code=query),
        ]
    first, *others = branches
    # Keep relationship predicates out of the book-text OR so each branch
    # can use its own index, including a bitmap OR over the book text fields.
    ids = first.values("pk").union(*(branch.values("pk") for branch in others), all=True)
    publisher_exact = publishers.alias(_name=normalized_name("name")).filter(
        _name__in=(publisher_query, f"نشر {publisher_query}", f"انتشارات {publisher_query}"),
    ).values("pk")
    title_rank = Q(_title__contains=query)
    if len(words) > 1 or title_word_variants(words[0]) != words:
        title_rank |= title_words(query)
    return books.filter(pk__in=ids).alias(
        _title=normalized_name("title", single_word=postgres and " " not in query),
        _code=Upper("code"),
        search_rank=Case(
            When(Q(_title=query) | Q(_code=query), then=0),
            When(_title__startswith=query, then=1),
            When(publisher_id__in=publisher_exact, then=2),
            When(title_rank, then=3),
            default=4,
        ),
    )


def catalog_search_cache_key(books, group, query):
    connection = connections[books.db]
    if connection.vendor != "postgresql" or not connection.get_autocommit():
        return None
    with connection.cursor() as cursor:
        cursor.execute("SELECT version FROM kabab_search_revision WHERE id = 1")
        revision = cursor.fetchone()[0]
    digest = sha256(query.upper().encode()).hexdigest()
    return f"{group}:{books.db}:{revision}:{digest}"


def suggested_books(query):
    books = Book.objects.public().select_related("publisher").only(
        "title", "slug", "public_slug", "code", "title_latin", "publisher__name",
    )
    cache_key = catalog_search_cache_key(books, "suggestions", query)
    cache = caches["catalog_search"]
    if cache_key is not None:
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

    matches = ranked_books(books, query).order_by("search_rank", "-created_at", "-pk")[:8]
    results = [{"title": catalog_title(book), "url": book.get_absolute_url()} for book in matches]
    if cache_key is not None:
        cache.set(cache_key, results)
    return results
