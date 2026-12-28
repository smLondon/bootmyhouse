"""Flight radar: the planes flying near home, for the kids' radar screen (devices/flightradar/).

How it works, step by step:
  1. Ask adsb.lol (a free feed made by volunteers' radio receivers) for every plane in a wide
     circle over London (`area_nm`, around `centre`). We ask about the whole of London rather
     than our street, so the service never learns where we live.
  2. Here on the Pi, keep only the planes within `range_km` of home (config.yaml's location),
     and work out where each one is from home: so many km east and so many km north. The radar
     only has to draw dots, with no maths about the Earth's shape.
  3. Look up each new flight's route and the plane's owner and model on hexdb.io (also free),
     and remember the answers, so each flight is only asked about once.

It only asks adsb.lol while the radar is looking (it asks the Pi every few seconds); when no one
has asked for 3 minutes it stops, so nothing is fetched while the radar is off.

    flights:            (config.yaml, under providers:)
      # centre: [51.5072, -0.1276]   # the middle of the circle we ask about (central London)
      # area_nm: 40                  # its size, in nautical miles
      # range_km: 40                 # planes this close to home are sent to the radar

    GET /api/flights    the planes near home (the kids' display key, or the admin password)
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
import unicodedata
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, Request

from ..core.config import DATA_DIR
from ..core.kidsroom import require_device
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

FEED = "https://api.adsb.lol/v2/lat/{lat}/lon/{lon}/dist/{nm}"
HEXDB = "https://hexdb.io"
AGENT = {"User-Agent": "home-dashboard/1.0"}  # no names or addresses sent
CACHE = DATA_DIR / "flights.json"  # what hexdb.io told us, kept between restarts
EVERY = timedelta(seconds=8)  # how often to ask while the radar is looking
IDLE_AFTER = 180  # seconds without the radar asking: stop fetching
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
        return EVERY if time.time() - self.asked_at < IDLE_AFTER else timedelta(minutes=5)

    async def fetch(self) -> dict[str, Any]:
        if time.time() - self.asked_at >= IDLE_AFTER:
            return {"planes": [], "idle": True, "at": time.time()}
        loc = self.config.location
        home_lat, home_lon = float(loc["lat"]), float(loc["lon"])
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
        return {"planes": planes[:40], "range_km": reach, "at": time.time()}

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


@router.get("/api/flights", dependencies=[Depends(require_device)])
def flights(request: Request):
    p: Flights | None = request.app.state.hub.providers.get("flights")
    if p is None:
        return {"planes": [], "error": "flights is not enabled in config.yaml"}
    woke = time.time() - p.asked_at >= IDLE_AFTER
    p.asked_at = time.time()
    if woke:
        p.request_refresh()  # the radar has just come on: fetch now, not in 5 minutes
    got = request.app.state.hub.get("flights") or {}
    return got.get("data") or {"planes": [], "at": time.time()}
