"""JSON-backed stores: which source URLs were already posted (dedup), and a permanent
record of every Binance Square post published (id, link, title, timestamp).

Vendored from /Users/aaa/Binansquare/src/state.py — only DATA_DIR changed, to the
portal's own data/content/ (was Binansquare's own data/)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "content"
STATE_FILE = DATA_DIR / "posted_urls.json"
PUBLISHED_LOG_FILE = DATA_DIR / "published_posts.json"
ROTATION_FILE = DATA_DIR / "rotation_state.json"


def load_posted_urls() -> set[str]:
    if not STATE_FILE.exists():
        return set()
    return set(json.loads(STATE_FILE.read_text()))


def mark_posted(url: str) -> None:
    urls = load_posted_urls()
    urls.add(url)
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(sorted(urls), indent=2))


def load_published_posts() -> list[dict]:
    if not PUBLISHED_LOG_FILE.exists():
        return []
    return json.loads(PUBLISHED_LOG_FILE.read_text())


def record_published_post(
    *,
    post_id: str | None,
    share_link: str | None,
    title: str,
    source_url: str,
    had_cover_image: bool,
) -> None:
    """Append a permanent record of a published post — the printed console output is
    ephemeral (lost on scheduler restart), this file is the durable history."""
    records = load_published_posts()
    records.append(
        {
            "posted_at": datetime.now(timezone.utc).isoformat(),
            "id": post_id,
            "link": share_link,
            "title": title,
            "source_url": source_url,
            "had_cover_image": had_cover_image,
        }
    )
    PUBLISHED_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    PUBLISHED_LOG_FILE.write_text(json.dumps(records, indent=2, ensure_ascii=False))


def next_rotation_index(name: str, modulo: int) -> int:
    """Persisted round-robin counter, keyed by `name` — e.g. rotating which currently-hot
    coin gets a $CASHTAG on each news post, so consecutive posts don't all tag the same
    top mover. Returns a value in [0, modulo) and advances the stored counter for next
    time; survives portal restarts since it's on disk, not in-process state."""
    if modulo <= 0:
        return 0
    state = {}
    if ROTATION_FILE.exists():
        try:
            state = json.loads(ROTATION_FILE.read_text())
        except (ValueError, OSError):
            state = {}
    idx = state.get(name, 0) % modulo
    state[name] = (idx + 1) % modulo
    ROTATION_FILE.parent.mkdir(parents=True, exist_ok=True)
    ROTATION_FILE.write_text(json.dumps(state, indent=2))
    return idx
