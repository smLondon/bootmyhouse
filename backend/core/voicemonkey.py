"""Speaking on an Amazon Echo through Voice Monkey (voicemonkey.io). Setup
steps are in backend/providers/briefing.py."""

from __future__ import annotations

from typing import Any

import httpx

API = "https://api-v3.voicemonkey.io"


async def announce(http: httpx.AsyncClient, token: str, device: str, speech: str, **extra: Any) -> None:
    """Say `speech` on one Voice Monkey speaker. `extra`: voice, language or
    chime (empty ones are left out). Raises RuntimeError if it doesn't go."""
    body = {"device": device, "speech": speech} | {k: v for k, v in extra.items() if v and k != "base_url"}
    r = await http.post(
        (extra.get("base_url") or API) + "/announce",
        headers={"Authorization": f"Bearer {token}"},
        json=body,
        timeout=30,
    )
    try:
        ok = r.is_success and r.json().get("success", True)
    except ValueError:
        ok = r.is_success
    if not ok:
        raise RuntimeError(f"Voice Monkey said {r.status_code}: {r.text[:200]}")


async def speakers(http: httpx.AsyncClient, token: str) -> list[str]:
    """The ids of every speaker (Echo) set up in Voice Monkey."""
    r = await http.get(API + "/devices", headers={"Authorization": f"Bearer {token}"}, timeout=15)
    r.raise_for_status()
    return [str(d["id"]) for d in r.json().get("data", []) if d.get("capability") == "speakers"]
