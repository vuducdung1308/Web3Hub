"""Stamp a small text watermark (creator handle) onto a generated cover image."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# Common macOS system font locations, tried in order. Falls back to PIL's built-in
# bitmap font (always available, just smaller/plainer) if none exist.
_FONT_CANDIDATES = [
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/System/Library/Fonts/SFNSText.ttf",
]

MARGIN = 20
PADDING = 10


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in _FONT_CANDIDATES:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def add_watermark(image_path: Path, text: str, font_size: int = 28) -> Path:
    """Stamps `text` in the bottom-right corner with a translucent background pill
    for legibility over any image, and overwrites image_path in place."""
    image = Image.open(image_path).convert("RGBA")
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font = _load_font(font_size)

    bbox = draw.textbbox((0, 0), text, font=font)
    text_w, text_h = bbox[2] - bbox[0], bbox[3] - bbox[1]

    x2, y2 = image.width - MARGIN, image.height - MARGIN
    x1, y1 = x2 - text_w - 2 * PADDING, y2 - text_h - 2 * PADDING

    draw.rounded_rectangle([x1, y1, x2, y2], radius=8, fill=(0, 0, 0, 140))
    draw.text((x1 + PADDING - bbox[0], y1 + PADDING - bbox[1]), text, font=font, fill=(255, 255, 255, 230))

    watermarked = Image.alpha_composite(image, overlay).convert("RGB")
    watermarked.save(image_path)
    return image_path
