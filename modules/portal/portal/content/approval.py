"""Draft store for the "approve before it goes to Square" gate.

When `approval_required` is on, a pipeline that has finished writing a post (text + image)
does not publish it: it saves a *draft* here and the Telegram bot shows it to the owner with
Post / Reject buttons. Only an approval triggers the real publish (`pipelines.execute_draft`).

A draft is one JSON file under data/content/drafts/. It holds everything needed to publish
later: the final text, the image files, and which account(s) / publish path to use.

Fails closed: if no notifier is registered (Telegram not available) nothing can be queued, so
the pipeline reports "not posted" instead of publishing without approval.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional
from uuid import uuid4

from .state import DATA_DIR

log = logging.getLogger("portal.content.approval")

DRAFTS_DIR = DATA_DIR / "drafts"
QUEUED = "queued for approval"
TTL_HOURS = {"signal": 1.0, "update": 3.0, "daily": 10.0}          # prices go stale fast; everything else is good for half a day
DEFAULT_TTL_HOURS = 12.0
PENDING_CAP = {"signals_auto": 3, "signal_updates": 6}    # how many drafts of one pipeline may wait at once (default 1)

_lock = threading.RLock()
_notifier: Optional[Callable[[Dict[str, Any]], bool]] = None


def configure(notifier: Optional[Callable[[Dict[str, Any]], bool]]) -> None:
    """Register the function that shows a new draft to the owner (None = approval unavailable)."""
    global _notifier
    _notifier = notifier


def available() -> bool:
    return _notifier is not None


def required(cfg) -> bool:
    """Gate active? Dry runs never publish, so they never need approval."""
    return bool(getattr(cfg, "approval_required", False)) and not cfg.dry_run


def is_queued(note: str) -> bool:
    return isinstance(note, str) and note.startswith(QUEUED)


def _path(draft_id: str):
    return DRAFTS_DIR / f"{draft_id}.json"


def save(draft: Dict[str, Any]) -> None:
    with _lock:
        DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
        tmp = DRAFTS_DIR / f"{draft['id']}.tmp"
        tmp.write_text(json.dumps(draft, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(_path(draft["id"]))


def get(draft_id: str) -> Optional[Dict[str, Any]]:
    if not draft_id.isalnum():
        return None
    try:
        return json.loads(_path(draft_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def all_drafts() -> List[Dict[str, Any]]:
    out = []
    if DRAFTS_DIR.is_dir():
        for f in DRAFTS_DIR.glob("*.json"):
            try:
                out.append(json.loads(f.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
    return sorted(out, key=lambda d: d.get("created", 0))


def pending(now: Optional[float] = None) -> List[Dict[str, Any]]:
    now = now or time.time()
    return [d for d in all_drafts() if d.get("status") == "pending" and d.get("expires", 0) > now]


def pending_count(pipeline: str) -> int:
    return sum(1 for d in pending() if d.get("pipeline") == pipeline)


def too_many_pending(pipeline: str) -> bool:
    """True when this pipeline already has its quota of drafts waiting — skip writing another one."""
    return pending_count(pipeline) >= PENDING_CAP.get(pipeline, 1)


def expire_due() -> List[Dict[str, Any]]:
    """Mark overdue pending drafts as expired; returns them so the bot can tidy their messages."""
    now, done = time.time(), []
    with _lock:
        for d in all_drafts():
            if d.get("status") == "pending" and d.get("expires", 0) <= now:
                d["status"] = "expired"
                save(d)
                done.append(d)
    return done


def claim(draft_id: str, new_status: str) -> Optional[Dict[str, Any]]:
    """Atomically move a still-pending, unexpired draft to `new_status` (so a double tap
    cannot publish twice). Returns the draft, or None if it was not claimable."""
    with _lock:
        d = get(draft_id)
        if not d or d.get("status") != "pending" or d.get("expires", 0) <= time.time():
            return None
        d["status"] = new_status
        save(d)
        return d


def queue(*, kind: str, pipeline: str, title: str, text: str, items: List[Dict[str, Any]],
          source_url: str = "", ttl_hours: Optional[float] = None, image_prompt: str = "",
          call: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Save a draft and show it to the owner. Returns None (nothing saved) if approval is
    unavailable or the owner could not be reached."""
    if _notifier is None:
        return None
    ttl = ttl_hours if ttl_hours is not None else TTL_HOURS.get(kind, DEFAULT_TTL_HOURS)
    draft = {"id": uuid4().hex[:8], "created": time.time(), "expires": time.time() + ttl * 3600,
             "status": "pending", "kind": kind, "pipeline": pipeline, "title": title, "text": text,
             "items": items, "source_url": source_url, "msg_id": None, "result": "", "image_prompt": image_prompt}
    if call:
        draft["call"] = call          # the trade levels: tracked for follow-ups once this draft is posted
    save(draft)
    try:
        ok = _notifier(draft)
    except Exception:
        log.exception("could not show draft %s", draft["id"])
        ok = False
    if not ok:
        try:
            _path(draft["id"]).unlink()
        except OSError:
            pass
        return None
    return get(draft["id"]) or draft
