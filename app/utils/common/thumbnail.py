"""运行总览的内存缩略图。"""

from io import BytesIO

from PIL import Image


def encode_thumbnail(image: Image.Image) -> bytes:
    image.thumbnail((480, 320), Image.Resampling.BILINEAR)
    output = BytesIO()
    image.convert("RGB").save(output, "JPEG", quality=75)
    return output.getvalue()
