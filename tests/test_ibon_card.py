"""QR pickup card rendering, including CJK and ASCII font fallback."""

from io import BytesIO

from PIL import Image

from app.ibon_card import find_cjk_font, render_ibon_card


def _open_png(data: bytes) -> Image.Image:
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    image = Image.open(BytesIO(data))
    image.load()
    return image


def test_card_png_has_nonzero_dimensions():
    png = render_ibon_card("1234567890", "2026/12/27 18:00:00", "報告.pdf")
    image = _open_png(png)
    assert image.format == "PNG"
    assert image.width >= 400
    assert image.height >= 400
    assert image.mode == "RGB"


def test_cjk_font_path_renders_when_available():
    font = find_cjk_font()
    png = render_ibon_card(
        "1234567890",
        "2026/12/27 18:00:00",
        "會議資料.pdf",
        font_path=font,
        force_ascii=False,
    )
    image = _open_png(png)
    assert image.size[0] > 0 and image.size[1] > 0
    extrema = image.convert("L").getextrema()
    assert extrema[0] < 40
    assert extrema[1] > 200


def test_ascii_fallback_without_cjk_font_has_no_replacement_need():
    png = render_ibon_card(
        "1234567890",
        "2026/12/27 18:00:00",
        "會議資料.pdf",
        force_ascii=True,
    )
    image = _open_png(png)
    assert image.width > 0 and image.height > 0
    # ASCII fallback must not depend on a CJK font; default bitmap font is Latin-only.
    extrema = image.convert("L").getextrema()
    assert extrema[0] < extrema[1]
