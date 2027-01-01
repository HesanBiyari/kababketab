import json
from html import unescape
from urllib.parse import urlencode

from django import template
from django.templatetags.static import static
from django.urls import reverse
from django.utils.html import strip_tags
from django.utils.safestring import mark_safe
from django.utils.text import Truncator

from store.isbn import checked_isbn

register = template.Library()
SITE_NAME = "کباب و کتاب"
SCHEMA = "https://schema.org/"
SOCIAL_LINKS = [
    "https://www.instagram.com/kababoketab.ir",
    "https://t.me/kababoketab_ir",
    "https://ble.ir/kababoketab",
]
TELEPHONES = ["+982166410976", "+989030925756"]

# Route names used by both crawler metadata and the static-page sitemap.
PUBLIC_PAGES = {
    "about": ("درباره ما", "با داستان شکل‌گیری کتابفروشی کباب و کتاب، شیوه انتخاب و معرفی کتاب‌ها و خدماتی که برای خوانندگان از مشاوره تا تحویل حضوری فراهم کرده‌ایم آشنا شوید."),
    "contact": ("تماس با ما", "شماره‌های تماس، ساعت پاسخ‌گویی، نشانی تحویل حضوری و راه‌های ارتباط با پشتیبانی کباب و کتاب را برای مشاوره خرید، استعلام موجودی یا پیگیری سفارش ببینید."),
    "faq": ("سؤالات متداول", "پاسخ سؤال‌های متداول درباره سفارش کتاب، استعلام موجودی، ساخت حساب، شیوه پرداخت، ارسال، پیگیری مرسوله و درخواست مرجوعی در کباب و کتاب را بخوانید."),
    "shipping_info": ("شرایط ارسال و تحویل", "شرایط ارسال کتاب با پست، پیک یا باربری را در تهران و سایر شهرها مقایسه کنید و درباره بسته‌بندی، پوشش آسیب و هماهنگی تحویل حضوری در تهران بخوانید."),
    "return_policy": ("قوانین مرجوعی", "شرایط بررسی درخواست مرجوعی و تعویض کتاب در کباب و کتاب، موارد قابل پیگیری و اطلاعاتی را که برای گزارش آسیب، ایراد چاپ یا مغایرت سفارش لازم است بخوانید."),
    "pledge": ("تعهدات فروشگاه", "تعهدات کباب و کتاب درباره اصالت کتاب، بسته‌بندی، ارسال و پاسخ‌گویی را بخوانید و با روند بررسی مغایرت، ایراد چاپ یا آسیب احتمالی سفارش خود آشنا شوید."),
    "bank_accounts": ("شماره حساب‌های فروشگاه", "اطلاعات رسمی حساب‌های کباب و کتاب را ببینید و راه هماهنگی با پشتیبانی پیش از انتقال وجه یا پیگیری یک پرداخت ثبت‌شده برای سفارش کتاب را پیدا کنید."),
    "terms": ("قوانین و مقررات", "قوانین استفاده از سایت کباب و کتاب، ثبت و پیگیری سفارش، پرداخت، تحویل، رسیدگی به آسیب و مغایرت و شیوه ارتباط با فروشگاه را پیش از سفارش مطالعه کنید."),
}
OTHER_PAGES = {
    "home": ("کتابفروشی کباب و کتاب", "کتاب‌های تازه‌رسیده، پرفروش و پیشنهادهای کباب و کتاب را مرور کنید و برای انتخاب کتاب بعدی‌تان، مشخصات، ناشر و وضعیت موجودی هر نسخه را ببینید."),
    "book_list": ("فهرست کتاب‌ها", "در فهرست کباب و کتاب میان رمان، ادبیات، علم و کتاب کودک جست‌وجو کنید و با فیلترهای موضوع، ناشر و موجودی، نسخه مناسب را با مشخصات کامل آن پیدا کنید."),
    "publisher_list": ("انتشارات", "ناشران حاضر در کاتالوگ کباب و کتاب را پیدا کنید و از صفحه هر ناشر، کتاب‌ها، نسخه‌های موجود و مشخصات آثار را برای انتخاب و مقایسه مرور کنید."),
    "order_lookup": ("رهگیری سفارش", "با کد سفارش و شماره موبایلی که هنگام ثبت سفارش در کباب و کتاب وارد کرده‌اید، آخرین وضعیت آماده‌سازی یا ارسال سفارش خود را در این صفحه پیگیری کنید."),
    "postal_tracking": ("رهگیری مرسولات پستی", "برگه‌های ارسال و اطلاعات رهگیری مرسولات پستی کباب و کتاب را بر اساس تاریخ ارسال مرور کنید و در صورت نیاز از پشتیبانی برای یافتن کد کمک بگیرید."),
    "return_request": ("ثبت درخواست مرجوعی", "برای ثبت درخواست بررسی آسیب، نقص یا مغایرت کتاب در کباب و کتاب، کد سفارش، شماره موبایل ثبت‌شده و شرح مشکل را در فرم مرجوعی وارد کنید."),
    "podcast": ("پادکست", "قسمت‌های پادکست کباب و کتاب را بر اساس موضوع مرور کنید و برای آشنایی با ایده‌های کتاب‌های غیرداستانی، قسمت مورد علاقه خود را انتخاب کنید."),
    "login": ("ورود و ثبت‌نام", "با شماره موبایل وارد حساب کباب و کتاب شوید تا وضعیت سفارش‌ها را ببینید، نشانی‌های تحویل را مدیریت کنید و در گفت‌وگو با پشتیبانی پیام بفرستید."),
    "wallet": ("کیف پول من", "موجودی و گردش‌های کیف پول حساب کباب و کتاب خود را بررسی کنید و جزئیات تراکنش‌ها و سفارش‌های مربوط به هر گردش را در حساب کاربری ببینید."),
}


def route_name(request):
    return request.resolver_match.url_name if request.resolver_match else None


@register.simple_tag(takes_context=True)
def canonical(context):
    if book_url := context.get("canonical_url"):
        return book_url
    request = context["request"]
    name = route_name(request)
    params = {}
    if context.get("selected_category_obj"):
        params["category"] = context["selected_category"]
    param = "publishers_page" if name == "home" else "page"
    page = context.get("publisher_rows" if name == "home" else "page_obj")
    if page and page.number > 1:
        params[param] = page.number
    return request.build_absolute_uri(request.path + ("?" + urlencode(params) if params else ""))


@register.simple_tag(takes_context=True)
def noindex(context):
    request = context["request"]
    name = route_name(request)
    if context.get("seo_not_found"):
        return True
    if name in {"book_list", "publisher_list", "publisher_detail"}:
        allowed = {"page"}
        if name == "book_list" and context.get("selected_category_obj"):
            allowed.add("category")
        return not context["page_obj"].paginator.count or any(
            len(values) != 1 or (
                key not in allowed and not key.startswith("utm_")
                and key not in {"gclid", "fbclid", "msclkid"}
            )
            for key, values in request.GET.lists()
        )
    if name in {"book_detail", "book_permalink", "book_permalink_pending"}:
        return "editions" in request.GET
    return name in {None, "account", "my_account", "my_orders", "register", "login",
                    "account_addresses", "account_address_add", "account_address_edit", "account_profile",
                    "verify_existing_account", "mobile_login", "order_lookup", "order_confirmation",
                    "return_request", "wallet", "postal_tracking", "checkout", "cart",
                    "personal_library", "library_add", "library_create_shelf", "library_shelf_action",
                    "support_messages", "support_ticket_detail"}


def book_metadata(book):
    title = " ".join(book.title.split())
    label = title if title == "کتاب" or title.startswith("کتاب ") else f"کتاب {title}"
    author = " ".join(book.author.name.split()) if book.author_id else ""
    publisher = " ".join(book.publisher.name.split()) if book.publisher_id else ""
    seo_title = " | ".join(part for part in (f"خرید {label}", author, publisher) if part)
    if not author and not publisher:
        seo_title = f"{seo_title} | {SITE_NAME}"

    details = [f"معرفی {label}"]
    if author:
        details.append(f"اثر {author}")
    if publisher:
        details.append(f"از {publisher}")
    if book.edition_number:
        details.append(f"چاپ {book.edition_number}")
    summary = " ".join(strip_tags(unescape(book.description[:800])).split())
    if not summary:
        summary = "مشخصات این نسخه و وضعیت موجودی را در کباب و کتاب ببینید."
    description = Truncator(f"{'، '.join(details)}. {summary}").chars(165)
    return seo_title, description


@register.simple_tag(takes_context=True)
def page_metadata(context):
    request = context["request"]
    name = route_name(request)
    if name == "shop":
        name = "book_list"
    if name in {"register", "mobile_login", "verify_existing_account"}:
        name = "login"
    title, description = PUBLIC_PAGES.get(name) or OTHER_PAGES.get(name) or OTHER_PAGES["home"]
    image = static("store/kababoketab-logo.webp")
    kind = "website"
    if book := context.get("book"):
        title, description = book_metadata(book)
        return {
            "title": title, "description": description,
            "image": request.build_absolute_uri(book.cover_url or image), "kind": "book",
        }
    elif publisher := context.get("publisher"):
        title = publisher.name
        description = f"کتاب‌های {title} را با مشخصات چاپ، معرفی و وضعیت موجودی در کباب و کتاب ببینید و آثار این ناشر را به‌تفکیک نسخه و عنوان مرور کنید."
        image = publisher.logo_url or image
    elif page := context.get("store_page"):
        title, description = page.title, page.intro.strip() or description
    elif category := context.get("selected_category_obj"):
        title = category["name"] if isinstance(category, dict) else category.name
        description = f"کتاب‌های {title} را در کباب و کتاب مرور کنید و با فیلتر ناشر، نویسنده، مترجم و وضعیت موجودی، عنوان یا نسخه مناسب برای مطالعه را پیدا کنید."
    elif query := context.get("query"):
        title = f"نتایج جست‌وجوی «{query}»"
    return {
        "title": title if name == "home" else f"{title} | {SITE_NAME}",
        "description": description if len(description) <= 160 else description[:157].rstrip() + "…",
        "image": request.build_absolute_uri(image), "kind": kind,
    }


def product(context, url, description):
    book, request = context["book"], context["request"]
    data = {
        "@type": ["Product", "Book"], "@id": f"{url}#book",
        "name": book.title, "url": url, "description": description,
    }
    if book.code:
        data["sku"] = book.code
    if isbn := checked_isbn(book.isbn):
        data["isbn"] = isbn
        if len(isbn) == 13:
            data["gtin13"] = isbn
    if book.edition_number:
        data["bookEdition"] = str(book.edition_number)
    if book.pages:
        data["numberOfPages"] = book.pages
    if book.cover_url:
        data["image"] = request.build_absolute_uri(book.cover_url)
    if book.author:
        data["author"] = {"@type": "Person", "name": book.author.name}
    if book.publisher:
        data["publisher"] = {"@type": "Organization", "name": book.publisher.name}
    availability = SCHEMA + ("InStock" if book.stock else "OutOfStock")
    if not request.catalog_mode and book.stock:
        data["offers"] = {"@type": "Offer", "url": url, "priceCurrency": "IRR",
                          "price": str(book.current_price * 10), "availability": availability}
    else:
        data["additionalProperty"] = {
            "@type": "PropertyValue", "name": "وضعیت موجودی",
            "propertyID": SCHEMA + "availability", "value": availability,
        }
    if context["rating_count"]:
        data["aggregateRating"] = {"@type": "AggregateRating", "ratingValue": round(context["rating_avg"], 1),
                                   "reviewCount": context["rating_count"]}
    return data


def breadcrumbs(context, url):
    items = [("خانه", reverse("home"))]
    if book := context.get("book"):
        items.append(("فهرست کتاب‌ها", reverse("book_list")))
        if book.publisher:
            items.append((book.publisher.name, reverse("publisher_detail", args=[book.publisher.slug])))
        items.append((book.title, url))
    elif publisher := context.get("publisher"):
        items.extend([("انتشارات", reverse("publisher_list")), (publisher.name, url)])
    elif category := context.get("selected_category_obj"):
        label = category["name"] if isinstance(category, dict) else category.name
        items.extend([("فهرست کتاب‌ها", reverse("book_list")), (label, url)])
    else:
        return None
    absolute = context["request"].build_absolute_uri
    return {
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": position, "name": label, "item": absolute(path)}
            for position, (label, path) in enumerate(items, start=1)
        ],
    }


@register.simple_tag(takes_context=True)
def structured_data(context, url, metadata):
    if context.get("seo_not_found"):
        return []
    request = context["request"]
    name = route_name(request)
    home = request.build_absolute_uri(reverse("home"))
    logo = request.build_absolute_uri(static("store/kababoketab-logo.webp"))
    organization = {"name": SITE_NAME, "url": home, "logo": logo, "sameAs": SOCIAL_LINKS, "telephone": TELEPHONES}
    entries = []
    if name == "home":
        entries.extend([
            {"@type": "WebSite", "name": SITE_NAME, "url": home},
            {"@type": "Organization", **organization},
        ])
    if name == "contact":
        entries.append({
            "@type": "BookStore", **organization,
            "address": {"@type": "PostalAddress", "addressCountry": "IR", "addressLocality": "تهران",
                        "streetAddress": "خیابان انقلاب، خیابان ۱۲ فروردین، خیابان روان‌مهر شرقی، بن‌بست اول، پلاک ۱"},
            "openingHoursSpecification": {
                "@type": "OpeningHoursSpecification",
                "dayOfWeek": [SCHEMA + day for day in ("Saturday", "Sunday", "Monday", "Tuesday", "Wednesday")],
                "opens": "10:00", "closes": "15:00",
            },
        })
    if faq := context.get("faq_schema"):
        entries.append(faq)
    if context.get("book"):
        entries.append(product(context, url, metadata["description"]))
    if crumbs := breadcrumbs(context, url):
        entries.append(crumbs)
    # JSON inside a script element must never contain a literal closing HTML tag.
    escapes = {60: r"\u003C", 62: r"\u003E", 38: r"\u0026"}
    return [
        mark_safe(json.dumps({"@context": SCHEMA, **entry}).translate(escapes))
        for entry in entries
    ]
