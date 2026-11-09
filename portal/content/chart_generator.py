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
from typing import TYPE_CHECKING, Optional

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import mplfinance as mpf
import pandas as pd
from matplotlib.patches import FancyBboxPatch

from . import _bot_path  # noqa: F401  (side effect: BOT_ROOT on sys.path)
from src.price_data import Candle
from src.signal_engine import TradeSignal

if TYPE_CHECKING:  # only the (unused) market-read chart needs it; older bundled engines lack it
    from src.signal_engine import MarketSnapshot

CANDLES_ON_CHART = 96
GREEN, RED, GOLD, BLUE = "#2ebd85", "#f6465d", "#f0b90b", "#4a90e2"
PURPLE = "#a78bfa"
BG = "#0d1017"
PANEL_BG = "#161b24"


WHITE = "#e6e9ef"


def _linreg(xs: list[float], ys: list[float]) -> tuple[float, float]:
    """Least-squares slope/intercept. Falls back to a flat line at the mean if the
    x-values are degenerate (e.g. a single-candle window)."""
    n = len(xs)
    mean_x, mean_y = sum(xs) / n, sum(ys) / n
    denom = sum((x - mean_x) ** 2 for x in xs)
    if denom == 0:
        return 0.0, mean_y
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / denom
    return slope, mean_y - slope * mean_x


def _draw_flag_channel(price_ax, candles: list[Candle], n_tail: int, direction: Optional[str]) -> None:
    """A trader's minimal freehand style, not the old indicator-dump: two parallel
    white lines fit through the recent highs/lows (the consolidation "flag"), plus one
    bold arrow projecting a breakout in the signal's own direction — same idea as
    someone sketching a channel + an arrow on TradingView, nothing else on the chart.
    x-axis is plain integer candle-index (0..n_tail-1), matching mplfinance's own
    layout (verified empirically — it does not use real calendar-time spacing)."""
    window_n = min(24, n_tail)
    if window_n < 4:
        return  # not enough bars to fit a meaningful channel
    window = candles[-window_n:]
    start_x = n_tail - window_n
    xs = list(range(window_n))
    highs = [c.high for c in window]
    lows = [c.low for c in window]

    slope_h, intercept_h = _linreg(xs, highs)
    slope_l, intercept_l = _linreg(xs, lows)
    # Share one slope between both lines (their average) so the channel reads as two
    # parallel boundaries, the way a trader draws it by hand, not two independent fits
    # that may converge or diverge.
    slope = (slope_h + slope_l) / 2
    mean_x = sum(xs) / window_n
    intercept_h = (sum(highs) / window_n) - slope * mean_x
    intercept_l = (sum(lows) / window_n) - slope * mean_x

    x0, x1 = start_x, start_x + window_n - 1
    upper0, upper1 = slope * 0 + intercept_h, slope * (window_n - 1) + intercept_h
    lower0, lower1 = slope * 0 + intercept_l, slope * (window_n - 1) + intercept_l

    price_ax.plot([x0, x1], [upper0, upper1], color=WHITE, linewidth=1.6, alpha=0.9, zorder=6, solid_capstyle="round")
    price_ax.plot([x0, x1], [lower0, lower1], color=WHITE, linewidth=1.6, alpha=0.9, zorder=6, solid_capstyle="round")

    if direction not in ("LONG", "SHORT"):
        return  # no clear bias -> channel only, no breakout arrow to draw

    channel_height = max(upper1 - lower1, upper0 - lower0)
    if channel_height <= 0:
        channel_height = max(upper1, lower1) * 0.02  # degenerate fallback, still visible
    arrow_x0, arrow_y0 = x1, (upper1 + lower1) / 2
    arrow_dx = max(6.0, window_n * 0.5)
    arrow_dy = channel_height * 2.4

    # Cap the vertical reach to whatever headroom already exists in the price axis
    # (from the candle wicks / EMA lines) rather than extending ylim to fit — a new
    # y-limit tends to plant a fresh axis tick right at the new boundary, which visibly
    # collides with the header row (a fixed-figure-position element) above the plot.
    y_bottom, y_top = price_ax.get_ylim()
    room = (y_top - arrow_y0) if direction == "LONG" else (arrow_y0 - y_bottom)
    if room > 0:
        arrow_dy = min(arrow_dy, room * 0.85)
    arrow_dy *= 1 if direction == "LONG" else -1
    arrow_x1, arrow_y1 = arrow_x0 + arrow_dx, arrow_y0 + arrow_dy

    price_ax.annotate(
        "", xy=(arrow_x1, arrow_y1), xytext=(arrow_x0, arrow_y0),
        arrowprops=dict(arrowstyle="-|>", color=WHITE, lw=2.4, alpha=0.95, mutation_scale=20),
        zorder=7, annotation_clip=False,
    )

    # Extend the x-axis (only) so the arrow has real "future" blank space to point
    # into, same as a live TradingView chart always showing empty space past the last
    # candle — safe to extend since the x-tick/date labels live at the bottom, nowhere
    # near the header.
    x_left, x_right = price_ax.get_xlim()
    price_ax.set_xlim(x_left, max(x_right, arrow_x1 + 2))


def _decimals_for(value: float) -> int:
    if value >= 100:
        return 2
    if value >= 1:
        return 4
    return 6


def _fmt(v: float, d: int) -> str:
    return f"{v:,.{d}f}"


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
    direction: Optional[str] = None  # "LONG" / "SHORT" / None — drives the breakout-arrow overlay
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
    hlines = dict(
        hlines=[lv[0] for lv in m.levels],
        colors=[lv[2] for lv in m.levels],
        linestyle=["--"] * len(m.levels),
        linewidths=[0.9] * len(m.levels),
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig, axes = mpf.plot(
        df, type="candle", style=_style(), hlines=hlines, volume=False,
        figratio=(16, 9), figscale=1.35, returnfig=True,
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

    # --- flag channel + breakout arrow (minimal freehand style) ---
    try:
        _draw_flag_channel(price_ax, candles, n, m.direction)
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
    fig.text(0.055, 0.874, "•  Market structure", color="#6b7280", fontsize=8)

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
        ohlc=(o, h, low, c), pct_change=pct, direction=signal.direction,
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
    direction = "LONG" if snap.bias == "up-leaning" else "SHORT" if snap.bias == "down-leaning" else None

    m = _ChartMeta(
        symbol=snap.symbol, timeframe=snap.timeframe,
        bias_label=bias_label, bias_color=bias_color, decimals=d,
        ohlc=(o, hi, lo, c), pct_change=pct, direction=direction,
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
