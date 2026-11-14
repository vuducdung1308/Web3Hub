"""SMF scanner: pick a source X handle in the hub, a Chrome extension (which has the
user's X login and the Kaito widget) scans it, results land here.

Flow: UI POST /jobs -> UI nudges the extension -> extension GET /jobs/current for the
parameters, scans profile by profile and POSTs each result to /jobs/{id}/events.
Nothing from the page or the extension is trusted beyond strict validation: handles
must match X's handle format, list sizes and string lengths are capped.
"""

from __future__ import annotations

import importlib.util
import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .hub import MODULES_DIR

router = APIRouter(prefix="/api/hub/smf")

HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
MAX_LIST = 60
_lock = threading.Lock()
_job: Optional[Dict[str, Any]] = None

SMF_DIR: Optional[Path] = (MODULES_DIR / "smf") if MODULES_DIR else None
DATA_DIR: Optional[Path] = (SMF_DIR / "data") if SMF_DIR else None


def _guard(request: Request, header: Optional[str], expected: str) -> None:
    host = (request.headers.get("host") or "").split(":")[0]
    if host not in ("127.0.0.1", "localhost", "[::1]") or header != expected:
        raise HTTPException(403, "forbidden")


def _xlsx_module():
    if SMF_DIR is None or not (SMF_DIR / "smf_xlsx.py").exists():
        raise HTTPException(500, "smf module not found")
    spec = importlib.util.spec_from_file_location("smf_xlsx", SMF_DIR / "smf_xlsx.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def _save(job: Dict[str, Any]) -> None:
    if DATA_DIR is None:
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / f"job_{job['root']}_{job['started_file']}.json").write_text(
        json.dumps(job, ensure_ascii=False), encoding="utf-8")


def _latest_from_disk() -> Optional[Dict[str, Any]]:
    if DATA_DIR is None or not DATA_DIR.is_dir():
        return None
    files = sorted(DATA_DIR.glob("job_*.json"), key=lambda p: p.stat().st_mtime)
    if not files:
        return None
    try:
        return json.loads(files[-1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _view(job: Dict[str, Any]) -> Dict[str, Any]:
    ranking: List[Dict[str, Any]] = []
    if job["profiles"]:
        ranking = _xlsx_module().ranking(job["profiles"])
    return {**{k: v for k, v in job.items() if k != "started_file"}, "ranking": ranking}


class JobIn(BaseModel):
    root: str
    depth: int = Field(default=1, ge=1, le=3)
    max_profiles: int = Field(default=30, ge=1, le=200)


@router.post("/jobs")
def start_job(body: JobIn, request: Request, x_hub_action: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    _guard(request, x_hub_action, "smf-start")
    root = body.root.strip().lstrip("@")
    if "x.com/" in root or "twitter.com/" in root:
        root = root.rstrip("/").split("/")[-1].split("?")[0]
    if not HANDLE_RE.match(root):
        raise HTTPException(400, "invalid X handle")
    global _job
    with _lock:
        if _job and _job["status"] in ("running", "stopping") and time.time() - _job["updated"] < 180:
            raise HTTPException(409, "a scan is already running")
        _job = {"id": uuid.uuid4().hex[:12], "root": root, "depth": body.depth, "max_profiles": body.max_profiles,
                "status": "running", "started": time.strftime("%Y-%m-%d %H:%M:%S"),
                "started_file": time.strftime("%Y%m%d_%H%M%S"), "updated": time.time(),
                "current": None, "profiles": [], "failed": [], "extension_seen": False}
        _save(_job)
        return {"id": _job["id"]}


@router.get("/jobs/current")
def current_job() -> Dict[str, Any]:
    with _lock:
        job = _job or _latest_from_disk()
        if job is None:
            return {"job": None}
        if job["status"] in ("running", "stopping") and time.time() - job["updated"] > 180:
            job["status"] = "stalled"
        return {"job": _view(job)}


class EventIn(BaseModel):
    type: str
    handle: str = ""
    depth: int = 0
    ok: bool = True
    stats: List[str] = []
    list: List[Dict[str, str]] = []


@router.post("/jobs/{job_id}/events")
def job_event(job_id: str, ev: EventIn, request: Request,
              x_hub_action: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    _guard(request, x_hub_action, "smf-event")
    with _lock:
        if not _job or _job["id"] != job_id:
            raise HTTPException(404, "unknown job")
        job = _job
        job["updated"] = time.time()
        job["extension_seen"] = True
        stop = job["status"] == "stopping"
        if ev.type == "current" and HANDLE_RE.match(ev.handle):
            job["current"] = ev.handle
        elif ev.type == "profile" and HANDLE_RE.match(ev.handle):
            if ev.ok:
                clean = [{"handle": x.get("handle", ""), "name": (x.get("name", "") or "")[:80]}
                         for x in ev.list[:MAX_LIST] if HANDLE_RE.match(x.get("handle", ""))]
                job["profiles"].append({"handle": ev.handle, "depth": max(0, min(ev.depth, 5)),
                                        "stats": [s[:80] for s in ev.stats[:12]], "list": clean})
            else:
                job["failed"].append(ev.handle)
            _save(job)
        elif ev.type in ("done", "stopped"):
            job["status"] = "done" if (ev.type == "done" and not stop) else "stopped"
            job["current"] = None
            _save(job)
        return {"stop": stop or job["status"] != "running"}


@router.post("/jobs/{job_id}/stop")
def stop_job(job_id: str, request: Request, x_hub_action: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    _guard(request, x_hub_action, "smf-start")
    with _lock:
        if not _job or _job["id"] != job_id:
            raise HTTPException(404, "unknown job")
        if _job["status"] == "running":
            _job["status"] = "stopping"
        return {"status": _job["status"]}


@router.get("/jobs/{job_id}/download.xlsx")
def download(job_id: str) -> FileResponse:
    with _lock:
        job = _job if (_job and _job["id"] == job_id) else _latest_from_disk()
        if not job or job["id"] != job_id or not job["profiles"]:
            raise HTTPException(404, "nothing to export")
        profiles = list(job["profiles"])
        name = f"SMF_{job['root']}_{job['started_file']}.xlsx"
    assert DATA_DIR is not None
    path = _xlsx_module().build_workbook(profiles, DATA_DIR / name)
    return FileResponse(str(path), filename=name,
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
