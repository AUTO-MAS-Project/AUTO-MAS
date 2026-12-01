"""社区通知图片绘制；由宿主在提交线程工作前加载 Pillow 及图片插件。"""

from __future__ import annotations

import re
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# Pillow 的编码器插件也先在调用线程载入，工作线程只测量、绘制和编码。
Image.init()


def encode_screenshot(data: bytes, *, quality: int) -> bytes:
    with Image.open(BytesIO(data)) as image:
        buffer = BytesIO()
        image.convert("RGB").save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


_FONT_CANDIDATES = (
    Path("C:/Windows/Fonts/msyh.ttc"),
    Path("C:/Windows/Fonts/simhei.ttf"),
    Path("/System/Library/Fonts/PingFang.ttc"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
    Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
)
_SYMBOL_FONT_CANDIDATES = (
    Path("C:/Windows/Fonts/seguiemj.ttf"),
    Path("/System/Library/Fonts/Apple Color Emoji.ttc"),
    Path("/usr/share/fonts/truetype/noto/NotoEmoji-Regular.ttf"),
    Path("/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"),
)
_SYMBOL_FALLBACK = {"✅": "[OK]", "❌": "[X]", "📥": "[+]"}


def _load_notification_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """加载可显示中文的通知字体，缺失时回退到 Pillow 内置字体。"""

    for path in _FONT_CANDIDATES:
        if path.is_file():
            return ImageFont.truetype(str(path), size)
    return ImageFont.load_default(size=size)


def _load_notification_symbol_font(size: int) -> ImageFont.FreeTypeFont | None:
    """加载通知符号字体，固定尺寸字体不可用时保留文字回退。"""

    for path in _SYMBOL_FONT_CANDIDATES:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size)
            except OSError:
                continue
    return None


def _notification_text_runs(
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    symbol_font: ImageFont.FreeTypeFont | None,
) -> list[tuple[str, ImageFont.FreeTypeFont | ImageFont.ImageFont]]:
    """测量与绘制使用相同字体，避免中文字体缺少图标时产生方框。"""

    runs = []
    for part in re.split(r"([✅❌📥])", text):
        if not part:
            continue
        if part in _SYMBOL_FALLBACK:
            runs.append(
                (part, symbol_font) if symbol_font else (_SYMBOL_FALLBACK[part], font)
            )
        else:
            runs.append((part, font))
    return runs


def _wrap_notification_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    *,
    symbol_font: ImageFont.FreeTypeFont | None = None,
) -> list[str]:
    """按像素宽度换行，兼容中文这类没有空格分隔的长文本。"""

    lines: list[str] = []
    current = ""
    for char in text:
        if char == "\n":
            lines.append(current)
            current = ""
            continue
        candidate = current + char
        candidate_width = sum(
            draw.textlength(part, font=run_font)
            for part, run_font in _notification_text_runs(
                candidate, font=font, symbol_font=symbol_font
            )
        )
        if current and candidate_width > max_width:
            lines.append(current)
            current = char
        else:
            current = candidate
    lines.append(current)
    return lines
