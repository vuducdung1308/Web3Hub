"""Generate a cover image for a post — via OpenAI Images, Google Gemini, or the free
community-run Pollinations.ai service."""

from __future__ import annotations

import base64
import urllib.parse
from pathlib import Path

import requests
from openai import OpenAI

POLLINATIONS_URL = "https://image.pollinations.ai/prompt/{prompt}"


def generate_cover_image(
    prompt: str,
    client: OpenAI,
    model: str,
    out_path: Path,
    size: str = "1536x1024",
) -> Path:
    kwargs = {"model": model, "prompt": prompt, "size": size, "n": 1}
    # gpt-image-1 always returns b64_json and rejects an explicit response_format;
    # older models (e.g. dall-e-3) default to a URL unless told otherwise.
    if model != "gpt-image-1":
        kwargs["response_format"] = "b64_json"

    response = client.images.generate(**kwargs)
    item = response.data[0]

    if getattr(item, "b64_json", None):
        image_bytes = base64.b64decode(item.b64_json)
    else:
        resp = requests.get(item.url, timeout=30)
        resp.raise_for_status()
        image_bytes = resp.content

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(image_bytes)
    return out_path


def generate_cover_image_pollinations(
    prompt: str,
    out_path: Path,
    width: int = 1344,
    height: int = 768,
    timeout: int = 90,
) -> Path:
    """Free, no API key. Community-run service — best-effort availability/quality,
    less consistent than a paid provider, but genuinely $0 per image."""
    encoded_prompt = urllib.parse.quote(prompt, safe="")
    url = POLLINATIONS_URL.format(prompt=encoded_prompt)
    resp = requests.get(
        url,
        params={"width": width, "height": height, "nologo": "true"},
        timeout=timeout,
    )
    resp.raise_for_status()
    content_type = resp.headers.get("Content-Type", "")
    if not content_type.startswith("image/"):
        raise RuntimeError(f"Pollinations không trả về ảnh (Content-Type: {content_type})")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(resp.content)
    return out_path


def generate_cover_image_gemini(
    prompt: str,
    api_key: str,
    model: str,
    out_path: Path,
    aspect_ratio: str = "16:9",
) -> Path:
    """model examples: "gemini-2.5-flash-image" (a.k.a. Nano Banana, cheap/fast) or an
    Imagen model like "imagen-4.0-generate-001" (higher quality, separate pricing)."""
    from google import genai  # local import: keep this an optional dependency
    from google.genai import types

    client = genai.Client(api_key=api_key)

    if model.startswith("imagen"):
        response = client.models.generate_images(
            model=model,
            prompt=prompt,
            config=types.GenerateImagesConfig(number_of_images=1, aspect_ratio=aspect_ratio),
        )
        image_bytes = response.generated_images[0].image.image_bytes
    else:
        # Nano Banana doesn't always honor aspect ratio purely from config depending on
        # SDK version, so reinforce it in the prompt text too as a fallback signal.
        full_prompt = f"{prompt}\n\nWidescreen {aspect_ratio} aspect ratio, landscape composition."
        try:
            config = types.GenerateContentConfig(image_config=types.ImageConfig(aspect_ratio=aspect_ratio))
        except AttributeError:
            config = None  # older SDK without image_config support — prompt hint still applies

        response = client.models.generate_content(model=model, contents=full_prompt, config=config)
        image_bytes = None
        for part in response.candidates[0].content.parts:
            if getattr(part, "inline_data", None) is not None:
                image_bytes = part.inline_data.data
                break
        if image_bytes is None:
            raise RuntimeError("Gemini không trả về ảnh nào cho prompt này (có thể bị từ chối do an toàn nội dung)")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(image_bytes)
    return out_path
