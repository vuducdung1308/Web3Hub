"""Persisted 'last ran at' timestamp per content-pipeline loop, so a portal restart
does NOT reset its interval clock back to zero.

Without this, every restart made each loop (_news_loop, _hot_movers_loop,
_hot_movers_acc2_loop, _signals_auto_loop) fire again after its short startup
stagger, no matter how recently it had actually last run — invisible in normal
operation, but during active development (the portal restarting many times in an
hour) it meant e.g. a "post every 6h" pipeline actually posting every few minutes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

STATE_FILE = Path(__file__).resolve().parent.parent.parent / "data" / "content" / "loop_state.json"


def _load() -> dict:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text())
    except (ValueError, OSError):
        return {}


def get_last_run(name: str) -> Optional[float]:
    return _load().get(name)


def set_last_run(name: str, ts: float) -> None:
    state = _load()
    state[name] = ts
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2))
