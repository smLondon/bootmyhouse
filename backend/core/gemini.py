"""Calling Gemini (Google AI Studio) for structured JSON replies."""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx

GEMINI = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# Cheapest stable Gemini model (Oct 2026); gemini-3.5-flash-lite is a newer alternative.
DEFAULT_MODEL = "gemini-2.5-flash-lite"


async def generate_json(
    http: httpx.AsyncClient,
    api_key: str,
    model: str,
    system: str,
    content: str,
    schema: dict[str, Any],
    thinking_budget: int = 1024,
    max_output_tokens: int = 4000,
    images: list[bytes] | None = None,
    media_resolution: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Returns (reply, usage). The schema (an OpenAPI subset) makes the reply valid JSON.
    Any images (JPEGs) go before the text."""
    parts: list[dict[str, Any]] = [
        {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(img).decode()}} for img in images or []
    ]
    parts.append({"text": content})
    r = await http.post(
        GEMINI.format(model=model),
        headers={"x-goog-api-key": api_key},
        json={
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": max_output_tokens,  # includes thinking
                "responseMimeType": "application/json",
                "responseSchema": schema,
                # A little thinking makes the small model much better at following
                # the rules. Billed as output.
                "thinkingConfig": {"thinkingBudget": thinking_budget},
                # "MEDIA_RESOLUTION_LOW": an image costs far fewer tokens
                **({"mediaResolution": media_resolution} if media_resolution else {}),
            },
        },
        timeout=120,
    )
    if r.status_code >= 400:
        try:
            msg = r.json().get("error", {}).get("message", r.text)
        except ValueError:
            msg = r.text
        raise RuntimeError(f"Gemini API {r.status_code}: {msg[:300]}")
    body = r.json()
    candidates = body.get("candidates") or []
    if not candidates or not candidates[0].get("content", {}).get("parts"):
        reason = body.get("promptFeedback", {}).get("blockReason") or (candidates[0].get("finishReason") if candidates else "no reply")
        raise RuntimeError(f"Gemini returned nothing ({reason})")
    reply = json.loads("".join(p.get("text", "") for p in candidates[0]["content"]["parts"]))
    meta = body.get("usageMetadata", {})
    usage = {
        "input_tokens": meta.get("promptTokenCount"),
        "output_tokens": (meta.get("candidatesTokenCount") or 0) + (meta.get("thoughtsTokenCount") or 0),
    }
    return reply, usage
