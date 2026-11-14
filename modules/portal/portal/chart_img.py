"""Render a small candlestick PNG for a signal, to attach to the Telegram push.

Pure standard library — no plotting deps, no headless browser. A tiny RGB
framebuffer + a stdlib-zlib PNG encoder + a 5x7 bitmap font. Fast (a few ms) and
deterministic, which matters for a LaunchAgent.

    render_signal_chart(symbol, interval, candles, entry=..., stop_loss=...,
                        tp1=..., tp2=..., direction="LONG") -> bytes | None
"""

from __future__ import annotations

import logging
import struct
import zlib
from typing import List, Optional, Sequence, Tuple

log = logging.getLogger("portal.chart_img")

# ---- palette (matches the portal's dark theme) ------------------------------
BG = (13, 17, 23)
GRID = (27, 36, 49)
TEXT = (139, 148, 158)
TITLE = (230, 237, 243)
FAINT = (110, 118, 129)
UP = (63, 185, 80)
DOWN = (248, 81, 73)
C_ENTRY = (88, 166, 255)
C_SL = (248, 81, 73)
C_TP1 = (63, 185, 80)
C_TP2 = (46, 160, 67)
C_GOLD = (240, 185, 11)
C_PURPLE = (167, 139, 250)

W, H = 1180, 560
L, R, T, B = 18, 168, 52, 58          # margins; right strip holds the price tags
PLOT_W, PLOT_H = W - L - R, H - T - B
VOL_H = int(PLOT_H * 0.15)
FS = 3                                # font pixel scale -> 15x21 glyphs
GLYPH_W = 5 * FS + FS                 # advance incl. 1px spacing, scaled


# ------------------------------------------------------------------ framebuffer
class _Canvas:
    __slots__ = ("w", "h", "buf")

    def __init__(self, w: int, h: int, bg: Tuple[int, int, int]):
        self.w, self.h = w, h
        self.buf = bytearray(bg * (w * h))

    def px(self, x: int, y: int, c: Tuple[int, int, int]) -> None:
        if 0 <= x < self.w and 0 <= y < self.h:
            i = (y * self.w + x) * 3
            self.buf[i:i + 3] = bytes(c)

    def rect(self, x0: int, y0: int, x1: int, y1: int, c: Tuple[int, int, int]) -> None:
        x0, x1 = sorted((max(0, x0), min(self.w, x1)))
        y0, y1 = sorted((max(0, y0), min(self.h, y1)))
        row = bytes(c) * (x1 - x0)
        for y in range(y0, y1):
            i = (y * self.w + x0) * 3
            self.buf[i:i + len(row)] = row

    def hline(self, x0: int, x1: int, y: int, c, dash: int = 0) -> None:
        if x0 > x1:
            x0, x1 = x1, x0
        for x in range(x0, x1 + 1):
            if not dash or (x // dash) % 2 == 0:
                self.px(x, y, c)

    def vline(self, x: int, y0: int, y1: int, c) -> None:
        if y0 > y1:
            y0, y1 = y1, y0
        for y in range(y0, y1 + 1):
            self.px(x, y, c)

    def line(self, x0: float, y0: float, x1: float, y1: float, c, dash: int = 0) -> None:
        """Simple stepped line (no anti-aliasing — fine for a decorative overlay)."""
        x0, y0, x1, y1 = int(x0), int(y0), int(x1), int(y1)
        dx, dy = x1 - x0, y1 - y0
        steps = max(abs(dx), abs(dy), 1)
        for i in range(steps + 1):
            if dash and (i // dash) % 2:
                continue
            self.px(x0 + dx * i // steps, y0 + dy * i // steps, c)

    def rect_alpha(self, x0: int, y0: int, x1: int, y1: int, c: Tuple[int, int, int], alpha: float) -> None:
        """Alpha-blended fill — for shaded zones where a flat rect would hide the
        candles underneath."""
        x0, x1 = sorted((max(0, x0), min(self.w, x1)))
        y0, y1 = sorted((max(0, y0), min(self.h, y1)))
        for y in range(y0, y1):
            row = (y * self.w + x0) * 3
            for x in range(x1 - x0):
                i = row + x * 3
                for k in range(3):
                    self.buf[i + k] = int(self.buf[i + k] * (1 - alpha) + c[k] * alpha)

    def text(self, s: str, x: int, y: int, c, scale: int = FS) -> int:
        for ch in s.upper():
            g = _FONT.get(ch, _FONT["?"])
            for ry, bits in enumerate(g):
                for rx in range(5):
                    if bits & (1 << (4 - rx)):
                        self.rect(x + rx * scale, y + ry * scale,
                                  x + rx * scale + scale, y + ry * scale + scale, c)
            x += 5 * scale + scale
        return x

    def text_w(self, s: str, scale: int = FS) -> int:
        return len(s) * (5 * scale + scale)

    def png(self) -> bytes:
        stride = self.w * 3
        raw = bytearray()
        for y in range(self.h):
            raw.append(0)
            raw += self.buf[y * stride:(y + 1) * stride]

        def chunk(tag: bytes, data: bytes) -> bytes:
            return (struct.pack(">I", len(data)) + tag + data
                    + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

        return (b"\x89PNG\r\n\x1a\n"
                + chunk(b"IHDR", struct.pack(">IIBBBBB", self.w, self.h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
                + chunk(b"IEND", b""))


# ---------------------------------------------------------------- 5x7 bitmap font
# rows top->bottom, low 5 bits, MSB = leftmost column.
_FONT = {
    " ": (0, 0, 0, 0, 0, 0, 0),
    "?": (0x0E, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04),
    ".": (0, 0, 0, 0, 0, 0x0C, 0x0C),
    ",": (0, 0, 0, 0, 0x0C, 0x04, 0x08),
    "-": (0, 0, 0, 0x1F, 0, 0, 0),
    "+": (0, 0x04, 0x04, 0x1F, 0x04, 0x04, 0),
    ":": (0, 0x0C, 0x0C, 0, 0x0C, 0x0C, 0),
    "/": (0x01, 0x01, 0x02, 0x04, 0x08, 0x10, 0x10),
    "%": (0x19, 0x19, 0x02, 0x04, 0x08, 0x13, 0x13),
    "0": (0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E),
    "1": (0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E),
    "2": (0x0E, 0x11, 0x01, 0x02, 0x04, 0x08, 0x1F),
    "3": (0x1F, 0x02, 0x04, 0x02, 0x01, 0x11, 0x0E),
    "4": (0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02),
    "5": (0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E),
    "6": (0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E),
    "7": (0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08),
    "8": (0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E),
    "9": (0x0E, 0x11, 0x11, 0x0F, 0x01, 0x02, 0x0C),
    "A": (0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11),
    "B": (0x1E, 0x11, 0x11, 0x1E, 0x11, 0x11, 0x1E),
    "C": (0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E),
    "D": (0x1C, 0x12, 0x11, 0x11, 0x11, 0x12, 0x1C),
    "E": (0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F),
    "F": (0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10),
    "G": (0x0E, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0F),
    "H": (0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11),
    "I": (0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E),
    "J": (0x07, 0x02, 0x02, 0x02, 0x02, 0x12, 0x0C),
    "K": (0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11),
    "L": (0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1F),
    "M": (0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11),
    "N": (0x11, 0x19, 0x15, 0x13, 0x11, 0x11, 0x11),
    "O": (0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E),
    "P": (0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10),
    "Q": (0x0E, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0D),
    "R": (0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11),
    "S": (0x0F, 0x10, 0x10, 0x0E, 0x01, 0x01, 0x1E),
    "T": (0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04),
    "U": (0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E),
    "V": (0x11, 0x11, 0x11, 0x11, 0x11, 0x0A, 0x04),
    "W": (0x11, 0x11, 0x11, 0x15, 0x15, 0x1B, 0x11),
    "X": (0x11, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0x11),
    "Y": (0x11, 0x11, 0x0A, 0x04, 0x04, 0x04, 0x04),
    "Z": (0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F),
}


def _fmt(v: Optional[float]) -> str:
    if v is None:
        return ""
    a = abs(v)
    if a >= 1000:
        return f"{v:,.2f}"
    if a >= 1:
        return f"{v:.4f}"
    return f"{v:.6f}"


def _draw_overlays(cv: "_Canvas", full: Sequence[Sequence], n: int, y_of, L: int, PLOT_W: int, slot: float) -> None:
    """Trendlines, S/R zones, RSI divergence markers, liquidity pools, volume profile
    — the same chartlab.py heuristics the web dashboard's interactive chart uses,
    computed over the SAME candles already being plotted (no re-fetch). `full` is the
    complete candle history passed to render_signal_chart (not just the visible tail),
    so pivots/trendlines can reference points before the visible window; those get
    clipped to the left edge rather than drawn off-canvas."""
    from .chartlab import compute_overlays

    chart_candles = [
        {"t": r[0] // 1000, "o": float(r[1]), "h": float(r[2]), "l": float(r[3]), "c": float(r[4]),
         "v": float(r[5]) if len(r) > 5 else 0.0}
        for r in full
    ]
    overlays = compute_overlays(chart_candles)
    offset = len(full) - n  # tail candle i == full candle (offset + i)
    time_pos = {row["t"]: i for i, row in enumerate(chart_candles)}

    def x_of(t: int) -> Optional[float]:
        idx = time_pos.get(t)
        if idx is None:
            return None
        xi = max(0.0, min(n - 1.0, idx - offset))
        return L + xi * slot + slot / 2

    def in_view(t: int) -> bool:
        """True if t's candle is within the visible tail — used to skip a divergence
        marker whose pivot(s) would otherwise collapse to the clipped left edge and
        land on top of the S/R label there."""
        idx = time_pos.get(t)
        return idx is not None and 0 <= idx - offset <= n - 1

    # support / resistance zones (top 2 by touches — this canvas's chunky bitmap font
    # needs more room per label than the matplotlib chart, so fewer zones stay legible)
    for z in overlays.get("sr_zones", [])[:2]:
        color = DOWN if z["kind"] == "resistance" else UP
        y0, y1 = y_of(z["high"]), y_of(z["low"])
        cv.rect_alpha(L, min(y0, y1), L + PLOT_W, max(y0, y1), color, 0.10)
        cv.text(f"{'R' if z['kind'] == 'resistance' else 'S'}{z['touches']}", L + 3, (y0 + y1) // 2 - 5, color, 2)

    # trendlines: diagonal, dashed once broken
    for tl in overlays.get("trendlines", []):
        p1, p2 = tl["points"]
        x1, x2 = x_of(p1["t"]), x_of(p2["t"])
        if x1 is None or x2 is None:
            continue
        color = UP if tl["kind"] == "up" else DOWN
        cv.line(x1, y_of(p1["price"]), x2, y_of(p2["price"]), color, dash=4 if tl["broken"] else 0)

    # RSI divergence: connect the two pivots, mark the later one (most recent 2 only,
    # and only if the later pivot actually falls within the visible tail — otherwise
    # both ends clip to the same left-edge pixel as a degenerate stub)
    for dv in overlays.get("divergences", [])[-2:]:
        p1, p2 = dv["price"][0], dv["price"][1]
        if not in_view(p2["t"]):
            continue
        x1, x2 = x_of(p1["t"]), x_of(p2["t"])
        if x1 is None or x2 is None:
            continue
        color = DOWN if dv["kind"] == "bearish" else UP
        y1, y2 = y_of(p1["v"]), y_of(p2["v"])
        cv.line(x1, y1, x2, y2, color, dash=3)
        cv.rect(int(x2) - 3, y2 - 3, int(x2) + 3, y2 + 3, color)
        cv.text(dv["kind"][:4], int(x2) + 5, y2 - 5, color, 2)

    # liquidity pools (top 2): thin dotted gold lines
    for pool in overlays.get("liquidity", {}).get("pools", [])[:2]:
        yy = y_of(pool["price"])
        cv.hline(L, L + PLOT_W, yy, C_GOLD, dash=5)
        cv.text(f"LIQ{pool['count']}", L + 3, yy - 16, C_GOLD, 2)

    # volume profile: alpha-blended horizontal bars hugging the right edge of the plot
    vp = overlays.get("volume_profile") or {}
    bins = vp.get("bins") or []
    if len(bins) >= 2:
        max_vol = vp.get("max_bin_volume") or max(b["volume"] for b in bins) or 1.0
        step_price = bins[1]["price"] - bins[0]["price"]
        vp_max_w = int(PLOT_W * 0.14)
        for b in bins:
            w = int((b["volume"] / max_vol) * vp_max_w)
            if w <= 0:
                continue
            yc = y_of(b["price"])
            half_h = max(1, int(abs(y_of(b["price"] + step_price / 2) - y_of(b["price"] - step_price / 2)) / 2))
            cv.rect_alpha(L + PLOT_W - w, yc - half_h, L + PLOT_W, yc + half_h, C_PURPLE, 0.18)
        if vp.get("poc"):
            yy = y_of(vp["poc"])
            cv.hline(L, L + PLOT_W, yy, C_PURPLE, dash=0)
            cv.text("POC", L + PLOT_W - 30, yy - 16, C_PURPLE, 2)


# candles: [[open_time_ms, o, h, l, c, v, ...], ...] oldest-first (market.klines_raw)
def render_signal_chart(
    symbol: str,
    interval: str,
    candles: Sequence[Sequence],
    *,
    entry: Optional[float] = None,
    stop_loss: Optional[float] = None,
    tp1: Optional[float] = None,
    tp2: Optional[float] = None,
    direction: str = "",
    bars: int = 72,
) -> Optional[bytes]:
    try:
        full = [r for r in candles if r and len(r) >= 5]
        rows = full[-max(24, bars):]
        if len(rows) < 24:
            return None
        o = [float(r[1]) for r in rows]
        hi_ = [float(r[2]) for r in rows]
        lo_ = [float(r[3]) for r in rows]
        cl = [float(r[4]) for r in rows]
        vol = [float(r[5]) if len(r) > 5 else 0.0 for r in rows]
        n = len(rows)

        lines = [
            (entry, C_ENTRY, "ENTRY", False),
            (stop_loss, C_SL, "SL", True),
            (tp1, C_TP1, "TP1", True),
            (tp2, C_TP2, "TP2", True),
        ]
        lo = min(lo_)
        hi = max(hi_)
        for v, *_ in lines:
            if v is not None:
                lo, hi = min(lo, v), max(hi, v)
        span = (hi - lo) or (hi * 0.01) or 1.0
        lo -= span * 0.06
        hi += span * 0.06

        cv = _Canvas(W, H, BG)

        def y_of(p: float) -> int:
            return int(T + PLOT_H - (p - lo) / (hi - lo) * PLOT_H)

        # grid + right-side price scale
        for i in range(5):
            p = lo + (hi - lo) * i / 4
            yy = y_of(p)
            cv.hline(L, L + PLOT_W, yy, GRID)
            cv.text(_fmt(p), L + PLOT_W + 10, yy - 10, TEXT, 2)

        slot = PLOT_W / n
        bw = max(2, int(slot * 0.6))

        # volume strip
        vmax = max(vol) or 1.0
        vfloor = T + PLOT_H
        for i in range(n):
            x = int(L + i * slot + (slot - bw) / 2)
            vh = int(vol[i] / vmax * VOL_H)
            c = (24, 58, 33) if cl[i] >= o[i] else (63, 27, 27)
            cv.rect(x, vfloor - vh, x + bw, vfloor, c)

        # trendlines / S-R / divergence / liquidity / volume profile — drawn before the
        # candles so zones/bars sit as background context, not tinted over the wicks.
        try:
            _draw_overlays(cv, full, n, y_of, L, PLOT_W, slot)
        except Exception:
            log.exception("chart overlay render failed")  # decorative — never break the chart

        # candles
        for i in range(n):
            xc = int(L + i * slot + slot / 2)
            x = int(L + i * slot + (slot - bw) / 2)
            up = cl[i] >= o[i]
            c = UP if up else DOWN
            cv.vline(xc, y_of(hi_[i]), y_of(lo_[i]), c)
            yo, yct = y_of(o[i]), y_of(cl[i])
            if abs(yct - yo) < 1:
                yct = yo + 1
            cv.rect(x, min(yo, yct), x + bw, max(yo, yct), c)

        # signal price lines + right-edge tags
        def tag(yy: int, s: str, c) -> None:
            yy = max(T + 12, min(T + PLOT_H - 12, yy))
            tw = min(cv.text_w(s, 2) + 12, R - 6)
            cv.rect(L + PLOT_W + 4, yy - 12, L + PLOT_W + 4 + tw, yy + 12, c)
            cv.text(s, L + PLOT_W + 10, yy - 7, BG, 2)

        for v, c, label, dash in lines:
            if v is None:
                continue
            yy = y_of(v)
            cv.hline(L, L + PLOT_W, yy, c, dash=6 if dash else 0)
            if not dash:
                cv.hline(L, L + PLOT_W, yy + 1, c)
            tag(yy, f"{label} {_fmt(v)}", c)

        # last price — skip if an entry line already sits on top of it
        last_y = y_of(cl[-1])
        if entry is None or abs(y_of(entry) - last_y) > 16:
            lc = UP if cl[-1] >= o[-1] else DOWN
            tag(last_y, _fmt(cl[-1]), lc)

        # title + footer
        title = f"{symbol}  {interval}"
        if direction:
            title += f"  {direction.upper()}"
        cv.text(title, L, 14, TITLE, FS)
        from datetime import datetime, timezone
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        cv.text(f"BINANCE AGENT OS SIGNAL PORTAL   {stamp}",
                L, H - B + 24, FAINT, 2)

        return cv.png()
    except Exception:
        log.exception("chart render failed")
        return None
