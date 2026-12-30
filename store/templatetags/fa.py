from datetime import date
from decimal import Decimal

from django import template

from store.book_titles import catalog_title, publisher_display_name
from store.local_dates import display_jalali

register = template.Library()
register.filter(catalog_title)
register.filter(publisher_display_name)

_DIGIT_MAP = str.maketrans("0123456789,", "۰۱۲۳۴۵۶۷۸۹٬")
_DECIMAL_DIGIT_MAP = str.maketrans("0123456789.", "۰۱۲۳۴۵۶۷۸۹٫")


@register.filter
def fa_digits(value):
    text = format(value, "f") if isinstance(value, Decimal) else str(value)
    return text.translate(_DECIMAL_DIGIT_MAP)


@register.filter(is_safe=True)
def fa_num(value):
    """قیمت با جداکنندهٔ هزارگان و ارقام فارسی؛ مثل ۵۷۰,۰۰۰."""
    try:
        text = f"{int(value):,}"
    except (TypeError, ValueError):
        return value
    return text.translate(_DIGIT_MAP)


@register.inclusion_tag("store/_numbered_pages.html", takes_context=True)
def numbered_pages(context, page, param="page", anchor=""):
    if not page or not page.has_other_pages():
        return {}
    params = context["request"].GET.copy()
    suffix = f"#{anchor}" if anchor else ""

    def link(number):
        params[param] = number
        return f"?{params.urlencode()}{suffix}"

    options = [
        None if number == page.paginator.ELLIPSIS else (number, link(number))
        for number in page.paginator.get_elided_page_range(
            page.number, on_each_side=2, on_ends=2,
        )
    ]
    return {
        "page": page,
        "options": options,
        "previous": link(page.previous_page_number()) if page.has_previous() else None,
        "following": link(page.next_page_number()) if page.has_next() else None,
    }


@register.filter
def jalali(value, style=None):
    return display_jalali(value, style)


@register.filter
def admin_readonly(field):
    name = field.field["field"]
    value = getattr(field.form.instance, name, None) if isinstance(name, str) else None
    return display_jalali(value) if isinstance(value, date) else field.contents()
