"""The bedside display: a CYD (ESP32-2432S028R, 2.8" touchscreen) in the master bedroom.

It shows the time and date, the temperature inside, the alarm (off, away or night mode), today's
prayer times and what's coming up on the calendar; and it switches the lamps, sets the heating
and arms or disarms night mode. All the work is done here: the device just shows this and sends
button presses, so what it shows can change without flashing it again.

    GET  /api/bedside          ->  everything it shows (compact, plain ASCII: its fonts are small)
    POST /api/bedside/action   {"what": "lamp", "room": "Living Room", "lamp": null, "on": true}
                               {"what": "all_off"}   (every lamp in the house off; nothing else)
                               {"what": "heating", "action": "target", "target": 20.5}
                                   (action: on | off | schedule | target | boost | cancel_boost; boost has "minutes")
                               {"what": "security", "mode": "night" | "off"}
                           ->  the same as GET, after the change

Its board has a button for each of the bed's lamps (`quick`: the bedside lamps by default, or
config.yaml's `bedside: { lamps: [{label: Left, room: Master Bedroom, lamp: Bedside Lamp Left}] }`)
and All off, with how many lamps are on in the house (`lamps_on`).

Its screen-saver is the house's logbook, as on a DOS screen (`log`: the newest 16 lines, newest
first, {"w": "14:02", "x": text, "a": 1 for the door or the alarm}); new lines are typed out.

It also gets the dashboard's alerts (the banners on the Today and House screens) and a doorbell
press; the critical ones (the alarm, the boiler, the doorbell) take over its screen.

It signs in with its own key, BEDSIDE_TOKEN in the Pi's .env, sent as `Authorization: Bearer <key>`
(or the admin password, for trying it from a browser).
"""

from __future__ import annotations

import os
import secrets
import time
import unicodedata
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from . import demo, system
from .admin import require_admin

# The house's time zone as the ESP32 wants it (POSIX), so its clock keeps time between looks.
POSIX_TZ = {"Europe/London": "GMT0BST,M3.5.0/1,M10.5.0"}
MAX_EVENTS = 6
TITLE_CHARS = 48
MAX_ALERTS = 6
DOORBELL_SHOWS = 120  # seconds a doorbell press stays on the display
# The dashboard's alert icons, as the device's (its icon font has these).
ALERT_ICONS = {
    "siren": "warn", "battery": "battery", "cloud-off": "cloud", "dishwasher": "soap", "washer": "shirt",
    "droplets": "drop", "flame-off": "fire", "lamp-off": "bulb", "sensor": "sensor", "wifi-off": "wifi", "cpu": "warn",
}


def require_device(request: Request) -> None:
    token = os.environ.get("BEDSIDE_TOKEN", "")
    header = request.headers.get("authorization", "")
    if token and header.lower().startswith("bearer ") and secrets.compare_digest(header[7:].strip().encode(), token.encode()):
        return
    require_admin(request)  # the admin password works too (trying it from a browser)


router = APIRouter(prefix="/api/bedside", tags=["bedside"], dependencies=[Depends(require_device)])


def plain(text: Any, limit: int | None = None) -> str:
    """ASCII only: the device's fonts have no accents, dashes or emoji."""
    s = str(text or "").replace("–", "-").replace("—", "-").replace("‘", "'").replace("’", "'").replace("“", '"').replace("”", '"').replace("°", " deg")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = " ".join(s.split())
    if limit and len(s) > limit:
        s = s[: limit - 3].rstrip() + "..."
    return s


def _data(hub: Any, pid: str) -> dict[str, Any]:
    return ((hub.get(pid) or {}).get("data")) or {}


def heating(hub: Any) -> dict[str, Any] | None:
    zones = _data(hub, "hive").get("zones") or []
    if not zones:
        return None
    z = zones[0]
    return {
        "zone": z["id"],
        "temp": z.get("current"),
        "target": z.get("target"),
        "mode": z.get("mode"),  # SCHEDULE | MANUAL | BOOST | OFF
        "heating": bool(z.get("heating")),
        "boost_minutes": z.get("boost_minutes"),
    }


def rooms(hub: Any) -> list[dict[str, Any]]:
    return [
        {"name": plain(r["name"]), "temp": r.get("temperature"), "humidity": r.get("humidity")}
        for r in _data(hub, "zigbee").get("rooms") or []
        if r.get("temperature") is not None and not r.get("stale")
    ]


def security(hub: Any) -> dict[str, Any] | None:
    s = hub.providers.get("security")
    if s is None:
        return None
    p = s.public()
    mode = "night" if p["night"] else "armed" if p["armed"] else "off"
    ends = p.get("night_ends")
    return {"mode": mode, "leaving": bool(p.get("leaving")), "until": datetime.fromtimestamp(ends).strftime("%H:%M") if ends else None}


def prayers(hub: Any, now: datetime) -> dict[str, Any] | None:
    days = _data(hub, "prayer").get("days") or []
    by_date = {d["date"]: d["prayers"] for d in days}
    today = by_date.get(now.date().isoformat())
    if not today:
        return None
    hhmm = now.strftime("%H:%M")
    upcoming = [(p, "today") for p in today if p["start"] > hhmm and p["id"] != "sunrise"]
    if not upcoming:
        tomorrow = by_date.get((now.date() + timedelta(days=1)).isoformat()) or []
        upcoming = [(p, "tomorrow") for p in tomorrow if p["id"] != "sunrise"]
    nxt = upcoming[0] if upcoming else None
    return {
        "today": [{"name": plain(p["name"]), "start": p["start"], "jamaat": p.get("jamaat")} for p in today],
        "next": {"name": plain(nxt[0]["name"]), "start": nxt[0]["start"], "jamaat": nxt[0].get("jamaat"), "day": nxt[1]} if nxt else None,
    }


def events(hub: Any, now: datetime, tz: ZoneInfo, limit: int = MAX_EVENTS, chars: int = TITLE_CHARS) -> list[dict[str, Any]]:
    out = []
    for e in _data(hub, "calendar").get("events") or []:
        try:
            if e.get("all_day"):
                start_day = date.fromisoformat(e["start"][:10])
                end_day = date.fromisoformat((e.get("end") or e["start"])[:10])
                if end_day <= now.date():
                    continue
                day, at, sort = max(start_day, now.date()), "All day", datetime.combine(max(start_day, now.date()), datetime.min.time(), tz)
            else:
                start = datetime.fromisoformat(e["start"]).astimezone(tz)
                end = datetime.fromisoformat(e.get("end") or e["start"]).astimezone(tz)
                if end <= now:
                    continue
                day, at, sort = start.date(), ("Now" if start <= now else start.strftime("%H:%M")), start
        except (KeyError, ValueError):
            continue
        label = "Today" if day == now.date() else "Tomorrow" if day == now.date() + timedelta(days=1) else day.strftime("%a %-d")
        out.append((sort, {"day": label, "at": at, "title": plain(e.get("title"), chars), "calendar": plain(e.get("calendar"))}))
    out.sort(key=lambda x: x[0])
    return [e for _, e in out[:limit]]


def alerts(hub: Any, now: float) -> list[dict[str, Any]]:
    """The dashboard's banners (alerts.py), most urgent first, and a doorbell press in the last
    couple of minutes. `urgent` ones take over the display's screen, even at night."""
    out = []
    ring = hub.providers.get("ring")
    for b in _data(hub, "ring").get("doorbells") or [{}]:
        rang = max([e["at"] for e in b.get("events") or [] if e.get("kind") == "ding"] + [getattr(ring, "last_ding", 0)])
        if now - rang < DOORBELL_SHOWS:
            at = datetime.fromtimestamp(rang).strftime("%H:%M")
            out.append({"id": f"ring:{int(rang)}", "level": "info", "urgent": True, "kind": "doorbell", "icon": "bell",
                        "title": "Someone's at the door", "detail": f"The doorbell rang at {at}"})
    for a in _data(hub, "alerts").get("alerts") or []:
        out.append({
            "id": a["id"],
            "level": a["level"],
            "urgent": a["level"] == "critical",
            "kind": "alarm" if a["id"] == "alarm" else None,
            "icon": ALERT_ICONS.get(a.get("icon"), "info"),
            "title": plain(a.get("title"), 44),
            "detail": plain(a.get("detail"), 70),
        })
    return out[:MAX_ALERTS]


def lights(hub: Any) -> list[dict[str, Any]]:
    out = []
    for r in _data(hub, "lights").get("rooms") or []:
        lamps = [{"name": plain(l["name"]), "on": l.get("on")} for l in r.get("lamps") or []]
        out.append({"room": plain(r["name"]), "on": any(l["on"] for l in lamps), "lamps": lamps, "error": any(l.get("error") for l in r.get("lamps") or [])})
    return out


QUICK_LAMPS = [
    {"label": "Left", "room": "Master Bedroom", "lamp": "Bedside Lamp Left"},
    {"label": "Right", "room": "Master Bedroom", "lamp": "Bedside Lamp Right"},
]


def quick(hub: Any) -> list[dict[str, Any]]:
    """The board's lamp buttons, each with whether its lamp is on."""
    rooms = {r["room"]: r for r in lights(hub)}
    raw = {plain(r["name"]): r for r in _data(hub, "lights").get("rooms") or []}
    out = []
    for q in (hub.config.raw.get("bedside") or {}).get("lamps") or QUICK_LAMPS:
        room = rooms.get(plain(q["room"])) or {}
        lamp = next((l for l in room.get("lamps") or [] if l["name"].lower() == plain(q["lamp"]).lower()), None)
        err = any(l.get("error") for l in (raw.get(plain(q["room"])) or {}).get("lamps") or [] if plain(l["name"]).lower() == plain(q["lamp"]).lower())
        out.append({"label": plain(q.get("label") or q["lamp"], 12), "room": plain(q["room"]), "lamp": plain(q["lamp"]),
                    "on": bool(lamp and lamp["on"]), "found": lamp is not None, "error": err})
    return out


def snapshot(request: Request) -> dict[str, Any]:
    hub = demo.view(request.app.state.hub)
    tzname = hub.config.location.get("timezone", "Europe/London")
    tz = ZoneInfo(tzname)
    now = datetime.now(tz)
    return {
        "t": time.time(),
        "tz": POSIX_TZ.get(tzname, "GMT0"),
        "heating": heating(hub),
        "rooms": rooms(hub),
        "security": security(hub),
        "prayers": prayers(hub, now),
        "events": events(hub, now, tz),
        "lights": lights(hub),
        "quick": quick(hub),
        "lamps_on": sum(1 for r in lights(hub) for l in r["lamps"] if l["on"]),
        "alerts": alerts(hub, time.time()),
        "pi": system.brief(),  # for its info panel (hold the clock)
        "log": log(hub),
    }


LOG_LINES = 16


def log(hub: Any) -> list[dict[str, Any]]:
    """The logbook's newest lines for the screen-saver (see car.log_lines). No '#': the display's
    labels take it as the start of a colour."""
    from .car import log_lines

    return [{"w": e["w"], "x": e["x"].replace("#", "No."), **({"a": e["a"]} if e.get("a") else {})} for e in log_lines(hub, LOG_LINES, spell_ends=False)]


@router.get("")
def bedside(request: Request):
    return snapshot(request)


class Action(BaseModel):
    what: str  # lamp | all_off | heating | security
    room: str | None = None
    lamp: str | None = None
    on: bool | None = None
    action: str | None = None
    target: float | None = None
    minutes: int | None = None
    mode: str | None = None  # night | off


@router.post("/action")
async def action(body: Action, request: Request):
    hub = request.app.state.hub
    request.state.where = "the bedside"
    if body.what == "lamp":
        from ..providers.lights import RoomBody, change_room

        if not body.room or body.on is None:
            raise HTTPException(400, "Which room, and on or off?")
        await change_room(body.room, RoomBody(on=body.on, lamp=body.lamp), request)
    elif body.what == "all_off":
        from ..providers.lights import RoomBody, change_room

        for r in lights(hub):
            if r["on"]:
                await change_room(r["room"], RoomBody(on=False), request)
    elif body.what == "heating":
        from ..providers.hive import ZoneChange, change_zone

        h = heating(hub)
        if h is None:
            raise HTTPException(404, "No thermostat")
        await change_zone(h["zone"], ZoneChange(action=body.action or "", target=body.target, minutes=body.minutes), request)
    elif body.what == "security":
        s = hub.providers.get("security")
        if s is None:
            raise HTTPException(404, "Away mode isn't enabled in config.yaml")
        if body.mode == "night":
            if s.armed and not s.night:
                raise HTTPException(409, "The house is in away mode: disarm it first")
            if not s.night:
                await s.arm("from the bedside", night=True)
        elif body.mode == "off":
            if s.armed:
                await s.disarm("from the bedside")
        else:
            raise HTTPException(400, "mode: night or off")
    else:
        raise HTTPException(400, "what: lamp, all_off, heating or security")
    return snapshot(request)
