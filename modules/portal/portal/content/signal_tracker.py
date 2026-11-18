"""Remember every trade call that went out to Square, and keep followers updated on it.

Each LONG/SHORT signal that is actually posted (to account 1, account 2, or both) is saved in
data/content/tracked_calls.json with its entry / stop-loss / TP1 / TP2. A scheduled run then:

  * replays the 5-minute candles since the last check against those levels and notices TP1, TP2,
    the stop, a return to entry after TP1 (breakeven) and a call that has gone stale;
  * writes a short follow-up post for each such event right away ("act now": take partial profit,
    move the stop, the call is closed), and
  * once a day writes one update covering every open call (price, P/L vs entry, stop and targets).

Every follow-up is a draft shown to the owner on Telegram first (the same approval gate as every
other post). All numbers come from code — no AI call — so a post can never mis-state a level.

Stop logic mirrors the portal's own position tracker: after TP1 the stop moves to entry. When one
candle spans both the stop and a target, the stop is assumed to have come first (conservative).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

from . import approval
from .signal_writer import _base_symbol, _decimals_for, _format_price, _labels
from .state import DATA_DIR

log = logging.getLogger("portal.content.signal_tracker")

LEDGER = DATA_DIR / "tracked_calls.json"
MAX_OPEN_DAYS = 7            # a call that hit nothing for this long is closed as "expired"
MIN_AGE_FOR_DAILY_H = 6      # a call posted a moment ago does not need a "daily" update yet
RECENT_CLOSED_H = 26         # the daily post also lists calls that closed since the last one
UPDATE_TTL_HOURS = {"update": 3.0, "daily": 10.0}   # a stale price update is worse than none

_lock = threading.RLock()


# ------------------------------------------------------------------------------- storage
def _load() -> Dict[str, Any]:
    try:
        data = json.loads(LEDGER.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data.setdefault("calls", [])
    data.setdefault("daily_date", "")
    return data


def _save(data: Dict[str, Any]) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    tmp = LEDGER.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(LEDGER)


def all_calls() -> List[Dict[str, Any]]:
    with _lock:
        return _load()["calls"]


def open_calls() -> List[Dict[str, Any]]:
    return [c for c in all_calls() if c["status"] != "closed"]


def call_from_signal(signal) -> Dict[str, Any]:
    """The levels of a TradeSignal, in the plain form that is stored with a draft."""
    return {"symbol": signal.symbol, "direction": signal.direction, "setup": signal.setup,
            "timeframe": signal.timeframe, "entry": signal.entry, "stop_loss": signal.stop_loss,
            "take_profit_1": signal.take_profit_1, "take_profit_2": signal.take_profit_2}


def register(call: Dict[str, Any], accounts: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Start tracking a call that has just been posted. `accounts` = [{"account": 1, "label": "acc1",
    "link": ...}] for every account it reached. Safe to call twice for the same call id."""
    if not accounts:
        return None
    with _lock:
        data = _load()
        for rec in data["calls"]:
            if rec["id"] == call["id"]:                       # a retried publish: only add accounts
                have = {a["account"] for a in rec["accounts"]}
                rec["accounts"] += [a for a in accounts if a["account"] not in have]
                _save(data)
                return rec
        now = time.time()
        rec = {"id": call["id"], "symbol": call["symbol"], "direction": call["direction"],
               "setup": call.get("setup", ""), "timeframe": call.get("timeframe", ""),
               "entry": call["entry"], "stop_loss": call["stop_loss"], "sl": call["stop_loss"],
               "take_profit_1": call["take_profit_1"], "take_profit_2": call["take_profit_2"],
               "accounts": accounts, "opened_at": now, "status": "open", "tp1_hit": False, "result": None,
               "closed_at": None, "last_checked_ms": int(now * 1000), "last_price": call["entry"],
               "events": [], "unsent": []}
        data["calls"].append(rec)
        _save(data)
        log.info("tracking %s %s call %s (entry %s, SL %s, TP1 %s, TP2 %s) on %s", rec["symbol"], rec["direction"],
                 rec["id"], rec["entry"], rec["stop_loss"], rec["take_profit_1"], rec["take_profit_2"],
                 "+".join(a["label"] for a in accounts))
        return rec


# ------------------------------------------------------------------------------ the maths
def pnl_pct(rec: Dict[str, Any], price: float) -> float:
    """Price move since entry in the direction of the call, in percent (not leveraged)."""
    move = (price - rec["entry"]) / rec["entry"] * 100
    return move if rec["direction"] == "LONG" else -move


def advance(rec: Dict[str, Any], candles) -> List[Dict[str, Any]]:
    """Replay closed candles newer than the last one checked against the call's levels. Updates `rec`
    in place (status, current stop, last price) and returns the new events, oldest first."""
    events: List[Dict[str, Any]] = []
    long = rec["direction"] == "LONG"

    def hit(kind: str, price: float, c) -> None:
        events.append({"type": kind, "price": price, "ts": c.close_time / 1000})

    def close(kind: str, c) -> None:
        rec["status"], rec["result"], rec["closed_at"] = "closed", kind, c.close_time / 1000

    for c in candles:
        if c.open_time <= rec["last_checked_ms"]:
            continue
        rec["last_checked_ms"] = c.open_time
        rec["last_price"] = c.close
        if rec["status"] == "closed":
            break
        stopped = c.low <= rec["sl"] if long else c.high >= rec["sl"]
        if stopped:                                          # conservative: the stop beats a target in one candle
            kind = "breakeven" if rec["tp1_hit"] else "sl"
            hit(kind, rec["sl"], c)
            close(kind, c)
            break
        tp1 = c.high >= rec["take_profit_1"] if long else c.low <= rec["take_profit_1"]
        if tp1 and not rec["tp1_hit"]:
            rec["tp1_hit"], rec["status"], rec["sl"] = True, "tp1", rec["entry"]
            hit("tp1", rec["take_profit_1"], c)
        tp2 = c.high >= rec["take_profit_2"] if long else c.low <= rec["take_profit_2"]
        if tp2 and rec["tp1_hit"]:
            hit("tp2", rec["take_profit_2"], c)
            close("tp2", c)
            break
    return events


def _interval_for(gap_seconds: float) -> Tuple[str, int]:
    """5-minute candles while the gap since the last check fits in one request, else hourly."""
    if gap_seconds <= 80 * 3600:
        return "5m", min(999, int(gap_seconds // 300) + 3)
    return "1h", min(999, int(gap_seconds // 3600) + 3)


def refresh(now: Optional[float] = None) -> int:
    """Check every open call against the market. Events land in rec["unsent"] until they have been
    shown to the owner, so a failed delivery is retried on the next run. Returns the number of new events."""
    from ..engine.price_data import fetch_klines
    now = now or time.time()
    new = 0
    with _lock:
        data = _load()
        for rec in data["calls"]:
            if rec["status"] == "closed":
                continue
            gap = max(300.0, now - rec["last_checked_ms"] / 1000)
            interval, limit = _interval_for(gap)
            try:
                candles = fetch_klines(rec["symbol"], interval=interval, limit=limit)
            except Exception as exc:
                log.warning("tracker: %s candles failed (%s) — will retry", rec["symbol"], exc)
                continue
            events = advance(rec, candles)
            if rec["status"] != "closed" and now - rec["opened_at"] > MAX_OPEN_DAYS * 86400:
                events.append({"type": "expired", "price": rec["last_price"], "ts": now})
                rec["status"], rec["result"], rec["closed_at"] = "closed", "expired", now
            rec["events"] += events
            rec["unsent"] += events
            new += len(events)
        _save(data)
    return new


# ------------------------------------------------------------------------------- the texts
_T = {
    "en": {
        "tp1": ("🎯 TP1 HIT", "Take partial profit now and move your stop to entry ({entry}). The rest rides risk-free toward TP2 ({tp2})."),
        "tp2": ("🏆 TP2 HIT", "Final target reached. The call is closed — take the rest of the profit."),
        "sl": ("🛑 STOP-LOSS HIT", "The call is closed at the stop. Take the loss, keep risk small and wait for the next setup."),
        "breakeven": ("↩️ BACK AT ENTRY", "Price returned to entry after TP1, so the remainder is closed at breakeven. The TP1 profit stays banked."),
        "expired": ("⏱ CALL CLOSED", "Neither the targets nor the stop were hit in {days} days, so this call is closed at the current price."),
        "entry": "Entry", "now": "Now", "sl_l": "SL", "sl_moved": "SL (moved to entry)", "tp1_l": "TP1", "tp2_l": "TP2",
        "result": "Result", "vs_entry": "vs entry", "banked": "TP1 banked", "tp1_done": "TP1 reached",
        "daily": "DAILY UPDATE", "open_calls": "open call(s)", "closed_recent": "Closed since the last update",
        "more": "+{n} more open call(s)", "stop_at_entry": "stop at entry",
    },
    "vi": {
        "tp1": ("🎯 CHẠM TP1", "Chốt một phần lời ngay và dời SL về điểm vào ({entry}). Phần còn lại chạy không rủi ro tới TP2 ({tp2})."),
        "tp2": ("🏆 CHẠM TP2", "Đã tới mục tiêu cuối. Lệnh đóng — chốt nốt phần lời còn lại."),
        "sl": ("🛑 CHẠM CẮT LỖ", "Lệnh đóng tại SL. Chấp nhận lỗ, giữ rủi ro nhỏ và chờ setup tiếp theo."),
        "breakeven": ("↩️ GIÁ VỀ ĐIỂM VÀO", "Giá quay lại điểm vào sau TP1 nên phần còn lại đóng hoà vốn. Phần lời TP1 vẫn giữ nguyên."),
        "expired": ("⏱ ĐÓNG LỆNH", "Sau {days} ngày giá không chạm mục tiêu cũng không chạm SL, nên lệnh này được đóng ở giá hiện tại."),
        "entry": "Điểm vào", "now": "Giá hiện tại", "sl_l": "SL", "sl_moved": "SL (đã dời về điểm vào)", "tp1_l": "TP1", "tp2_l": "TP2",
        "result": "Kết quả", "vs_entry": "so với điểm vào", "banked": "đã chốt TP1", "tp1_done": "đã chạm TP1",
        "daily": "CẬP NHẬT HẰNG NGÀY", "open_calls": "lệnh đang mở", "closed_recent": "Đã đóng kể từ lần cập nhật trước",
        "more": "+{n} lệnh đang mở nữa", "stop_at_entry": "SL tại điểm vào",
    },
}


def _t(language: str) -> dict:
    return _T.get(language, _T["en"])


def _disclaimer(language: str) -> str:
    return _labels(language)["signal_disclaimer"]


def _px(rec: Dict[str, Any], value: float) -> str:
    return _format_price(value, _decimals_for(rec["entry"]))


def _signed(value: float) -> str:
    text = f"{value:+.2f}%"
    return "0.00%" if text in ("+0.00%", "-0.00%") else text


def event_text(rec: Dict[str, Any], events: List[Dict[str, Any]], language: str = "en") -> Tuple[str, str]:
    """(title, post body) for the newest event of a call; an earlier TP1 in the same batch is mentioned."""
    T = _t(language)
    ev = events[-1]
    kind, price = ev["type"], ev["price"]
    head, advice = T[kind]
    advice = advice.format(entry=_px(rec, rec["entry"]), tp2=_px(rec, rec["take_profit_2"]), days=MAX_OPEN_DAYS)
    lines = [f"{head} - {rec['symbol']} ({rec['direction']})", "",
             f"📍 {T['entry']}: {_px(rec, rec['entry'])}"]
    if kind in ("tp1", "tp2"):
        lines.append(f"💰 {T['now']}: {_px(rec, price)} ({_signed(pnl_pct(rec, price))} {T['vs_entry']})")
    elif kind == "expired":
        lines.append(f"💰 {T['now']}: {_px(rec, price)} ({_signed(pnl_pct(rec, price))} {T['vs_entry']})")
    if kind == "tp1":
        lines.append(f"🛑 {T['sl_moved']}: {_px(rec, rec['entry'])}")
        lines.append(f"🎯 {T['tp2_l']}: {_px(rec, rec['take_profit_2'])}")
    elif kind == "sl":
        lines.append(f"🛑 {T['sl_l']}: {_px(rec, price)}")
        lines.append(f"📌 {T['result']}: {_signed(pnl_pct(rec, price))} {T['vs_entry']}")
    elif kind == "breakeven":
        lines.append(f"📌 {T['result']}: 0.00% ({T['banked']}: {_signed(pnl_pct(rec, rec['take_profit_1']))})")
    elif kind == "tp2":
        lines.append(f"📌 {T['result']}: TP1 {_signed(pnl_pct(rec, rec['take_profit_1']))} · TP2 {_signed(pnl_pct(rec, price))}")
    elif kind == "expired":
        lines.append(f"📌 {T['result']}: {_signed(pnl_pct(rec, price))} {T['vs_entry']}")
    body = "\n".join(lines) + f"\n\n➡️ {advice}\n\n{_disclaimer(language)}\n\n${_base_symbol(rec['symbol'])}"
    return f"{rec['symbol']}: {head}", body


def _call_block(rec: Dict[str, Any], T: dict) -> str:
    price = rec["last_price"]
    is_long = rec["direction"] == "LONG"
    sl = f"{T['sl_l']} {_px(rec, rec['sl'])}" + (f" ({T['stop_at_entry']})" if rec["tp1_hit"] else "")
    tp1 = f"{T['tp1_l']} {_px(rec, rec['take_profit_1'])}" + (" ✅" if rec["tp1_hit"] else "")
    return (f"{'📈' if is_long else '📉'} {rec['symbol']} {rec['direction']}: {_px(rec, price)} ({_signed(pnl_pct(rec, price))})\n"
            f"   {T['entry']} {_px(rec, rec['entry'])} · {sl} · {tp1} · {T['tp2_l']} {_px(rec, rec['take_profit_2'])}")


def daily_text(open_: List[Dict[str, Any]], closed: List[Dict[str, Any]], language: str = "en") -> Tuple[str, str]:
    T = _t(language)
    shown = open_[:5]
    parts = [f"📊 {T['daily']} - {len(open_)} {T['open_calls']}", ""]
    parts += [_call_block(r, T) + "\n" for r in shown]
    if len(open_) > len(shown):
        parts.append(T["more"].format(n=len(open_) - len(shown)) + "\n")
    if closed:
        parts.append(f"✅ {T['closed_recent']}:")
        for r in closed[:4]:
            res = {"tp2": "TP2", "sl": "SL", "breakeven": "BE", "expired": "—"}.get(r["result"], r["result"])
            last = r["events"][-1]["price"] if r["events"] else r["last_price"]
            parts.append(f"• {r['symbol']} {r['direction']}: {res} ({_signed(pnl_pct(r, last))})")
        parts.append("")
    cashtags = " ".join(dict.fromkeys(f"${_base_symbol(r['symbol'])}" for r in open_[:5] + closed[:4]))
    body = "\n".join(parts).rstrip() + f"\n\n{_disclaimer(language)}\n\n{cashtags}"
    return f"{T['daily'].title()}: {len(open_)} {T['open_calls']}", body


# ----------------------------------------------------------------------------- delivery
def _accounts_of(recs: List[Dict[str, Any]]) -> List[int]:
    return sorted({a["account"] for r in recs for a in r["accounts"]})


def _deliver(cfg, title: str, text: str, accounts: List[int], kind: str) -> Tuple[bool, str]:
    """Queue a follow-up for the owner's approval, or post it straight away when the gate is off.
    Returns (delivered, note); delivered=False means "try again next run"."""
    from . import pipelines
    if approval.required(cfg):
        items = [{"account": n, "mode": "square", "label": f"acc{n}", "images": []} for n in accounts]
        d = approval.queue(kind=kind, pipeline="signal_updates", title=title, text=text, items=items,
                           source_url="signal-update", ttl_hours=UPDATE_TTL_HOURS[kind])
        if d is None:
            return False, "not drafted: Telegram is not available"
        return True, f"{approval.QUEUED} (draft {d['id']})"
    notes, ok_any = [], False
    for n in accounts:
        key = cfg.binance_square_api_key_2 if n == 2 else cfg.binance_square_api_key
        if not key:
            notes.append(f"acc{n}: no Square API key")
            continue
        ok, _, note = pipelines._post_to_square(key, f"acc{n}", text, [], SimpleNamespace(title=title), kind)
        ok_any = ok_any or ok
        notes.append(note)
    return ok_any, "; ".join(notes)


def run(cfg, telegram=None, *, force_daily: bool = False) -> str:
    """One pass: look for TP/SL events and draft their posts, then the daily update if it is due."""
    if not (cfg.binance_square_api_key or cfg.dry_run):
        return "skipped: BINANCE_SQUARE_OPENAPI_KEY not set"
    if cfg.dry_run:
        return f"[DRY RUN] {len(open_calls())} open call(s) tracked — no check, no posts"
    if not open_calls() and not force_daily:
        return "no open calls to follow"
    language = cfg.content_language
    notes: List[str] = []
    new = refresh()

    # 1) things that need action now: one post per call, newest event
    for rec in [r for r in all_calls() if r["unsent"]]:
        if approval.required(cfg) and approval.too_many_pending("signal_updates"):
            notes.append("update drafts are still waiting for approval")
            break
        title, body = event_text(rec, rec["unsent"], language)
        ok, note = _deliver(cfg, title, body, _accounts_of([rec]), "update")
        notes.append(f"{rec['symbol']} {rec['unsent'][-1]['type']} -> {note}")
        if ok:
            with _lock:
                data = _load()
                for r in data["calls"]:
                    if r["id"] == rec["id"]:
                        r["unsent"] = []
                _save(data)

    # 2) the once-a-day round-up of every open call
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    due = force_daily or (now.hour >= cfg.signal_update_hour and _load()["daily_date"] != today)
    if due:
        age_h = 0 if force_daily else MIN_AGE_FOR_DAILY_H
        cutoff = time.time() - RECENT_CLOSED_H * 3600
        open_ = [r for r in open_calls() if time.time() - r["opened_at"] >= age_h * 3600]
        closed = [r for r in all_calls() if r["status"] == "closed" and (r["closed_at"] or 0) >= cutoff]
        if not open_:
            notes.append("daily update: no open call old enough" if not force_daily else "no open calls")
            _mark_daily(today, force_daily)
        elif approval.required(cfg) and approval.too_many_pending("signal_updates"):
            notes.append("daily update postponed: drafts are still waiting for approval")
        else:
            title, body = daily_text(open_, closed, language)
            ok, note = _deliver(cfg, title, body, _accounts_of(open_), "daily")
            notes.append(f"daily update ({len(open_)} open) -> {note}")
            if ok:
                _mark_daily(today, force_daily)
    return "; ".join(notes) if notes else f"{len(open_calls())} open call(s), {new} new event(s) — nothing to post"


def _mark_daily(today: str, forced: bool) -> None:
    if forced:                    # a manual /update must not use up today's scheduled one
        return
    with _lock:
        data = _load()
        data["daily_date"] = today
        _save(data)


# ----------------------------------------------------------------------- for the Telegram bot
def summary_vi() -> str:
    """Plain Vietnamese list of the open calls, for the /calls command."""
    open_ = open_calls()
    if not open_:
        return "📌 Chưa có lệnh nào đang được theo dõi. Lệnh được lưu lại khi bạn duyệt đăng một bài tín hiệu."
    T = _t("vi")
    blocks = []
    for r in open_:
        age_h = (time.time() - r["opened_at"]) / 3600
        accs = "+".join(a["label"] for a in r["accounts"])
        blocks.append(_call_block(r, T) + f"\n   {accs} · đăng {age_h:.0f}h trước")
    return f"📌 {len(open_)} lệnh đang theo dõi (giá cập nhật mỗi vài phút):\n\n" + "\n\n".join(blocks)
