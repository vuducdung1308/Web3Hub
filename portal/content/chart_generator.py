"""Render a post's annotated price chart as a styled PNG — real OHLCV candles +
EMA20/50/200 + key levels, laid out like a trading-desk analysis card:
framed border, header with OHLC + bias, right-hand info panel, shaded risk/reward
zones, pill level labels, volume subpanel, footer.

Everything plotted is real data from src/price_data + src/indicators. The levels
drawn are exactly the ones in the post text — no synthetic prices.

  generate_signal_chart(signal, ...)  -> entry / invalidation / target lines + zones
  generate_market_chart(snap,   ...)  -> 20-bar high / low lines (no trade)

Vendored from /Users/aaa/Binansquare/src/chart_generator.py — unchanged except the
src.* imports below, which resolve via BOT_ROOT on sys.path (see ._bot_path) instead
of sibling modules in the same package.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import mplfinance as mpf
import pandas as pd
from matplotlib.patches import FancyBboxPatch

from . import _bot_path  # noqa: F401  (side effect: BOT_ROOT on sys.path)
from ..chartlab import compute_overlays
from src.indicators import ema
from src.price_data import Candle
from src.signal_engine import EMA_FAST_TREND, EMA_SLOW_TREND, EMA_ULTRAFAST_TREND, MarketSnapshot, TradeSignal

CANDLES_ON_CHART = 96
GREEN, RED, GOLD, BLUE = "#2ebd85", "#f6465d", "#f0b90b", "#4a90e2"
PURPLE = "#a78bfa"
BG = "#0d1017"
PANEL_BG = "#161b24"


def _candles_to_dicts(candles: list[Candle]) -> list[dict]:
    return [
        {"t": c.open_time // 1000, "o": c.open, "h": c.high, "l": c.low, "c": c.close, "v": c.volume}
        for c in candles
    ]


def _draw_overlays(price_ax, candles: list[Candle], n_tail: int, decimals: int) -> None:
    """Trendlines, S/R zones, RSI divergence markers, liquidity pools, volume profile
    — same chartlab.py heuristics the web dashboard's interactive chart uses, computed
    over the SAME candles already being plotted (no re-fetch). x-axis is plain integer
    candle-index (0..n_tail-1) — verified empirically against mplfinance's own layout,
    it does not use real calendar-time spacing."""
    overlays = compute_overlays(_candles_to_dicts(candles))
    offset = len(candles) - n_tail  # tail[i] == candles[offset + i]
    time_pos = {c.open_time // 1000: i for i, c in enumerate(candles)}

    def x_of(t: int) -> Optional[float]:
        idx = time_pos.get(t)
        if idx is None:
            return None
        return max(0.0, min(n_tail - 1.0, idx - offset))

    def in_view(t: int) -> bool:
        """True if t's candle is within the visible tail — a divergence whose later
        pivot is older than that would otherwise clip both ends to the same edge."""
        idx = time_pos.get(t)
        return idx is not None and 0 <= idx - offset <= n_tail - 1

    xlim = price_ax.get_xlim()

    # --- support / resistance zones: full-width shaded bands (top 3 by touches —
    # chartlab returns up to 5, more than that just stacks unreadable labels) ---
    for z in overlays.get("sr_zones", [])[:3]:
        color = RED if z["kind"] == "resistance" else GREEN
        price_ax.axhspan(z["low"], z["high"], facecolor=color, alpha=0.08, zorder=0)
        price_ax.annotate(
            f"{'R' if z['kind'] == 'resistance' else 'S'}·{z['touches']}",
            xy=(0.0, z["mid"]), xycoords=("axes fraction", "data"),
            va="center", ha="left", fontsize=6, color=color, fontweight="bold",
            alpha=0.85, zorder=4, annotation_clip=False,
            xytext=(2, 5), textcoords="offset points",
        )

    # --- trendlines: diagonal, dotted once broken ---
    for tl in overlays.get("trendlines", []):
        p1, p2 = tl["points"]
        x1, x2 = x_of(p1["t"]), x_of(p2["t"])
        if x1 is None or x2 is None or x1 == x2:
            continue
        color = GREEN if tl["kind"] == "up" else RED
        price_ax.plot(
            [x1, x2], [p1["price"], p2["price"]], color=color, linewidth=1.1,
            linestyle=":" if tl["broken"] else "--", alpha=0.8, zorder=3,
        )

    # --- RSI divergence: connect the two price pivots, mark the later one (most
    # recent 2 only — chartlab returns up to 4) ---
    for dv in overlays.get("divergences", [])[-2:]:
        p1, p2 = dv["price"][0], dv["price"][1]
        if not in_view(p2["t"]):
            continue
        x1, x2 = x_of(p1["t"]), x_of(p2["t"])
        if x1 is None or x2 is None:
            continue
        color = RED if dv["kind"] == "bearish" else GREEN
        y1, y2 = p1["v"], p2["v"]
        price_ax.plot([x1, x2], [y1, y2], color=color, linewidth=1.0, linestyle="-.", alpha=0.75, zorder=3)
        price_ax.scatter([x2], [y2], s=22, color=color, marker="v" if dv["kind"] == "bearish" else "^",
                          zorder=5, edgecolors=BG, linewidths=0.5)
        price_ax.annotate(
            f"{dv['kind']} div", xy=(x2, y2), xytext=(2, 6 if dv["kind"] == "bearish" else -10),
            textcoords="offset points", fontsize=6, color=color, fontweight="bold", zorder=5,
        )

    # --- liquidity pools: thin gold dotted lines (top 2 — more just clutters the
    # same left edge the S/R labels already use) ---
    for pool in overlays.get("liquidity", {}).get("pools", [])[:2]:
        price_ax.axhline(pool["price"], color=GOLD, linewidth=0.8, linestyle=(0, (1, 2)), alpha=0.55, zorder=2)
        price_ax.annotate(
            f"liq·{pool['count']}", xy=(0.0, pool["price"]), xycoords=("axes fraction", "data"),
            va="center", ha="left", fontsize=6, color=GOLD, alpha=0.8, zorder=4,
            xytext=(2, -8), textcoords="offset points", annotation_clip=False,
        )

    # --- volume profile: horizontal bars hugging the right edge ---
    vp = overlays.get("volume_profile") or {}
    bins = vp.get("bins") or []
    if len(bins) >= 2:
        max_vol = vp.get("max_bin_volume") or max(b["volume"] for b in bins) or 1.0
        step = bins[1]["price"] - bins[0]["price"]
        vp_max_width = (xlim[1] - xlim[0]) * 0.16
        for b in bins:
            w = (b["volume"] / max_vol) * vp_max_width
            if w <= 0:
                continue
            price_ax.barh(
                b["price"], width=w, left=xlim[1] - w, height=step * 0.9,
                color=BLUE, alpha=0.16, zorder=0, edgecolor="none",
            )
        if vp.get("poc"):
            price_ax.axhline(vp["poc"], color=BLUE, linewidth=0.9, linestyle="-", alpha=0.5, zorder=2)
            price_ax.annotate(
                "POC", xy=(1.0, vp["poc"]), xycoords=("axes fraction", "data"),
                va="center", ha="right", fontsize=6, color=BLUE, fontweight="bold",
                alpha=0.9, zorder=4, xytext=(-2, 8), textcoords="offset points", annotation_clip=False,
            )


def _decimals_for(value: float) -> int:
    if value >= 100:
        return 2
    if value >= 1:
        return 4
    return 6


def _fmt(v: float, d: int) -> str:
    return f"{v:,.{d}f}"


def _ema_tail(closes: list[float], period: int, n: int) -> list[float]:
    series = ema(closes, period)
    if not series:
        return [float("nan")] * n
    if len(series) >= n:
        return series[-n:]
    return [float("nan")] * (n - len(series)) + series


@dataclass
class _ChartMeta:
    symbol: str
    timeframe: str
    bias_label: str  # "BULLISH BIAS" / "BEARISH BIAS" / "NEUTRAL"
    bias_color: str
    decimals: int
    ohlc: tuple[float, float, float, float]
    pct_change: float
    levels: list[tuple[float, str, str]]  # (price, label, color) — drawn as dashed hline + right pill
    zones: list[tuple[float, float, str]] = field(default_factory=list)  # (y0, y1, color) shaded on right 45%
    panel_left: list[tuple[str, str]] = field(default_factory=list)  # (label, value) for the LEVELS box
    panel_right: list[tuple[str, str]] = field(default_factory=list)  # (label, value) for the INDICATORS box


def _style():
    return mpf.make_mpf_style(
        base_mpf_style="nightclouds",
        marketcolors=mpf.make_marketcolors(up=GREEN, down=RED, edge="inherit", wick="inherit", volume="#39414f"),
        facecolor=BG,
        figcolor=BG,
        gridcolor="#1e2430",
        gridstyle=":",
        rc={"axes.edgecolor": "#2a3140", "ytick.color": "#8b93a3", "xtick.color": "#8b93a3"},
    )


def _pill(ax, y: float, text: str, color: str):
    # ha="left" so the label extends RIGHTWARD from the axes' own right edge, into the
    # dedicated margin PLOT_RIGHT frees up — not leftward over the most recent candles,
    # which is exactly the price action a reader needs an unobstructed view of.
    ax.annotate(
        f" {text} ",
        xy=(1.0, y),
        xycoords=("axes fraction", "data"),
        va="center",
        ha="left",
        fontsize=7,
        color="#0d1017",
        fontweight="bold",
        bbox=dict(boxstyle="round,pad=0.3", fc=color, ec="none"),
        clip_on=False,
        annotation_clip=False,
        zorder=8,
    )


def _info_box(fig, x: float, y: float, w: float, h: float, title: str, rows: list[tuple[str, str]]):
    fig.patches.append(
        FancyBboxPatch(
            (x, y), w, h,
            boxstyle="round,pad=0.006,rounding_size=0.012",
            transform=fig.transFigure, fc=PANEL_BG, ec="#2a3140", lw=0.8, zorder=5,
        )
    )
    fig.text(x + 0.012, y + h - 0.028, title, color="#c7ccd6", fontsize=8.5, fontweight="bold", zorder=6)
    line_y = y + h - 0.058
    for label, value in rows:
        fig.text(x + 0.012, line_y, label, color="#8b93a3", fontsize=7.5, zorder=6)
        fig.text(x + w - 0.012, line_y, value, color="#e6e9ef", fontsize=7.5, ha="right", zorder=6, fontweight="bold")
        line_y -= 0.026


def _render(candles: list[Candle], m: _ChartMeta, out_path: Path) -> Path:
    tail = candles[-CANDLES_ON_CHART:]
    closes_full = [c.close for c in candles]
    n = len(tail)
    df = pd.DataFrame(
        {
            "Open": [c.open for c in tail],
            "High": [c.high for c in tail],
            "Low": [c.low for c in tail],
            "Close": [c.close for c in tail],
            "Volume": [c.volume for c in tail],
        },
        index=pd.to_datetime([c.open_time for c in tail], unit="ms"),
    )
    ema_plots = [
        mpf.make_addplot(_ema_tail(closes_full, EMA_ULTRAFAST_TREND, n), color=BLUE, width=0.9),
        mpf.make_addplot(_ema_tail(closes_full, EMA_FAST_TREND, n), color=GOLD, width=0.9),
        mpf.make_addplot(_ema_tail(closes_full, EMA_SLOW_TREND, n), color=GREEN, width=1.1),
    ]
    hlines = dict(
        hlines=[lv[0] for lv in m.levels],
        colors=[lv[2] for lv in m.levels],
        linestyle=["--"] * len(m.levels),
        linewidths=[0.9] * len(m.levels),
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig, axes = mpf.plot(
        df, type="candle", style=_style(), addplot=ema_plots, hlines=hlines, volume=True,
        figratio=(16, 9), figscale=1.35, returnfig=True,
        panel_ratios=(4.5, 1),
    )
    # mplfinance ignores subplots_adjust — compress every axis into the left ~64%
    # of the figure by hand so the right-side info panel has its own clear space
    # and never sits on top of the candles. The 0.64-0.745 gap this leaves is where
    # the price-level pills now sit (see _pill: ha="left") instead of overlapping the
    # most recent candles.
    PLOT_RIGHT = 0.64
    for ax in fig.axes:
        p = ax.get_position()
        if p.x1 > PLOT_RIGHT:
            ax.set_position([p.x0, max(p.y0, 0.12), PLOT_RIGHT - p.x0, min(p.height, 0.74)])
    price_ax = axes[0]

    # --- trendlines / S-R / divergence / liquidity / volume profile (chartlab.py) ---
    try:
        _draw_overlays(price_ax, candles, n, m.decimals)
    except Exception:
        pass  # decorative — never let an overlay glitch break the post

    # --- shaded risk / reward zones on the right ~45% of the plot ---
    x0, x1 = price_ax.get_xlim()
    zx = x0 + (x1 - x0) * 0.55
    for y0, y1, color in m.zones:
        price_ax.axhspan(min(y0, y1), max(y0, y1), xmin=0.55, xmax=1.0, facecolor=color, alpha=0.14, zorder=0)
    _ = zx  # (kept for readability)

    # --- right-edge pill labels ---
    for price, label, color in m.levels:
        _pill(price_ax, price, f"{label}  {_fmt(price, m.decimals)}", color)

    # --- header ---
    o, h, low, c = m.ohlc
    fig.text(0.055, 0.945, f"◆  {m.symbol} Technical Analysis", color="#e6e9ef", fontsize=14, fontweight="bold")
    fig.text(0.055, 0.945, "", color="#8b93a3")
    fig.text(0.30, 0.947, f"·  {m.timeframe}", color="#8b93a3", fontsize=11)
    fig.text(0.978, 0.945, f"{m.bias_label}  {'▲' if m.bias_color == GREEN else '▼' if m.bias_color == RED else ''}",
             color=m.bias_color, fontsize=11, fontweight="bold", ha="right")
    chg_color = GREEN if m.pct_change >= 0 else RED
    fig.text(
        0.055, 0.905,
        f"O {_fmt(o, m.decimals)}   H {_fmt(h, m.decimals)}   L {_fmt(low, m.decimals)}   C {_fmt(c, m.decimals)}",
        color="#8b93a3", fontsize=8.5,
    )
    fig.text(0.055 + 0.34, 0.905, f"{m.pct_change:+.2f}%", color=chg_color, fontsize=8.5, fontweight="bold")
    for i, (col, lab) in enumerate(((BLUE, "EMA 20"), (GOLD, "EMA 50"), (GREEN, "EMA 200"))):
        fig.text(0.055 + i * 0.055, 0.874, lab, color=col, fontsize=8, fontweight="bold")
    fig.text(0.055 + 3 * 0.055 + 0.01, 0.874, "•  Market structure", color="#6b7280", fontsize=8)

    # --- right info panel (heights follow row counts) ---
    px, pw, top = 0.745, 0.235, 0.855
    if m.panel_left:
        h1 = 0.05 + len(m.panel_left) * 0.026
        _info_box(fig, px, top - h1, pw, h1, "TECHNICAL ANALYSIS", m.panel_left)
        top = top - h1 - 0.03
    if m.panel_right:
        h2 = 0.05 + len(m.panel_right) * 0.026
        _info_box(fig, px, top - h2, pw, h2, "INDICATORS", m.panel_right)

    # --- footer ---
    now = datetime.now().astimezone()
    fig.text(0.055, 0.045, f"Public market data  ·  {now:%d %b %Y}  ·  {now:%H:%M} {now:%Z}",
             color="#5b6270", fontsize=7)
    fig.text(0.978, 0.045, "Educational purpose only. Not financial advice.", color="#5b6270", fontsize=7, ha="right")
    fig.text(0.055, 0.018, "Binansquare  ·  automated technical analysis", color="#4b5563", fontsize=7.5, fontweight="bold")

    # --- outer frame ---
    frame = FancyBboxPatch(
        (0.012, 0.012), 0.976, 0.976,
        boxstyle="round,pad=0.0,rounding_size=0.02",
        transform=fig.transFigure, fc="none", ec=GOLD, lw=1.1, alpha=0.55, zorder=10,
    )
    fig.patches.append(frame)

    fig.savefig(str(out_path), dpi=140, facecolor=BG)
    plt.close(fig)
    return out_path


def generate_signal_chart(signal: TradeSignal, candles: list[Candle], out_path: Path) -> Path:
    d = _decimals_for(signal.entry)
    tail = candles[-CANDLES_ON_CHART:]
    o, h, low, c = tail[-1].open, max(x.high for x in tail[-1:]), min(x.low for x in tail[-1:]), tail[-1].close
    o = tail[-1].open
    h = tail[-1].high
    low = tail[-1].low
    c = tail[-1].close
    pct = (c - o) / o * 100 if o else 0.0
    bias_label = "BULLISH BIAS" if signal.direction == "LONG" else "BEARISH BIAS"
    bias_color = GREEN if signal.direction == "LONG" else RED
    risk = abs(signal.entry - signal.stop_loss)
    rr1 = abs(signal.take_profit_1 - signal.entry) / risk if risk else 0
    rr2 = abs(signal.take_profit_2 - signal.entry) / risk if risk else 0

    m = _ChartMeta(
        symbol=signal.symbol, timeframe=signal.timeframe,
        bias_label=bias_label, bias_color=bias_color, decimals=d,
        ohlc=(o, h, low, c), pct_change=pct,
        levels=[
            (signal.stop_loss, "INVALIDATION", RED),
            (signal.entry, "LAST", BLUE),
            (signal.take_profit_1, "TARGET 1", GREEN),
            (signal.take_profit_2, "TARGET 2", GREEN),
        ],
        zones=[
            (signal.entry, signal.stop_loss, RED),
            (signal.entry, signal.take_profit_2, GREEN),
        ],
        panel_left=[
            ("WATCH", _fmt(signal.entry, d)),
            ("INVALID", _fmt(signal.stop_loss, d)),
            ("TARGET 1", _fmt(signal.take_profit_1, d)),
            ("TARGET 2", _fmt(signal.take_profit_2, d)),
        ],
        panel_right=[
            ("Confidence", f"{signal.confidence}/100"),
            ("RSI 14", f"{signal.rsi_value:.1f}"),
            ("MACD Hist", f"{signal.macd_histogram:+.6f}".rstrip("0").rstrip(".")),
            ("ADX 14", f"{signal.adx_value:.1f}"),
            ("ATR 14", f"{signal.atr_pct * 100:.2f}%"),
            ("Volume", f"{signal.volume_ratio:.2f}x"),
            ("R:R", f"{rr1:.2f} / {rr2:.2f}"),
        ],
    )
    return _render(candles, m, out_path)


def generate_market_chart(snap: MarketSnapshot, candles: list[Candle], out_path: Path) -> Path:
    d = _decimals_for(snap.price)
    tail = candles[-CANDLES_ON_CHART:]
    o, hi, lo, c = tail[-1].open, tail[-1].high, tail[-1].low, tail[-1].close
    pct = (c - o) / o * 100 if o else 0.0
    bias_map = {
        "up-leaning": ("BULLISH LEAN", GREEN),
        "down-leaning": ("BEARISH LEAN", RED),
        "mixed": ("NEUTRAL / MIXED", "#8b93a3"),
    }
    bias_label, bias_color = bias_map.get(snap.bias, ("NEUTRAL", "#8b93a3"))

    m = _ChartMeta(
        symbol=snap.symbol, timeframe=snap.timeframe,
        bias_label=bias_label, bias_color=bias_color, decimals=d,
        ohlc=(o, hi, lo, c), pct_change=pct,
        levels=[
            (snap.recent_high, "20-BAR HIGH", RED),
            (snap.price, "LAST", BLUE),
            (snap.recent_low, "20-BAR LOW", GREEN),
        ],
        zones=[],
        panel_left=[
            ("PRICE", _fmt(snap.price, d)),
            ("R-HIGH", _fmt(snap.recent_high, d)),
            ("R-LOW", _fmt(snap.recent_low, d)),
            ("EMA 50", _fmt(snap.ema50, d)),
            ("EMA 200", _fmt(snap.ema200, d)),
        ],
        panel_right=[
            ("Bias", snap.bias),
            ("RSI 14", f"{snap.rsi:.1f}"),
            ("MACD Hist", f"{snap.macd_histogram:+.6f}".rstrip("0").rstrip(".")),
            ("ADX 14", f"{snap.adx:.1f}"),
            ("ATR 14", f"{snap.atr_pct * 100:.2f}%"),
            ("Volume", f"{snap.volume_ratio:.2f}x"),
        ],
    )
    return _render(candles, m, out_path)
