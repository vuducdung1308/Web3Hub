"""Cartoon-infographic look for the auto-posted cover images.

The text writers (trending topic, hot movers, news) each return an `image_prompt` that is a
creative BRIEF: a quoted headline, a cartoon scene acting out the event, and a few short
quoted labels. `compose_prompt` wraps that brief in one shared style guide so every post
looks like it belongs to the same channel.

Image models only draw legible lettering when the text is spelled out in quotes and kept
short, and only the newer ones (Gemini 3.x image, gpt-image-1) do it reliably. The free
Pollinations service garbles lettering, so for it the quoted text is dropped.
"""

from __future__ import annotations

import re

# Shared by every writer prompt: what the "image_prompt" JSON field must contain.
IMAGE_BRIEF_RULES = """\
  "image_prompt" (an ENGLISH creative brief for a hand-drawn CARTOON INFOGRAPHIC cover \
image — a witty editorial comic panel that explains this exact event at a glance. It must \
contain, in this order:
    1. HEADLINE: "<3-6 word punchy title, written in the post's language>" — shown in a big \
banner at the top of the image.
    2. SCENE: 2-3 expressive cartoon characters acting out THIS event as a visual metaphor \
(for example sharks for whales or institutions, a bull and a bear for the two sides of a \
move, a rocket for a surge, a cracking vault or broken lock for a hack, a scale tipping for \
a rate decision), plus the props that make it specific. It must look wrong if reused for a \
different day's story.
    3. LABELS: up to 3 very short callouts or one speech bubble, each in double quotes and \
at most 4 words (a ticker with a number is fine, but ONLY numbers that appear in the data \
you were given — never invent figures).
  No real people's faces, no real company logos or brand marks; coins may appear as plain \
round tokens carrying their ticker text.)"""

_STYLE = (
    "Wide {ratio} hand-drawn cartoon infographic illustration for a crypto social-media post, "
    "in the style of a witty editorial comic: thick clean outlines, bright saturated colours, "
    "expressive characters, light background with subtle doodle details that contain no writing. "
    "A big banner across the top carries the headline."
)
_RULES = (
    "TEXT RULES: the only words in the whole image are the banner headline, the callout labels "
    "and the tiny corner note given above. Spell each exactly as given, large and crisp, without "
    "quotation marks. Use each label once. Do NOT draw any empty speech bubbles, blank signs, "
    "blank screens or placeholder boxes — if there is nothing to write, draw no bubble or sign. "
    "No real people's faces, no real company logos."
)
_DISCLAIMER = {"vi": "Không phải lời khuyên đầu tư", "en": "Not financial advice"}


def _parse(brief: str) -> tuple[str, str, list[str]]:
    """(headline, scene, labels) from the writer's brief; headline/labels empty if it did not follow the format."""
    h = re.search(r'HEADLINE\s*:\s*["\u201c]?(.+?)["\u201d]?\s*(?:\n|$)', brief, re.I)
    sc = re.search(r"SCENE\s*:\s*(.+?)(?=\n\s*LABELS?\s*:|\Z)", brief, re.I | re.S)
    lb = re.search(r"LABELS?\s*:\s*(.+)", brief, re.I | re.S)
    labels = re.findall(r'["\u201c]([^"\u201d\n]{1,40})["\u201d]', lb.group(1)) if lb else []
    scene = (sc.group(1) if sc else brief).replace('"', "").strip()
    return (h.group(1).strip() if h else ""), scene, [x.strip() for x in labels][:3]


def safe_brief(brief: str, headline_fallback: str = "") -> str:
    """A plainer brief for a retry after the model refused the first one (real company names and
    specific scenes are the usual trigger): same headline, generic cartoon scene, no labels."""
    headline, _, _ = _parse(brief)
    headline = headline or headline_fallback
    return (f'HEADLINE: "{headline}"\n' if headline else "") + (
        "SCENE: a friendly cartoon bull and bear beside a few generic round coin tokens and a simple chart arrow, "
        "clean and cheerful, no brands, no real companies.")


def compose_prompt(brief: str, *, style: str, provider: str, language: str = "en", ratio: str = "16:9",
                   mascot: str = "") -> str:
    """The final text sent to the image model."""
    brief = brief.strip()
    if style != "cartoon":
        return brief
    headline, scene, labels = _parse(brief)
    if provider == "pollinations":                       # cannot spell: keep the scene, drop the lettering
        return (f"Hand-drawn cartoon editorial illustration, thick outlines, bright colours, expressive "
                f"characters. {scene} No text, no letters, no numbers anywhere in the image.")
    parts = [_STYLE.format(ratio=ratio)]
    if headline:
        parts.append(f"Banner headline (exact text): {headline}")
    parts.append(f"Scene: {scene}")
    if labels:
        parts.append("Callout labels (exact text, one callout each): " + " | ".join(labels))
    parts.append(f"Tiny note in the bottom-left corner (exact text): {_DISCLAIMER.get(language, _DISCLAIMER['en'])}")
    if mascot.strip():
        parts.append(f"Recurring narrator mascot reacting to the story: {mascot.strip()}.")
    parts.append(_RULES)
    return "\n\n".join(parts)
