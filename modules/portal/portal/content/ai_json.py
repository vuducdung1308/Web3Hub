"""Shared helper: ask an LLM (OpenAI or Gemini) for a JSON object, with Gemini retries
since its JSON mode occasionally emits malformed output (stray characters mid-string,
garbled trailing text)."""

from __future__ import annotations

import json

from .text_utils import parse_first_json_object


def generate_json_openai(system_prompt: str, user_prompt: str, api_key: str, model: str) -> dict:
    from openai import OpenAI

    client = OpenAI(api_key=api_key)
    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        response_format={"type": "json_object"},
        temperature=0.6,
    )
    return json.loads(response.choices[0].message.content)


def generate_json_gemini(
    system_prompt: str, user_prompt: str, api_key: str, model: str, max_attempts: int = 3
) -> dict:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    last_error: Exception | None = None
    for _ in range(max_attempts):
        response = client.models.generate_content(
            model=model,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                response_mime_type="application/json",
                temperature=0.6,
            ),
        )
        try:
            return parse_first_json_object(response.text)
        except (ValueError, KeyError) as exc:
            last_error = exc
    raise RuntimeError(f"Gemini trả về JSON không hợp lệ sau {max_attempts} lần thử: {last_error}")


def generate_json(provider: str, system_prompt: str, user_prompt: str, api_key: str, model: str) -> dict:
    if provider == "gemini":
        return generate_json_gemini(system_prompt, user_prompt, api_key, model)
    return generate_json_openai(system_prompt, user_prompt, api_key, model)
