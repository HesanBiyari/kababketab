from django.http import JsonResponse
from django.templatetags.static import static
from django.views.decorators.http import require_safe


@require_safe
def manifest(request):
    return JsonResponse({
        "name": "کتابفروشی کباب و کتاب",
        "short_name": "کباب و کتاب",
        "id": "/",
        "start_url": "/",
        "scope": "/",
        "lang": "fa",
        "dir": "rtl",
        "display": "standalone",
        "theme_color": "#c32131",
        "background_color": "#ffffff",
        "icons": [
            {"src": static(f"store/app-icon-{size}.png"), "sizes": f"{size}x{size}", "type": "image/png"}
            for size in (192, 512)
        ],
    }, content_type="application/manifest+json")


@require_safe
def site_icon(request, filename, content_type):
    from django.contrib.staticfiles.storage import staticfiles_storage
    from django.http import FileResponse

    # Static finder serves source assets on the development runserver.
    if not staticfiles_storage.exists(filename):
        from django.contrib.staticfiles import finders

        file = open(finders.find(filename), "rb")
    else:
        file = staticfiles_storage.open(filename, "rb")
    response = FileResponse(file, content_type=content_type)
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response
