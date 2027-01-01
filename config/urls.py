from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.sitemaps import views as sitemap_views
from store.site_assets import manifest, site_icon
from store.sitemaps import robots, sitemaps
from django.urls import include, path
from store.admin import KababBookAdminSite

handler404 = "store.views.page_not_found"
admin.site.__class__ = KababBookAdminSite
urlpatterns = [
    path(settings.ADMIN_URL_PREFIX, admin.site.urls),
    path("favicon.ico", site_icon, {"filename": "store/favicon.ico", "content_type": "image/x-icon"}, name="favicon"),
    path("apple-touch-icon.png", site_icon, {"filename": "store/apple-touch-icon.png", "content_type": "image/png"}, name="apple_touch_icon"),
    path("manifest.json", manifest, name="site_manifest"),
    path("robots.txt", robots, name="robots"),
    path("sitemap.xml", sitemap_views.index, {"sitemaps": sitemaps, "sitemap_url_name": "store_sitemap_section"}, name="store_sitemap"),
    path("sitemap-<section>.xml", sitemap_views.sitemap, {"sitemaps": sitemaps}, name="store_sitemap_section"),
    path("", include("store.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
