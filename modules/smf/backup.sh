#!/bin/bash
# Snapshot the SMF scan data (job_*.json) and the follow ledger (follow_log.json) to a folder outside the repo.
# Usage: backup.sh [destination]   (default: ~/Documents/Web3Hub-backups/smf)
# Keeps the 30 newest snapshots. Excel files are not copied: they can be rebuilt from the JSON.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)/data"
DEST="${1:-$HOME/Documents/Web3Hub-backups/smf}"
[ -d "$SRC" ] || { echo "no data directory at $SRC"; exit 1; }
SNAP="$DEST/$(date +%Y%m%d_%H%M%S)"
mkdir -p "$SNAP"
cp -p "$SRC"/follow_log.json "$SNAP"/ 2>/dev/null || true   # follow ledger (absent until the first follow run)
cp -p "$SRC"/job_*.json "$SNAP"/ 2>/dev/null || { echo "no scan files to back up"; rmdir "$SNAP"; exit 0; }
ls -1d "$DEST"/*/ | sort -r | tail -n +31 | while read -r old; do rm -rf "$old"; done
echo "Backed up $(ls "$SNAP" | wc -l | tr -d ' ') scan files to $SNAP"
