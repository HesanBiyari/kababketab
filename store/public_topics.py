import re

from .models import Category


def topic(key, name, *aliases):
    return {"slug": f"topic-{key}", "name": name, "aliases": (name, *aliases)}


TOPIC_GROUPS = (
    {"name": "دسته‌بندی کتاب‌ها", "topics": (
        topic("fiction", "ادبیات داستانی", "رمان", "داستان"),
        topic("self-help", "خودپروری", "خودیاری", "توسعه فردی", "رشد فردی"),
        topic("psychology", "روان‌شناسی", "روانشناسی"),
        topic("philosophy", "فلسفی", "فلسفه"),
        topic("short-stories", "داستان کوتاه", "مجموعه داستان کوتاه"),
        topic("drama", "ادبیات نمایشی", "نمایشنامه", "نمایش‌نامه"),
        topic("history", "تاریخی", "تاریخ"),
        topic("politics", "سیاسی", "سیاست", "علوم سیاسی"),
    )},
    {"name": "انواع داستان", "topics": (
        topic("romance", "داستان عاشقانه", "رمان عاشقانه", "عاشقانه"),
        topic("philosophical-fiction", "داستان فلسفی", "رمان فلسفی"),
        topic("historical-fiction", "داستان تاریخی", "رمان تاریخی"),
        topic("fantasy", "داستان فانتزی", "فانتزی", "رمان فانتزی"),
        topic("mystery", "داستان معمایی", "معمایی", "رمان معمایی"),
        topic("crime", "داستان جنایی", "جنایی", "رمان جنایی"),
        topic("science-fiction", "داستان علمی تخیلی", "علمی تخیلی", "رمان علمی تخیلی"),
        topic("psychological-fiction", "داستان روان‌شناسانه", "داستان روانشناسانه", "رمان روانشناسانه"),
    )},
)
PUBLIC_TOPICS = {entry["slug"]: entry for group in TOPIC_GROUPS for entry in group["topics"]}


def normalize_topic(name):
    name = name.translate(str.maketrans("يك", "یک"))
    return re.sub(r"[\s\u200c\-]+", "", name)


def topic_category_ids(selected, rows=None):
    aliases = {normalize_topic(name) for name in selected["aliases"]}
    children = {}
    matching = set()
    if rows is None:
        rows = Category.objects.values_list("pk", "name", "parent_id")
    for pk, name, parent in rows:
        if normalize_topic(name) in aliases:
            matching.add(pk)
        children.setdefault(parent, []).append(pk)
    pending = list(matching)
    while pending:
        for child in children.get(pending.pop(), ()):
            if child not in matching:
                matching.add(child)
                pending.append(child)
    return matching
