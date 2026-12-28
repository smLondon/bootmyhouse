"""The office desk panel: a Guition JC3248W535 (ESP32-S3, 3.5" 320x480 touchscreen) on the desk.

Five tabs along the bottom:
- Home: the time, the office's and outside's temperatures, the next prayer, rain coming, what's
  next on the calendar, big buttons for the office's lamps, the TV (on with the dashboard, or
  off) and "All off"; and a line for an alert, what's playing or who's home.
- Day: the weather hour by hour, today's prayer times, today's and tomorrow's calendar.
- House: the heating (set to, - and +, boost), every room's lamps, who's home, the appliances.
- Door: the doorbell's latest picture, its last rings and motion, and the car on the drive.
- Focus: a work timer (on the panel itself); at the end the light strip flashes.
When the doorbell rings, the doorbell's picture fills the screen; the dashboard's critical
alerts take over too.

It lights up while someone's at the desk (the desk's presence sensor) or after a touch, and
dims when the room's empty. All the thinking is done here; the device draws.

    GET  /api/office                 -> everything it shows (plain ASCII and the degree sign)
    POST /api/office/action          {"what": "lamp", "lamp": "Desk Lamp", "on": true}  (the office's)
                                     {"what": "room", "room": "Kitchen", "on": false}  (a room's lamps)
                                     {"what": "tv", "on": true}   (on: shows the dashboard)
                                     {"what": "all_off"}          (the office's lamps and TV)
                                     {"what": "heating", "action": "target", "target": 20}
                                         (action: target | boost (minutes) | cancel_boost)
                                     {"what": "flash"}            (the light strip: Focus is over)
                                  -> the same as GET, after the change
    GET  /api/office/doorbell.raw    -> the doorbell's latest picture, 320x240 RGB565 (little-endian)

    office_panel:        (config.yaml, top level; all optional)
      room: Office       # its lamps, temperature, presence and TV (the room's `tv:` under lights)
      flash: Desk Strip Light  # flashed when Focus ends (default: the room's lamp with "strip" in its name)

It signs in with OFFICE_TOKEN from the Pi's .env (`Authorization: Bearer <key>`), or the admin
password from a browser.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import secrets
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from . import demo
from .admin import require_admin
from .bedside import POSIX_TZ, alerts, events, heating, lights, plain, prayers

log = logging.getLogger(__name__)

PIC_W, PIC_H = 320, 240
RAIN_HOURS = 6  # how far ahead "rain at 15:00" looks
RAIN_POP = 40  # % chance that counts as rain coming
MAX_EVENTS = 4  # on Home
DAY_EVENTS = 14  # today's and tomorrow's, on Day
TITLE_CHARS = 36
HOURS = 8


def require_device(request: Request) -> None:
    token = os.environ.get("OFFICE_TOKEN", "")
    header = request.headers.get("authorization", "")
    if token and header.lower().startswith("bearer ") and secrets.compare_digest(header[7:].strip().encode(), token.encode()):
        return
    require_admin(request)


router = APIRouter(prefix="/api/office", tags=["office"], dependencies=[Depends(require_device)])


def _data(hub: Any, pid: str) -> dict[str, Any]:
    return ((hub.get(pid) or {}).get("data")) or {}


def room_name(hub: Any) -> str:
    return (hub.config.raw.get("office_panel") or {}).get("room") or "Office"


def weather_icon(code: int | None, is_day: bool = True) -> str:
    if code is None:
        return "cloud"
    if code == 0:
        return "sun" if is_day else "moon"
    if code in (1, 2):
        return "cloud_sun" if is_day else "cloud_moon"
    if code == 3:
        return "cloud"
    if code in (45, 48):
        return "fog"
    if 71 <= code <= 77 or code in (85, 86):
        return "snow"
    if code >= 95:
        return "storm"
    return "rain"


def outside(hub: Any, now: datetime) -> dict[str, Any] | None:
    w = _data(hub, "weather")
    cur = w.get("current") or {}
    if cur.get("temp") is None:
        return None
    rain = _data(hub, "rain")
    raining = bool(rain.get("raining")) and not rain.get("wet_sensor")
    # The next hour with a good chance of rain, in the next few hours.
    coming = None
    for h in w.get("hourly") or []:
        try:
            at = datetime.fromisoformat(h["time"]).replace(tzinfo=now.tzinfo)
        except (KeyError, ValueError):
            continue
        if at + timedelta(hours=1) <= now or at > now + timedelta(hours=RAIN_HOURS):
            continue
        if (h.get("pop") or 0) >= RAIN_POP:
            coming = {"at": "now" if at <= now else at.strftime("%H:%M"), "pop": h["pop"]}
            break
    if raining:
        rain_text = "Raining now"
    elif coming:
        rain_text = f"Rain likely {'now' if coming['at'] == 'now' else 'from ' + coming['at']}, {coming['pop']}%"
    else:
        rain_text = f"Dry for the next {RAIN_HOURS} h"
    return {
        "temp": round(cur["temp"]),
        "feels": round(cur["feels_like"]) if cur.get("feels_like") is not None else None,
        "icon": "rain" if raining else weather_icon(cur.get("code"), cur.get("is_day", True)),
        "rain": rain_text,
        "wet": raining or bool(coming),
    }


def hours(hub: Any, now: datetime) -> list[dict[str, Any]]:
    """The weather hour by hour, from this hour."""
    out = []
    for h in (_data(hub, "weather").get("hourly") or []):
        try:
            at = datetime.fromisoformat(h["time"]).replace(tzinfo=now.tzinfo)
        except (KeyError, ValueError):
            continue
        if at + timedelta(hours=1) <= now:
            continue
        out.append({"h": at.strftime("%H"), "icon": weather_icon(h.get("code"), h.get("is_day", True)), "temp": round(h["temp"]), "pop": h.get("pop") or 0})
        if len(out) >= HOURS:
            break
    return out


def appliances(hub: Any, now: float, tz: ZoneInfo) -> list[dict[str, Any]]:
    """One line each: running since, finished at, or a top-up due."""
    out = []
    at = lambda t: datetime.fromtimestamp(t, tz).strftime("%H:%M")  # noqa: E731
    for a in _data(hub, "zigbee").get("appliances") or []:
        sup = a.get("supplies") or {}
        due = [("salt" if d == "salt" else "rinse aid") for d in sup.get("due") or []]
        if a.get("state") == "running":
            text, tone = f"running since {at(a['since'])}", "on"
        elif a.get("state") == "finished":
            text, tone = f"finished at {at((a.get('last') or {}).get('end') or a['since'])}", "done"
        elif due or sup.get("low"):
            text, tone = " and ".join(due) + " due" if due else f"{sup.get('tablets')} tablets left", "warn"
        else:
            last = a.get("last") or {}
            text, tone = (f"ran {datetime.fromtimestamp(last['end'], tz).strftime('%a %H:%M')}" if last.get("end") else "idle"), "idle"
        out.append({"name": plain(a["name"], 20), "text": plain(text, 30), "tone": tone})
    return out


def door(hub: Any, now: float, tz: ZoneInfo) -> dict[str, Any] | None:
    bells = _data(hub, "ring").get("doorbells") or []
    if not bells:
        return None
    b = bells[0]
    evs = b.get("events") or []
    # The last press: its recent events are mostly motion, so from the log of them all.
    rang = next((e["at"] for e in evs if e.get("kind") == "ding"), None) or last_ding()
    drive = b.get("drive")
    car = None
    if drive:
        cars = drive.get("cars") or []
        car = (" and ".join(cars) + " on the drive" if cars else "Nothing on the drive") + f" (as of {datetime.fromtimestamp(drive['at'], tz).strftime('%H:%M')})"
    return {
        "events": [{"kind": e["kind"], "at": datetime.fromtimestamp(e["at"], tz).strftime("%H:%M"), "today": datetime.fromtimestamp(e["at"], tz).date() == datetime.fromtimestamp(now, tz).date()} for e in evs[:6]],
        "last_ring": ago(now - rang) if rang else None,
        "battery": b.get("battery"),
        "car": plain(car, 60) if car else None,
    }


def last_ding() -> float | None:
    from ..providers.ring import EVENTS_LOG

    if not EVENTS_LOG.exists():
        return None
    for line in reversed(EVENTS_LOG.read_text().splitlines()[-2000:]):
        if '"ding"' in line:
            try:
                return float(json.loads(line)["t"])
            except (ValueError, KeyError):
                continue
    return None


def ago(s: float) -> str:
    if s < 90:
        return "just now"
    if s < 3600:
        return f"{round(s / 60)} min ago"
    if s < 86400:
        return f"{round(s / 3600)} h ago"
    return f"{round(s / 86400)} days ago"


def office_room(hub: Any) -> dict[str, Any]:
    name = room_name(hub)
    z = next((r for r in _data(hub, "zigbee").get("rooms") or [] if r.get("name") == name), None) or {}
    lr = next((r for r in _data(hub, "lights").get("rooms") or [] if r.get("name") == name), None) or {}
    return {
        "name": plain(name),
        "temp": z.get("temperature") if not z.get("stale") else None,
        "humidity": round(z["humidity"]) if z.get("humidity") is not None and not z.get("stale") else None,
        "present": bool(lr.get("occupied")),
        "lamps": [{"name": plain(l["name"], 16), "on": bool(l.get("on")), "error": bool(l.get("error"))} for l in lr.get("lamps") or []],
    }


def office_tv(hub: Any) -> tuple[Any, str, dict[str, Any]] | None:
    """(the tv provider, its id, its record) for the office room's `tv:`."""
    lights = hub.providers.get("lights")
    if not lights:
        return None
    room = next((r for r in lights.rooms() if r["name"] == room_name(hub)), None)
    t = lights.tv_settings(room) if room else None
    return lights.tv_found(t) if t else None


def tv(hub: Any) -> dict[str, Any] | None:
    found = office_tv(hub)
    if not found:
        return None
    _, tv_id, _ = found
    rec = next((t for t in _data(hub, "tv").get("tvs") or [] if t.get("id") == tv_id), None) or {}
    return {"on": bool(rec.get("on")), "dashboard": bool(rec.get("dashboard"))}


def music(hub: Any) -> dict[str, Any] | None:
    for a in _data(hub, "spotify").get("accounts") or []:
        n = a.get("now") or {}
        if n.get("title") and n.get("playing"):
            return {"title": plain(n["title"], 40), "by": plain(n.get("by"), 32), "room": plain(n.get("room") or n.get("device"), 20)}
    return None


def people(hub: Any) -> list[dict[str, Any]]:
    rooms = {p["id"]: p["room"] for p in _data(hub, "ble").get("people") or [] if p.get("room")}
    out = []
    for p in _data(hub, "presence").get("people") or []:
        home = bool(p.get("home"))
        out.append({"name": plain(p.get("name"), 12), "home": home, **({"room": plain(rooms[p["id"]], 16)} if home and rooms.get(p.get("id")) else {})})
    return out


def doorbell_at(hub: Any) -> int:
    for b in _data(hub, "ring").get("doorbells") or []:
        if b.get("image"):
            return int(b["image"].get("at") or 0)
    return 0


def snapshot(request: Request) -> dict[str, Any]:
    hub = demo.view(request.app.state.hub)
    tzname = hub.config.location.get("timezone", "Europe/London")
    tz = ZoneInfo(tzname)
    now = datetime.now(tz)
    p = prayers(hub, now)
    evs = events(hub, now, tz, DAY_EVENTS, TITLE_CHARS)
    h = heating(hub)
    assistant = _data(hub, "heating")
    return {
        "t": time.time(),
        "tz": POSIX_TZ.get(tzname, "GMT0"),
        "room": office_room(hub),
        "outside": outside(hub, now),
        "prayer": p["next"] if p else None,
        "events": evs[:MAX_EVENTS],
        "day": {"today": [e for e in evs if e["day"] == "Today"], "tomorrow": [e for e in evs if e["day"] == "Tomorrow"]},
        "prayers": [{"name": x["name"], "start": x["start"]} for x in (p["today"] if p else []) if x["name"].lower() != "sunrise"],
        "hours": hours(hub, now),
        "heating": h | {"status": plain(assistant.get("status"), 60) if assistant.get("mode") not in (None, "off") else None} if h else None,
        "rooms": [{"room": r["room"], "on": r["on"]} for r in lights(hub)],
        "appliances": appliances(hub, time.time(), tz),
        "door": door(hub, time.time(), tz),
        "tv": tv(hub),
        "music": music(hub),
        "people": people(hub),
        "alerts": alerts(hub, time.time()),
        "doorbell_at": doorbell_at(hub),
    }


def _in_background(coro: Any) -> None:
    """Switching the TV on waits for it to start (up to a minute), longer than the panel waits."""

    def done(t: asyncio.Task) -> None:
        if not t.cancelled() and t.exception():
            log.warning("office panel: the TV: %s", t.exception())

    asyncio.get_running_loop().create_task(coro).add_done_callback(done)


@router.get("")
def office(request: Request):
    return snapshot(request)


class Action(BaseModel):
    what: str  # lamp | room | tv | all_off | heating | flash
    lamp: str | None = None
    room: str | None = None
    on: bool | None = None
    action: str | None = None
    target: float | None = None
    minutes: int | None = None


@router.post("/action")
async def action(body: Action, request: Request):
    from ..providers.lights import RoomBody, change_room

    hub = request.app.state.hub
    request.state.where = "the office panel"
    room = room_name(hub)
    if body.what == "lamp":
        if body.on is None:
            raise HTTPException(400, "on: true or false")
        await change_room(room, RoomBody(on=body.on, lamp=body.lamp), request)
    elif body.what == "tv":
        found = office_tv(hub)
        if not found:
            raise HTTPException(404, "No TV for the office (the room's tv: under lights)")
        tvp, tv_id, _ = found
        _in_background(tvp.run(tv_id, "show" if body.on else "off", request))
    elif body.what == "all_off":
        await change_room(room, RoomBody(on=False), request)
        t = tv(hub)
        found = office_tv(hub)
        if t and t["on"] and found:
            tvp, tv_id, _ = found
            _in_background(tvp.run(tv_id, "off", request))
    elif body.what == "room":
        if not body.room or body.on is None:
            raise HTTPException(400, "Which room, and on or off?")
        await change_room(body.room, RoomBody(on=body.on), request)
    elif body.what == "heating":
        from ..providers.hive import ZoneChange, change_zone

        h = heating(hub)
        if h is None:
            raise HTTPException(404, "No thermostat")
        if body.action not in ("target", "boost", "cancel_boost"):
            raise HTTPException(400, "action: target, boost or cancel_boost")
        await change_zone(h["zone"], ZoneChange(action=body.action, target=body.target, minutes=body.minutes), request)
    elif body.what == "flash":
        _in_background(flash(hub, room, request))
    else:
        raise HTTPException(400, "what: lamp, room, tv, all_off, heating or flash")
    return snapshot(request)


async def flash(hub: Any, room: str, request: Request) -> None:
    """Focus is over: the light strip off and on twice (or on and off, if it was off), then as it was."""
    from ..providers.lights import RoomBody, change_room

    r = office_room(hub)
    name = (hub.config.raw.get("office_panel") or {}).get("flash") or next((l["name"] for l in r["lamps"] if "strip" in l["name"].lower()), None)
    lamp = next((l for l in r["lamps"] if l["name"] == plain(name, 16)), None) if name else None
    if not lamp:
        return
    was = lamp["on"]
    request.state.where = "the office panel's Focus timer"
    for on in (not was, was, not was, was):
        await change_room(room, RoomBody(on=on, lamp=name), request)
        await asyncio.sleep(0.8)


@router.get("/doorbell.raw")
def doorbell_picture(request: Request):
    """The latest doorbell picture, cropped and scaled to 320x240, as RGB565 the panel draws as is."""
    from PIL import Image

    from ..providers.ring import IMAGES, latest_image

    hub = request.app.state.hub
    bells = _data(hub, "ring").get("doorbells") or []
    img = latest_image(bells[0]["id"]) if bells and not demo.on() else None  # (demo mode: no pictures of the street)
    if not img:
        raise HTTPException(404, "No doorbell picture yet")
    path = IMAGES / img["url"].rsplit("/", 1)[-1]
    im = Image.open(path).convert("RGB")
    # Fill 4:3, cropping the sides of a wider picture.
    w, h = im.size
    want = PIC_W / PIC_H
    if w / h > want:
        nw = int(h * want)
        im = im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
    elif w / h < want:
        nh = int(w / want)
        im = im.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))
    im = im.resize((PIC_W, PIC_H), Image.LANCZOS)
    out = io.BytesIO()
    px = im.tobytes()
    buf = bytearray(PIC_W * PIC_H * 2)
    for i in range(PIC_W * PIC_H):
        r, g, b = px[i * 3], px[i * 3 + 1], px[i * 3 + 2]
        v = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
        buf[i * 2] = v & 0xFF
        buf[i * 2 + 1] = v >> 8
    out.write(buf)
    return Response(out.getvalue(), media_type="application/octet-stream", headers={"X-Picture-At": str(img["at"])})
