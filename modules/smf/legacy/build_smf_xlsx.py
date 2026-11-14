"""Dựng file Excel từ smf_raw.txt (dữ liệu Top Smart Followers lấy từ widget Kaito trên X).

Cách dùng: python build_smf_xlsx.py [smf_raw.txt] [SMF_DungMagicSquare.xlsx]
"""
import sys
from collections import defaultdict
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

src = Path(sys.argv[1] if len(sys.argv) > 1 else "smf_raw.txt")
dst = Path(sys.argv[2] if len(sys.argv) > 2 else "SMF_DungMagicSquare.xlsx")

# --- Đọc dữ liệu ---
profiles = []  # [{handle, depth, stats, list:[(handle, name)]}]
for block in src.read_text(encoding="utf-8").strip().split("\n\n"):
    lines = block.strip().split("\n")
    handle, depth, stats = lines[0].split("|", 2)
    smf = [tuple(l.split("\t", 1)) for l in lines[1:] if l.strip()]
    profiles.append({"handle": handle, "depth": int(depth), "stats": stats, "list": smf})

root = profiles[0]["handle"]
crawled = {p["handle"].lower() for p in profiles}


def stat(stats: str, key: str) -> str:
    for part in stats.split(";"):
        k, _, v = part.partition(":")
        if k.strip().lower().startswith(key.lower()):
            return v.strip()
    return ""


HEAD = Font(bold=True, color="FFFFFF")
FILL = PatternFill("solid", fgColor="1F4E78")


def header(ws, cols):
    ws.append(cols)
    for c in ws[1]:
        c.font, c.fill = HEAD, FILL
        c.alignment = Alignment(vertical="center")
    ws.freeze_panes = "A2"


def autosize(ws, maxw=50):
    for col in ws.columns:
        w = max(len(str(c.value or "")) for c in col)
        ws.column_dimensions[get_column_letter(col[0].column)].width = min(max(10, w + 2), maxw)


def link(ws, row, col, handle):
    c = ws.cell(row=row, column=col)
    c.hyperlink = f"https://x.com/{handle}"
    c.style = "Hyperlink"


wb = Workbook()

# --- Sheet 1: Tổng quan từng profile đã quét ---
ws = wb.active
ws.title = "Tổng quan"
header(ws, ["Tầng", "Handle", "Total Smart Followers", "Số SMF hiển thị", "Thống kê Kaito", "Link"])
for p in profiles:
    total = stat(p["stats"], "Total Smart")
    ws.append([p["depth"], p["handle"], int(total.replace(",", "")) if total.replace(",", "").isdigit() else total,
               len(p["list"]), p["stats"].replace(";", " | "), f"https://x.com/{p['handle']}"])
    link(ws, ws.max_row, 6, p["handle"])
autosize(ws, 70)

# --- Sheet 2: Chi tiết quan hệ Nguồn -> SMF ---
ws = wb.create_sheet("Chi tiết")
header(ws, ["Tầng nguồn", "Nguồn (profile)", "STT", "SMF handle", "SMF tên", "Tầng SMF", "Link SMF"])
for p in profiles:
    for i, (h, name) in enumerate(p["list"], 1):
        ws.append([p["depth"], p["handle"], i, h, name, p["depth"] + 1, f"https://x.com/{h}"])
        link(ws, ws.max_row, 7, h)
ws.auto_filter.ref = ws.dimensions
autosize(ws)

# --- Sheet 3: Xếp hạng SMF xuất hiện nhiều nhất ---
count = defaultdict(list)
names = {}
for p in profiles:
    for h, name in p["list"]:
        count[h].append(p["handle"])
        names[h] = name
ranked = sorted(count.items(), key=lambda kv: (-len(kv[1]), kv[0].lower()))

ws = wb.create_sheet("Xếp hạng")
header(ws, ["Hạng", "SMF handle", "SMF tên", "Số lần xuất hiện", "Là SMF trực tiếp của bạn?",
            "Xuất hiện trong danh sách của", "Link"])
direct = {h for h, _ in profiles[0]["list"]}
for rank, (h, sources) in enumerate(ranked, 1):
    ws.append([rank, h, names[h], len(sources), "Có" if h in direct else "",
               ", ".join(sources), f"https://x.com/{h}"])
    link(ws, ws.max_row, 7, h)
ws.auto_filter.ref = ws.dimensions
autosize(ws, 80)

wb.save(dst)
uniq = len(count)
print(f"Đã lưu {dst}: {len(profiles)} profile, {sum(len(p['list']) for p in profiles)} dòng quan hệ, {uniq} SMF khác nhau")
print("Top 10:", [(h, len(s)) for h, s in ranked[:10]])
