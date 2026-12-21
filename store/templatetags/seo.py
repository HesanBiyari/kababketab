import json
from urllib.parse import urlencode

from django import template
from django.urls import reverse
from django.utils.safestring import mark_safe

from store.isbn import checked_isbn

register = template.Library()


@register.simple_tag(takes_context=True)
def canonical(context):
    request = context["request"]
    name = request.resolver_match.url_name if request.resolver_match else None
    aliases = {"shop": "book_list", "contactus": "contact"}
    path = reverse(aliases[name]) if name in aliases else request.path
    params = {}
    if context.get("selected_category_obj"):
        params["category"] = context["selected_category"]
    param = "publishers_page" if name == "home" else "page"
    page = context.get("publisher_rows" if name == "home" else "page_obj")
    if page and page.number > 1:
        params[param] = page.number
    return request.build_absolute_uri(path + ("?" + urlencode(params) if params else ""))


@register.simple_tag(takes_context=True)
def noindex(context):
    request = context["request"]
    name = request.resolver_match.url_name if request.resolver_match else None
    if name in {"book_list", "shop", "publisher_list"}:
        return bool(set(request.GET) - {"page", "category"} or
                    ("category" in request.GET and not context.get("selected_category_obj")))
    return name in {None, "account", "my_account", "my_orders", "register", "login",
                    "account_addresses", "account_address_add", "account_address_edit", "account_profile",
                    "verify_existing_account", "mobile_login", "order_lookup", "order_confirmation",
                    "return_request", "wallet", "postal_tracking", "checkout", "cart"}


@register.simple_tag(takes_context=True)
def product_data(context):
    book, request = context["book"], context["request"]
    data = {"@context": "https://schema.org", "@type": ["Product", "Book"],
            "name": book.title, "url": context["canonical_url"]}
    if book.code:
        data["sku"] = book.code
    if isbn := checked_isbn(book.isbn):
        data["isbn"] = isbn
    if book.pages:
        data["numberOfPages"] = book.pages
    if book.cover_url:
        data["image"] = request.build_absolute_uri(book.cover_url)
    if book.author:
        data["author"] = {"@type": "Person", "name": book.author.name}
    if book.publisher:
        data["publisher"] = {"@type": "Organization", "name": book.publisher.name}
    if not request.catalog_mode and book.stock:
        data["offers"] = {"@type": "Offer", "priceCurrency": "IRR",
                          "price": str(book.current_price * 10),
                          "availability": "https://schema.org/" + ("InStock" if book.stock else "OutOfStock")}
    if context["rating_count"]:
        data["aggregateRating"] = {"@type": "AggregateRating", "ratingValue": round(context["rating_avg"], 1),
                                   "reviewCount": context["rating_count"]}
    # JSON inside a script element must never contain a literal closing HTML tag.
    return mark_safe(json.dumps(data).translate({60: r"\u003C", 62: r"\u003E", 38: r"\u0026"}))
