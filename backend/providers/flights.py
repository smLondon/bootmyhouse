"""Flight radar: the planes flying near home, for the dashboard's aircraft screen (a map of the
local area, frontend/src/screens/aircraft) and the kids' radar (devices/flightradar/, paused).

How it works, step by step:
  1. Ask adsb.lol (a free feed made by volunteers' radio receivers) for every plane in a wide
     circle over London (`area_nm`, around `centre`). We ask about the whole of London rather
     than our street, so the service never learns where we live.
  2. Here on the Pi, keep only the planes within `range_km` of home (config.yaml's location),
     and work out where each one is from home: so many km east and so many km north. The radar
     only has to draw dots, with no maths about the Earth's shape.
  3. Look up each new flight's route and the plane's owner and model on hexdb.io (also free),
     and remember the answers, so each flight is only asked about once.

It asks adsb.lol every few seconds while a screen is looking (the aircraft screen says so with
POST /api/flights/watch, the radar by asking), and otherwise every 2 minutes, so the rotation knows
whether there's anything to show.

In demo mode (filming for social media) everything is centred on Charing Cross instead of the
house, and the map shows central London, so a video doesn't give away where we live.

    flights:            (config.yaml, under providers:)
      # centre: [51.5072, -0.1276]   # the middle of the circle we ask about (central London)
      # area_nm: 40                  # its size, in nautical miles
      # range_km: 40                 # planes this close to home are sent to the screens

    GET /api/flights        the planes near home (the kids' display key, or the admin password)
    POST /api/flights/watch the aircraft screen is showing: ask every few seconds for a while
    GET /api/flights/map    the local area's map, in km from the centre (data/flight_map.json,
                            made by backend/tools/flight_map.py for the whole of London)
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
import unicodedata
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, Request

from ..core import demo
from ..core.config import DATA_DIR
from ..core.kidsroom import require_device
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

FEED = "https://api.adsb.lol/v2/lat/{lat}/lon/{lon}/dist/{nm}"
HEXDB = "https://hexdb.io"
AGENT = {"User-Agent": "home-dashboard/1.0"}  # no names or addresses sent
CACHE = DATA_DIR / "flights.json"  # what hexdb.io told us, kept between restarts
EVERY = timedelta(seconds=8)  # how often to ask while a screen is looking
BACKGROUND = timedelta(minutes=2)  # and otherwise
IDLE_AFTER = 180  # seconds without a screen looking: back to BACKGROUND
CHARING_CROSS = (51.5080, -0.1247)  # the centre in demo mode
MAP = DATA_DIR / "flight_map.json"
MAP_KM = (15, 10)  # the map's cut-out: this far from the centre east-west and north-south (screens are wide)
ROUTE_FOR = 12 * 3600  # a flight number's route is asked again after this long
EARTH_KM = 6371.0

router = APIRouter()


def east_north_km(home_lat: float, home_lon: float, lat: float, lon: float) -> tuple[float, float]:
    """Where a plane is from home, in km east (x) and km north (y). Close enough over 40 km."""
    north = math.radians(lat - home_lat) * EARTH_KM
    east = math.radians(lon - home_lon) * EARTH_KM * math.cos(math.radians(home_lat))
    return east, north


# Helicopter model codes seen round here (the air ambulance, police, news and training ones).
HELICOPTERS = re.compile(r"^(R22|R44|R66|EC\d\d|H\d\d\d?|AS\d\d|A1\d\d|AW\d+|EH10|S76|S92|B06|B407|B429|B505|G2CA|MD\d+|NH90)$")


def kind_of(p: dict[str, Any]) -> str:
    """The kind of aircraft, for the radar's icon: from the category the plane broadcasts,
    or if it doesn't say, from its model code and speed."""
    cat = str(p.get("category") or "")
    if cat == "A7" or HELICOPTERS.match(str(p.get("t") or "")):
        return "heli"
    if cat in ("A5", "A4"):  # big jets (A380, 777, 747...)
        return "heavy"
    if cat in ("A1", "B1", "B4", "B6"):  # small planes, gliders, drones
        return "light"
    if not cat and float(p.get("gs") or 0) < 160:  # under 300 km/h: a small plane
        return "light"
    return "jet"


def plain(text: Any) -> str | None:
    """Only plain English letters: the radar's screen can't show 'é' or a long dash.
    'Rome–Fiumicino' -> 'Rome-Fiumicino', 'Zürich' -> 'Zurich'."""
    if not text:
        return None
    t = str(text).translate({0x2013: "-", 0x2014: "-", 0x2019: "'", 0x2018: "'"})
    return unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().strip() or None


def short_airport(name: str | None) -> str | None:
    """'London Heathrow Airport' -> 'Heathrow': short enough for a small screen."""
    if not name:
        return None
    n = re.sub(r"\(.*?\)", "", name)  # "Innsbruck (Kranebitten)" -> "Innsbruck"
    n = re.sub(r"\b(International|Intl\.?|Airport|Aerodrome|Airfield)\b", "", n)
    n = " ".join(n.split())
    if n.startswith("London ") and n != "London City":  # "London Heathrow" -> "Heathrow"
        n = n[7:]
    return n or name


@register
class Flights(Provider):
    id = "flights"
    refresh = EVERY
    router = router

    def __init__(self, *a: Any, **kw: Any):
        super().__init__(*a, **kw)
        saved = load_json(CACHE) or {}
        self.routes: dict[str, dict[str, Any]] = saved.get("routes", {})  # "BAW283" -> {"from", "to", "at"}
        self.airports: dict[str, str | None] = saved.get("airports", {})  # "EGLL" -> "Heathrow"
        self.aircraft: dict[str, dict[str, Any]] = saved.get("aircraft", {})  # "aa7ba7" -> {"model", "owner"}
        self.asked_at = 0.0  # when the radar last asked
        self._looking: set[str] = set()  # lookups under way

    def opt(self, key: str, default: Any) -> Any:
        return self.settings.get(key, default)

    def next_refresh(self, data: dict[str, Any]) -> timedelta:
        return EVERY if time.time() - self.asked_at < IDLE_AFTER else BACKGROUND

    def centre(self) -> tuple[str, float, float]:
        """("home" or "london", lat, lon): what the screens are centred on."""
        if demo.on():
            return ("london", *CHARING_CROSS)
        loc = self.config.location
        return "home", float(loc["lat"]), float(loc["lon"])

    async def fetch(self) -> dict[str, Any]:
        where, home_lat, home_lon = self.centre()
        clat, clon = self.opt("centre", [51.5072, -0.1276])
        r = await self.http.get(FEED.format(lat=clat, lon=clon, nm=int(self.opt("area_nm", 40))), headers=AGENT, timeout=15)
        r.raise_for_status()
        reach = float(self.opt("range_km", 40))
        planes = []
        for p in r.json().get("ac") or []:
            if p.get("lat") is None or p.get("alt_baro") == "ground":
                continue  # no position yet, or on the ground at an airport
            x, y = east_north_km(home_lat, home_lon, p["lat"], p["lon"])
            dist = math.hypot(x, y)
            if dist > reach:
                continue
            cs = str(p.get("flight") or "").strip()
            hexid = str(p.get("hex") or "").lower()
            route = self.routes.get(cs) or {}
            craft = self.aircraft.get(hexid) or {}
            planes.append(
                {
                    "id": hexid,
                    "cs": cs or str(p.get("r") or hexid).upper(),  # flight number, else the plane's registration
                    "x": round(x, 2),  # km east of home (west is minus)
                    "y": round(y, 2),  # km north of home (south is minus)
                    "km": round(dist, 1),
                    "trk": round(float(p.get("track") or p.get("true_heading") or 0)),  # which way it's going: 0 north, 90 east
                    "ft": int(p.get("alt_baro") or 0),  # height in feet
                    "kmh": round(float(p.get("gs") or 0) * 1.852),  # speed: knots to km/h
                    "up": int(p.get("baro_rate") or 0),  # climbing (plus) or coming down (minus), feet a minute
                    "kind": kind_of(p),
                    "model": plain(craft.get("model") or p.get("t")),
                    "owner": plain(craft.get("owner")),
                    "from": plain(route.get("from")),
                    "to": plain(route.get("to")),
                }
            )
        planes.sort(key=lambda q: q["km"])
        for q in planes:  # nearest first: the ones on the radar's middle
            cs = q["cs"] if q["cs"] != q["id"].upper() else ""
            if (cs and time.time() - self.routes.get(cs, {}).get("at", 0) > ROUTE_FOR) or q["id"] not in self.aircraft:
                self.look_up_later(cs, q["id"])
        return {"planes": planes[:40], "range_km": reach, "centre": where, "at": time.time()}

    # --- hexdb.io: routes, airports, owners (in the background, so the radar never waits) -----

    def look_up_later(self, cs: str, hexid: str) -> None:
        key = f"{cs}/{hexid}"
        if key in self._looking or len(self._looking) > 6:
            return
        self._looking.add(key)
        asyncio.get_running_loop().create_task(self.look_up(cs, hexid, key))

    async def look_up(self, cs: str, hexid: str, key: str) -> None:
        try:
            if cs and time.time() - self.routes.get(cs, {}).get("at", 0) > ROUTE_FOR:
                r = await self.http.get(f"{HEXDB}/callsign-route", params={"callsign": cs}, headers=AGENT, timeout=10)
                route = r.text.strip() if r.status_code == 200 else ""
                ends = route.split("-") if re.fullmatch(r"[A-Z0-9]{4}(-[A-Z0-9]{4})+", route) else []
                self.routes[cs] = {
                    "from": await self.airport(ends[0]) if ends else None,
                    "to": await self.airport(ends[-1]) if ends else None,
                    "at": time.time(),
                }
            if hexid and hexid not in self.aircraft:
                r = await self.http.get(f"{HEXDB}/api/v1/aircraft/{hexid}", headers=AGENT, timeout=10)
                d = r.json() if r.status_code == 200 else {}
                model = " ".join(x for x in (d.get("Manufacturer"), d.get("Type")) if x) or None
                self.aircraft[hexid] = {"model": model, "owner": d.get("RegisteredOwners")}
            self.save()
        except Exception as e:
            log.info("flights: couldn't look up %s (%s)", key, e)
        finally:
            self._looking.discard(key)

    async def airport(self, icao: str) -> str | None:
        if icao not in self.airports:
            r = await self.http.get(f"{HEXDB}/api/v1/airport/icao/{icao}", headers=AGENT, timeout=10)
            self.airports[icao] = short_airport((r.json() if r.status_code == 200 else {}).get("airport")) or icao
        return self.airports[icao]

    def save(self) -> None:
        # Old routes are forgotten after a week, so the file doesn't grow forever.
        week = time.time() - 7 * 86400
        self.routes = {k: v for k, v in self.routes.items() if v.get("at", 0) > week}
        self.aircraft = dict(list(self.aircraft.items())[-5000:])  # the latest 5,000 planes seen
        save_private_json(CACHE, {"routes": self.routes, "airports": self.airports, "aircraft": self.aircraft})


def watched(p: "Flights") -> None:
    woke = time.time() - p.asked_at >= IDLE_AFTER
    p.asked_at = time.time()
    if woke:
        p.request_refresh()  # a screen has just started looking: fetch now, not in 2 minutes


@router.post("/api/flights/watch")
def watch(request: Request):
    p: Flights | None = request.app.state.hub.providers.get("flights")
    if p is not None:
        watched(p)
    return {"ok": p is not None}


_maps: dict[str, dict[str, Any]] = {}


def cut_map(lat0: float, lon0: float, reach: tuple[float, float] = MAP_KM) -> dict[str, Any]:
    """The shapes and names within `reach` km (east-west, north-south) of (lat0, lon0), in km east (x) and north (y),
    rounded to 10 m. Shapes that cross the edge are kept whole (the screen clips them)."""
    full = json.loads(MAP.read_text())
    rx, ry = reach
    kx, ky = math.radians(1) * EARTH_KM * math.cos(math.radians(lat0)), math.radians(1) * EARTH_KM

    def xy(lat: float, lon: float) -> tuple[float, float]:
        return round((lon - lon0) * kx, 2), round((lat - lat0) * ky, 2)

    layers: dict[str, list[list[float]]] = {}
    for name, shapes in full.get("layers", {}).items():
        kept = []
        for flat in shapes:
            pts = [xy(flat[i], flat[i + 1]) for i in range(0, len(flat), 2)]
            if any(abs(x) <= rx and abs(y) <= ry for x, y in pts):
                kept.append([v for p in pts for v in p])
        layers[name] = kept
    names = {}
    for kind in ("places", "stations", "airports"):
        names[kind] = [
            {**{k: v for k, v in n.items() if k not in ("lat", "lon")}, "x": x, "y": y}
            for n in full.get(kind, [])
            for x, y in [xy(n["lat"], n["lon"])]
            if abs(x) <= rx and abs(y) <= ry
        ]
    return {"reach": reach, "layers": layers, **names}


@router.get("/api/flights/map")
def flight_map(request: Request):
    p: Flights | None = request.app.state.hub.providers.get("flights")
    if p is None or not MAP.exists():
        return {"layers": {}, "places": [], "stations": [], "airports": [], "missing": True}
    where, lat, lon = p.centre()
    key = f"{where}:{MAP.stat().st_mtime}"
    if key not in _maps:
        _maps.clear()  # one at a time: the whole of London stays on the disk, not in memory
        _maps[key] = {"centre": where, **cut_map(lat, lon)}
    return _maps[key]


@router.get("/api/flights", dependencies=[Depends(require_device)])
def flights(request: Request):
    p: Flights | None = request.app.state.hub.providers.get("flights")
    if p is None:
        return {"planes": [], "error": "flights is not enabled in config.yaml"}
    watched(p)
    got = request.app.state.hub.get("flights") or {}
    return got.get("data") or {"planes": [], "at": time.time()}
