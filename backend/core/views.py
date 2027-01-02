"""Which dashboard a screen should be showing now (1 Jan 2027, the user's choices): the kitchen's
Fire tablet takes turns round the clock between the normal dashboard, the sports news and
Teletext (config.yaml view_rotation). Worked out from the clock alone, so it doesn't matter how
often the kiosk app reloads its page: whatever it loads asks here and goes to the right one.

    GET /api/view   {"rotates": false} for any other screen, else
                    {"rotates": true, "view": "/ssn", "slot": <id>, "until": <ms>, "why": ...}

Night mode's dark hours (night.dark) keep it on the normal dashboard, which blanks itself then,
and a Premier League or Champions League match keeps it on the sports news (ssn_goals). A view
picked by hand stays until its slot ends (the pages remember that, not here). The athaan's card
and the alarm (shown only by the normal dashboard) take it there and back (ssn.takeover_now).
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from . import ssn, ssn_goals

router = APIRouter()

DEFAULT_VIEWS = [{"path": "/", "minutes": 30}, {"path": "/ssn", "minutes": 15}, {"path": "/teletext", "minutes": 15}]


def _minutes(hhmm: str) -> int:
    h, m = str(hhmm).split(":")
    return int(h) * 60 + int(m)


def _dark(hub: Any, now: datetime) -> datetime | None:
    """When night mode's dark hours end, if it's in them now (else None)."""
    win = str(((hub.config.raw.get("night") or {}).get("dark")) or "")
    if "-" not in win:
        return None
    a, b = (_minutes(x) for x in win.split("-", 1))
    m = now.hour * 60 + now.minute
    inside = a <= m < b if a < b else (m >= a or m < b)
    if not inside:
        return None
    end = now.replace(hour=b // 60, minute=b % 60, second=0, microsecond=0)
    return end if end > now else end + timedelta(days=1)


def view_now(hub: Any, now_s: float | None = None) -> dict[str, Any]:
    c = hub.config.raw.get("view_rotation") or {}
    views = [v for v in (c.get("views") or DEFAULT_VIEWS) if v.get("path") and float(v.get("minutes") or 0) > 0]
    tz = ZoneInfo(hub.config.raw.get("location", {}).get("timezone") or "Europe/London")
    now_s = time.time() if now_s is None else now_s
    now = datetime.fromtimestamp(now_s, tz)
    if ssn_goals.match_on().get("live"):
        return {"view": "/ssn", "slot": "match", "until": round((now_s + 60) * 1000), "why": "match"}
    end = _dark(hub, now)
    if end:
        return {"view": "/", "slot": f"night-{end:%Y%m%d}", "until": round(end.timestamp() * 1000), "why": "night"}
    # Round the clock from local midnight: each view its minutes in turn
    cycle = sum(float(v["minutes"]) for v in views) * 60
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    into = now_s - midnight
    n, at = divmod(into, cycle)
    start = midnight + n * cycle
    for i, v in enumerate(views):
        length = float(v["minutes"]) * 60
        if at < length:
            return {"view": v["path"], "slot": f"{round(start)}-{i}", "until": round((now_s + length - at) * 1000), "why": "turn"}
        at -= length
    return {"view": "/", "slot": "none", "until": round((now_s + 60) * 1000), "why": "turn"}


def rotates(hub: Any, request: Request) -> bool:
    c = hub.config.raw.get("view_rotation") or {}
    host = request.client.host if request.client else ""
    return bool(c.get("enabled", True)) and host in [str(s) for s in c.get("screens") or []]


@router.get("/view.js")
def view_js():
    return FileResponse(Path(__file__).resolve().parent.parent / "phone" / "view.js",
                        media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@router.get("/api/view")
async def get_view(request: Request):
    hub = request.app.state.hub
    if not rotates(hub, request):
        return {"rotates": False}
    # The athaan's card or the alarm: the pages go to the normal dashboard for it, and come back
    return {"rotates": True, "takeover": ssn.takeover_now(hub)} | view_now(hub)
