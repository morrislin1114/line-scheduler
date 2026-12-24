"""Render a vertical ibon pickup QR card as PNG bytes."""

from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Optional

import qrcode
from PIL import Image, ImageDraw, ImageFont
from qrcode.constants import ERROR_CORRECT_M

logger = logging.getLogger(__name__)

CARD_WIDTH = 720
CARD_PADDING = 48
QR_BOX = 12
QR_BORDER = 4

_CJK_FONT_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKtc-Regular.otf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansTC-Regular.otf",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "/usr/share/fonts/truetype/arphic/uming.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
    "C:\\Windows\\Fonts\\msjh.ttc",
    "C:\\Windows\\Fonts\\mingliu.ttc",
)

_FONT_GLOBS = (
    "/usr/share/fonts/**/*NotoSansCJK*",
    "/usr/share/fonts/**/*NotoSansTC*",
    "/usr/share/fonts/**/*SourceHanSans*",
    "/usr/share/fonts/**/*wqy*",
    "/usr/share/fonts/**/*CJK*",
    "/usr/share/fonts/**/*PingFang*",
)

_LATIN_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
)


def _font_supports_cjk(path: str) -> bool:
    try:
        font = ImageFont.truetype(path, 32)
        mask = font.getmask("列印取件")
        bbox = mask.getbbox()
    except Exception:
        return False
    return bool(bbox) and bbox[2] > bbox[0] and bbox[3] > bbox[1]


def find_cjk_font() -> Optional[str]:
    """Return a system font path that can draw Traditional Chinese, or None."""
    seen: set[str] = set()
    candidates: list[str] = list(_CJK_FONT_CANDIDATES)
    for pattern in _FONT_GLOBS:
        try:
            root = Path("/usr/share/fonts")
            relative = pattern.split("/usr/share/fonts/", 1)[-1]
            candidates.extend(str(path) for path in root.glob(relative))
        except Exception:
            continue
    for path in candidates:
        if path in seen or not Path(path).is_file():
            continue
        seen.add(path)
        if _font_supports_cjk(path):
            return path
    return None


def find_latin_font() -> Optional[str]:
    for path in _LATIN_FONT_CANDIDATES:
        if Path(path).is_file():
            return path
    return None


def _load_font(path: Optional[str], size: int) -> ImageFont.ImageFont:
    if path:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            logger.info("Font load failed for %s; using default bitmap font", path)
    return ImageFont.load_default()


def _ascii_safe(text: str) -> str:
    cleaned = "".join(char if 32 <= ord(char) < 127 else "_" for char in text)
    cleaned = cleaned.strip("_") or "file"
    if cleaned.startswith("."):
        cleaned = "file" + cleaned
    return cleaned


def _text_size(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


def _wrap_filename(text: str, limit: int = 28, *, ascii_only: bool = False) -> str:
    if len(text) <= limit:
        return text
    suffix = "..." if ascii_only else "…"
    keep = max(1, limit - len(suffix))
    return text[:keep] + suffix


def render_ibon_card(
    pincode: str,
    deadline: str,
    filename: str,
    *,
    font_path: Optional[str] = None,
    force_ascii: bool = False,
) -> bytes:
    """Return a high-contrast PNG card whose QR payload is the 10-digit pincode."""
    cjk_path = None if force_ascii else (font_path or find_cjk_font())
    use_cjk = bool(cjk_path) and not force_ascii
    draw_path = cjk_path if use_cjk else find_latin_font()
    title_font = _load_font(draw_path, 36)
    label_font = _load_font(draw_path, 26)
    code_font = _load_font(draw_path, 52)
    small_font = _load_font(draw_path, 22)

    display_name = filename if use_cjk else _ascii_safe(filename)
    display_name = _wrap_filename(display_name, 32 if use_cjk else 36, ascii_only=not use_cjk)
    if use_cjk:
        title = "7-ELEVEN ibon 雲端列印"
        code_label = "取件編號"
        deadline_label = "列印期限"
        file_label = "檔名"
        hint = "請至 ibon 掃描 QR Code 或輸入取件編號"
    else:
        title = "7-ELEVEN ibon Cloud Print"
        code_label = "Pickup Code"
        deadline_label = "Deadline"
        file_label = "File"
        hint = "Scan the QR code or enter the pickup code at ibon"

    qr = qrcode.QRCode(
        version=None,
        error_correction=ERROR_CORRECT_M,
        box_size=QR_BOX,
        border=QR_BORDER,
    )
    qr.add_data(pincode)
    qr.make(fit=True)
    qr_image = qr.make_image(fill_color="black", back_color="white").convert("RGB")

    probe = Image.new("RGB", (CARD_WIDTH, 200), "white")
    probe_draw = ImageDraw.Draw(probe)
    title_h = _text_size(probe_draw, title, title_font)[1]
    label_h = _text_size(probe_draw, code_label, label_font)[1]
    code_h = _text_size(probe_draw, pincode, code_font)[1]
    small_h = _text_size(probe_draw, hint, small_font)[1]
    name_h = _text_size(probe_draw, display_name, label_font)[1]

    height = (
        CARD_PADDING
        + title_h
        + 28
        + qr_image.height
        + 28
        + label_h
        + 8
        + code_h
        + 24
        + label_h
        + 8
        + small_h
        + 24
        + label_h
        + 8
        + name_h
        + 20
        + small_h
        + CARD_PADDING
    )
    card = Image.new("RGB", (CARD_WIDTH, height), "white")
    draw = ImageDraw.Draw(card)
    draw.rectangle((0, 0, CARD_WIDTH, 16), fill="#f15a22")

    y = CARD_PADDING
    _draw_centered(draw, title, title_font, y, fill="#111111")
    y += title_h + 28
    qr_x = (CARD_WIDTH - qr_image.width) // 2
    card.paste(qr_image, (qr_x, y))
    y += qr_image.height + 28
    _draw_centered(draw, code_label, label_font, y, fill="#555555")
    y += label_h + 8
    _draw_centered(draw, pincode, code_font, y, fill="#111111")
    y += code_h + 24
    _draw_centered(draw, deadline_label, label_font, y, fill="#555555")
    y += label_h + 8
    deadline_text = deadline or ("—" if use_cjk else "-")
    if not use_cjk:
        deadline_text = _ascii_safe(deadline_text) if deadline else "-"
    _draw_centered(draw, deadline_text, small_font, y, fill="#111111")
    y += small_h + 24
    _draw_centered(draw, file_label, label_font, y, fill="#555555")
    y += label_h + 8
    _draw_centered(draw, display_name, label_font, y, fill="#111111")
    y += name_h + 20
    _draw_centered(draw, hint, small_font, y, fill="#555555")

    buffer = io.BytesIO()
    card.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _draw_centered(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    y: int,
    *,
    fill: str,
) -> None:
    width, _ = _text_size(draw, text, font)
    x = max(CARD_PADDING // 2, (CARD_WIDTH - width) // 2)
    draw.text((x, y), text, font=font, fill=fill)
