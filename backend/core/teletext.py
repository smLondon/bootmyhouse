"""The Teletext / HOUSEFAX dashboard (/teletext): an authentic 40x25 Mode 7 view of the house,
using the Bedstead teletext font (backend/phone/fonts/bedstead.woff) and sextant block graphics.

    GET /teletext             the page (open on the home network, as /dos and / are)
    GET /teletext/font.woff   the Bedstead WOFF font
    GET /api/teletext         live snapshot of the dashboard's providers, logbook, and week stats

Never includes secrets, tokens, raw emails, tagged faces, or admin-only data. Tailscale Funnel
only permits /api/car (app.py), so this stays on the home network and tailnet.
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from . import boiler, demo, logbook, stream
from .config import DATA_DIR

PAGE = Path(__file__).resolve().parent.parent / "phone" / "teletext.html"
FONT = Path(__file__).resolve().parent.parent / "phone" / "fonts" / "bedstead.woff"
CYCLES_LOG = DATA_DIR / "energy" / "appliances.jsonl"

router = APIRouter(tags=["teletext"])

_week_cache: dict[str, Any] = {}


def _data(hub: Any, pid: str) -> dict[str, Any]:
    return ((hub.get(pid) or {}).get("data")) or {}


def _week_stats() -> dict[str, Any]:
    """Weekly appliance run counts and heating hours, cached for 5 minutes."""
    now = time.time()
    if _week_cache.get("at", 0) > now - 300:
        return _week_cache["v"]
    since = now - 7 * 86400
    runs: dict[str, int] = {}
    if CYCLES_LOG.exists():
        try:
            for raw in CYCLES_LOG.read_text().splitlines():
                if not raw:
                    continue
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue
                t = row.get("end") or row.get("ended_at") or row.get("t") or row.get("start") or 0
                if isinstance(t, (int, float)) and t >= since:
                    name = str(row.get("appliance") or row.get("name") or "").strip()
                    if name:
                        runs[name] = runs.get(name, 0) + 1
        except OSError:
            pass
    try:
        heat_h = round(boiler.heating_hours(since), 1)
    except Exception:
        heat_h = None
    v = {"runs": runs, "heating_h": heat_h}
    _week_cache.update(at=now, v=v)
    return v


def _people(hub: Any) -> list[dict[str, Any]]:
    ble_rooms = {
        p["id"]: p["room"]
        for p in (_data(hub, "ble").get("people") or [])
        if p.get("id") and p.get("room")
    }
    out = []
    for p in _data(hub, "presence").get("people") or []:
        if not p.get("name"):
            continue
        out.append({
            "id": p.get("id"),
            "name": p.get("name"),
            "home": bool(p.get("home")),
            "room": ble_rooms.get(p.get("id")) if p.get("home") else None,
            "since": p.get("since"),
        })
    return out


def _security(hub: Any) -> dict[str, Any] | None:
    sec = hub.providers.get("security") if hub else None
    if not sec:
        return None
    p = sec.public()
    return {
        "armed": bool(p.get("armed")),
        "night": bool(p.get("night")),
        "siren": bool(p.get("siren")),
        "pending": p.get("pending"),
        "exit_until": p.get("exit_until"),
    }


def _ring(hub: Any) -> dict[str, Any] | None:
    bells = _data(hub, "ring").get("doorbells") or []
    if not bells:
        return None
    b = bells[0]
    events = [
        {"kind": e.get("kind"), "at": e.get("at")}
        for e in (b.get("events") or [])[:8]
    ]
    return {
        "name": b.get("name") or "Front Door",
        "battery": b.get("battery"),
        "drive": b.get("drive"),
        "events": events,
    }


def _lights(hub: Any) -> list[dict[str, Any]]:
    out = []
    for r in _data(hub, "lights").get("rooms") or []:
        lamps = [
            {"name": l.get("name"), "on": bool(l.get("on")), "error": bool(l.get("error"))}
            for l in (r.get("lamps") or [])
        ]
        out.append({
            "name": r.get("name"),
            "occupied": bool(r.get("occupied") or r.get("motion")),
            "last_motion": r.get("last_motion"),
            "sensor_quiet_since": r.get("sensor_quiet_since"),
            "lamps": lamps,
        })
    return out


def _zigbee(hub: Any) -> dict[str, Any]:
    z = _data(hub, "zigbee")
    rooms = [
        {
            "name": r.get("name"),
            "temperature": r.get("temperature"),
            "humidity": r.get("humidity"),
            "steamy": bool(r.get("steamy")),
            "stale": bool(r.get("stale")),
            "battery": r.get("battery"),
        }
        for r in (z.get("rooms") or [])
    ]
    appliances = [
        {
            "name": a.get("name"),
            "state": a.get("state"),
            "watts": a.get("watts"),
            "started_at": a.get("started_at"),
            "ended_at": a.get("ended_at"),
            "duration_s": a.get("duration_s"),
            "kwh": a.get("kwh"),
            "cost": a.get("cost"),
            "supplies": a.get("supplies"),
        }
        for a in (z.get("appliances") or [])
    ]
    return {"rooms": rooms, "appliances": appliances}


def _news(hub: Any) -> dict[str, Any]:
    feeds = _data(hub, "news").get("feeds") or {}
    out = {}
    for key in ("news", "sport"):
        f = feeds.get(key) or {}
        out[key] = {
            "title": f.get("title") or key.title(),
            "items": [
                {
                    "title": it.get("title") or "",
                    "summary": it.get("summary") or "",
                    "published": it.get("published"),
                }
                for it in (f.get("items") or [])[:8]
                if it.get("title")
            ],
        }
    return out


def _football(hub: Any) -> dict[str, Any] | None:
    f = _data(hub, "football")
    if not f:
        return None

    def match(m: dict[str, Any]) -> dict[str, Any]:
        return {
            "comp": m.get("comp"),
            "utc": m.get("utc"),
            "status": m.get("status"),
            "minute": m.get("minute"),
            "home": (m.get("home") or {}).get("name"),
            "home_tla": (m.get("home") or {}).get("tla"),
            "away": (m.get("away") or {}).get("name"),
            "away_tla": (m.get("away") or {}).get("tla"),
            "score": m.get("score"),
        }

    tbl = f.get("table") or {}
    rows = [
        {
            "pos": r.get("pos"),
            "team": (r.get("team") or {}).get("name"),
            "tla": (r.get("team") or {}).get("tla"),
            "played": r.get("played"),
            "gd": r.get("gd"),
            "points": r.get("points"),
        }
        for r in (tbl.get("rows") or [])[:20]
    ]
    return {
        "live": [match(m) for m in (f.get("live") or [])[:10]],
        "results": [match(m) for m in (f.get("results") or [])[:10]],
        "fixtures": [match(m) for m in (f.get("fixtures") or [])[:12]],
        "table": {"comp": tbl.get("comp") or "PL", "rows": rows},
    }


def _travel(hub: Any) -> dict[str, Any] | None:
    t = _data(hub, "travel")
    if not t:
        return None
    return {
        "tube": [
            {
                "name": l.get("name"),
                "status": l.get("status"),
                "level": l.get("level"),
                "reason": l.get("reason"),
            }
            for l in (t.get("tube") or [])
        ],
        "rail": t.get("rail"),
        "buses": (t.get("buses") or [])[:6],
        "trips": (t.get("trips") or [])[:6],
        "road_news": (t.get("road_news") or [])[:6],
    }


def _weather(hub: Any) -> dict[str, Any] | None:
    w = _data(hub, "weather")
    if not w:
        return None
    return {
        "units": w.get("units"),
        "current": w.get("current"),
        "today": w.get("today"),
        "hourly": (w.get("hourly") or [])[:12],
        "daily": (w.get("daily") or [])[:6],
    }


def _prayer(hub: Any) -> dict[str, Any] | None:
    p = _data(hub, "prayer")
    if not p:
        return None
    return {
        "source": p.get("source"),
        "days": (p.get("days") or [])[:2],
        "jumuah": p.get("jumuah"),
    }


def _today(hub: Any) -> dict[str, Any] | None:
    t = _data(hub, "today")
    if not t:
        return None
    return {
        "day": t.get("day"),
        "is_tomorrow": bool(t.get("is_tomorrow")),
        "today": (t.get("today") or [])[:10],
        "events": (t.get("events") or [])[:12],
        "dont_forget": (t.get("dont_forget") or [])[:10],
        "clashes": (t.get("clashes") or [])[:6],
        "parcels": (t.get("parcels") or [])[:6],
        "source": t.get("source"),
    }


def _energy(hub: Any) -> dict[str, Any] | None:
    o = _data(hub, "octopus")
    if not o:
        return None
    fuels = []
    for f in o.get("fuels") or []:
        days = (f.get("days") or [])[-7:]
        fuels.append({
            "fuel": f.get("fuel"),
            "days": [
                {"date": d.get("date"), "kwh": d.get("kwh"), "cost": d.get("cost"), "complete": bool(d.get("complete"))}
                for d in days
            ],
        })
    return {"fuels": fuels}


def _rain(hub: Any) -> dict[str, Any] | None:
    r = _data(hub, "rain")
    if not r:
        return None
    return {
        "raining": bool(r.get("raining")),
        "since": r.get("since"),
        "last_rain": r.get("last_rain"),
        "wet_dry": bool(r.get("wet_dry")),
        "lux": (r.get("light") or {}).get("lux"),
        "washing": r.get("washing"),
        "season": bool(r.get("season")),
    }


def _hive(hub: Any) -> list[dict[str, Any]]:
    return [
        {
            "name": z.get("name"),
            "current": z.get("current"),
            "target": z.get("target"),
            "mode": z.get("mode"),
            "heating": bool(z.get("heating")),
            "boost_minutes": z.get("boost_minutes"),
        }
        for z in (_data(hub, "hive").get("zones") or [])
        if z.get("online") is not False
    ]


def _logbook(hub: Any) -> list[dict[str, Any]]:
    try:
        evs = logbook.events(hub, time.time() - 36 * 3600)
        return [
            {
                "t": e.get("t"),
                "cat": e.get("cat") or "",
                "icon": e.get("icon") or "",
                "text": str(e.get("text") or ""),
            }
            for e in evs[:24]
            if e.get("text")
        ]
    except Exception:
        return []


def snapshot(hub: Any) -> dict[str, Any]:
    tz_name = (hub.config.location.get("timezone") if hub else None) or "Europe/London"
    tz = ZoneInfo(tz_name)
    now = datetime.now(tz)
    heating = _data(hub, "heating")
    goal_mod = None
    try:
        from ..providers.goals import fresh_goal
        goal_mod = fresh_goal(hub)
    except Exception:
        goal_mod = None
    return {
        "now": time.time(),
        "local_date": now.date().isoformat(),
        "local_hhmm": now.strftime("%H:%M"),
        "location": (hub.config.location.get("name") if hub else None) or "London",
        "security": _security(hub),
        "alerts": [
            {"id": a.get("id"), "level": a.get("level"), "title": a.get("title"), "detail": a.get("detail") or ""}
            for a in (_data(hub, "alerts").get("alerts") or [])
        ],
        "people": _people(hub),
        "presence_ok": _data(hub, "presence").get("ok", True),
        "hive": _hive(hub),
        "assistant": {"mode": heating.get("mode"), "status": heating.get("status")} if heating else None,
        "zigbee": _zigbee(hub),
        "lights": _lights(hub),
        "energy": _energy(hub),
        "week_stats": _week_stats(),
        "rain": _rain(hub),
        "ring": _ring(hub),
        "weather": _weather(hub),
        "prayer": _prayer(hub),
        "travel": _travel(hub),
        "news": _news(hub),
        "football": _football(hub),
        "goal": goal_mod,
        "today": _today(hub),
        "logbook": _logbook(hub),
        "stream": stream.after(0)[-24:],
    }


@router.get("/teletext")
def page():
    return FileResponse(PAGE, headers={"Cache-Control": "no-cache"})


@router.get("/teletext/font.woff")
def font():
    return FileResponse(FONT, media_type="font/woff", headers={"Cache-Control": "max-age=604800"})


@router.get("/api/teletext")
def get_teletext(request: Request):
    return snapshot(demo.view(request.app.state.hub))
