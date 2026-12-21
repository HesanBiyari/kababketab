import hashlib
import logging
import re
from io import BytesIO

from django import template
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from PIL import Image, ImageOps

register = template.Library()
logger = logging.getLogger(__name__)
LOCAL_COVERS = re.compile(r"book-covers/[a-f0-9]{64}(?:_[A-Za-z0-9]{7})?\.(?:webp|jpg)")


def thumbnail_name(name):
    digest = hashlib.sha256(f"book-card-v1:{name}".encode()).hexdigest()
    return f"book-covers/{digest}.webp"


def generate_thumbnail(name):
    target = thumbnail_name(name)
    if default_storage.exists(target):
        return True
    try:
        with default_storage.open(name, "rb") as source, Image.open(source) as image:
            if image.width * image.height > 16_000_000:
                return False
            image = ImageOps.exif_transpose(image)
            image.thumbnail((360, 540), Image.Resampling.LANCZOS)
            result = BytesIO()
            image.convert("RGB").save(result, "WEBP", quality=78)
        default_storage.save(target, ContentFile(result.getvalue()))
        return True
    except (OSError, ValueError, Image.DecompressionBombError):
        logger.warning("Unable to create book card thumbnail for %s", name)
        return False


@register.filter
def card_cover(url):
    name = local_cover_name(url)
    if name:
        target = thumbnail_name(name)
        if default_storage.exists(target):
            return default_storage.url(target)
    return url


def local_cover_name(url):
    if not url:
        return None
    prefix = default_storage.url("")
    if not url.startswith(prefix):
        return None
    name = url[len(prefix):]
    return name if LOCAL_COVERS.fullmatch(name) else None


@register.simple_tag(takes_context=True)
def work_url(context, book):
    """Resolve work URL using request.work_grouping_enabled with zero extra DB queries."""
    request = context.get("request")
    enabled = getattr(request, "work_grouping_enabled", None)
    if enabled is None:
        enabled = context.get("work_grouping_enabled")
    return book.get_work_url(grouping_enabled=enabled)
