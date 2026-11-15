"""Web3Hub overview: reads every modules/<id>/module.json next to this portal and
reports one status card per tool.

Manifest fields: id, name, kind (service | job | extension), description, plus
  service:   health.url, start.launchd
  job:       run.cmd (list), run.cwd, requires (python imports), inputs, outputs
  extension: install.path, version_file
Commands only ever come from these manifests (never from the request), and the run
endpoint rejects foreign Host headers and requests without the X-Hub-Action header.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from fastapi import APIRouter, Header, HTTPException, Request

PORTAL_ROOT = Path(__file__).resolve().parent.parent
_default_dir = PORTAL_ROOT.parent if PORTAL_ROOT.parent.name == "modules" else None
MODULES_DIR: Optional[Path] = Path(os.environ["HUB_MODULES_DIR"]) if os.environ.get("HUB_MODULES_DIR") else _default_dir

RUN_TIMEOUT_SEC = 300
router = APIRouter(prefix="/api/hub")

_runs: Dict[str, Dict[str, Any]] = {}
_runs_lock = threading.Lock()


def _read_manifests() -> List[Dict[str, Any]]:
    if MODULES_DIR is None or not MODULES_DIR.is_dir():
        return []
    out: List[Dict[str, Any]] = []
    for mf in sorted(MODULES_DIR.glob("*/module.json")):
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
            data["_dir"] = mf.parent
            data.setdefault("id", mf.parent.name)
            out.append(data)
        except (OSError, ValueError) as exc:
            out.append({"id": mf.parent.name, "name": mf.parent.name, "kind": "invalid",
                        "description": f"module.json unreadable: {exc}", "_dir": mf.parent})
    return out


def _fmt_ts(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def _launchd_state(label: str) -> Optional[str]:
    try:
        res = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{label}"],
                             capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return "not loaded"
    for line in res.stdout.splitlines():
        line = line.strip()
        if line.startswith("state = "):
            return line[len("state = "):]
    return "loaded"


def _service_status(m: Dict[str, Any]) -> Dict[str, Any]:
    info: Dict[str, Any] = {"status": "unknown", "details": []}
    url = (m.get("health") or {}).get("url")
    if url:
        try:
            r = requests.get(url, timeout=2)
            info["status"] = "up" if r.ok else "down"
            info["details"].append(f"health: {r.status_code}")
        except requests.RequestException:
            info["status"] = "down"
            info["details"].append("health: no response")
    label = (m.get("start") or {}).get("launchd")
    if label:
        info["details"].append(f"launchd: {_launchd_state(label)}")
    return info


def _job_status(m: Dict[str, Any]) -> Dict[str, Any]:
    info: Dict[str, Any] = {"status": "idle", "details": [], "runnable": True}
    base: Path = m["_dir"]
    missing = [r for r in m.get("requires", []) if importlib.util.find_spec(r) is None]
    if missing:
        info["status"] = "needs setup"
        info["details"].append("missing packages: " + ", ".join(missing))
        info["runnable"] = False
    with _runs_lock:
        run = _runs.get(m["id"])
    if run:
        if run.get("running"):
            info["status"] = "running"
        else:
            info["details"].append(f"last run: exit {run['exit']} at {run['finished']}")
            if run["exit"] != 0 and info["status"] == "idle":
                info["status"] = "last run failed"
        info["last_output"] = run.get("tail", "")
    return info


def _extension_status(m: Dict[str, Any]) -> Dict[str, Any]:
    info: Dict[str, Any] = {"status": "runs in Chrome", "details": []}
    base: Path = m["_dir"]
    vf = m.get("version_file")
    if vf:
        try:
            info["details"].append("version: " + str(json.loads((base / vf).read_text())["version"]))
        except (OSError, ValueError, KeyError):
            pass
    path = (m.get("install") or {}).get("path")
    if path:
        info["details"].append(f"load unpacked: {base / path}")
    return info


def _ago(ts: float) -> str:
    sec = max(0, int(time.time() - ts))
    if sec < 90:
        return "just now"
    if sec < 5400:
        return f"{sec // 60} min ago"
    if sec < 172800:
        return f"{sec // 3600} h ago"
    return f"{sec // 86400} d ago"


def _in(ts: float) -> str:
    sec = int(ts - time.time())
    if sec <= 90:
        return "any moment"
    if sec < 5400:
        return f"in {sec // 60} min"
    return f"in {sec // 3600} h {(sec % 3600) // 60:02d} min"


def _iso_ts(value: str) -> float:
    return datetime.fromisoformat(value).astimezone(timezone.utc).timestamp()


def _portal_metrics(m: Dict[str, Any]) -> Dict[str, Any]:
    """Real numbers from this portal's own data files — never raises."""
    metrics: List[Dict[str, str]] = []
    extra: Dict[str, Any] = {}
    base: Path = m["_dir"]
    try:
        posts = json.loads((base / "data/content/published_posts.json").read_text())
        now = time.time()
        recent = [p for p in posts if now - _iso_ts(p["posted_at"]) < 86400]
        acc2 = sum(1 for p in recent if "acc2" in p.get("source_url", ""))
        extra["posts_24h"] = len(recent)
        metrics.append({"label": "Square posts, last 24h", "value": f"{len(recent)}  (acc1 {len(recent) - acc2} · acc2 {acc2})"})
        if posts:
            last = max(posts, key=lambda p: p["posted_at"])
            metrics.append({"label": "Last post", "value": f"{_ago(_iso_ts(last['posted_at']))} — {last.get('title', '')[:48]}"})
    except Exception:
        metrics.append({"label": "Square posts", "value": "unavailable"})
    try:
        from .content.runtime_config import effective
        from .content.schedule_state import get_last_run
        from .content.settings import load_content_settings
        cfg = effective(load_content_settings())  # .env + the overrides saved from /content
        for name, on, interval in (
                ("hot_movers", cfg.hot_movers_enabled, cfg.hot_movers_interval_hours * 3600),
                ("hot_movers_acc2", cfg.hot_movers_2_enabled and bool(cfg.binance_square_api_key_2), cfg.hot_movers_2_interval_hours * 3600),
                ("signals_auto", cfg.signals_auto_enabled, cfg.signals_auto_interval_minutes * 60)):
            last = get_last_run(name)
            label = f"Next {name.replace('_', ' ')}"
            if not (cfg.enabled and on):
                metrics.append({"label": label, "value": "off"})
            elif last:
                metrics.append({"label": label, "value": _in(max(last + interval, time.time()))})
        metrics.append({"label": "Mode", "value": f"trade {os.environ.get('TRADE_MODE', '?')} · content {('dry-run' if cfg.dry_run else 'LIVE') if cfg.enabled else 'OFF'}"})
    except Exception:
        pass
    try:
        con = sqlite3.connect(f"file:{base / 'data/portal.db'}?mode=ro", uri=True, timeout=2)
        n7, last = con.execute(
            "select count(*), max(ts) from signal_event where kind='entry' and ts > datetime('now','-7 day')").fetchone()
        con.close()
        metrics.append({"label": "Entry signals, 7 days", "value": f"{n7}" + (f"  (last {_ago(_iso_ts(last))})" if last else "")})
    except Exception:
        pass
    return {"metrics": metrics, **extra}


def _job_metrics(m: Dict[str, Any]) -> List[Dict[str, str]]:
    base: Path = m["_dir"]
    out: List[Dict[str, str]] = []
    for label, key in (("Input", "inputs"), ("Output", "outputs")):
        for rel in m.get(key, []):
            p = base / rel
            out.append({"label": label, "value": f"{rel} — {_ago(p.stat().st_mtime)} ({p.stat().st_size // 1024} KB)"
                        if p.exists() else f"{rel} — missing"})
    return out


def _tool_status(m: Dict[str, Any]) -> Dict[str, Any]:
    info: Dict[str, Any] = {"status": "ready", "details": []}
    ext = (m.get("install") or {}).get("path")
    if ext:
        info["details"].append(f"extension: {m['_dir'] / ext}")
    return info


def _content_card() -> Dict[str, Any]:
    """Status + metrics of the Square auto-posting config (live, from .env + /content overrides)."""
    from .content import runtime_config as rc
    from .content.settings import load_content_settings
    cfg = rc.effective(load_content_settings())
    active = [n for n in rc.PIPELINES if rc.schedule(cfg, n)["active"]]
    status = "off" if not cfg.enabled else ("dry run" if cfg.dry_run else "running")
    nxt = [rc.schedule(cfg, n)["next_run"] for n in active]
    nxt = [t for t in nxt if t]
    metrics = [
        {"label": "Auto-posting", "value": "OFF" if not cfg.enabled else ("DRY RUN (nothing posted)" if cfg.dry_run else "LIVE")},
        {"label": "Pipelines on", "value": (f"{len(active)} of {len(rc.PIPELINES)}  ·  " + ", ".join(n.replace("_", " ") for n in active)) if active else f"0 of {len(rc.PIPELINES)}"},
        {"label": "Trending topics", "value": "on" if cfg.trending_topics_enabled else "off"},
        {"label": "Accounts", "value": "1" + (" + 2" if cfg.binance_square_api_key_2 else "")},
    ]
    if nxt:
        metrics.append({"label": "Next post", "value": _in(min(nxt))})
    return {"status": status, "metrics": metrics, "details": []}


def _tool_metrics(m: Dict[str, Any]) -> List[Dict[str, str]]:
    data = m["_dir"] / "data"
    files = sorted(data.glob("job_*.json"), key=lambda p: p.stat().st_mtime) if data.is_dir() else []
    if not files:
        return [{"label": "Last scan", "value": "none yet"}]
    try:
        job = json.loads(files[-1].read_text(encoding="utf-8"))
        return [{"label": "Last scan", "value": f"@{job['root']} — {_ago(files[-1].stat().st_mtime)}"},
                {"label": "Profiles scanned", "value": str(len(job["profiles"]))}]
    except (OSError, ValueError, KeyError):
        return []


def _describe(m: Dict[str, Any]) -> Dict[str, Any]:
    kind = m.get("kind")
    status = {"service": _service_status, "job": _job_status, "extension": _extension_status,
              "tool": _tool_status}.get(
        kind, lambda _m: {"status": "invalid", "details": []})(m)
    card = {"id": m["id"], "name": m.get("name", m["id"]), "kind": kind,
            "description": m.get("description", ""), "metrics": [], **status}
    if m["id"] == "content":
        try:
            card.update(_content_card())
        except Exception:
            card.update(status="invalid", metrics=[{"label": "Settings", "value": "unavailable"}])
    elif m["id"] == "portal":
        card.update(_portal_metrics(m))
    elif kind == "job":
        card["metrics"] = _job_metrics(m)
    elif kind == "tool":
        card["metrics"] = _tool_metrics(m)
    if m.get("ui"):
        card["ui"] = m["ui"]
    if m.get("icon"):
        card["icon"] = str(m["icon"])[:20]
    return card


@router.get("/modules")
def list_modules() -> Dict[str, Any]:
    cards = [_describe(m) for m in _read_manifests()]
    bad = {"down", "last run failed", "invalid", "needs setup"}
    return {"modules_dir": str(MODULES_DIR) if MODULES_DIR else None, "modules": cards,
            "summary": {"modules": len(cards),
                        "attention": sum(1 for c in cards if c["status"] in bad),
                        "services_up": sum(1 for c in cards if c["kind"] == "service" and c["status"] == "up"),
                        "services": sum(1 for c in cards if c["kind"] == "service"),
                        "posts_24h": next((c.get("posts_24h") for c in cards if c["id"] == "portal"), None)}}


def _run_job(m: Dict[str, Any]) -> None:
    base: Path = m["_dir"]
    spec = m["run"]
    cmd = list(spec["cmd"])
    if cmd and cmd[0] in ("python", "python3"):
        cmd[0] = sys.executable
    result: Dict[str, Any] = {"running": False, "exit": -1, "tail": ""}
    try:
        proc = subprocess.run(cmd, cwd=str((base / spec.get("cwd", ".")).resolve()),
                              capture_output=True, text=True, timeout=RUN_TIMEOUT_SEC)
        result.update(exit=proc.returncode, tail=((proc.stdout or "") + (proc.stderr or ""))[-2000:])
    except subprocess.TimeoutExpired:
        result.update(tail=f"timed out after {RUN_TIMEOUT_SEC}s")
    except OSError as exc:
        result.update(tail=str(exc))
    result["finished"] = _fmt_ts(time.time())
    with _runs_lock:
        _runs[m["id"]] = result


@router.post("/modules/{module_id}/run")
def run_module(module_id: str, request: Request, x_hub_action: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    host = (request.headers.get("host") or "").split(":")[0]
    if host not in ("127.0.0.1", "localhost", "[::1]") or x_hub_action != "run":
        raise HTTPException(403, "forbidden")
    m = next((x for x in _read_manifests() if x["id"] == module_id), None)
    if m is None:
        raise HTTPException(404, "unknown module")
    if m.get("kind") != "job" or not (m.get("run") or {}).get("cmd"):
        raise HTTPException(400, "module is not a runnable job")
    base: Path = m["_dir"].resolve()
    if base not in (base / m["run"].get("cwd", ".")).resolve().parents and \
            (base / m["run"].get("cwd", ".")).resolve() != base:
        raise HTTPException(400, "run.cwd escapes the module folder")
    if not _job_status(m)["runnable"]:
        raise HTTPException(409, "module has missing dependencies — see its card")
    with _runs_lock:
        if _runs.get(module_id, {}).get("running"):
            raise HTTPException(409, "already running")
        _runs[module_id] = {"running": True, "exit": None, "tail": "", "finished": None}
    threading.Thread(target=_run_job, args=(m,), daemon=True).start()
    return {"started": True}
