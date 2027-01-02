"""The car display: a CYD in the car, on a phone's hotspot, showing the DOS dashboard's stream as it happens.

The car isn't on the home network or the tailnet (an ESP32 can't run Tailscale, and a phone's
hotspot doesn't carry the phone's Tailscale), so it reaches the Pi over the internet, through
Tailscale Funnel. Funnel is set up for this one address only, on its own port (8443), so the
rest of the dashboard stays tailnet-only on 443:

    sudo tailscale funnel --bg --https=8443 --set-path=/car http://127.0.0.1:80/api/car

    -> https://<the Pi's name>.<your tailnet>.ts.net:8443/car   (the car display's address)

And in app.py, anything Funnel brings in for another path is refused, in case it's ever set up
wider than that.

It's off unless it's switched on on the admin page ("Car display"): while it's off, /api/car
answers 404 to everyone, as if there were nothing there. It can be switched on for a few hours,
and goes off by itself after. It needs its own key, CAR_TOKEN in the Pi's .env
(`Authorization: Bearer <key>`); wrong keys also get 404, and after 20 in 10 minutes every key
does, for 10 minutes.

    GET /api/car?v=<what it has>  ->  {"v", "house", "alarm", "events": [{"w", "c", "x", "a"?, "r"?}, ...]}
                                       or {"v", "same": 1} when nothing's changed (it asks every 15 s
                                       over mobile data)
    POST /api/car?v=...  {"live"?: {...}, "trip"?: {...}}  ->  the same, plus "got": the trip's id
                                       (the car's OBD readings and finished trips: providers/trips.py)
    GET /api/car/settings, PUT /api/car/settings {"on": bool, "hours"?: n}   (admin)

Switched off, the car's trips are still taken from the home Wi-Fi (never over Funnel): the answer is
then {"off": 1, "got"?: id}, and the display shows it's switched off as before. So trips reach the
Pi once the car's back on the drive, without the house's stream being open to the internet.

The lines are the DOS dashboard's (core/stream.py, as on the office TV; since 27 Dec 2026, before
that the logbook's). w is when ("14:02", or "Mon 21:10" before today; "" for a new day's line), c
the line's kind (GOAL, PEOPLE, TFL...), x the text (plain ASCII, the CYD's fonts have no accents or
dashes), a = 1 for an alert (red), 2 a warning (amber), r its ASCII art (stream.art: a picture's
name, or a word in big letters). Newest first.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import time
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from . import demo, logbook, stream
from .admin import admin
from .config import DATA_DIR
from .storage import load_json, save_private_json

log = logging.getLogger(__name__)

SETTINGS_PATH = DATA_DIR / "car.json"
WIFI_PATH = DATA_DIR / "car_wifi.jsonl"  # the display's Wi-Fi drop record (wifi_record), newest last
WIFI_KEEP = 300

# The ESP32 Wi-Fi driver's reasons for letting go, the ones that come up
WIFI_REASONS = {
    2: "its login expired", 3: "the network said goodbye", 4: "idle too long", 6: "not logged in",
    7: "not joined", 15: "the password handshake timed out", 200: "lost the signal (no beacon)",
    201: "network gone", 202: "password refused", 203: "join refused", 204: "handshake timed out",
    205: "connection failed",
}
# esp_reset_reason()
STARTS = {1: "power on", 3: "a restart", 4: "a crash", 5: "a hang", 6: "a hang", 7: "a hang", 9: "a power dip"}
# HTTPClient's own (negative) codes
HTTP_ERRORS = {-1: "couldn't connect", -2: "send failed", -3: "send failed", -4: "not connected",
               -5: "connection lost", -6: "no stream", -8: "too little memory", -11: "timed out"}


def wifi_words(e: dict[str, Any]) -> str:
    k, r = e.get("k"), int(e.get("r") or 0)
    if k == "dropped":
        what = f"the Wi-Fi let go: {WIFI_REASONS.get(r, f'reason {r}')}"
    elif k == "no Pi":
        what = "on the Wi-Fi, but no answer from the Pi for 45 s"
    elif k == "ask failed":
        what = f"an ask failed with the Wi-Fi up: {HTTP_ERRORS.get(r, f'HTTP {r}')}"
    elif k == "start":
        what = f"started ({STARTS.get(r, f'reason {r}')})"
    else:
        what = f"{k} {r}"
    net = f" on {e['net']}" if e.get("net") else ""
    rssi = f", signal {e['rssi']} dBm" if e.get("rssi") else ""
    return what + net + rssi


def wifi_record(items: list[Any]) -> int:
    """The display's Wi-Fi drop record: logged and kept. Returns how many it took (the display then
    forgets them)."""
    got = []
    for e in items[:20]:
        if not isinstance(e, dict):
            continue
        e = {k: e.get(k) for k in ("t", "up", "k", "net", "r", "rssi")}
        e["words"] = wifi_words(e)
        e["got"] = round(time.time())
        when = datetime.fromtimestamp(e["t"]).strftime("%d %b %H:%M:%S") if e.get("t") else f"{e.get('up')} s after starting"
        log.info("car: Wi-Fi record %s: %s", when, e["words"])
        got.append(e)
    if got:
        try:
            old = WIFI_PATH.read_text().splitlines()[-WIFI_KEEP:] if WIFI_PATH.exists() else []
            WIFI_PATH.write_text("\n".join(old + [json.dumps(g) for g in got]) + "\n")
        except OSError as err:
            log.warning("car: couldn't keep the Wi-Fi record: %s", err)
    return len(items[:20])


def wifi_recent(n: int = 10) -> list[dict[str, Any]]:
    try:
        return [json.loads(l) for l in WIFI_PATH.read_text().splitlines()[-n:]]
    except (OSError, ValueError):
        return []
EVENTS = 30  # how many it's sent
HOURS = 24  # from how far back
TEXT_MAX = 110  # characters: the screen shows two lines of the newest, one of the rest
CACHE_S = 10  # the logbook is read from files: not more often than this
FAILURES_ALLOWED = 20
FAILURES_WINDOW = 600
ALERT_ICONS = {"door", "face", "alarm", "siren"}

router = APIRouter(prefix="/api/car", tags=["car"])

_failures: list[float] = []
_cache: dict[str, Any] = {"at": 0.0, "body": None}
_seen: dict[str, Any] = {}  # when the display last asked, and how (home Wi-Fi or the internet)


def settings() -> dict[str, Any]:
    s = load_json(SETTINGS_PATH) or {}
    if s.get("on") and s.get("until") and time.time() > s["until"]:  # its hours are up
        s = {"on": False, "changed": s["until"], "why": "its time was up"}
        save_private_json(SETTINGS_PATH, s)
        logbook.record("security", "Car display switched off (its time was up)", icon="car")
    return s


def enabled() -> bool:
    return bool(settings().get("on"))


def _refuse() -> HTTPException:
    return HTTPException(404, "Not Found")


def require_car(request: Request, off_ok: bool = False) -> None:
    """The car's key, and only while it's switched on (off_ok: or at home). Everything else gets 404."""
    now = time.time()
    _failures[:] = [t for t in _failures if now - t < FAILURES_WINDOW]
    token = os.environ.get("CAR_TOKEN", "")
    header = request.headers.get("authorization", "")
    given = header[7:].strip() if header.lower().startswith("bearer ") else ""
    at_home = not request.headers.get("tailscale-funnel-request")
    if len(_failures) >= FAILURES_ALLOWED or not token or not (enabled() or (off_ok and at_home)):
        raise _refuse()
    if not secrets.compare_digest(given.encode(), token.encode()):
        _failures.append(now)
        log.warning("car: wrong key from %s", "the internet" if request.headers.get("tailscale-funnel-request") else request.client.host if request.client else "?")
        raise _refuse()


def plain(text: Any) -> str:
    """'Sailor Song – Gigi Perez', '18.0°', curly quotes -> plain ASCII for the CYD's fonts."""
    import unicodedata

    t = str(text or "").translate({0x2013: "-", 0x2014: "-", 0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"', 0x2192: "->", 0xB0: "C", 0x2026: "..."})
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()
    t = " ".join(t.split())
    return t if len(t) <= TEXT_MAX else t[: TEXT_MAX - 3].rstrip() + "..."


def when(t: float, today: str) -> str:
    d = datetime.fromtimestamp(t)
    return d.strftime("%H:%M") if d.strftime("%Y-%m-%d") == today else d.strftime("%a %H:%M")


_lines_cache: dict[tuple[int, bool], tuple[float, list[dict[str, Any]]]] = {}


def log_lines(hub: Any, n: int = EVENTS, spell_ends: bool = True) -> list[dict[str, Any]]:
    """The logbook's newest n lines (from the last HOURS), newest first, as the CYDs show them:
    {"w": when, "c": category, "x": plain text, "a": 1 for the door, the alarm or a critical
    warning, 2 for a warning (alerts.py logs them)}. Read from the
    files at most every CACHE_S. spell_ends adds "(to 14:20)" to a spell of movement; the bedside
    display leaves it off, so a spell that goes on doesn't look like a new line."""
    key = (n, spell_ends)
    hit = _lines_cache.get(key)
    if hit and time.time() - hit[0] < CACHE_S:
        return hit[1]
    now = time.time()
    today = datetime.now().strftime("%Y-%m-%d")
    out = []
    for e in logbook.events(hub, now - HOURS * 3600)[:n]:
        text = e.get("text", "")
        if spell_ends and e.get("until") and e["until"] - e["t"] >= 60:
            text += f" (to {datetime.fromtimestamp(e['until']).strftime('%H:%M')})"
        item: dict[str, Any] = {"w": when(e["t"], today), "c": e.get("cat", ""), "x": plain(text)}
        if e.get("cat") == "security" and (e.get("icon", "") in ALERT_ICONS or "alarm" in text.lower()):
            item["a"] = 1
        elif e.get("cat") == "warnings" and e.get("icon") in ("warn", "siren"):
            item["a"] = 1 if e["icon"] == "siren" else 2  # a critical one red, a warning amber
        out.append(item)
    _lines_cache[key] = (now, out)
    return out


def stream_lines(n: int = EVENTS) -> list[dict[str, Any]]:
    """The DOS dashboard's newest n lines (core/stream.py, from the last HOURS), newest first:
    {"w": when ("" for a new day's line), "c": its kind (GOAL, PEOPLE...), "x": plain text,
    "a": 1 for an alert (red), 2 for a warning (amber), "r": its art (stream.art), if any}."""
    now = time.time()
    today = datetime.now().strftime("%Y-%m-%d")
    out = []
    for l in reversed(stream.after(0)):
        if len(out) >= n or l["t"] < now - HOURS * 3600:
            break
        item: dict[str, Any] = {"w": "" if l["kind"] == "DATE" else when(l["t"], today), "c": l["kind"], "x": plain(l["text"])}
        if l.get("level") in ("alert", "warn"):
            item["a"] = 1 if l["level"] == "alert" else 2
        if r := stream.art(l):
            item["r"] = r
        out.append(item)
    return out


def feed(hub: Any) -> dict[str, Any]:
    """What the car display shows: the DOS dashboard's stream (as on the office TV), the alarm,
    and whether the house is armed."""
    events = stream_lines()

    house, alarm = None, None
    sec = hub.providers.get("security")
    if sec:
        p = sec.public()
        house = "Night mode" if p["night"] else "Armed" if p["armed"] else "Disarmed"
        if p.get("siren"):
            alarm = plain(f"ALARM: movement, {p['siren'].get('source') or 'in the house'}")
        elif p.get("pending"):
            alarm = plain(f"Movement: {p['pending'].get('source', '')}, alarm soon unless disarmed")
    body = {"house": house, "alarm": alarm, "events": events}
    body["v"] = hashlib.sha1(json.dumps(body, sort_keys=True).encode()).hexdigest()[:12]
    return body


@router.get("")
def car(request: Request, v: str = ""):
    require_car(request)
    _seen.update(t=time.time(), via="the internet" if request.headers.get("tailscale-funnel-request") else "home Wi-Fi")
    if time.time() - _cache["at"] > CACHE_S or _cache["body"] is None:
        _cache.update(at=time.time(), body=feed(demo.view(request.app.state.hub)))
    body = _cache["body"]
    return {"v": body["v"], "same": 1} if v == body["v"] else body


class CarPost(BaseModel):
    live: dict[str, Any] | None = None  # the car's readings now (OBD)
    trip: dict[str, Any] | None = None  # a finished trip
    wifi: list[Any] | None = None  # the display's Wi-Fi drop record (wifi_record)


@router.post("")
def car_post(body: CarPost, request: Request, v: str = ""):
    """The usual ask, with the car's readings and a finished trip (providers/trips.py)."""
    require_car(request, off_ok=True)
    from ..providers import trips

    p = trips.provider()
    got, extra = None, {}
    if p:
        if body.live:
            # the car's fuel (older cars don't say), its range per 1% of fuel, the cheapest near home when low
            extra.update(p.for_display(p.live(body.live)))
        if body.trip:
            got = p.add_trip(body.trip)
    if got:
        extra["got"] = got
    if body.wifi:
        extra["wifi_got"] = wifi_record(body.wifi)
    if not enabled():  # at home, switched off: the trip's taken, nothing else is said
        return {"off": 1, **extra}
    return {**car(request, v), **extra}


class CarSettings(BaseModel):
    on: bool
    hours: float | None = None  # on for this long, then off by itself


@router.get("/settings", dependencies=admin)
def get_settings():
    return {**settings(), "token_set": bool(os.environ.get("CAR_TOKEN")), "seen": _seen.get("t"), "seen_via": _seen.get("via"), "wifi": wifi_recent()}


@router.put("/settings", dependencies=admin)
def put_settings(body: CarSettings):
    hours = max(0.5, min(body.hours, 72)) if body.on and body.hours else None
    s = {"on": body.on, "changed": time.time(), "until": time.time() + hours * 3600 if hours else None}
    save_private_json(SETTINGS_PATH, s)
    _cache["body"] = None
    what = f"on for {hours:g} hours" if hours else "on" if body.on else "off"
    logbook.record("security", f"Car display switched {what}", icon="car")
    log.info("car: switched %s", what)
    return get_settings()
