def publisher_display_name(value):
    name = value.strip()
    return name if name == "انتشارات" or name.startswith("انتشارات ") else f"انتشارات {name}"


def catalog_title(book):
    title = book.title.strip()
    if title != "کتاب" and not title.startswith("کتاب "):
        title = f"کتاب {title}"
    if book.publisher_id:
        title = f"{title} | {publisher_display_name(book.publisher.name)}"
    return title
