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


def ranking(profiles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """SMFs ordered by how many scanned profiles list them (then alphabetically)."""
    sources: Dict[str, List[str]] = defaultdict(list)
    names: Dict[str, str] = {}
    for p in profiles:
        for x in p["list"]:
            sources[x["handle"]].append(p["handle"])
            names[x["handle"]] = x.get("name", "")
    direct = {x["handle"] for x in profiles[0]["list"]} if profiles else set()
    rows = [{"handle": h, "name": names[h], "count": len(s), "direct": h in direct, "sources": s}
            for h, s in sources.items()]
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


def build_workbook(profiles: List[Dict[str, Any]], dst: Path) -> Path:
    wb = Workbook()

    ws = wb.active
    ws.title = "Tổng quan"
    _header(ws, ["Tầng", "Handle", "Total Smart Followers", "Số SMF hiển thị", "Thống kê Kaito", "Link"])
    for p in profiles:
        total = stat(p["stats"], "Total Smart").replace(",", "")
        ws.append([p["depth"], p["handle"], int(total) if total.isdigit() else total, len(p["list"]),
                   " | ".join(p["stats"]), f"https://x.com/{p['handle']}"])
        _link(ws, ws.max_row, 6, p["handle"])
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
    _header(ws, ["Hạng", "SMF handle", "SMF tên", "Số lần xuất hiện", "Là SMF trực tiếp của nguồn?",
                 "Xuất hiện trong danh sách của", "Link"])
    for rank, r in enumerate(ranking(profiles), 1):
        ws.append([rank, r["handle"], r["name"], r["count"], "Có" if r["direct"] else "",
                   ", ".join(r["sources"]), f"https://x.com/{r['handle']}"])
        _link(ws, ws.max_row, 7, r["handle"])
    ws.auto_filter.ref = ws.dimensions
    _autosize(ws, 80)

    dst.parent.mkdir(parents=True, exist_ok=True)
    wb.save(dst)
    return dst


if __name__ == "__main__":
    src = Path(sys.argv[1])
    job = json.loads(src.read_text(encoding="utf-8"))
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else src.with_suffix(".xlsx")
    build_workbook(job["profiles"], out)
    print(f"Saved {out}: {len(job['profiles'])} profiles")
