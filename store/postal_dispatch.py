from io import BytesIO

from django.core.exceptions import ValidationError


MAX_UPLOAD_SIZE = 15 * 1024 * 1024
MAX_PAGES = 12
MAX_SIDE = 2200


def render_dispatch_upload(upload):
    from PIL import Image, ImageOps
    from pypdfium2 import PdfDocument, PdfiumError

    if upload.size > MAX_UPLOAD_SIZE:
        raise ValidationError("حداکثر حجم فایل ۱۵ مگابایت است.")
    data = upload.read()
    try:
        if data.startswith(b"%PDF-"):
            with PdfDocument(data) as document:
                if not 1 <= len(document) <= MAX_PAGES:
                    raise ValidationError("فایل PDF باید بین ۱ تا ۱۲ صفحه داشته باشد.")
                images = []
                for page in document:
                    try:
                        scale = MAX_SIDE / max(page.get_size())
                        bitmap = page.render(scale=scale)
                        try:
                            images.append(encode_page(bitmap.to_pil()))
                        finally:
                            bitmap.close()
                    finally:
                        page.close()
                return images
        with Image.open(BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as image:
            if image.width * image.height > 25_000_000:
                raise ValidationError("ابعاد عکس بیش از حد مجاز است.")
            return [encode_page(ImageOps.exif_transpose(image))]
    except (OSError, ValueError, PdfiumError, Image.DecompressionBombError) as error:
        raise ValidationError("یک عکس JPG، PNG یا WebP یا یک PDF سالم بارگذاری کنید.") from error


def encode_page(image):
    image = image.convert("RGBA")
    image.thumbnail((MAX_SIDE, MAX_SIDE))
    background = image.convert("RGB")
    background.paste("white", mask=image.getchannel("A").point(lambda alpha: 255 - alpha))
    result = BytesIO()
    background.save(result, format="JPEG", quality=86, optimize=True)
    return result.getvalue()
