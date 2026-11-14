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
import subprocess
import sys
import threading
import time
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
            info["details"].append(f"health {r.status_code}")
        except requests.RequestException:
            info["status"] = "down"
            info["details"].append("health check failed")
    label = (m.get("start") or {}).get("launchd")
    if label:
        info["details"].append(f"launchd: {_launchd_state(label)}")
    return info


def _job_status(m: Dict[str, Any]) -> Dict[str, Any]:
    info: Dict[str, Any] = {"status": "idle", "details": [], "runnable": True}
    base: Path = m["_dir"]
    for rel in m.get("outputs", []):
        p = base / rel
        info["details"].append(f"{rel}: {_fmt_ts(p.stat().st_mtime)} ({p.stat().st_size // 1024} KB)"
                               if p.exists() else f"{rel}: not built yet")
    missing = [r for r in m.get("requires", []) if importlib.util.find_spec(r) is None]
    if missing:
        info["status"] = "needs setup"
        info["details"].append("missing python packages: " + ", ".join(missing))
        info["runnable"] = False
    with _runs_lock:
        run = _runs.get(m["id"])
    if run:
        if run.get("running"):
            info["status"] = "running"
        else:
            info["details"].append(f"last run {run['finished']}: exit {run['exit']}")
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
            info["details"].append("version " + str(json.loads((base / vf).read_text())["version"]))
        except (OSError, ValueError, KeyError):
            pass
    path = (m.get("install") or {}).get("path")
    if path:
        info["details"].append(f"load unpacked: {base / path}")
    return info


def _describe(m: Dict[str, Any]) -> Dict[str, Any]:
    kind = m.get("kind")
    status = {"service": _service_status, "job": _job_status, "extension": _extension_status}.get(
        kind, lambda _m: {"status": "invalid", "details": []})(m)
    return {"id": m["id"], "name": m.get("name", m["id"]), "kind": kind,
            "description": m.get("description", ""), **status}


@router.get("/modules")
def list_modules() -> Dict[str, Any]:
    return {"modules_dir": str(MODULES_DIR) if MODULES_DIR else None,
            "modules": [_describe(m) for m in _read_manifests()]}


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
