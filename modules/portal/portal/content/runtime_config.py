"""Settings for the Square content pipelines that can be changed from the portal UI.

The `.env` file stays the baseline (and the only place for API keys, which this module
never exposes). On top of it, `data/content/config.json` holds the values changed in the
portal's /content page. `effective(base)` returns the .env settings with those
overrides applied; the poller re-reads it every few seconds, so a change takes effect
without restarting the portal.

Every editable field is declared once in `GROUPS` — label, type, bounds — and that same
table validates what the API accepts, so the UI can never write a value the pipelines
would choke on.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from .settings import ContentSettings
from .state import DATA_DIR

CONFIG_FILE = DATA_DIR / "config.json"

_PROVIDERS = ["gemini", "openai"]
_TOKEN_RE = re.compile(r"^[A-Z0-9]{2,12}$")


def _f(key: str, label: str, typ: str, help: str = "", **kw: Any) -> Dict[str, Any]:
    return {"key": key, "label": label, "type": typ, "help": help, **kw}


# type: bool | int | float | str | select | list
GROUPS: List[Dict[str, Any]] = [
    {
        "id": "general", "title": "General",
        "fields": [
            _f("enabled", "Auto-posting master switch", "bool", "Off = no pipeline posts anything."),
            _f("dry_run", "Dry run (write, never post)", "bool",
               "On = every pipeline only logs what it would post. Turn OFF to post for real.", danger=True),
            _f("approval_required", "Ask me in Telegram before anything is posted", "bool",
               "Each post (scheduled or commanded) is sent to your Telegram with Post / Reject buttons and is only published after you approve. Needs the Telegram bot; if it is unavailable nothing is posted.", primary=False),
            _f("content_language", "Post language", "select", choices=["en", "vi"]),
            _f("generate_images", "Generate cover images", "bool"),
            _f("image_provider", "Image provider", "select", choices=["gemini", "openai", "pollinations"],
               help="Cartoon infographics with a headline need gemini or openai: Pollinations cannot spell, so it only gets the scene without lettering."),
            _f("image_style", "Image style", "select", choices=["cartoon", "plain"],
               help="cartoon = headline banner + characters acting out the topic + callouts. plain = the old single-scene picture."),
            _f("gemini_image_model", "Gemini image model", "select",
               choices=["gemini-3.1-flash-image", "gemini-3-pro-image", "gemini-2.5-flash-image"],
               help="3.1-flash: good lettering, ~$0.07/image. 3-pro: best lettering, ~$0.13. 2.5-flash: cheapest, lettering often garbled."),
            _f("image_mascot", "Recurring mascot (optional)", "str",
               "Describe a character that appears in every image, e.g. a small green frog in a Bitcoin shirt.", max_len=120),
            _f("watermark_text", "Image watermark text", "str", "Leave empty for no watermark.", max_len=60),
            _f("square_extension_enabled", "Post account 1 through the Chrome extension", "bool",
               "Real coin card, but needs Chrome open and logged in. Off = API only."),
        ],
    },
    {
        "id": "signals_auto", "title": "Trading signals", "pipeline": "signals_auto",
        "blurb": "Scans the biggest movers and majors with the portal's signal engine; also posts instantly when your watchlist fires an entry.",
        "fields": [
            _f("signals_auto_enabled", "Enabled", "bool", primary=True),
            _f("signals_auto_interval_minutes", "Scan every (minutes)", "int", min=5, max=1440),
            _f("signals_auto_top_n", "Movers to scan", "int", min=3, max=60),
            _f("signals_auto_min_volume_usd", "Min 24h volume (USD)", "float", min=0, max=1e12),
            _f("signals_auto_dedupe_hours", "Don't repeat a coin within (hours)", "int", min=1, max=168),
            _f("signals_auto_majors", "Always-scanned majors", "list", "Comma-separated, e.g. BTC,ETH,SOL"),
            _f("signals_auto_acc2_enabled", "Mirror to account 2", "bool", "Needs the 2nd account key in .env."),
            _f("signal_text_provider", "Text provider", "select", choices=_PROVIDERS),
            _f("signal_text_model", "Text model", "str", max_len=80),
        ],
    },
    {
        "id": "signal_updates", "title": "Trade-call updates", "pipeline": "signal_updates",
        "blurb": "Every signal that gets posted is remembered. This writes a follow-up when TP1, TP2 or the stop is hit, plus one daily round-up of the open calls. Drafts go to Telegram first.",
        "fields": [
            _f("signal_updates_enabled", "Enabled", "bool", primary=True),
            _f("signal_updates_interval_minutes", "Check prices every (minutes)", "int", min=5, max=240),
            _f("signal_update_hour", "Daily update at (hour, 0-23)", "int", min=0, max=23),
        ],
    },
    {
        "id": "hot_movers", "title": "Hot movers — account 1", "pipeline": "hot_movers",
        "blurb": "Top gainers/losers post. Tries a trending-topic post first if that is enabled below.",
        "fields": [
            _f("hot_movers_enabled", "Enabled", "bool", primary=True),
            _f("hot_movers_interval_hours", "Post every (hours)", "int", min=1, max=72),
            _f("hot_movers_top_n", "Coins listed", "int", min=3, max=10),
            _f("hot_movers_min_volume_usd", "Min 24h volume (USD)", "float", min=0, max=1e12),
            _f("hot_movers_text_provider", "Text provider", "select", choices=_PROVIDERS),
            _f("hot_movers_text_model", "Text model", "str", max_len=80),
        ],
    },
    {
        "id": "hot_movers_acc2", "title": "Hot movers — account 2", "pipeline": "hot_movers_acc2",
        "blurb": "Its own schedule and its own content (never a copy of account 1's post). Needs the 2nd account key in .env.",
        "fields": [
            _f("hot_movers_2_enabled", "Enabled", "bool", primary=True),
            _f("hot_movers_2_interval_hours", "Post every (hours)", "int", min=1, max=72),
        ],
    },
    {
        "id": "trending", "title": "Trending topics",
        "blurb": "A post about a Binance Square trending hashtag, tagged with related coins/stocks (BTC+ETH if none). Runs inside the hot-movers posts of each account, so it follows their schedule. Off = those accounts go straight to the gainers/losers post.",
        "fields": [
            _f("trending_topics_enabled", "Enabled", "bool", primary=True),
            _f("trending_topics_scan_limit", "Hashtags to look through", "int", min=3, max=50),
            _f("trending_topics_dedupe_hours", "Don't repeat a hashtag within (hours)", "int", min=1, max=168),
            _f("trending_topics_text_provider", "Text provider", "select", choices=_PROVIDERS),
            _f("trending_topics_text_model", "Text model", "str", max_len=80),
        ],
    },
    {
        "id": "news", "title": "News", "pipeline": "news",
        "blurb": "Rewrites a hot news item (RSS, Binance announcements, CryptoPanic). Account 1 only.",
        "fields": [
            _f("news_enabled", "Enabled", "bool", primary=True),
            _f("news_interval_hours", "Post every (hours)", "int", min=1, max=72),
            _f("news_posts_per_run", "Posts per run", "int", min=1, max=5),
            _f("news_text_provider", "Text provider", "select", choices=_PROVIDERS),
            _f("news_text_model", "Text model", "str", max_len=80),
        ],
    },
    {
        "id": "pnl_card", "title": "PnL card (second image on signal posts)",
        "blurb": "Illustrative card appended to account 1's entry-signal posts. Numbers are simulated and the card says so on the image.",
        "fields": [
            _f("pnl_card_enabled", "Enabled", "bool", primary=True),
            _f("pnl_card_display_name", "Display name", "str", max_len=40),
            _f("pnl_card_referral_code", "Referral code", "str", max_len=30),
            _f("pnl_card_leverage", "Leverage shown (x)", "int", min=1, max=125),
            _f("pnl_card_margin_usdt", "Margin shown (USDT)", "float", min=1, max=100000),
        ],
    },
]

FIELDS: Dict[str, Dict[str, Any]] = {f["key"]: f for g in GROUPS for f in g["fields"]}

_lock = threading.Lock()
_cache: Dict[str, Any] = {"mtime": None, "data": {}}


def _read() -> Dict[str, Any]:
    try:
        mtime = CONFIG_FILE.stat().st_mtime_ns
    except OSError:
        return {}
    with _lock:
        if _cache["mtime"] == mtime:
            return dict(_cache["data"])
        try:
            raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        data = {k: v for k, v in raw.items() if k in FIELDS} if isinstance(raw, dict) else {}
        _cache.update(mtime=mtime, data=data)
        return dict(data)


def overrides() -> Dict[str, Any]:
    return _read()


def _coerce(field: Dict[str, Any], value: Any) -> Any:
    """Validate one value against its field declaration; raises ValueError."""
    t, label = field["type"], field["label"]
    if t == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"{label}: must be true or false")
        return value
    if t in ("int", "float"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{label}: must be a number")
        if t == "int":
            if int(value) != value:
                raise ValueError(f"{label}: must be a whole number")
            value = int(value)
        else:
            value = float(value)
        if not (field["min"] <= value <= field["max"]):
            raise ValueError(f"{label}: must be between {field['min']:g} and {field['max']:g}")
        return value
    if t == "select":
        if value not in field["choices"]:
            raise ValueError(f"{label}: must be one of {', '.join(field['choices'])}")
        return value
    if t == "str":
        if not isinstance(value, str):
            raise ValueError(f"{label}: must be text")
        value = value.strip()
        if len(value) > field.get("max_len", 200) or "\n" in value:
            raise ValueError(f"{label}: too long")
        return value
    if t == "list":
        items = value.split(",") if isinstance(value, str) else value
        if not isinstance(items, list):
            raise ValueError(f"{label}: must be a comma-separated list")
        out = [str(x).strip().upper() for x in items if str(x).strip()]
        if not out or len(out) > 30 or not all(_TOKEN_RE.match(x) for x in out):
            raise ValueError(f"{label}: use 1-30 symbols like BTC,ETH")
        return out
    raise ValueError(f"{label}: unsupported")


def _write(data: Dict[str, Any]) -> None:
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, CONFIG_FILE)


def save(values: Dict[str, Any]) -> Dict[str, Any]:
    """Validate every value first (all or nothing), then persist. Returns the new overrides."""
    clean: Dict[str, Any] = {}
    for key, value in values.items():
        if key not in FIELDS:
            raise ValueError(f"unknown setting: {key}")
        clean[key] = _coerce(FIELDS[key], value)
    with _lock:
        current = {k: v for k, v in _read_unlocked().items()}
        current.update(clean)
        _write(current)
        _cache["mtime"] = None
    return current


def _read_unlocked() -> Dict[str, Any]:
    try:
        raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in raw.items() if k in FIELDS} if isinstance(raw, dict) else {}


def reset(key: str) -> None:
    if key not in FIELDS:
        raise ValueError(f"unknown setting: {key}")
    with _lock:
        current = _read_unlocked()
        current.pop(key, None)
        _write(current)
        _cache["mtime"] = None


def effective(base: Optional[ContentSettings]) -> Optional[ContentSettings]:
    """The .env settings with the UI overrides applied."""
    if base is None:
        return None
    ov = _read()
    return dataclasses.replace(base, **ov) if ov else base


def describe(base: ContentSettings) -> List[Dict[str, Any]]:
    """The groups with each field's current value, .env default and overridden flag."""
    ov, eff = _read(), effective(base)
    groups = []
    for g in GROUPS:
        fields = []
        for f in g["fields"]:
            k = f["key"]
            fields.append({**f, "value": getattr(eff, k), "default": getattr(base, k), "overridden": k in ov})
        groups.append({**{k: v for k, v in g.items() if k != "fields"}, "fields": fields})
    return groups


# name -> (enabled?, interval seconds, pipelines.run_* function name). One table used by the
# poller (to run them), the UI and the hub (to show status), so they can never disagree.
PIPELINES = {
    "news": (lambda c: c.news_enabled, lambda c: c.news_interval_hours * 3600, "run_news"),
    "hot_movers": (lambda c: c.hot_movers_enabled, lambda c: c.hot_movers_interval_hours * 3600, "run_hot_movers"),
    "hot_movers_acc2": (
        lambda c: bool(c.binance_square_api_key_2) and c.hot_movers_2_enabled,
        lambda c: c.hot_movers_2_interval_hours * 3600, "run_hot_movers_acc2"),
    "signals_auto": (
        lambda c: c.signals_auto_enabled, lambda c: c.signals_auto_interval_minutes * 60, "run_signals_auto"),
    "signal_updates": (
        lambda c: c.signal_updates_enabled, lambda c: c.signal_updates_interval_minutes * 60, "run_signal_updates"),
}


def schedule(cfg: ContentSettings, name: str) -> Dict[str, Any]:
    """Live view of one pipeline: active?, interval, last/next run."""
    import time
    from .schedule_state import get_last_run
    enabled_fn, interval_fn, _ = PIPELINES[name]
    last = get_last_run(name)
    interval = max(60, interval_fn(cfg))
    active = bool(cfg.enabled and enabled_fn(cfg))
    return {"active": active, "interval_sec": interval, "last_run": last,
            "next_run": (max(last + interval, time.time()) if last else None) if active else None}
