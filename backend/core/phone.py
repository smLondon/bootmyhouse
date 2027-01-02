"""The phone page (/phone): the house at a glance and its main controls, sized
for a phone and reachable away from home over Tailscale.

It signs in once with the admin password and keeps a cookie for a year
(admin.py), rather than the browser's password box. The page itself holds
nothing private; everything comes from GET /api/phone, and its buttons use
the same endpoints as the admin page (away mode, the thermostat, the TV,
the dishwasher's supplies) plus "say something on the Echo" here.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, Response as PlainResponse
from pydantic import BaseModel

from . import demo, voicemonkey
from .admin import SESSION_COOKIE, admin, locked_out, session_value, wrong_password
from .config import ROOT

router = APIRouter(tags=["phone"])

COOKIE_DAYS = 365


PAGE_DIR = ROOT / "backend" / "phone"

# Chrome installs the page as an app (rather than a shortcut) only over HTTPS,
# with this manifest, its icons, and a service worker: see the README.
MANIFEST = {
    "name": "Home",
    "short_name": "Home",
    "description": "The house at a glance: away mode, heating, who's home",
    "start_url": "/phone",
    "scope": "/phone",
    "display": "standalone",
    "background_color": "#0b0f17",
    "theme_color": "#0b0f17",
    "icons": [{"src": f"/phone/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png", "purpose": "any maskable"} for n in (192, 512)],
}
# Does nothing but exist: the page always loads fresh from the Pi.
SERVICE_WORKER = "self.addEventListener('fetch', () => {});\n"


@router.get("/phone")
def phone_page():
    return FileResponse(PAGE_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@router.get("/phone/rooms")
def rooms_walk_page():
    """Recording what each room sounds like to the Bluetooth listeners (providers/ble.py: the walk)."""
    return FileResponse(PAGE_DIR / "rooms.html", headers={"Cache-Control": "no-cache"})


@router.get("/home")
def home_page():
    """The other phone page: the same data and buttons, laid out as a smart-home app (rooms, a
    cutaway of the house, swipe to arm)."""
    return FileResponse(PAGE_DIR / "home.html", headers={"Cache-Control": "no-cache"})


@router.get("/ipad")
def ipad_page():
    """The old iPad's own page (an iPad 4: iOS 10.3, Safari 10.1, 1024x768): the day and the house's
    buttons, in plain old JavaScript (no build) for its browser. Same data, buttons and sign-in as
    the phone page."""
    return FileResponse(PAGE_DIR / "ipad.html", headers={"Cache-Control": "no-cache"})


ROOM_PHOTOS = ROOT / "data" / "rooms"


@router.get("/api/phone/rooms", dependencies=admin)
def room_photos():
    """Which rooms have a photo: data/rooms/<room id>.jpg (ids as in the House screen's layout.ts)."""
    return {"photos": sorted(f.stem for f in ROOM_PHOTOS.glob("*.jpg"))} if ROOM_PHOTOS.is_dir() else {"photos": []}


@router.get("/api/phone/rooms/{room}.jpg", dependencies=admin)
def room_photo(room: str):
    f = ROOM_PHOTOS / f"{room}.jpg"
    if not room.replace("-", "").isalnum() or not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, headers={"Cache-Control": "private, max-age=3600"})


@router.get("/phone.webmanifest")
def manifest():
    return JSONResponse(MANIFEST, media_type="application/manifest+json")


@router.get("/phone-sw.js")
def service_worker():
    return PlainResponse(SERVICE_WORKER, media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@router.get("/phone/icon-{size}.png")
def icon(size: int):
    if size not in (192, 512):
        raise HTTPException(404)
    return FileResponse(PAGE_DIR / f"icon-{size}.png", headers={"Cache-Control": "max-age=86400"})


class Login(BaseModel):
    password: str


def _boiler() -> dict[str, Any] | None:
    from . import boiler

    try:
        return boiler.summary()
    except Exception:
        return None


def _boilercam(hub: Any) -> dict[str, Any] | None:
    from . import boilercam

    try:
        return boilercam.summary(hub)
    except Exception:
        return None


@router.post("/api/phone/login")
async def login(body: Login, request: Request, response: Response):
    password = os.environ.get("ADMIN_PASSWORD", "")
    if not password:
        raise HTTPException(403, "Set ADMIN_PASSWORD in the Pi's .env first")
    if locked_out():
        raise HTTPException(429, "Too many wrong passwords: try again in 10 minutes")
    if not secrets.compare_digest(body.password.encode(), password.encode()):
        wrong_password()
        await asyncio.sleep(1)
        raise HTTPException(401, "That's not the password")
    response.set_cookie(
        SESSION_COOKIE,
        session_value(password),
        max_age=COOKIE_DAYS * 86400,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
    )
    return {"ok": True}


@router.post("/api/phone/logout")
def logout(response: Response):
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


def _data(hub: Any, pid: str) -> dict[str, Any]:
    return ((hub.get(pid) or {}).get("data")) or {}


def with_rooms(hub: Any, people: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Which room each person's in, from Bluetooth (backend/providers/ble.py), if known."""
    rooms = {p["id"]: p["room"] for p in _data(hub, "ble").get("people") or [] if p.get("room")}
    return [{**p, "room": rooms.get(p.get("id"))} if p.get("home") and rooms.get(p.get("id")) else p for p in people]



def _athaan(hub: Any) -> dict[str, Any] | None:
    from ..providers.speaker import athaan_card

    return athaan_card(hub)


def _goal(hub: Any) -> dict[str, Any] | None:
    from ..providers.goals import fresh_goal

    return fresh_goal(hub)

@router.get("/api/phone", dependencies=admin)
def summary(request: Request):
    """Everything the phone page shows, in one go."""
    hub = demo.view(request.app.state.hub)
    sec = hub.providers.get("security")
    blink, ring = _data(hub, "blink"), _data(hub, "ring")
    weather = _data(hub, "weather").get("current") or {}
    heating = _data(hub, "heating")
    bells = ring.get("doorbells") or []
    return {
        "now": time.time(),
        "house": hub.config.location.get("house") or "Home",
        "away": sec.public() if sec else None,
        "cameras": {"status": blink.get("status"), "armed": blink.get("armed"), "events": [e for e in blink.get("events", []) if e.get("kind") == "motion"][:5], "list": blink.get("cameras", [])}
        if blink
        else None,
        "people": with_rooms(hub, _data(hub, "presence").get("people", [])),
        "presence_ok": _data(hub, "presence").get("ok", True),
        "thermostats": [z for z in _data(hub, "hive").get("zones", []) if z.get("online")],
        "assistant": {"mode": heating.get("mode"), "status": heating.get("status")} if heating else None,
        "boiler": _boiler(),
        "boilercam": _boilercam(hub),
        "rooms": _data(hub, "zigbee").get("rooms", []),
        "appliances": _data(hub, "zigbee").get("appliances", []),
        "outside": {"temp": weather.get("temp"), "feels_like": weather.get("feels_like"), "code": weather.get("code"), "is_day": weather.get("is_day")}
        if weather
        else None,
        "doorbell": {"name": bells[0].get("name"), "battery": bells[0].get("battery"), "image": bells[0].get("image"), "drive": bells[0].get("drive"), "events": bells[0].get("events", [])[:3]}
        if bells
        else None,
        "bike": _data(hub, "bike") or None,
        "tvs": [
            {k: t.get(k) for k in ("id", "name", "kind", "on", "can_wake", "can_power", "playing", "dashboard", "view")} for t in _data(hub, "tv").get("tvs", [])
        ],
        "echo": _echo(hub) is not None,
        "lights": _data(hub, "lights").get("rooms", []),
        "alerts": _data(hub, "alerts").get("alerts", []),  # the iPad's banners and sounds
        "goal": _goal(hub),  # an Arsenal goal in the last 2 minutes: the iPad's "GOAL!" card
        "athaan": _athaan(hub),  # the athaan's card while it's on (3 minutes): the iPad shows it too
        "rain": _data(hub, "rain") or None,
        "hold": hub.providers["room_hold"].public() if "room_hold" in hub.providers else None,
        "music": [
            {k: a["now"].get(k) for k in ("title", "by", "art", "device", "room", "playing", "progress_ms", "duration_ms", "at")} | {"account": a.get("name")}
            for a in _data(hub, "spotify").get("accounts", [])
            if a.get("now") and a["now"].get("title")
        ],
    }


@router.get("/api/phone/today", dependencies=admin)
def today(request: Request):
    """The Today tab: the day at a glance (the kitchen screen's: events, what not to forget,
    clashes, parcels), the weather for the day and the prayer times. Fetched when the tab is
    opened, not with every poll."""
    hub = demo.view(request.app.state.hub)
    w = _data(hub, "weather")
    return {
        "now": time.time(),
        "today": _data(hub, "today") or None,
        "weather": {
            "current": w.get("current"),
            "today": w.get("today"),
            "hourly": (w.get("hourly") or [])[:30],
            "daily": (w.get("daily") or [])[:2],
        }
        if w
        else None,
        "prayer": {"source": _data(hub, "prayer").get("source"), "days": (_data(hub, "prayer").get("days") or [])[:2]} if _data(hub, "prayer") else None,
    }


def _echo(hub: Any) -> Any:
    """The morning briefing, whose Voice Monkey token and Echo the page speaks through."""
    b = hub.providers.get("briefing")
    return b if b and b.settings.get("token") and b.settings.get("device") else None


class Say(BaseModel):
    text: str


@router.post("/api/phone/say", dependencies=admin)
async def say(body: Say, request: Request):
    """Say something on the Echo (the briefing's one), e.g. "Dinner's ready"."""
    b = _echo(request.app.state.hub)
    text = body.text.strip()
    if b is None:
        raise HTTPException(404, "No Echo set up (the briefing's token and device in config.yaml)")
    if not 0 < len(text) <= 300:
        raise HTTPException(400, "Up to 300 characters")
    try:
        await voicemonkey.announce(b.http, b.settings["token"], b.settings["device"], text, voice=b.settings.get("voice"))
    except RuntimeError as e:
        raise HTTPException(502, str(e))
    return {"ok": True}
