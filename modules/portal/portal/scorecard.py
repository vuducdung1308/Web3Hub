"""Signal scorecard: how the signals the portal actually fired turned out.

Spec: docs/scorecard/SPEC.vi.md. Everything is derived on demand from `signal_event`
(no table of its own), so it can never drift from the source and a rebuild is just a
recompute. The pure functions (pair_trades, summarize, group_by, equity_curve) do no I/O;
ScorecardService adds the DB read + a cache keyed on (MAX(id), COUNT(*)).

How the signal loop writes events (poller._process_symbol), which the pairing mirrors:
  entry -> [tp1_hit] -> one of sl_hit | tp2_hit | technical_reversal
At most one paper position per symbol. After TP1 the stop moves to entry, so the stop
written on later exit rows is the entry price: the ORIGINAL stop only lives on the entry
row. Exit rows carry the position's entry price but no key to the entry row.
"""

from __future__ import annotations

import math
import os
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query

TERMINAL_EXITS = ("sl_hit", "tp2_hit", "technical_reversal")
GROUP_KEYS = ("setup", "symbol", "source", "adx", "rsi", "weekday", "hour")
# (upper bound exclusive, label); the last bound is +inf.
BUCKETS = {
    "adx": ((20, "<20"), (25, "20–25"), (35, "25–35"), (math.inf, "≥35")),
    "rsi": ((40, "<40"), (55, "40–55"), (70, "55–70"), (math.inf, "≥70")),
}
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


# ----------------------------------------------------------------- config
def _float_env(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class ScorecardConfig:
    fee_pct: float = 0.1          # per side, percent
    tp1_fraction: float = 0.5     # share of the position taken off at TP1
    price_basis: str = "recorded"  # "recorded" (the close the poller saw) | "level"
    flat_band: float = 0.05       # |r_net| below this counts as flat
    min_sample: int = 20
    hide_below: int = 5
    stale_days: float = 14
    default_source: str = "portal"


def load_scorecard_config() -> ScorecardConfig:
    basis = os.environ.get("SCORECARD_PRICE_BASIS", "").strip().lower() or "recorded"
    if basis not in ("recorded", "level"):
        basis = "recorded"
    return ScorecardConfig(
        fee_pct=max(0.0, _float_env("SCORECARD_FEE_PCT", 0.1)),
        tp1_fraction=min(1.0, max(0.0, _float_env("SCORECARD_TP1_FRACTION", 0.5))),
        price_basis=basis,
        flat_band=max(0.0, _float_env("SCORECARD_FLAT_BAND", 0.05)),
        min_sample=max(1, int(_float_env("SCORECARD_MIN_SAMPLE", 20))),
        hide_below=max(0, int(_float_env("SCORECARD_HIDE_BELOW", 5))),
        stale_days=max(0.0, _float_env("SCORECARD_STALE_DAYS", 14)),
        default_source=os.environ.get("SCORECARD_DEFAULT_SOURCE", "").strip() or "portal",
    )


# ----------------------------------------------------------------- model
@dataclass
class Trade:
    entry_id: int
    source: str
    symbol: str
    direction: str
    setup: Optional[str]
    opened_at: str
    entry_px: Optional[float]
    sl0: Optional[float]
    tp1: Optional[float]
    tp2: Optional[float]
    adx0: Optional[float] = None
    rsi0: Optional[float] = None
    exit_ids: List[int] = field(default_factory=list)
    status: str = "open"           # open | closed | unresolved | invalid
    closed_at: Optional[str] = None
    tp1_hit: bool = False
    tp1_px: Optional[float] = None
    exit_px: Optional[float] = None
    exit_reason: Optional[str] = None
    r_gross: Optional[float] = None
    r_net: Optional[float] = None
    outcome: Optional[str] = None
    hold_hours: Optional[float] = None
    r_open: Optional[float] = None
    stale: bool = False

    @property
    def sign(self) -> int:
        return -1 if (self.direction or "").upper() == "SHORT" else 1

    @property
    def risk(self) -> Optional[float]:
        if self.entry_px is None or self.sl0 is None:
            return None
        return self.sign * (self.entry_px - self.sl0)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _parse_ts(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _trade_from_entry(ev: dict) -> Trade:
    entry_px = ev.get("entry") if ev.get("entry") is not None else ev.get("price")
    t = Trade(
        entry_id=ev["id"], source=ev.get("source") or "portal", symbol=ev["symbol"],
        direction=(ev.get("direction") or "LONG").upper(), setup=ev.get("setup"),
        opened_at=ev["ts"], entry_px=entry_px, sl0=ev.get("stop_loss"),
        tp1=ev.get("take_profit_1"), tp2=ev.get("take_profit_2"),
        adx0=ev.get("adx"), rsi0=ev.get("rsi"),
    )
    risk = t.risk
    if risk is None or risk <= 0:
        t.status = "invalid"
    return t


def _entry_matches(t: Trade, ev: dict) -> bool:
    e = ev.get("entry")
    if e is None or not t.entry_px:
        return False
    return abs(e - t.entry_px) / abs(t.entry_px) < 1e-6


# ----------------------------------------------------------------- R math
def r_multiple(t: Trade, exit_px: float, cfg: ScorecardConfig) -> Tuple[float, float]:
    """(r_gross, r_net) for `t` if the remainder is closed at `exit_px` (SPEC §4.3)."""
    risk = t.risk
    f = cfg.tp1_fraction if (t.tp1_hit and t.tp1_px is not None) else 0.0
    tp1_px = t.tp1_px if f else 0.0
    s = t.sign
    r_gross = (f * s * (tp1_px - t.entry_px) + (1 - f) * s * (exit_px - t.entry_px)) / risk
    fee_r = cfg.fee_pct / 100.0 * (t.entry_px + f * tp1_px + (1 - f) * exit_px) / risk
    return r_gross, r_gross - fee_r


def _price_for_tp1(t: Trade, ev: dict, cfg: ScorecardConfig) -> Optional[float]:
    if cfg.price_basis == "level" and t.tp1 is not None:
        return t.tp1
    return ev.get("price")


def _price_for_exit(t: Trade, ev: dict, reason: str, cfg: ScorecardConfig) -> Optional[float]:
    if cfg.price_basis == "level":
        if reason == "sl_hit" and t.sl0 is not None:
            return t.sl0
        if reason == "breakeven":
            return t.entry_px
        if reason == "tp2_hit" and t.tp2 is not None:
            return t.tp2
    return ev.get("price")


def _close(t: Trade, ev: dict, reason: str, cfg: ScorecardConfig) -> None:
    t.exit_ids.append(ev["id"])
    t.closed_at = ev["ts"]
    t.exit_reason = reason
    t.exit_px = _price_for_exit(t, ev, reason, cfg)
    if t.status == "invalid" or t.exit_px is None:
        t.status = "invalid"
        return
    t.status = "closed"
    t.r_gross, t.r_net = r_multiple(t, t.exit_px, cfg)
    if t.r_net > cfg.flat_band:
        t.outcome = "win"
    elif t.r_net < -cfg.flat_band:
        t.outcome = "loss"
    else:
        t.outcome = "flat"
    o, c = _parse_ts(t.opened_at), _parse_ts(t.closed_at)
    if o and c:
        t.hold_hours = round((c - o).total_seconds() / 3600, 2)


# ----------------------------------------------------------------- pairing
def pair_trades(events: Iterable[dict], cfg: ScorecardConfig) -> Tuple[List[Trade], List[dict]]:
    """Turn signal_event rows into trades (SPEC §4.1). Returns (trades, orphan_exits)."""
    groups: Dict[Tuple[str, str], List[dict]] = defaultdict(list)
    for ev in events:
        groups[(ev.get("source") or "portal", ev["symbol"])].append(ev)

    trades: List[Trade] = []
    orphans: List[dict] = []
    for evs in groups.values():
        evs.sort(key=lambda e: e["id"])
        cur: Optional[Trade] = None
        for ev in evs:
            if ev.get("kind") == "entry":
                if cur is not None and cur.status != "invalid":
                    cur.status = "unresolved"   # replaced with no exit in between
                cur = _trade_from_entry(ev)
                trades.append(cur)
                continue
            if cur is None or not _entry_matches(cur, ev):
                orphans.append(ev)
                continue
            setup = ev.get("setup")
            if setup == "tp1_hit" and not cur.tp1_hit:
                cur.tp1_hit = True
                cur.tp1_px = _price_for_tp1(cur, ev, cfg)
                cur.exit_ids.append(ev["id"])
                continue
            if setup in TERMINAL_EXITS:
                reason = "breakeven" if (setup == "sl_hit" and cur.tp1_hit) else setup
                _close(cur, ev, reason, cfg)
                cur = None
                continue
            orphans.append(ev)
    trades.sort(key=lambda t: t.entry_id)
    return trades, orphans


def mark_open(trades: Iterable[Trade], price_fn: Callable[[str], Optional[float]],
              cfg: ScorecardConfig, now: Optional[datetime] = None) -> None:
    """Fill r_open / stale on open trades from live prices. Never feeds summarize()."""
    now = now or datetime.now(timezone.utc)
    for t in trades:
        if t.status != "open":
            continue
        opened = _parse_ts(t.opened_at)
        t.stale = bool(opened and (now - opened) > timedelta(days=cfg.stale_days))
        px = price_fn(t.symbol)
        if px is not None and t.risk:
            t.r_open = round(r_multiple(t, px, cfg)[1], 4)


# ----------------------------------------------------------------- stats
def wilson(k: int, n: int, z: float = 1.96) -> Optional[List[float]]:
    if n <= 0:
        return None
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return [round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)]


def _closed_sorted(trades: Iterable[Trade]) -> List[Trade]:
    return sorted((t for t in trades if t.status == "closed"), key=lambda t: t.closed_at or "")


def summarize(trades: Iterable[Trade], cfg: ScorecardConfig) -> Dict[str, Any]:
    closed = _closed_sorted(trades)
    rs = [t.r_net for t in closed]
    wins = sum(1 for t in closed if t.outcome == "win")
    losses = sum(1 for t in closed if t.outcome == "loss")
    decided = wins + losses
    gains = sum(r for r in rs if r > 0)
    pains = -sum(r for r in rs if r < 0)

    peak = cum = max_dd = 0.0
    streak = max_streak = 0
    for t in closed:
        cum += t.r_net
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
        streak = streak + 1 if t.outcome == "loss" else 0
        max_streak = max(max_streak, streak)

    holds = [t.hold_hours for t in closed if t.hold_hours is not None]
    by_reason: Dict[str, int] = defaultdict(int)
    for t in closed:
        by_reason[t.exit_reason or "?"] += 1
    n = len(closed)
    return {
        "n": n,
        "wins": wins,
        "losses": losses,
        "flats": n - decided,
        "win_rate": round(wins / decided, 4) if decided else None,
        "win_rate_ci": wilson(wins, decided),
        "avg_r": round(sum(rs) / n, 4) if n else None,
        "sum_r": round(sum(rs), 4),
        "profit_factor": round(gains / pains, 3) if pains > 0 else None,
        "max_dd_r": round(max_dd, 4),
        "max_loss_streak": max_streak,
        "avg_hold_h": round(sum(holds) / len(holds), 2) if holds else None,
        "tp1_rate": round(sum(1 for t in closed if t.tp1_hit) / n, 4) if n else None,
        "by_reason": dict(by_reason),
        "enough": n >= cfg.min_sample,
    }


def _bucket(kind: str, value: Optional[float]) -> str:
    if value is None:
        return "n/a"
    for bound, label in BUCKETS[kind]:
        if value < bound:
            return label
    return "n/a"


def _group_label(t: Trade, key: str) -> str:
    if key in ("adx", "rsi"):
        return _bucket(key, t.adx0 if key == "adx" else t.rsi0)
    if key in ("weekday", "hour"):
        dt = _parse_ts(t.opened_at)
        if not dt:
            return "n/a"
        return WEEKDAYS[dt.weekday()] if key == "weekday" else f"{dt.hour:02d}h"
    return str(getattr(t, key) or "n/a")


def group_by(trades: Iterable[Trade], key: str, cfg: ScorecardConfig,
             include_small: bool = False) -> List[Dict[str, Any]]:
    if key not in GROUP_KEYS:
        raise ValueError(f"unknown group key: {key}")
    buckets: Dict[str, List[Trade]] = defaultdict(list)
    for t in trades:
        if t.status == "closed":
            buckets[_group_label(t, key)].append(t)
    out = []
    for label, ts in buckets.items():
        s = summarize(ts, cfg)
        if not include_small and s["n"] < cfg.hide_below:
            continue
        out.append({"key": key, "label": label, **s})
    out.sort(key=lambda g: (-g["n"], g["label"]))
    return out


def equity_curve(trades: Iterable[Trade]) -> List[Dict[str, Any]]:
    cum = 0.0
    out = []
    for t in _closed_sorted(trades):
        cum += t.r_net
        out.append({"t": t.closed_at, "cum_r": round(cum, 4), "symbol": t.symbol, "r": round(t.r_net, 4)})
    return out


def in_window(t: Trade, start: Optional[datetime], end: datetime) -> bool:
    """Closed trades belong to the window of their close; anything else to its open."""
    dt = _parse_ts(t.closed_at if t.status == "closed" else t.opened_at)
    if dt is None:
        return False
    return (start is None or dt >= start) and dt <= end


def data_quality(trades: List[Trade], orphans: List[dict]) -> Dict[str, Any]:
    invalid_by_source: Dict[str, int] = defaultdict(int)
    for t in trades:
        if t.status == "invalid":
            invalid_by_source[t.source] += 1
    return {
        "orphan_exits": len(orphans),
        "invalid_trades": sum(invalid_by_source.values()),
        "unresolved": sum(1 for t in trades if t.status == "unresolved"),
        "unresolved_ids": [t.entry_id for t in trades if t.status == "unresolved"],
        "invalid_by_source": dict(invalid_by_source),
    }


# ----------------------------------------------------------------- service
class ScorecardService:
    def __init__(self, store, price_fn: Callable[[str], Optional[float]],
                 cfg: Optional[ScorecardConfig] = None, db_path: str = ""):
        self.store = store
        self.price_fn = price_fn
        self.cfg = cfg or load_scorecard_config()
        self.db_path = db_path
        self._cache_key: Optional[Tuple[int, int]] = None
        self._cache: Tuple[List[Trade], List[dict]] = ([], [])
        self.computes = 0  # how many times the pairing actually ran (tests / debugging)

    def trades(self) -> Tuple[List[Trade], List[dict]]:
        key = self.store.signal_event_fingerprint()
        if key != self._cache_key:
            self._cache = pair_trades(self.store.all_signal_events(), self.cfg)
            self._cache_key = key
            self.computes += 1
        return self._cache

    def _filtered(self, source: Optional[str], setup: Optional[str],
                  symbol: Optional[str]) -> Tuple[List[Trade], List[Trade], List[dict]]:
        all_trades, orphans = self.trades()
        src = source or self.cfg.default_source
        sym = symbol.upper() if symbol else None
        picked = [
            t for t in all_trades
            if (src == "all" or t.source == src)
            and (not setup or t.setup == setup)
            and (not sym or t.symbol == sym)
        ]
        return picked, all_trades, orphans

    def report(self, days: int = 30, source: Optional[str] = None, setup: Optional[str] = None,
               symbol: Optional[str] = None, groups: Iterable[str] = (),
               include_small: bool = False, now: Optional[datetime] = None) -> Dict[str, Any]:
        now = now or datetime.now(timezone.utc)
        picked, all_trades, orphans = self._filtered(source, setup, symbol)
        start = now - timedelta(days=days) if days > 0 else None
        cur = [t for t in picked if in_window(t, start, now)]
        prev: Optional[List[Trade]] = None
        if start is not None:
            prev_start = start - timedelta(days=days)
            prev = [t for t in picked if t.status == "closed" and in_window(t, prev_start, start)
                    and _parse_ts(t.closed_at) < start]
        open_trades = [t for t in picked if t.status == "open"]
        mark_open(open_trades, self.price_fn, self.cfg, now)
        return {
            "generated_at": now.isoformat(),
            "db_path": self.db_path,
            "config": asdict(self.cfg),
            "filters": {"source": source or self.cfg.default_source, "setup": setup, "symbol": symbol},
            "window": {"days": days, "from": start.isoformat() if start else None, "to": now.isoformat()},
            "summary": summarize(cur, self.cfg),
            "prev_summary": summarize(prev, self.cfg) if prev is not None else None,
            "groups": {k: group_by(cur, k, self.cfg, include_small) for k in groups},
            "equity": equity_curve(cur),
            "open": [_open_row(t) for t in open_trades],
            "data_quality": data_quality(all_trades, orphans),
        }

    def trade_list(self, days: int = 30, source: Optional[str] = None, setup: Optional[str] = None,
                   symbol: Optional[str] = None, status: Optional[str] = None, limit: int = 200,
                   now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        now = now or datetime.now(timezone.utc)
        picked, _, _ = self._filtered(source, setup, symbol)
        start = now - timedelta(days=days) if days > 0 else None
        rows = [t for t in picked
                if (t.status == "open" or in_window(t, start, now))
                and (not status or t.status == status)]
        open_rows = [t for t in rows if t.status == "open"]
        mark_open(open_rows, self.price_fn, self.cfg, now)
        rest = sorted((t for t in rows if t.status != "open"),
                      key=lambda t: t.closed_at or t.opened_at, reverse=True)
        return [t.to_dict() for t in (open_rows + rest)[:limit]]


def _open_row(t: Trade) -> Dict[str, Any]:
    return {"entry_id": t.entry_id, "symbol": t.symbol, "setup": t.setup, "opened_at": t.opened_at,
            "entry_px": t.entry_px, "tp1_hit": t.tp1_hit, "r_open": t.r_open, "stale": t.stale}


# ----------------------------------------------------------------- HTTP
def build_router(service: ScorecardService) -> APIRouter:
    router = APIRouter(prefix="/api/scorecard")

    def _check_groups(group_by_: List[str]) -> List[str]:
        bad = [g for g in group_by_ if g not in GROUP_KEYS]
        if bad:
            raise HTTPException(422, f"unknown group_by {bad}; allowed {list(GROUP_KEYS)}")
        return group_by_

    @router.get("")
    async def get_scorecard(
        days: int = Query(30, ge=0, le=3650),
        source: Optional[str] = None,
        setup: Optional[str] = None,
        symbol: Optional[str] = None,
        group_by_: List[str] = Query([], alias="group_by"),
        include_small: bool = False,
    ) -> Dict[str, Any]:
        return service.report(days=days, source=source, setup=setup, symbol=symbol,
                              groups=_check_groups(group_by_), include_small=include_small)

    @router.get("/trades")
    async def get_trades(
        days: int = Query(30, ge=0, le=3650),
        source: Optional[str] = None,
        setup: Optional[str] = None,
        symbol: Optional[str] = None,
        status: Optional[str] = Query(None, pattern="^(open|closed|unresolved|invalid)$"),
        limit: int = Query(200, ge=1, le=1000),
    ) -> List[Dict[str, Any]]:
        return service.trade_list(days=days, source=source, setup=setup, symbol=symbol,
                                  status=status, limit=limit)

    return router
