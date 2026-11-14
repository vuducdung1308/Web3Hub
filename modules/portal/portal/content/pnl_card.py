"""A Binance-Futures-style "position card" image — matching the user's OWN real
Binance app share card exactly (their reference: solid black background with a large
diamond/Binance-logo watermark motif, plain circular avatar, symbol + side + leverage,
one big ROI%, entry/mark price row, footer with referral code + QR). Only the
coin/symbol, side, leverage and prices change between cards — everything else mirrors
that reference layout.

IMPORTANT — the numbers here are ILLUSTRATIVE, not a real filled order: most posted
signals are AI-generated technical analysis, not an actual trade the account opened.
Presenting a fabricated PnL as if it were a real screenshot would be misleading (and is
exactly the kind of fake-trading-result content platforms police hardest). Per the
user's own explicit instruction, every card this module renders MUST carry a large,
high-contrast "simulated" banner — never remove it, shrink it to fine print, or make
it optional. The referral code / display name / QR target are the user's own real
assets; only the price move and PnL are illustrative.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import qrcode
from PIL import Image, ImageDraw, ImageFont

CARD_W, CARD_H = 828, 1104  # 3:4 portrait

BLACK = (5, 5, 6)
GREEN = (14, 203, 129)
RED = (246, 70, 93)
WHITE = (255, 255, 255)
GRAY = (158, 163, 173)
YELLOW = (240, 185, 11)
SIM_BANNER_BG = (240, 185, 11)
SIM_BANNER_FG = (10, 10, 10)

_LABELS = {
    "vi": {
        "perpetual": "Vĩnh cửu", "long": "Mua", "short": "Bán",
        "entry": "Giá vào lệnh", "mark": "Giá đánh dấu", "referral": "Mã giới thiệu",
        "sim_banner": "MÔ PHỎNG MINH HOẠ — KHÔNG PHẢI VỊ THẾ THẬT",
    },
    "en": {
        "perpetual": "Perpetual", "long": "Long", "short": "Short",
        "entry": "Entry Price", "mark": "Mark Price", "referral": "Referral Code",
        "sim_banner": "SIMULATED — NOT A REAL POSITION",
    },
}

_BOLD_CANDIDATES = ["/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/System/Library/Fonts/SFNS.ttf"]
_REGULAR_CANDIDATES = ["/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/SFNS.ttf"]


def _font(bold: bool, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in _BOLD_CANDIDATES if bold else _REGULAR_CANDIDATES:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def _decimals_for(value: float) -> int:
    if value >= 100:
        return 2
    if value >= 1:
        return 4
    if value >= 0.1:
        return 6
    return 7


def _fmt_price(v: float, d: int, language: str) -> str:
    s = f"{v:,.{d}f}"
    return s.replace(",", "\0").replace(".", ",").replace("\0", ".") if language == "vi" else s


def _cover_crop(img: Image.Image, w: int, h: int) -> Image.Image:
    """Resize+center-crop to exactly (w, h), preserving aspect ratio (CSS `cover`)."""
    src_ratio = img.width / img.height
    dst_ratio = w / h
    if src_ratio > dst_ratio:
        new_h, new_w = h, int(h * src_ratio)
    else:
        new_w, new_h = w, int(w / src_ratio)
    img = img.resize((new_w, new_h), Image.LANCZOS)
    x0, y0 = (new_w - w) // 2, (new_h - h) // 2
    return img.crop((x0, y0, x0 + w, y0 + h))


def _circle_avatar(img: Image.Image, size: int) -> Image.Image:
    photo = _cover_crop(img.convert("RGB"), size, size)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size, size), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(photo, (0, 0), mask)
    return out


def _initials_avatar(display_name: str, size: int) -> Image.Image:
    """No-photo fallback: a solid Binance-yellow circle with the name's initials."""
    letters = [w[0] for w in display_name.strip().split() if w][:2]
    initials = "".join(letters).upper() or "?"
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(out)
    d.ellipse((0, 0, size, size), fill=YELLOW + (255,))
    font = _font(True, int(size * 0.42))
    bbox = d.textbbox((0, 0), initials, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    d.text(((size - tw) / 2 - bbox[0], (size - th) / 2 - bbox[1]), initials, font=font, fill=BLACK)
    return out


def _diamond_watermark(w: int, h: int) -> Image.Image:
    """Solid black background with a large stylized diamond motif bleeding off the
    top-right corner — the same visual mood as the user's real Binance app share card,
    without tracing Binance's own trademarked logo file pixel-for-pixel."""
    bg = Image.new("RGB", (w, h), BLACK)
    draw = ImageDraw.Draw(bg)

    def diamond(cx: int, cy: int, r: int, fill) -> None:
        draw.polygon([(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)], fill=fill)

    diamond(int(w * 0.80), int(h * 0.16), int(w * 0.62), (20, 20, 22))
    diamond(int(w * 0.95), int(h * 0.02), int(w * 0.34), (14, 14, 16))
    return bg


def _qr_image(data: str, size: int) -> Image.Image:
    qr = qrcode.QRCode(border=1, box_size=10)
    qr.add_data(data)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    return img.resize((size, size), Image.NEAREST)


@dataclass
class PnlCardResult:
    path: Path
    direction: str
    price_move_pct: float
    pnl_usdt: float
    pnl_pct: float
    entry_price: float
    last_price: float


def generate_pnl_card(
    *,
    display_name: str,
    referral_code: str,
    symbol: str,
    direction: str,  # "LONG" or "SHORT"
    entry_price: float,
    out_path: Path,
    photo_path: str | Path | None = None,
    qr_url: str | None = None,
    language: str = "en",
    leverage: int = 10,
    margin_usdt: float = 10.0,
    move_pct_range: tuple[float, float] = (0.3, 1.5),
) -> PnlCardResult:
    """Renders one card to out_path. The price move is a random draw within
    `move_pct_range` (magnitude, either sign) applied to entry_price — NOT a real fill
    — so the same signal can render as either a small paper gain or a small paper loss,
    same as a genuinely fresh position would naturally show a few minutes in. Only ROI%
    is shown (no dollar PnL), matching the user's real reference card."""
    L = _LABELS.get(language, _LABELS["en"])
    d = _decimals_for(entry_price)
    price_move_pct = random.uniform(*move_pct_range) * random.choice([1, -1])
    mark_price = entry_price * (1 + price_move_pct / 100)
    directional_move_pct = price_move_pct if direction == "LONG" else -price_move_pct
    pnl_usdt = margin_usdt * leverage * directional_move_pct / 100
    pnl_pct = directional_move_pct * leverage

    card = _diamond_watermark(CARD_W, CARD_H)
    draw = ImageDraw.Draw(card)

    # --- avatar + name + timestamp ---
    avatar_size = 64
    avatar = _circle_avatar(Image.open(photo_path), avatar_size) if photo_path else _initials_avatar(display_name, avatar_size)
    card.paste(avatar, (44, 44), avatar)
    draw.text((124, 46), display_name, font=_font(True, 30), fill=WHITE)
    now = datetime.now().astimezone()
    draw.text((124, 84), now.strftime("%Y-%m-%d %H:%M:%S"), font=_font(False, 20), fill=GRAY)

    # --- symbol / side / leverage ---
    y = 360
    draw.text((44, y), f"{symbol} {L['perpetual']}", font=_font(True, 34), fill=WHITE)
    y += 56
    side_color = GREEN if direction == "LONG" else RED
    side_label = L["long"] if direction == "LONG" else L["short"]
    draw.text((44, y), side_label, font=_font(True, 26), fill=side_color)
    side_w = draw.textbbox((0, 0), side_label, font=_font(True, 26))[2]
    draw.text((44 + side_w + 14, y), "|", font=_font(False, 26), fill=GRAY)
    draw.text((44 + side_w + 34, y), f"{leverage}x", font=_font(True, 26), fill=GRAY)

    # --- big ROI% (no dollar amount — matches the real reference card) ---
    y += 86
    pnl_color = GREEN if pnl_pct >= 0 else RED
    pnl_str = _fmt_price(pnl_pct, 2, language)
    pnl_str = ("+" if pnl_pct >= 0 else "") + pnl_str + "%"
    draw.text((44, y), pnl_str, font=_font(True, 76), fill=pnl_color)

    # --- entry / mark price ---
    y += 130
    draw.text((44, y), L["entry"], font=_font(False, 22), fill=GRAY)
    draw.text((44 + CARD_W * 0.44, y), L["mark"], font=_font(False, 22), fill=GRAY)
    y += 34
    draw.text((44, y), _fmt_price(entry_price, d, language), font=_font(True, 28), fill=WHITE)
    draw.text((44 + CARD_W * 0.44, y), _fmt_price(mark_price, d, language), font=_font(True, 28), fill=WHITE)

    # --- divider + mandatory simulated banner ---
    band_top = y + 90
    draw.line([(0, band_top), (CARD_W, band_top)], fill=(40, 40, 40), width=1)

    banner_h = 46
    banner_top = band_top + 20
    draw.rectangle([0, banner_top, CARD_W, banner_top + banner_h], fill=SIM_BANNER_BG)
    bf = _font(True, 22)
    bw = draw.textbbox((0, 0), L["sim_banner"], font=bf)[2]
    draw.text(((CARD_W - bw) / 2, banner_top + (banner_h - 26) / 2), L["sim_banner"], font=bf, fill=SIM_BANNER_FG)

    # --- footer: BINANCE FUTURES + referral code, QR on the right ---
    foot_y = banner_top + banner_h + 30
    draw.text((44, foot_y), "BINANCE FUTURES", font=_font(True, 26), fill=YELLOW)
    draw.text((44, foot_y + 40), f"{L['referral']}  {referral_code}", font=_font(False, 22), fill=GRAY)
    if qr_url:
        qr_size = 110
        qr = _qr_image(qr_url, qr_size)
        pad = 10
        draw.rectangle(
            [CARD_W - 44 - qr_size - pad, foot_y - pad, CARD_W - 44 + pad, foot_y + qr_size + pad],
            fill=WHITE,
        )
        card.paste(qr, (CARD_W - 44 - qr_size, foot_y))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    card.save(out_path, quality=92)

    return PnlCardResult(
        path=out_path, direction=direction, price_move_pct=price_move_pct,
        pnl_usdt=pnl_usdt, pnl_pct=pnl_pct, entry_price=entry_price, last_price=mark_price,
    )
