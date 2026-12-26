from django.contrib.sitemaps import Sitemap
from django.http import HttpResponse
from django.urls import reverse

from .models import Book, Publisher, StorePage


class BookSitemap(Sitemap):
    limit = 5000

    def items(self):
        return Book.objects.public().order_by("pk").only("slug", "public_slug", "code", "title_latin")


class PublisherSitemap(Sitemap):
    def items(self):
        return Publisher.objects.order_by("pk").only("slug")

    def location(self, publisher):
        return reverse("publisher_detail", args=[publisher.slug])


class PageSitemap(Sitemap):
    limit = 5000

    def items(self):
        return StorePage.objects.filter(is_published=True).order_by("pk").only("slug")

    def location(self, page):
        return reverse("store_page_detail", args=[page.slug])


class CatalogSitemap(Sitemap):
    def items(self):
        return ["home", "book_list", "publisher_list", "about", "contact", "shipping_info", "return_policy"]

    def location(self, name):
        return reverse(name)


sitemaps = {"catalog": CatalogSitemap, "books": BookSitemap, "publishers": PublisherSitemap, "pages": PageSitemap}


def robots(request):
    sitemap = request.build_absolute_uri(reverse("store_sitemap"))
    return HttpResponse(
        f"User-agent: *\nDisallow: /accounts/\nDisallow: /cart/\nDisallow: /checkout/\nSitemap: {sitemap}\n",
        content_type="text/plain; charset=utf-8",
    )
