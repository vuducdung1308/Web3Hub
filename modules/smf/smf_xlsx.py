"""Excel report for an SMF scan.

A scan is a list of profiles: {handle, depth, stats: ["Total Smart followers: 75", ...],
list: [{handle, name}, ...]} — profiles[0] is the source account.

CLI:  python3 smf_xlsx.py data/job_<handle>_<ts>.json [out.xlsx]
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

HEAD = Font(bold=True, color="FFFFFF")
FILL = PatternFill("solid", fgColor="1F4E78")


def stat(stats: List[str], key: str) -> str:
    for part in stats:
        k, _, v = part.partition(":")
        if k.strip().lower().startswith(key.lower()):
            return v.strip()
    return ""


def ratio(followers: Any, following: Any) -> Any:
    """followers / following, or None when either is unknown / following is 0."""
    if isinstance(followers, int) and isinstance(following, int) and following > 0:
        return round(followers / following, 1)
    return None


def ranking(profiles: List[Dict[str, Any]], counts: Dict[str, Dict[str, int]] | None = None) -> List[Dict[str, Any]]:
    """SMFs ordered by how many scanned profiles list them (then alphabetically).
    `counts` maps handle(lowercase) -> {followers, following}."""
    counts = counts or {}
    sources: Dict[str, List[str]] = defaultdict(list)
    names: Dict[str, str] = {}
    for p in profiles:
        for x in p["list"]:
            sources[x["handle"]].append(p["handle"])
            names[x["handle"]] = x.get("name", "")
    direct = {x["handle"] for x in profiles[0]["list"]} if profiles else set()
    rows = []
    for h, s in sources.items():
        c = counts.get(h.lower(), {})
        rows.append({"handle": h, "name": names[h], "count": len(s), "direct": h in direct, "sources": s,
                     "followers": c.get("followers"), "following": c.get("following"),
                     "ratio": ratio(c.get("followers"), c.get("following"))})
    rows.sort(key=lambda r: (-r["count"], r["handle"].lower()))
    return rows


def _header(ws, cols) -> None:
    ws.append(cols)
    for c in ws[1]:
        c.font, c.fill = HEAD, FILL
        c.alignment = Alignment(vertical="center")
    ws.freeze_panes = "A2"


def _autosize(ws, maxw: int = 50) -> None:
    for col in ws.columns:
        w = max(len(str(c.value or "")) for c in col)
        ws.column_dimensions[get_column_letter(col[0].column)].width = min(max(10, w + 2), maxw)


def _link(ws, row: int, col: int, handle: str) -> None:
    c = ws.cell(row=row, column=col)
    c.hyperlink = f"https://x.com/{handle}"
    c.style = "Hyperlink"


def build_workbook(profiles: List[Dict[str, Any]], dst: Path, counts: Dict[str, Dict[str, int]] | None = None) -> Path:
    counts = counts or {}
    wb = Workbook()

    ws = wb.active
    ws.title = "Tổng quan"
    _header(ws, ["Tầng", "Handle", "Total Smart Followers", "Số SMF hiển thị", "Following", "Followers", "Ratio",
                 "Thống kê Kaito", "Link"])
    for p in profiles:
        total = stat(p["stats"], "Total Smart").replace(",", "")
        c = counts.get(p["handle"].lower(), {})
        ws.append([p["depth"], p["handle"], int(total) if total.isdigit() else total, len(p["list"]),
                   c.get("following"), c.get("followers"), ratio(c.get("followers"), c.get("following")),
                   " | ".join(p["stats"]), f"https://x.com/{p['handle']}"])
        _link(ws, ws.max_row, 9, p["handle"])
    _autosize(ws, 70)

    ws = wb.create_sheet("Chi tiết")
    _header(ws, ["Tầng nguồn", "Nguồn (profile)", "STT", "SMF handle", "SMF tên", "Tầng SMF", "Link SMF"])
    for p in profiles:
        for i, x in enumerate(p["list"], 1):
            ws.append([p["depth"], p["handle"], i, x["handle"], x.get("name", ""), p["depth"] + 1,
                       f"https://x.com/{x['handle']}"])
            _link(ws, ws.max_row, 7, x["handle"])
    ws.auto_filter.ref = ws.dimensions
    _autosize(ws)

    ws = wb.create_sheet("Xếp hạng")
    _header(ws, ["Hạng", "SMF handle", "SMF tên", "Following", "Followers", "Ratio", "Số lần xuất hiện",
                 "Là SMF trực tiếp của nguồn?", "Xuất hiện trong danh sách của", "Link"])
    for rank, r in enumerate(ranking(profiles, counts), 1):
        ws.append([rank, r["handle"], r["name"], r["following"], r["followers"], r["ratio"], r["count"],
                   "Có" if r["direct"] else "", ", ".join(r["sources"]), f"https://x.com/{r['handle']}"])
        _link(ws, ws.max_row, 10, r["handle"])
    ws.auto_filter.ref = ws.dimensions
    _autosize(ws, 80)

    dst.parent.mkdir(parents=True, exist_ok=True)
    wb.save(dst)
    return dst


def master_rows(jobs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Merge every saved scan into one list: one row per distinct SMF handle.
    Counts come from the most recent scan that has them."""
    jobs = sorted(jobs, key=lambda j: j.get("started_file", ""))
    rows: Dict[str, Dict[str, Any]] = {}
    for j in jobs:
        day = j.get("started", "")[:10]
        for p in j.get("profiles", []):
            for x in p["list"]:
                key = x["handle"].lower()
                r = rows.setdefault(key, {"handle": x["handle"], "name": "", "sources": set(), "roots": set(),
                                          "first_seen": day, "last_seen": day, "followers": None, "following": None})
                r["name"] = x.get("name") or r["name"]
                r["sources"].add(p["handle"].lower())
                r["roots"].add(j.get("root", ""))
                r["last_seen"] = day
        for h, c in (j.get("counts") or {}).items():
            if h in rows and c.get("followers") is not None:
                rows[h]["followers"], rows[h]["following"] = c["followers"], c["following"]
    out = []
    for r in rows.values():
        out.append({**r, "sources": sorted(r["sources"]), "roots": sorted(r["roots"]),
                    "ratio": ratio(r["followers"], r["following"])})
    out.sort(key=lambda r: (-len(r["sources"]), r["handle"].lower()))
    return out


FOLLOW_LABEL = {"followed": "Đã follow", "requested": "Đã gửi yêu cầu follow", "unconfirmed": "Đã bấm follow (chưa xác nhận)",
                "already": "Đã follow từ trước", "skipped": "Bỏ qua (ratio đã đổi)", "gone": "Không còn tài khoản",
                "failed": "Lỗi"}


def build_master_workbook(jobs: List[Dict[str, Any]], dst: Path, follow: Dict[str, Dict[str, Any]] | None = None) -> Path:
    follow = follow or {}
    wb = Workbook()
    ws = wb.active
    ws.title = "Tất cả SMF"
    _header(ws, ["Hạng", "SMF handle", "SMF tên", "Following", "Followers", "Ratio", "Số nguồn", "Số lần quét gốc",
                 "Quét từ (handle gốc)", "Thấy lần đầu", "Thấy lần cuối", "Xuất hiện trong danh sách của", "Link",
                 "Follow", "Follow lúc"])
    for rank, r in enumerate(master_rows(jobs), 1):
        f = follow.get(r["handle"].lower()) or {}
        ws.append([rank, r["handle"], r["name"], r["following"], r["followers"], r["ratio"], len(r["sources"]),
                   len(r["roots"]), ", ".join(r["roots"]), r["first_seen"], r["last_seen"], ", ".join(r["sources"]),
                   f"https://x.com/{r['handle']}", FOLLOW_LABEL.get(f.get("status"), ""), f.get("at", "")])
        _link(ws, ws.max_row, 13, r["handle"])
    ws.auto_filter.ref = ws.dimensions
    _autosize(ws, 60)

    ws = wb.create_sheet("Các lần quét")
    _header(ws, ["Handle gốc", "Bắt đầu", "Độ sâu", "Profile đã quét", "Profile lỗi", "SMF duy nhất", "Đã có Following/Followers"])
    for j in sorted(jobs, key=lambda j: j.get("started_file", "")):
        hs = {x["handle"].lower() for p in j.get("profiles", []) for x in p["list"]}
        ws.append([j.get("root"), j.get("started"), j.get("depth"), len(j.get("profiles", [])),
                   len(j.get("failed", [])), len(hs), len(j.get("counts") or {})])
    _autosize(ws)
    dst.parent.mkdir(parents=True, exist_ok=True)
    wb.save(dst)
    return dst


if __name__ == "__main__":
    src = Path(sys.argv[1])
    job = json.loads(src.read_text(encoding="utf-8"))
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else src.with_suffix(".xlsx")
    build_workbook(job["profiles"], out, job.get("counts"))
    print(f"Saved {out}: {len(job['profiles'])} profiles")
