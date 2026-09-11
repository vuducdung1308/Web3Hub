"""Fetch recent crypto news from free sources.

Two sources are combined:
- RSS feeds (CoinDesk, Cointelegraph, Decrypt) — no API key needed, always available.
- CryptoPanic "hot" filter — free API, needs CRYPTOPANIC_API_KEY. Used when present
  because it ranks posts by community engagement, which is a good proxy for "hot news".
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import feedparser
import requests

RSS_FEEDS = [
    "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "https://cointelegraph.com/rss",
    "https://decrypt.co/feed",
]

CRYPTOPANIC_URL = "https://cryptopanic.com/api/v1/posts/"

# Binance's own announcements CMS (no key needed). catalogId -> label.
BINANCE_CMS_URL = "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query"
BINANCE_ARTICLE_BASE = "https://www.binance.com/en/support/announcement/"
BINANCE_CATALOGS = {
    48: "Binance Listing",
    49: "Binance News",
    161: "Binance Delisting",
}


@dataclass
class NewsItem:
    title: str
    url: str
    source: str
    published: float  # unix timestamp
    summary: str = ""


def _fetch_rss() -> list[NewsItem]:
    items: list[NewsItem] = []
    for feed_url in RSS_FEEDS:
        try:
            parsed = feedparser.parse(feed_url)
        except Exception:
            continue
        source = parsed.feed.get("title", feed_url)
        for entry in parsed.entries:
            published = time.time()
            if getattr(entry, "published_parsed", None):
                published = time.mktime(entry.published_parsed)
            items.append(
                NewsItem(
                    title=entry.get("title", "").strip(),
                    url=entry.get("link", ""),
                    source=source,
                    published=published,
                    summary=entry.get("summary", "").strip(),
                )
            )
    return items


def _fetch_cryptopanic(api_key: str) -> list[NewsItem]:
    if not api_key:
        return []
    try:
        resp = requests.get(
            CRYPTOPANIC_URL,
            params={"auth_token": api_key, "filter": "hot", "public": "true"},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        return []

    items: list[NewsItem] = []
    for post in data.get("results", []):
        items.append(
            NewsItem(
                title=post.get("title", "").strip(),
                url=post.get("url") or post.get("source", {}).get("url", ""),
                source="CryptoPanic:" + post.get("source", {}).get("title", "unknown"),
                published=time.time(),
                summary="",
            )
        )
    return items


def _flatten_cms_body(node, out: list[str]) -> None:
    """Binance CMS article bodies are a nested {node, child, text} tree, not HTML."""
    if isinstance(node, dict):
        if node.get("node") == "text" and node.get("text"):
            out.append(node["text"])
        for child in node.get("child", []) or []:
            _flatten_cms_body(child, out)
    elif isinstance(node, list):
        for child in node:
            _flatten_cms_body(child, out)


def _fetch_binance_announcements(per_catalog: int = 6) -> list[NewsItem]:
    """Official Binance announcements — listings, delistings, platform news. No key.
    The CMS endpoint only accepts a few pageSize values (10 is safe); trim after."""
    items: list[NewsItem] = []
    for catalog_id, label in BINANCE_CATALOGS.items():
        try:
            resp = requests.get(
                BINANCE_CMS_URL,
                params={"type": 1, "pageNo": 1, "pageSize": 10, "catalogId": catalog_id},
                headers={"clienttype": "web", "User-Agent": "Mozilla/5.0"},
                timeout=15,
            )
            resp.raise_for_status()
            catalogs = (resp.json().get("data") or {}).get("catalogs") or []
        except Exception:
            continue
        for cat in catalogs:
            for a in cat.get("articles", [])[:per_catalog]:
                code = a.get("code", "")
                if not code or not a.get("title"):
                    continue
                items.append(
                    NewsItem(
                        title=a["title"].strip(),
                        url=BINANCE_ARTICLE_BASE + code,
                        source=label,
                        published=a.get("releaseDate", 0) / 1000 or time.time(),
                        summary="",
                    )
                )
    return items


def fetch_hot_news(cryptopanic_api_key: str = "", limit: int = 10) -> list[NewsItem]:
    """Return the most recent, deduplicated crypto news items, newest first.

    Sources: Binance's own announcements (listings / delistings / platform news —
    official, no key) + CryptoPanic (engagement-ranked, needs a key) + RSS feeds.
    """
    combined = _fetch_binance_announcements() + _fetch_cryptopanic(cryptopanic_api_key) + _fetch_rss()

    seen_urls: set[str] = set()
    deduped: list[NewsItem] = []
    for item in combined:
        if not item.url or item.url in seen_urls or not item.title:
            continue
        seen_urls.add(item.url)
        deduped.append(item)

    deduped.sort(key=lambda i: i.published, reverse=True)
    return deduped[:limit]
