"""Rough local cost estimate for image generation, based on published per-image
pricing. This is an ESTIMATE for quick reference only — the authoritative number is
always the provider's own billing dashboard:
  - OpenAI:  https://platform.openai.com/usage
  - Gemini:  https://aistudio.google.com/usage (or Google Cloud Console billing)

Vendored from /Users/aaa/Binansquare/src/cost_tracker.py — only COST_LOG_FILE changed.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

COST_LOG_FILE = Path(__file__).resolve().parent.parent.parent / "data" / "content" / "image_costs.json"

# USD per image, as published by each provider. Gemini 2.5 Flash Image is billed per
# output token (1290 tokens/image) which works out to a fixed ~$0.039 regardless of
# resolution. gpt-image-1's cost depends on the "quality" setting — we don't pin one,
# so OpenAI picks "auto"; $0.063 (medium) is used as a middle-of-the-road estimate.
KNOWN_COST_PER_IMAGE = {
    ("gemini", "gemini-2.5-flash-image"): 0.039,
    ("gemini", "gemini-3.1-flash-image"): 0.067,   # estimates for ~1K images
    ("gemini", "gemini-3-pro-image"): 0.134,
    ("openai", "gpt-image-1"): 0.063,
    ("pollinations", "pollinations"): 0.0,
}
DEFAULT_COST_ESTIMATE = 0.05  # fallback for an unlisted provider/model combo


def record_image_cost(provider: str, model: str) -> None:
    cost = KNOWN_COST_PER_IMAGE.get((provider, model), DEFAULT_COST_ESTIMATE)
    records = _load()
    records.append(
        {
            "at": datetime.now(timezone.utc).isoformat(),
            "provider": provider,
            "model": model,
            "estimated_cost_usd": cost,
        }
    )
    COST_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    COST_LOG_FILE.write_text(json.dumps(records, indent=2))


def _load() -> list[dict]:
    if not COST_LOG_FILE.exists():
        return []
    return json.loads(COST_LOG_FILE.read_text())


def summarize() -> dict:
    records = _load()
    by_provider: dict[str, dict] = {}
    for r in records:
        bucket = by_provider.setdefault(r["provider"], {"count": 0, "estimated_cost_usd": 0.0})
        bucket["count"] += 1
        bucket["estimated_cost_usd"] += r["estimated_cost_usd"]
    total = sum(r["estimated_cost_usd"] for r in records)
    return {"total_images": len(records), "total_estimated_cost_usd": round(total, 4), "by_provider": by_provider}
