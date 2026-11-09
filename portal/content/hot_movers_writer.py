"""Turn Binance 24hr ticker data (src/hot_movers.py) into a Binance Square post.

The gainer/loser list itself is built deterministically from real numbers; the AI
layer only writes a short narrative intro around it. Binance Square rejects posts
with too many $cashtags (confirmed by trial: 7 failed, 2 succeeded, exact limit
unconfirmed) — only the top 2 gainers get a $cashtag; everything else is named in
plain text to stay safely under that limit.
"""

from __future__ import annotations

from dataclasses import dataclass

from .ai_json import generate_json
from .hot_movers import Mover
from .text_utils import ensure_tokens, strip_markdown

MAX_CASHTAGS = 2

HOT_MOVERS_SYSTEM_PROMPT = """You are a crypto markets editor for Binance Square.
You receive a list of the biggest 24h movers on Binance (real, already-computed price
data) — not article news, live market data.
Task: write a short OPENING (2-4 sentences, ~40-60 words) that does two things per
Binance Square's own creator formula — "Call the move + Your take": (1) state what's
happening (which side is leading, how one-sided the move looks), then (2) a genuine
read on what that pattern suggests (e.g. broad strength vs. one name carrying the list,
gainers/losers roughly balanced = chop vs. lopsided = a clear risk mood). This "take" is
what earns a read past the first line — a bare mood label ("bullish today") without it
gets scrolled past.
Requirements:
- Use ONLY the data provided, never invent additional coins or numbers.
- Do NOT list individual coins in detail — that part is appended by the system right
  after, don't repeat it (you may still name the top mover once, to set up your take).
- Write the ENTIRE response (title, intro, everything) in the language specified in the
  user message below — do not default to any other language.
- NO markdown (no **, no *, no # headings, no backticks).
- Reply with ONLY a JSON object with 3 keys:
  "title" (short, mentions the top gainer's name),
  "intro" (the opening text described above),
  "image_prompt" (an ENGLISH description for a cover image — describe a SPECIFIC scene
  tied to the actual data you were given, not a generic "volatile market" mood shot.
  Reference the top mover's DIRECTION and the overall balance through shape/color/motif
  ONLY — e.g. a rocket or surging light trail for a lopsided gainer-led move, a
  cracking/falling motif for a lopsided loser-led move, a tug-of-war or split composition
  for a balanced mix — something that would look wrong if swapped onto a different day's
  data. Do NOT ask for the coin's name, ticker, or any word/letter to be written, labeled,
  or spelled out anywhere in the scene, even "conceptually" or on an object — image models
  render text as garbled, backwards nonsense, so any instruction that implies visible
  lettering (a sign, a label, a logo with a name) will produce a broken-looking image.
  Represent the coin only through color/shape motifs, never through its name. Digital
  art / editorial illustration style, NO text/numbers/letters/labels anywhere in the
  image, NO real logos or brands, NO real human faces)."""


@dataclass
class HotMoversPost:
    title: str
    body: str
    image_prompt: str = ""


def _format_pct(value: float) -> str:
    return f"{value:+.2f}%"


def _format_volume(usd: float) -> str:
    if usd >= 1_000_000_000:
        return f"${usd / 1_000_000_000:.2f}B"
    return f"${usd / 1_000_000:.1f}M"


def _format_mover_line(mover: Mover, rank: int, tag: bool, vol_label: str) -> str:
    label = f"${mover.base}" if tag else mover.base
    return f"{rank}. {label} {_format_pct(mover.price_change_percent)} ({vol_label} {_format_volume(mover.quote_volume_usd)})"


_LABELS = {
    "vi": {
        "gainers_header": "TOP TĂNG GIÁ 24H",
        "losers_header": "TOP GIẢM GIÁ 24H",
        "volume_label": "KL 24h",
        "top_gainers_prompt": "Top tăng giá 24h",
        "top_losers_prompt": "Top giảm giá 24h",
        "disclaimer": (
            "Dữ liệu lấy trực tiếp từ Binance, chỉ mang tính tham khảo biến động thị trường, "
            "không phải lời khuyên đầu tư. Luôn tự nghiên cứu (DYOR) trước khi giao dịch."
        ),
    },
    "en": {
        "gainers_header": "TOP 24H GAINERS",
        "losers_header": "TOP 24H LOSERS",
        "volume_label": "24h vol",
        "top_gainers_prompt": "Top 24h gainers",
        "top_losers_prompt": "Top 24h losers",
        "disclaimer": (
            "Data sourced directly from Binance, for market-movement reference only — "
            "not investment advice. Always DYOR before trading."
        ),
    },
}


def _labels(language: str) -> dict:
    return _LABELS.get(language, _LABELS["vi"])


def generate_hot_movers_post(
    movers: dict[str, list[Mover]],
    provider: str,
    api_key: str,
    model: str,
    language: str = "vi",
) -> HotMoversPost:
    L = _labels(language)
    lang_note = "Viết bằng tiếng Việt." if language == "vi" else "Write in English."
    gainers = movers["gainers"]
    losers = movers["losers"]

    gainer_lines = "\n".join(f"{m.base}: {_format_pct(m.price_change_percent)}" for m in gainers)
    loser_lines = "\n".join(f"{m.base}: {_format_pct(m.price_change_percent)}" for m in losers)
    user_prompt = (
        f"{lang_note}\n\n"
        f"{L['top_gainers_prompt']}:\n{gainer_lines}\n\n"
        f"{L['top_losers_prompt']}:\n{loser_lines}"
    )

    payload = generate_json(provider, HOT_MOVERS_SYSTEM_PROMPT, user_prompt, api_key, model)
    title = strip_markdown(payload["title"]).strip()
    intro = strip_markdown(payload["intro"]).strip()

    gainer_block = f"{L['gainers_header']}\n" + "\n".join(
        _format_mover_line(m, i + 1, tag=i < MAX_CASHTAGS, vol_label=L["volume_label"]) for i, m in enumerate(gainers)
    )
    loser_block = f"{L['losers_header']}\n" + "\n".join(
        _format_mover_line(m, i + 1, tag=False, vol_label=L["volume_label"]) for i, m in enumerate(losers)
    )

    body = f"{intro}\n\n{gainer_block}\n\n{loser_block}\n\n{L['disclaimer']}"

    required_tags = [f"${m.base}" for m in gainers[:MAX_CASHTAGS]]
    body = ensure_tokens(body, required_tags)

    image_prompt = strip_markdown(payload.get("image_prompt", "")).strip()
    return HotMoversPost(title=title, body=body, image_prompt=image_prompt)
