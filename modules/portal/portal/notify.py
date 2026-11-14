"""Best-effort Telegram push for signals the portal detects.

Independent of the bot's own notifier — configured purely from the portal's own
TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID so you can point it at a different bot/chat (or
leave it off) without touching the trading bot.
"""

from __future__ import annotations

import logging
from typing import Optional

import requests

log = logging.getLogger("portal.notify")

_API = "https://api.telegram.org/bot{token}/sendMessage"
_API_PHOTO = "https://api.telegram.org/bot{token}/sendPhoto"
_TIMEOUT = 12


class Telegram:
    def __init__(self, token: str, chat_id: str) -> None:
        self.token = (token or "").strip()
        self.chat_id = (chat_id or "").strip()

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    def send(self, text: str) -> bool:
        """Never raises. Returns True on a 200 from Telegram."""
        if not self.enabled:
            return False
        try:
            r = requests.post(
                _API.format(token=self.token),
                json={"chat_id": self.chat_id, "text": text,
                      "disable_web_page_preview": True},
                timeout=_TIMEOUT,
            )
            if r.status_code != 200:
                log.warning("telegram send failed: %s %s", r.status_code, r.text[:200])
                return False
            return True
        except Exception as exc:  # network, DNS, timeout...
            log.warning("telegram send error: %s", exc)
            return False

    def send_photo(self, png: bytes, caption: str = "") -> bool:
        """Send a PNG with the message as its caption. Never raises."""
        if not self.enabled or not png:
            return False
        try:
            r = requests.post(
                _API_PHOTO.format(token=self.token),
                data={"chat_id": self.chat_id, "caption": caption[:1024]},
                files={"photo": ("chart.png", png, "image/png")},
                timeout=_TIMEOUT + 8,
            )
            if r.status_code != 200:
                log.warning("telegram photo failed: %s %s", r.status_code, r.text[:200])
                return False
            return True
        except Exception as exc:
            log.warning("telegram photo error: %s", exc)
            return False


_ACRONYMS = {"rsi", "adx", "ema", "sma", "macd", "vwap", "atr", "bb", "obv"}


def _setup_label(setup: str) -> str:
    """`rsi_divergence` -> `RSI divergence` — readable but still compact."""
    parts = (setup or "").replace("-", "_").split("_")
    return " ".join(p.upper() if p.lower() in _ACRONYMS else p for p in parts if p)


def _why(ev: dict, setup: str) -> str:
    """One short rationale line: setup + the notable read on RSI / ADX.

    Just enough to defend the entry in a glance — no raw indicator dump.
    """
    bits = []
    label = _setup_label(setup)
    if label:
        bits.append(label)
    rsi = ev.get("rsi")
    if rsi is not None:
        r = round(rsi)
        zone = " oversold" if r < 35 else " overbought" if r > 65 else ""
        bits.append(f"RSI {r}{zone}")
    adx = ev.get("adx")
    if adx is not None:
        a = round(adx)
        trend = " strong" if a >= 25 else " weak" if a < 20 else ""
        bits.append(f"ADX {a}{trend}")
    return "why: " + " · ".join(bits) if bits else ""


def _fmt_price(v: Optional[float]) -> str:
    if v is None:
        return "–"
    if abs(v) >= 1000:
        return f"{v:,.2f}"
    if abs(v) >= 1:
        return f"{v:,.4f}"
    return f"{v:.6f}"


def format_signal(ev: dict) -> str:
    """One Telegram message for a signal_event row (as stored/broadcast).

    Line 1 is the whole trade — action, pair, price — so it reads in a glance
    before the level moves. Everything after it is skippable context.
    """
    sym = ev.get("symbol", "?")
    setup = ev.get("setup") or ""
    src = ev.get("source") or "portal"
    tag = f"  ·  {src}" if src != "portal" else ""

    if ev.get("kind") == "exit":
        px = _fmt_price(ev.get("price") if ev.get("price") is not None else ev.get("entry"))
        lines = [f"🔴 EXIT {sym} @ {px}{tag}"]
        why = _why(ev, setup)
        if ev.get("entry") is not None:
            why = f"entry {_fmt_price(ev['entry'])}" + (f" · {why[5:]}" if why else "")
        if why:
            lines.append(why)
        return "\n".join(lines)

    is_long = (ev.get("direction") or "").upper() == "LONG"
    arrow = "🟢" if is_long else "🔻"
    action = ev.get("direction") or ("LONG" if is_long else "SHORT")
    entry = ev.get("entry") if ev.get("entry") is not None else ev.get("price")
    lines = [f"{arrow} {action} {sym} @ {_fmt_price(entry)}{tag}"]
    if ev.get("entry") is not None:
        lines.append(
            f"SL {_fmt_price(ev.get('stop_loss'))} · "
            f"TP {_fmt_price(ev.get('take_profit_1'))} / {_fmt_price(ev.get('take_profit_2'))}"
        )
    why = _why(ev, setup)
    if why:
        lines.append(why)
    return "\n".join(lines)
