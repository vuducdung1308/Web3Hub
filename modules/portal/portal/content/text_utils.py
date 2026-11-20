"""Strip markdown formatting AI models tend to add, since Binance Square posts
render as plain text — literal "**", "`", "# " etc. would show up as-is."""

from __future__ import annotations

import json
import re

_BOLD_DOUBLE_STAR = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_BOLD_DOUBLE_UNDERSCORE = re.compile(r"__(.+?)__", re.DOTALL)
_ITALIC_STAR = re.compile(r"(?<!\*)\*(?!\*)([^*\n]+?)\*(?!\*)")
_ITALIC_UNDERSCORE = re.compile(r"(?<!_)_(?!_)([^_\n]+?)_(?!_)")
_INLINE_CODE = re.compile(r"`([^`\n]+?)`")
# A markdown header needs a space after the #'s — a hashtag ("#BinanceP2PAnToan")
# never has one, so this won't touch real hashtags.
_HEADER = re.compile(r"^#{1,6}\s+", re.MULTILINE)


def strip_markdown(text: str) -> str:
    text = _BOLD_DOUBLE_STAR.sub(r"\1", text)
    text = _BOLD_DOUBLE_UNDERSCORE.sub(r"\1", text)
    text = _ITALIC_STAR.sub(r"\1", text)
    text = _ITALIC_UNDERSCORE.sub(r"\1", text)
    text = _INLINE_CODE.sub(r"\1", text)
    text = _HEADER.sub("", text)
    # Fallback for any unmatched/nested markers the regexes above missed.
    text = text.replace("**", "").replace("__", "").replace("`", "")
    return text


def ensure_tokens(body: str, tokens: list[str] | None) -> str:
    """Append any required tokens (hashtags, cashtags, mentions) missing from body.

    AI models don't reliably include every required token every time, so this is a
    deterministic safety net rather than relying solely on prompt instructions.
    """
    if not tokens:
        return body
    body_lower = body.lower()
    missing = [t for t in tokens if t.lower() not in body_lower]
    if not missing:
        return body
    lines = body.rstrip().split("\n")
    if _TAG_LINE.match(lines[-1].strip()):  # join an existing trailing tag line
        lines[-1] = lines[-1].rstrip() + " " + " ".join(missing)
        return "\n".join(lines)
    return body.rstrip() + "\n\n" + " ".join(missing)


_TAG_LINE = re.compile(r"^(?:[#$][^\s#$]+\s*)+$")


def append_before_tags(body: str, line: str) -> str:
    """Add `line` as its own paragraph at the end of `body`, but above a trailing line made
    only of #hashtags / $cashtags, so tags stay the very last thing in the post."""
    lines = body.rstrip().split("\n")
    if len(lines) > 1 and _TAG_LINE.match(lines[-1].strip()):
        head = "\n".join(lines[:-1]).rstrip()
        return f"{head}\n\n{line}\n\n{lines[-1].strip()}"
    return body.rstrip() + "\n\n" + line


# Deterministic disclaimer: the style guide tells the model NOT to write one (it tends to
# write long ones), so code adds one short line instead — unless the model wrote its own.
_DISCLAIMER_MARKERS = [
    "không phải lời khuyên đầu tư", "không phải là lời khuyên đầu tư", "miễn trừ trách nhiệm",
    "tự nghiên cứu", "dyor",
    "not financial advice", "not investment advice", "not a financial advice", "do your own research",
]
DISCLAIMER_LINE = {
    "vi": "Không phải lời khuyên đầu tư. DYOR.",
    "en": "Not financial advice. DYOR.",
}


def ensure_disclaimer(body: str, language: str) -> str:
    if any(marker in body.lower() for marker in _DISCLAIMER_MARKERS):
        return body
    return append_before_tags(body, DISCLAIMER_LINE.get(language, DISCLAIMER_LINE["en"]))


def parse_first_json_object(text: str) -> dict:
    """Gemini's response_mime_type="application/json" mode occasionally appends
    garbled/duplicated trailing text after a otherwise-valid JSON object, which breaks
    strict json.loads(). Parse just the first complete object and ignore anything after."""
    start = text.index("{")
    obj, _ = json.JSONDecoder().raw_decode(text, start)
    return obj
