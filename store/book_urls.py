from django.utils.text import slugify


def edition_slug(book):
    code = slugify(book.code) or f"book-{book.pk}"
    title = slugify(book.title_latin) or slugify(book.slug) or "book"
    return f"{code[:40]}-{title[:90].rstrip('-_') or 'book'}"


def collision_slug(base, pk):
    # slugify collapses repeated dashes, so this suffix cannot be a normal slug.
    return f"{base}--{pk}"
