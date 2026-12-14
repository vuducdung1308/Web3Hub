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
_follow: Optional[Dict[str, Any]] = None   # the follow run (separate from the scan job)

# Follow rule: SMFs whose followers/following is below `max_ratio` are likely to follow back.
# Both numbers are user settings (web panel or /follow <count> <ratio>), saved in follow_settings.json;
# these are only the defaults and the allowed ranges.
FOLLOW_MAX_RATIO = 2.0
FOLLOW_BATCH = 15
BATCH_RANGE = (1, 100)        # follows per run — X is quick to flag accounts that follow in bulk, keep it modest
RATIO_RANGE = (0.1, 100.0)
FOLLOW_MODES = ("ratio", "all", "following")  # ratio: SMFs with a known ratio below max_ratio; all: every SMF in the
                                              # master Excel; following: the Following list of one X handle (`source`)
NO_RATIO_CHECK = 1e9              # max_ratio sent to the extension in "all" mode (it then skips its own ratio check)
FOLLOW_SPARE = 10     # extra candidates queued so skips (already followed, ratio changed...) don't shorten the run
ACTED = {"followed", "requested", "unconfirmed"}                            # outcomes that count toward the batch
SETTLED = {"followed", "requested", "unconfirmed", "already", "skipped", "gone"}  # never visited again
OUTCOMES = SETTLED | {"error", "blocked"}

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


def _all_jobs() -> List[Dict[str, Any]]:
    jobs: List[Dict[str, Any]] = []
    if DATA_DIR is not None and DATA_DIR.is_dir():
        for f in DATA_DIR.glob("job_*.json"):
            try:
                j = json.loads(f.read_text(encoding="utf-8"))
                if j.get("profiles"):
                    jobs.append(j)
            except (OSError, ValueError):
                continue
    return jobs


def _view(job: Dict[str, Any]) -> Dict[str, Any]:
    ranking: List[Dict[str, Any]] = []
    if job["profiles"]:
        ranking = _xlsx_module().ranking(job["profiles"], job.get("counts"))
    return {**{k: v for k, v in job.items() if k != "started_file"}, "ranking": ranking}


class JobIn(BaseModel):
    root: str
    depth: int = Field(default=1, ge=1, le=3)
    max_profiles: int = Field(default=30, ge=1, le=200)
    pace: str = Field(default="slow", pattern="^(normal|slow|very_slow)$")
    ratio_top: int = Field(default=40, ge=0, le=1000)  # depth>=2: fetch follower/following of the top-N unscanned SMFs afterwards (0 = off)


def parse_handle(raw: str) -> str:
    """'@name', 'name' or an x.com / twitter.com URL -> the bare handle; raises HTTPException(400)."""
    root = raw.strip().lstrip("@")
    if "x.com/" in root or "twitter.com/" in root:
        root = root.rstrip("/").split("/")[-1].split("?")[0]
    if not HANDLE_RE.match(root):
        raise HTTPException(400, "invalid X handle")
    return root


def start_scan_run(root: str, depth: int = 1, max_profiles: int = 30, pace: str = "slow", ratio_top: int = 40,
                   pending_start: bool = False) -> Dict[str, Any]:
    """Create a scan job. `pending_start` marks one that nobody clicked 'Scan' for on the SMF page
    (e.g. started from Telegram): the Chrome extension notices it on its 30 s alarm and starts it."""
    root = parse_handle(root)
    global _job
    with _lock:
        if _job and _job["status"] in ("running", "stopping") and time.time() - _job["updated"] < 180:
            raise HTTPException(409, "a scan is already running")
        if _follow_active():
            raise HTTPException(409, "a follow run is in progress")
        _job = {"id": uuid.uuid4().hex[:12], "root": root, "depth": depth, "max_profiles": max_profiles, "pace": pace, "ratio_top": ratio_top, "note": "",
                "status": "running", "started": time.strftime("%Y-%m-%d %H:%M:%S"),
                "started_file": time.strftime("%Y%m%d_%H%M%S"), "updated": time.time(),
                "current": None, "profiles": [], "failed": [], "extension_seen": False, "pending_start": pending_start,
                "counts": {}, "phase": "scan", "enrich_queue": [], "enrich_done": 0}
        _save(_job)
        return {"id": _job["id"]}


def stop_scan_run() -> Optional[str]:
    """Ask the running scan to stop; returns its status (None when there is no scan)."""
    with _lock:
        if not _job:
            return None
        if _job["status"] == "running":
            _job["status"] = "stopping"
        return _job["status"]


def scan_snapshot() -> Optional[Dict[str, Any]]:
    """The current scan (live view, 'stalled' when the extension went quiet), without the ranking."""
    with _lock:
        if _job is None:
            return None
        if _job["status"] in ("running", "stopping") and time.time() - _job["updated"] > 180:
            _job["status"] = "stalled"
        return {k: v for k, v in _job.items() if k not in ("started_file",)}


def scan_workbook(job_id: str) -> Optional[Path]:
    """Build the Excel file of one scan (None if it has no profiles)."""
    with _lock:
        job = _job if (_job and _job["id"] == job_id) else _latest_from_disk()
        if not job or job["id"] != job_id or not job["profiles"] or DATA_DIR is None:
            return None
        profiles, counts = list(job["profiles"]), dict(job.get("counts") or {})
        name = f"SMF_{job['root']}_{job['started_file']}.xlsx"
    return _xlsx_module().build_workbook(profiles, DATA_DIR / name, counts)


def master_workbook() -> Optional[Path]:
    jobs = _all_jobs()
    if not jobs or DATA_DIR is None:
        return None
    return _xlsx_module().build_master_workbook(jobs, DATA_DIR / f"SMF_ALL_{time.strftime('%Y%m%d_%H%M%S')}.xlsx", _ledger())


@router.post("/jobs")
def start_job(body: JobIn, request: Request, x_hub_action: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    _guard(request, x_hub_action, "smf-start")
    return start_scan_run(body.root, body.depth, body.max_profiles, body.pace, body.ratio_top)


@router.get("/jobs/current")
def current_job() -> Dict[str, Any]:
    global _job
    with _lock:
        if _job is None:
            _job = _latest_from_disk()  # adopt the last saved scan so it can be enriched / exported
        job = _job
        if job is None:
            return {"job": None}
        for k, v in (("counts", {}), ("phase", "scan"), ("enrich_queue", []), ("enrich_done", 0), ("pace", "slow"), ("note", ""), ("ratio_top", 0)):
            job.setdefault(k, v)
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
    message: str = ""
    followers: Optional[int] = Field(default=None, ge=0, le=10**10)
    following: Optional[int] = Field(default=None, ge=0, le=10**10)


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
        job["pending_start"] = False      # the extension has taken it
        stop = job["status"] == "stopping"
        if ev.type == "current" and HANDLE_RE.match(ev.handle):
            job["current"] = ev.handle
        elif ev.type == "note":
            job["note"] = ev.message[:200]
        elif ev.type == "counts" and HANDLE_RE.match(ev.handle):
            job["enrich_done"] = job.get("enrich_done", 0) + 1
            if ev.ok and ev.followers is not None and ev.following is not None:
                job.setdefault("counts", {})[ev.handle.lower()] = {"followers": ev.followers, "following": ev.following}
            _save(job)
        elif ev.type == "profile" and HANDLE_RE.match(ev.handle):
            if ev.ok and ev.followers is not None and ev.following is not None:
                job.setdefault("counts", {})[ev.handle.lower()] = {"followers": ev.followers, "following": ev.following}
            if ev.ok:
                clean = [{"handle": x.get("handle", ""), "name": (x.get("name", "") or "")[:80]}
                         for x in ev.list[:MAX_LIST] if HANDLE_RE.match(x.get("handle", ""))]
                job["profiles"].append({"handle": ev.handle, "depth": max(0, min(ev.depth, 5)),
                                        "stats": [s[:80] for s in ev.stats[:12]], "list": clean})
            else:
                job["failed"].append(ev.handle)
            _save(job)
        elif ev.type == "done" and not stop and job["phase"] == "scan" and job["depth"] >= 2 and job.get("ratio_top", 0) > 0:
            # Scan finished: now read follower/following of the SMFs we only know from lists (never scanned, so no extra tier).
            queue = _enrich_queue(job, job["ratio_top"])
            if queue:
                job.update(note="", phase="enrich", enrich_queue=queue, enrich_done=0, current=None)
                _save(job)
                return {"stop": False, "next": "enrich"}
            job["status"], job["current"] = "done", None
            _save(job)
        elif ev.type in ("done", "stopped"):
            job["status"] = "done" if (ev.type == "done" and not stop) else "stopped"
            job["current"] = None
            job["phase"] = "scan"
            _save(job)
        return {"stop": stop or job["status"] != "running"}


def _enrich_queue(job: Dict[str, Any], top: int) -> List[str]:
    ranked = _xlsx_module().ranking(job["profiles"], job.get("counts"))
    return [r["handle"] for r in ranked if r["followers"] is None][:top]


class EnrichIn(BaseModel):
    top: int = Field(default=40, ge=1, le=1000)
    pace: str = Field(default="slow", pattern="^(normal|slow|very_slow)$")


@router.post("/jobs/{job_id}/enrich")
def enrich_job(job_id: str, body: EnrichIn, request: Request,
               x_hub_action: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    """Queue the top-N ranked SMFs that have no follower/following counts yet."""
    _guard(request, x_hub_action, "smf-start")
    with _lock:
        if not _job or _job["id"] != job_id:
            raise HTTPException(404, "unknown job")
        if _job["status"] in ("running", "stopping"):
            raise HTTPException(409, "scan still running")
        ranked = _xlsx_module().ranking(_job["profiles"], _job.get("counts"))
        queue = [r["handle"] for r in ranked[: body.top] if r["followers"] is None]  # manual: top-N of the whole ranking
        if not queue:
            raise HTTPException(409, "the top entries already have counts")
        _job.update(note="", pace=body.pace, status="running", phase="enrich", enrich_queue=queue, enrich_done=0, updated=time.time(), current=None)
        return {"queued": len(queue)}


@router.post("/jobs/{job_id}/stop")
def stop_job(job_id: str, request: Request, x_hub_action: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    _guard(request, x_hub_action, "smf-start")
    with _lock:
        if not _job or _job["id"] != job_id:
            raise HTTPException(404, "unknown job")
        if _job["status"] == "running":
            _job["status"] = "stopping"
        return {"status": _job["status"]}


# ---------------------------------------------------------------- follow SMFs with a low ratio
# Ledger of every handle the follower has touched, so nobody is followed (or visited) twice.

def _ledger() -> Dict[str, Dict[str, Any]]:
    if DATA_DIR is None:
        return {}
    try:
        raw = json.loads((DATA_DIR / "follow_log.json").read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _ledger_save(log: Dict[str, Dict[str, Any]]) -> None:
    if DATA_DIR is None:
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = DATA_DIR / "follow_log.tmp"
    tmp.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(DATA_DIR / "follow_log.json")


def follow_settings() -> Dict[str, Any]:
    """The saved follow settings ({"batch", "max_ratio", "mode", "source"}), falling back to the defaults."""
    out = {"batch": FOLLOW_BATCH, "max_ratio": FOLLOW_MAX_RATIO, "mode": "ratio", "source": ""}
    if DATA_DIR is not None:
        try:
            raw = json.loads((DATA_DIR / "follow_settings.json").read_text(encoding="utf-8"))
            out = validate_follow_settings(raw.get("batch", out["batch"]), raw.get("max_ratio", out["max_ratio"]),
                                           raw.get("mode", out["mode"]), raw.get("source", ""), need_source=False)
        except (OSError, ValueError, AttributeError, HTTPException):
            pass
    return out


def validate_follow_settings(batch: Any, max_ratio: Any, mode: Any = "ratio", source: Any = "",
                             need_source: bool = True) -> Dict[str, Any]:
    try:
        b, r = int(batch), float(max_ratio)
    except (TypeError, ValueError):
        raise HTTPException(422, "count must be a whole number and ratio a number")
    if b != float(batch) or not BATCH_RANGE[0] <= b <= BATCH_RANGE[1]:
        raise HTTPException(422, f"count must be a whole number from {BATCH_RANGE[0]} to {BATCH_RANGE[1]}")
    if not RATIO_RANGE[0] <= r <= RATIO_RANGE[1]:
        raise HTTPException(422, f"ratio must be from {RATIO_RANGE[0]:g} to {RATIO_RANGE[1]:g}")
    if mode not in FOLLOW_MODES:
        raise HTTPException(422, "mode must be 'ratio', 'all' or 'following'")
    src = ""
    if source:
        try:
            src = parse_handle(str(source))
        except HTTPException:
            raise HTTPException(422, "source must be a valid X handle, e.g. @nbaluong4101992")
    if mode == "following" and not src and need_source:
        raise HTTPException(422, "enter the X handle whose following list to follow")
    return {"batch": b, "max_ratio": round(r, 2), "mode": mode, "source": src}


def _resolve(batch: Any, max_ratio: Any, mode: Any, source: Any = None, need_source: bool = True) -> Dict[str, Any]:
    """Saved settings with any given value overriding them (validated)."""
    saved = follow_settings()
    return validate_follow_settings(saved["batch"] if batch is None else batch,
                                    saved["max_ratio"] if max_ratio is None else max_ratio,
                                    saved["mode"] if mode is None else mode,
                                    saved["source"] if source is None else source, need_source=need_source)


def save_follow_settings(batch: Any, max_ratio: Any, mode: Any = "ratio", source: Any = "") -> Dict[str, Any]:
    cfg = validate_follow_settings(batch, max_ratio, mode, source, need_source=False)
    if DATA_DIR is not None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = DATA_DIR / "follow_settings.tmp"
        tmp.write_text(json.dumps(cfg), encoding="utf-8")
        tmp.replace(DATA_DIR / "follow_settings.json")
    return cfg


def _follow_active() -> bool:
    return bool(_follow and _follow["status"] in ("running", "stopping") and time.time() - _follow["updated"] < 180)


def _settled(log: Dict[str, Dict[str, Any]]) -> set:
    """Handles (lowercase) never to visit again: followed/visited, or failed twice."""
    return {k for k, e in log.items()
            if e.get("status") in SETTLED or (e.get("status") == "failed" and e.get("fails", 0) >= 2)}


def _follow_candidates(max_ratio: Optional[float] = None, mode: Optional[str] = None) -> List[Dict[str, Any]]:
    """SMFs not followed/visited yet: with a known ratio below `max_ratio` ("ratio" mode), or every SMF in the
    master Excel, counts known or not ("all" mode). "following" mode has no list up front (the extension reads
    it from X when the run starts), so it returns []. Defaults come from the saved settings.
    Most-listed first (the SMFs many accounts share are the most relevant), then lowest ratio."""
    saved = follow_settings()
    max_ratio = saved["max_ratio"] if max_ratio is None else max_ratio
    mode = saved["mode"] if mode is None else mode
    if mode == "following":
        return []
    jobs = _all_jobs()
    if not jobs:
        return []
    done = _settled(_ledger())
    out = []
    for r in _xlsx_module().master_rows(jobs):
        fl, fg = r["followers"], r["following"]
        known = fl is not None and bool(fg)
        if mode != "all" and (not known or fl / fg >= max_ratio):
            continue
        if r["handle"].lower() in done:
            continue
        out.append({"handle": r["handle"], "name": r["name"], "followers": fl, "following": fg,
                    "ratio": round(fl / fg, 2) if known else None, "sources": len(r["sources"])})
    # most-listed first, then lowest known ratio; unknown ratios after known ones
    out.sort(key=lambda r: (-r["sources"], r["ratio"] is None, r["ratio"] or 0, r["handle"].lower()))
    return out


def _follow_view(job: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if job is None:
        return None
    if job["status"] in ("running", "stopping") and time.time() - job["updated"] > 180:
        job["status"] = "stalled"
    return {k: v for k, v in job.items() if k != "queue_full"}


@router.get("/follow")
def follow_overview(batch: Optional[int] = None, max_ratio: Optional[float] = None,
                    mode: Optional[str] = None, source: Optional[str] = None) -> Dict[str, Any]:
    """Everything the follow panel needs: rule, candidates, totals, recent actions, the current run.
    `batch` / `max_ratio` / `mode` / `source` preview other values without saving them (the panel's inputs)."""
    saved = follow_settings()
    cfg = _resolve(batch, max_ratio, mode, source, need_source=False)
    cands = _follow_candidates(cfg["max_ratio"], cfg["mode"])
    log = _ledger()
    stats: Dict[str, int] = {}
    for e in log.values():
        stats[e.get("status", "?")] = stats.get(e.get("status", "?"), 0) + 1
    recent = sorted(log.values(), key=lambda e: e.get("at", ""), reverse=True)[:40]
    with _lock:
        job = _follow_view(_follow)
    return {"rule": _rule(cfg), "batch": cfg["batch"], "max_ratio": cfg["max_ratio"], "mode": cfg["mode"],
            "source": cfg["source"], "saved": saved, "limits": {"batch": list(BATCH_RANGE), "max_ratio": list(RATIO_RANGE)},
            "eligible": None if cfg["mode"] == "following" else len(cands), "next": cands[:cfg["batch"]],
            "stats": stats, "recent": recent, "job": job}


def _rule(cfg: Dict[str, Any]) -> str:
    if cfg["mode"] == "following":
        return (f"accounts in @{cfg['source']}'s Following list" if cfg["source"] else "accounts in an X user's Following list") \
            + " that you don't follow yet (ratio ignored)"
    return ("every SMF in the master Excel (ratio ignored)" if cfg["mode"] == "all"
            else f"followers / following < {cfg['max_ratio']:g}")


def start_follow_run(batch: Optional[int] = None, max_ratio: Optional[float] = None,
                     mode: Optional[str] = None, source: Optional[str] = None) -> Dict[str, Any]:
    """Queue one follow run (<= `batch` follows). Values given here become the new saved settings; omitted ones
    come from the saved settings. In "following" mode the queue starts empty: the extension first reads
    x.com/<source>/following and posts the handles back (event "queue"). Shared by the web UI and the Telegram
    bot; raises HTTPException(409/422) when it cannot start. The Chrome extension picks the run up."""
    global _follow
    saved = follow_settings()
    cfg = _resolve(batch, max_ratio, mode, source)
    with _lock:
        if _job and _job["status"] in ("running", "stopping") and time.time() - _job["updated"] < 180:
            raise HTTPException(409, "a scan is running — wait for it to finish")
        if _follow_active():
            raise HTTPException(409, "a follow run is already in progress")
        want = cfg["batch"] + max(FOLLOW_SPARE, cfg["batch"] // 2)
        collect = None
        if cfg["mode"] == "following":
            queue: List[Dict[str, Any]] = []
            collect = {"handle": cfg["source"], "want": want, "skip": sorted(_settled(_ledger()))[:5000]}
        else:
            cands = _follow_candidates(cfg["max_ratio"], cfg["mode"])
            if not cands:
                raise HTTPException(409, "every SMF in the master Excel was already followed or visited — scan more" if cfg["mode"] == "all"
                                    else f"no SMF left with ratio < {cfg['max_ratio']:g} (scan more, raise the ratio, or fetch missing counts)")
            queue = cands[:want]
        if cfg != saved:
            save_follow_settings(cfg["batch"], cfg["max_ratio"], cfg["mode"], cfg["source"])
        _follow = {"id": uuid.uuid4().hex[:12], "status": "running", "started": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "updated": time.time(), "batch": cfg["batch"], "mode": cfg["mode"], "source": cfg["source"],
                   "max_ratio": cfg["max_ratio"] if cfg["mode"] == "ratio" else NO_RATIO_CHECK,
                   "collect": collect, "queue": queue, "results": [], "acted": 0, "current": None, "note": "", "seen": False}
        return {"id": _follow["id"], "queued": len(queue), "collect": bool(collect)}


def stop_follow_run() -> Optional[str]:
    """Ask the running follow run to stop; returns its status (None when there is no run)."""
    with _lock:
        if not _follow:
            return None
        if _follow["status"] == "running":
            _follow["status"] = "stopping"
        return _follow["status"]


def follow_snapshot() -> Optional[Dict[str, Any]]:
    with _lock:
        return _follow_view(_follow)


class FollowStartIn(BaseModel):
    batch: Optional[int] = None
    max_ratio: Optional[float] = None
    mode: Optional[str] = None
    source: Optional[str] = Field(default=None, max_length=200)


@router.post("/follow/jobs")
def start_follow(request: Request, body: Optional[FollowStartIn] = None,
                 x_hub_action: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    _guard(request, x_hub_action, "smf-follow")
    b = body or FollowStartIn()
    return start_follow_run(b.batch, b.max_ratio, b.mode, b.source)


@router.get("/follow/current")
def follow_current() -> Dict[str, Any]:
    with _lock:
        return {"job": _follow_view(_follow)}


class FollowEventIn(BaseModel):
    type: str
    handle: str = ""
    outcome: str = ""
    note: str = ""
    followers: Optional[int] = Field(default=None, ge=0, le=10**10)
    following: Optional[int] = Field(default=None, ge=0, le=10**10)
    handles: List[Dict[str, str]] = Field(default_factory=list, max_length=1000)   # "queue": [{handle, name}]
    seen: int = Field(default=0, ge=0, le=100000)                                 # "queue": cells looked at


@router.post("/follow/jobs/{job_id}/events")
def follow_event(job_id: str, ev: FollowEventIn, request: Request,
                 x_hub_action: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    _guard(request, x_hub_action, "smf-event")
    with _lock:
        job = _follow
        if not job or job["id"] != job_id:
            raise HTTPException(404, "unknown follow run")
        job["updated"] = time.time()
        job["seen"] = True      # the extension is alive and working on it
        queued = {q["handle"].lower() for q in job["queue"]}
        if ev.type == "queue" and job.get("collect") and job["status"] == "running" and not job["queue"]:
            # the extension read x.com/<source>/following: keep valid, new, not-yet-followed handles
            col = job["collect"]
            skip, seen_h, queue = set(col["skip"]) | {col["handle"].lower()}, set(), []
            for x in ev.handles:
                h = str(x.get("handle", "")).lstrip("@")
                if not HANDLE_RE.match(h) or h.lower() in skip or h.lower() in seen_h:
                    continue
                seen_h.add(h.lower())
                queue.append({"handle": h, "name": str(x.get("name", ""))[:80], "followers": None, "following": None,
                              "ratio": None, "sources": 0})
                if len(queue) >= col["want"]:
                    break
            job["queue"] = queue
            job["note"] = f"Read {ev.seen} accounts from @{col['handle']}'s Following list · {len(queue)} new to follow"
            if not queue:
                job["status"], job["current"] = "done", None
                job["note"] = (ev.note[:200] if ev.note else
                               f"No one new to follow in @{col['handle']}'s Following list ({ev.seen} accounts read).")
            return {"stop": job["status"] != "running", "queue": queue}
        if ev.type == "current" and ev.handle.lower() in queued:
            job["current"] = ev.handle
        elif ev.type == "note":
            job["note"] = ev.note[:200]
        elif ev.type == "result" and ev.handle.lower() in queued and ev.outcome in OUTCOMES \
                and job["status"] in ("running", "stopping") and not any(r["handle"].lower() == ev.handle.lower() for r in job["results"]):
            job["results"].append({"handle": ev.handle, "outcome": ev.outcome, "note": ev.note[:200],
                                   "at": time.strftime("%H:%M:%S")})
            if ev.outcome == "blocked":
                job["note"] = ("X refused the follow (limit or rate limit?): " + ev.note)[:200]
            else:                                       # "blocked" leaves the handle untouched so it can be retried later
                log = _ledger()
                key = ev.handle.lower()
                e = log.get(key, {})
                fails = e.get("fails", 0) + (1 if ev.outcome == "error" else 0)
                e.update(handle=ev.handle, status="failed" if ev.outcome == "error" else ev.outcome, fails=fails,
                         at=time.strftime("%Y-%m-%d %H:%M:%S"), note=ev.note[:200],
                         followers=ev.followers, following=ev.following)
                log[key] = e
                _ledger_save(log)
            if ev.outcome in ACTED:
                job["acted"] += 1
                if job["acted"] >= job["batch"] and job["status"] == "running":
                    job["status"], job["current"] = "done", None
        elif ev.type in ("done", "stopped") and job["status"] in ("running", "stopping"):
            job["status"] = "done" if (ev.type == "done" and job["status"] == "running") else "stopped"
            job["current"] = None
        return {"stop": job["status"] != "running"}


@router.post("/follow/jobs/{job_id}/stop")
def stop_follow(job_id: str, request: Request, x_hub_action: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    _guard(request, x_hub_action, "smf-follow")
    with _lock:
        if not _follow or _follow["id"] != job_id:
            raise HTTPException(404, "unknown follow run")
    return {"status": stop_follow_run()}


@router.get("/all")
def all_scans() -> Dict[str, Any]:
    """Every SMF from every saved scan, merged (one row per handle)."""
    jobs = _all_jobs()
    rows = _xlsx_module().master_rows(jobs) if jobs else []
    log = _ledger()
    return {"scans": len(jobs), "total": len(rows), "with_counts": sum(1 for r in rows if r["followers"] is not None),
            "rows": [{**r, "follow": (log.get(r["handle"].lower()) or {}).get("status")} for r in rows]}


@router.get("/all.xlsx")
def all_scans_xlsx() -> FileResponse:
    jobs = _all_jobs()
    if not jobs:
        raise HTTPException(404, "nothing to export")
    assert DATA_DIR is not None
    name = f"SMF_ALL_{time.strftime('%Y%m%d_%H%M%S')}.xlsx"
    path = _xlsx_module().build_master_workbook(jobs, DATA_DIR / name, _ledger())
    return FileResponse(str(path), filename=name,
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.get("/jobs/{job_id}/download.xlsx")
def download(job_id: str) -> FileResponse:
    with _lock:
        job = _job if (_job and _job["id"] == job_id) else _latest_from_disk()
        if not job or job["id"] != job_id or not job["profiles"]:
            raise HTTPException(404, "nothing to export")
        profiles = list(job["profiles"])
        counts = dict(job.get("counts") or {})
        name = f"SMF_{job['root']}_{job['started_file']}.xlsx"
    assert DATA_DIR is not None
    path = _xlsx_module().build_workbook(profiles, DATA_DIR / name, counts)
    return FileResponse(str(path), filename=name,
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
