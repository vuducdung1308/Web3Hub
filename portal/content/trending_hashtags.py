"""Binance Square's own trending-hashtag list — used two ways:
1. `pick_relevant_hashtags` tags an already-written post with a matching hot hashtag.
2. `fetch_trending_topics` feeds the raw list (with stats) to trending_topics_writer.py
   so a whole POST can be written about a trending topic itself.

The endpoint below is the public (no-key) call the square.binance.com website itself
makes to render its "Hot" sidebar — found by inspecting the site's own network
requests, same no-key pattern as news_fetcher.py's Binance announcements call.
Documented nowhere; if Binance ever changes/removes it, callers just get an empty list.
"""

from __future__ import annotations

import logging
import re
import time

import requests

log = logging.getLogger("portal.content")

HOT_LIST_URL = "https://www.binance.com/bapi/composite/v2/public/pgc/hashtag/hot-list"

_cache: dict = {"ts": 0.0, "items": []}
_CACHE_TTL_SECONDS = 600


def _fetch_raw(limit: int) -> list[dict]:
    now = time.time()
    if now - _cache["ts"] < _CACHE_TTL_SECONDS and _cache["items"]:
        return _cache["items"][:limit]
    try:
        resp = requests.get(
            HOT_LIST_URL, headers={"clienttype": "web", "User-Agent": "Mozilla/5.0"}, timeout=15
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("code") != "000000":
            return _cache["items"][:limit]
        items = [item for item in payload.get("data", {}).get("data", []) if item.get("hashtag")]
    except Exception:
        log.warning("trending hashtags fetch failed", exc_info=True)
        return _cache["items"][:limit]
    _cache["ts"] = now
    _cache["items"] = items
    return items[:limit]


def fetch_trending_hashtags(limit: int = 30) -> list[str]:
    """Return up to `limit` currently-trending Square hashtags (e.g. ["#CPIWatch", ...]),
    already ranked by Binance's own trending algorithm. Cached for 10 minutes since the
    list barely moves in that window and every pipeline run would otherwise refetch it."""
    return [item["hashtag"] for item in _fetch_raw(limit)]


def fetch_trending_topics(limit: int = 15) -> list[dict]:
    """Return up to `limit` trending items with their stats, e.g.
    {"hashtag": "#BitcoinGoldenCrossConfirms", "contentCount": 507, "viewCount": 15488,
    "contentCount7days": 0, "contentCount30days": 1}. Feeds trending_topics_writer.py."""
    return [
        {
            "hashtag": item["hashtag"],
            "contentCount": item.get("contentCount", 0),
            "viewCount": item.get("viewCount", 0),
            "contentCount7days": item.get("contentCount7days", 0),
            "contentCount30days": item.get("contentCount30days", 0),
        }
        for item in _fetch_raw(limit)
    ]


def pick_relevant_hashtags(post_text: str, hashtags: list[str], limit: int = 2) -> list[str]:
    """Only surface trending hashtags that are actually about a coin/topic the post
    already mentions (matched by ticker or full project name). Binance's trending list
    mixes crypto-market tags with unrelated macro/political/other-asset ones (e.g.
    "#USToSanctionBigBankMonday", "#AppleRises3.56%AfterIPhoneDuoLaunch") — bolting one
    of those onto an unrelated post for cheap reach would read as spam, so an empty
    match returns no hashtags rather than a random popular one."""
    from .coin_tags import _NAME_TO_SYMBOL, _SAFE_TICKERS  # reuse the same coin vocabulary

    post_lower = post_text.lower()
    mentioned_terms: set[str] = set()
    for name, symbol in _NAME_TO_SYMBOL.items():
        if name in post_lower or symbol.lower() in post_lower:
            mentioned_terms.add(name)
            mentioned_terms.add(symbol.lower())
    for ticker in _SAFE_TICKERS:
        if re.search(rf"\b{ticker}\b", post_text):
            mentioned_terms.add(ticker.lower())

    picked: list[str] = []
    for tag in hashtags:
        tag_lower = tag.lower()
        if any(term in tag_lower for term in mentioned_terms):
            picked.append(tag)
        if len(picked) >= limit:
            break
    return picked
