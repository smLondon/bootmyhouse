"""The fallback when Gemini isn't available: a small model on Ollama, on the
Oracle Cloud server (reached over Tailscale).

It's slow (a Today summary takes about 4 minutes) and reads text only, so
only background jobs use it: the Today panel, the email summary and the
heating assistant's evening review. Never the speaker (needs quick replies,
and audio) or Ring (pictures). Each of those jobs carries on without it
(plain facts, the last summary) and starts the fallback in the background,
so nothing waits on it.

Config (top level of config.yaml):
    ollama:
      url: ${OLLAMA_URL}      # http://<server's Tailscale address>:11434
      model: qwen3:4b-instruct-2507-q4_K_M
      # think: false          # for qwen3:1.7b (it thinks for ages otherwise)
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Awaitable, Callable

import httpx

log = logging.getLogger(__name__)

DEFAULT_MODEL = "qwen3:4b-instruct-2507-q4_K_M"
TIMEOUT = 600  # the first request after the model loads takes longer
NUM_CTX = 8192  # the prompt spells out the schema; the server has the memory

# The server runs one request at a time; queue ours here rather than in Ollama,
# so each request's timeout only counts its own run.
_lock = asyncio.Lock()


def settings(config: Any) -> dict[str, Any] | None:
    """The ollama: section, or None if there's no url (fallback off)."""
    s = (getattr(config, "raw", None) or {}).get("ollama") or {}
    return s if s.get("url") else None


def json_schema(schema: Any) -> Any:
    """Gemini's schema (an OpenAPI subset: OBJECT, STRING, nullable,
    propertyOrdering) as standard JSON Schema, fields in Gemini's order."""
    if isinstance(schema, list):
        return [json_schema(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k in ("propertyOrdering", "nullable"):
            continue
        if k == "type" and isinstance(v, str):
            out[k] = [v.lower(), "null"] if schema.get("nullable") else v.lower()
        elif k == "properties":
            order = [n for n in schema.get("propertyOrdering") or [] if n in v] + [n for n in v if n not in (schema.get("propertyOrdering") or [])]
            out[k] = {n: json_schema(v[n]) for n in order}
        else:
            out[k] = json_schema(v)
    return out


_TYPES = {"object": dict, "array": list, "string": str, "number": (int, float), "integer": int, "boolean": bool, "null": type(None)}


def check(value: Any, schema: dict[str, Any], path: str = "reply") -> None:
    """Raises if the reply doesn't have the schema's shape (JSON mode doesn't
    enforce it; enums are left to each job's own checks)."""
    types = schema.get("type")
    types = types if isinstance(types, list) else [types] if types else []
    if types and not any(isinstance(value, _TYPES[t]) and not (t in ("number", "integer") and isinstance(value, bool)) for t in types):
        raise RuntimeError(f"Ollama's reply has the wrong shape at {path}")
    if isinstance(value, dict):
        for name in schema.get("required", []):
            if name not in value:
                raise RuntimeError(f"Ollama's reply is missing {path}.{name}")
        for name, sub in (schema.get("properties") or {}).items():
            if name in value:
                check(value[name], sub, f"{path}.{name}")
    elif isinstance(value, list) and "items" in schema:
        for i, x in enumerate(value):
            check(x, schema["items"], f"{path}[{i}]")


def example(schema: Any) -> Any:
    """A made-up reply in the schema's shape (standard JSON Schema), to show the model."""
    t = schema.get("type") if isinstance(schema, dict) else None
    t = t[0] if isinstance(t, list) else t
    if "enum" in (schema or {}):
        return schema["enum"][0]
    if t == "object":
        return {k: example(v) for k, v in (schema.get("properties") or {}).items()}
    if t == "array":
        return [example(schema.get("items") or {})]
    return {"string": "...", "integer": 0, "number": 0, "boolean": False}.get(t)


def _is_schema(reply: Any) -> bool:
    """The model sent the schema back instead of filling it in (1 Jan 2027: qwen3 4B, now and then)."""
    return isinstance(reply, dict) and "properties" in reply and reply.get("type") == "object"


async def generate_json(
    http: httpx.AsyncClient,
    cfg: dict[str, Any],
    system: str,
    content: str,
    schema: dict[str, Any],
    max_output_tokens: int = 1500,
    _again: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Returns (reply, usage), like gemini.generate_json.

    Since Ollama 0.40, /api/chat with a schema in "format" lets qwen3 write
    a plan first (returned as "thinking", even with think: false), then
    constrains the JSON in alphabetical field order; the replies came back
    slow, cut off or empty. So the prompt goes in raw, in Qwen's own chat
    format, the schema is spelled out in it, and "format": "json" only makes
    the reply JSON; check() then makes sure of its shape."""
    shape = json_schema(schema)
    asked = system
    if _again:
        system += (
            "\n\nDon't send the schema back: fill it in. A reply looks like this (made-up values):\n"
            + json.dumps(example(shape), ensure_ascii=False)
        )
    system += (
        "\n\nReply with JSON only, in exactly this shape (a JSON Schema), with the fields in this order:\n"
        + json.dumps(shape, ensure_ascii=False)
    )
    prompt = f"<|im_start|>system\n{system}<|im_end|>\n<|im_start|>user\n{content}<|im_end|>\n<|im_start|>assistant\n"
    if cfg.get("think") is False:
        prompt += "<think>\n\n</think>\n\n"  # qwen3's thinking models: skip it
    body: dict[str, Any] = {
        "model": cfg.get("model", DEFAULT_MODEL),
        "prompt": prompt,
        "raw": True,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.2, "num_ctx": int(cfg.get("num_ctx", NUM_CTX)), "num_predict": max_output_tokens},
    }
    async with _lock:
        r = await http.post(cfg["url"].rstrip("/") + "/api/generate", json=body, timeout=float(cfg.get("timeout", TIMEOUT)))
    if r.status_code >= 400:
        try:
            msg = r.json().get("error", r.text)
        except ValueError:
            msg = r.text
        raise RuntimeError(f"Ollama {r.status_code}: {str(msg)[:300]}")
    data = r.json()
    text = data.get("response") or ""
    if not text.strip():
        raise RuntimeError(f"Ollama returned nothing ({data.get('done_reason', 'no reply')})")
    usage = {"input_tokens": data.get("prompt_eval_count"), "output_tokens": data.get("eval_count")}
    if (usage["input_tokens"] or 0) >= body["options"]["num_ctx"] - 50:
        log.warning("ollama: the prompt filled the %d-token window; the start may have been cut", body["options"]["num_ctx"])
    if data.get("done_reason") == "length":
        raise RuntimeError("Ollama ran out of room before finishing the reply")
    try:
        reply = json.loads(text)
    except ValueError as e:
        raise RuntimeError(f"Ollama's reply wasn't valid JSON: {e}") from e
    if _is_schema(reply) and not _again:
        log.info("ollama: the reply was the schema itself; asking again with an example")
        return await generate_json(http, cfg, asked, content, schema, max_output_tokens, _again=True)
    check(reply, shape)
    secs = (data.get("total_duration") or 0) / 1e9
    log.info("ollama: %s in %.0f s (%s in / %s out tokens)", body["model"], secs, usage["input_tokens"], usage["output_tokens"])
    return reply, usage


async def generate_text(http: httpx.AsyncClient, cfg: dict[str, Any], system: str, content: str, max_output_tokens: int = 400) -> tuple[str, dict[str, Any]]:
    """Plain text, for a job that only wants some sentences (the story of the day). Returns (text, usage).
    No JSON: a tiny JSON shape, spelled out, tends to come back copied rather than filled in."""
    prompt = f"<|im_start|>system\n{system}<|im_end|>\n<|im_start|>user\n{content}<|im_end|>\n<|im_start|>assistant\n"
    if cfg.get("think") is False:
        prompt += "<think>\n\n</think>\n\n"
    body: dict[str, Any] = {
        "model": cfg.get("model", DEFAULT_MODEL),
        "prompt": prompt,
        "raw": True,
        "stream": False,
        "options": {"temperature": 0.2, "num_ctx": int(cfg.get("num_ctx", NUM_CTX)), "num_predict": max_output_tokens},
    }
    async with _lock:
        r = await http.post(cfg["url"].rstrip("/") + "/api/generate", json=body, timeout=float(cfg.get("timeout", TIMEOUT)))
    if r.status_code >= 400:
        raise RuntimeError(f"Ollama {r.status_code}: {r.text[:300]}")
    data = r.json()
    text = re.sub(r"<think>.*?</think>", "", data.get("response") or "", flags=re.S).strip()
    if data.get("done_reason") == "length":
        raise RuntimeError("Ollama ran out of room before finishing the reply")
    if not text:
        raise RuntimeError(f"Ollama returned nothing ({data.get('done_reason', 'no reply')})")
    usage = {"input_tokens": data.get("prompt_eval_count"), "output_tokens": data.get("eval_count")}
    log.info("ollama: %s text in %.0f s (%s in / %s out tokens)", body["model"], (data.get("total_duration") or 0) / 1e9, usage["input_tokens"], usage["output_tokens"])
    return text, usage


class Fallback:
    """One background fallback run at a time per job."""

    def __init__(self, name: str):
        self.name = name
        self.task: asyncio.Task[Any] | None = None

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def start(self, job: Callable[[], Awaitable[Any]], note: str = "Gemini unavailable, asking Ollama in the background") -> bool:
        """Starts job() unless one is already running. True if started."""
        if self.running:
            return False

        async def run() -> None:
            try:
                await job()
            except Exception as e:
                log.warning("%s: the Ollama job failed: %s", self.name, e)

        self.task = asyncio.create_task(run(), name=f"{self.name}-ollama")
        log.info("%s: %s", self.name, note)
        return True
