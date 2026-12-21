from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.sitemaps import views as sitemap_views
from store.sitemaps import robots, sitemaps
from django.urls import include, path
from store.admin import KababBookAdminSite

admin.site.__class__ = KababBookAdminSite
urlpatterns = [
    path(settings.ADMIN_URL_PREFIX, admin.site.urls),
    path("robots.txt", robots, name="robots"),
    path("sitemap.xml", sitemap_views.index, {"sitemaps": sitemaps, "sitemap_url_name": "store_sitemap_section"}, name="store_sitemap"),
    path("sitemap-<section>.xml", sitemap_views.sitemap, {"sitemaps": sitemaps}, name="store_sitemap_section"),
    path("", include("store.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
