"""Travel: Tube status, trains from a local station, the next buses at the local stops, and
drive times (with live traffic) to places in the calendar, plus road disruptions on the way.
(The Travel screen shows the buses; the drive times are on the Today screen.)

Sources:
  - Tube and rail line status, road disruptions, bus arrivals: TfL Unified API (no key).
  - Live departures: National Rail Darwin via the Rail Data Marketplace
    (free key, RAIL_DATA_API_KEY). Without it, only line status is shown.
  - Drive times: Google Routes API, traffic-aware (GOOGLE_MAPS_API_KEY,
    in the same Google Cloud project). Calls are cached so a month stays
    well inside Google's free allowance.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from ..core.provider import Provider, register

log = logging.getLogger(__name__)

TFL = "https://api.tfl.gov.uk"
ROADS_KEEP = 30 * 60  # seconds the last road news is shown while TfL's isn't coming through
ROUTES = "https://routes.googleapis.com/directions/v2:computeRoutes"
RAIL_DEFAULT = "https://api1.raildata.org.uk/1010-live-departure-board-dep1_2/LDBWS/api/20220120/GetDepBoardWithDetails/{crs}"

# TfL severity codes: 10 good, 18 no issues, 19 information, 20 service closed, 16 not running.
GOOD, CLOSED = {10, 18, 19}, {16, 20}
# Calendar locations that aren't places you drive to.
ONLINE = re.compile(r"(https?://|zoom|teams|google meet|meet\.google|webex|skype|online|phone|call)", re.I)


def _line_status(line: dict[str, Any]) -> dict[str, Any]:
    statuses = line.get("lineStatuses") or [{"statusSeverity": 10, "statusSeverityDescription": "Good Service"}]
    worst = min(statuses, key=lambda s: s.get("statusSeverity", 10) if s.get("statusSeverity") not in GOOD else 99)
    sev = worst.get("statusSeverity", 10)
    level = "good" if sev in GOOD else "closed" if sev in CLOSED else "minor" if sev >= 7 else "severe"
    return {
        "id": line["id"],
        "name": line["name"],
        "status": worst.get("statusSeverityDescription", ""),
        "level": level,
        "reason": (worst.get("reason") or "").strip() or None,
    }


def _decode_polyline(s: str) -> list[tuple[float, float]]:
    """Google's encoded polyline format -> [(lat, lon), ...]."""
    pts, i, lat, lon = [], 0, 0, 0
    while i < len(s):
        for which in (0, 1):
            shift = result = 0
            while True:
                b = ord(s[i]) - 63
                i += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if result & 1 else result >> 1
            if which == 0:
                lat += delta
            else:
                lon += delta
        pts.append((lat / 1e5, lon / 1e5))
    return pts


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    (la1, lo1), (la2, lo2) = a, b
    p = math.pi / 180
    h = math.sin((la2 - la1) * p / 2) ** 2 + math.cos(la1 * p) * math.cos(la2 * p) * math.sin((lo2 - lo1) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def _near(point: tuple[float, float], path: list[tuple[float, float]], km: float) -> bool:
    return any(_km(point, p) <= km for p in path)


def _seconds(d: str | None) -> int | None:
    return int(float(d.rstrip("s"))) if d else None


BUS_EVERY = timedelta(seconds=30)  # the buses' times; the rest every `refresh`
BUS_AHEAD = 30 * 60  # seconds: buses due within this long are shown
BUS_PER_ROUTE = 2  # the next this many of each route at a stop


@register
class Travel(Provider):
    id = "travel"
    refresh = timedelta(minutes=3)

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        # (destination, departure bucket) -> (fetched_at, route), so Google is
        # asked at most every 15 min close to a trip, and every 2 h otherwise.
        self._routes: dict[tuple[str, int], tuple[float, dict[str, Any] | None]] = {}
        self._route_calls: list[float] = []
        self._roads: tuple[float, list[dict[str, Any]]] | None = None  # the last good road news, for TfL's hiccups
        self._rest: tuple[float, dict[str, Any]] | None = None  # everything but the buses, fetched every `refresh`
        self._stops: dict[str, dict[str, Any]] = {}  # bus stop id -> {letter, name, towards}: asked once

    async def fetch(self) -> dict[str, Any]:
        """The buses every 30 s; the Tube, trains, road news and trips every 3 minutes."""
        if not self._rest or time.time() - self._rest[0] >= self.refresh.total_seconds():
            self._rest = (time.time(), await self.fetch_rest())
        data = dict(self._rest[1])
        if self.settings.get("bus_stops"):
            try:
                data["buses"] = await self._buses()
            except Exception as e:
                log.warning("travel: buses failed: %s", e)
                data["buses"] = None
                data["errors"] = {**data.get("errors", {}), "buses": f"{type(e).__name__}: {e}"}
        return data

    def next_refresh(self, data: dict[str, Any]) -> timedelta:
        return BUS_EVERY if self.settings.get("bus_stops") else self.refresh

    async def fetch_rest(self) -> dict[str, Any]:
        tube, rail, roads, trips = await asyncio.gather(
            self._tube(), self._rail(), self._road_disruptions(), self._trips(), return_exceptions=True
        )
        if isinstance(tube, Exception):
            raise tube  # the core of the screen; the rest are optional
        errors = {k: f"{type(v).__name__}: {v}" for k, v in (("rail", rail), ("roads", roads), ("trips", trips)) if isinstance(v, Exception)}
        for k, e in errors.items():
            log.warning("travel: %s failed: %s", k, e)
        rail = None if isinstance(rail, Exception) else rail
        if isinstance(roads, Exception):
            # Now and then TfL answers with an error instead of the list: keep showing the last one for a while.
            roads = self._roads[1] if self._roads and time.time() - self._roads[0] < ROADS_KEEP else []
        else:
            self._roads = (time.time(), roads)
        trips = [] if isinstance(trips, Exception) else trips

        # Road news: disruptions along any planned route, or close to home.
        home = (float(self.config.location["lat"]), float(self.config.location["lon"]))
        near_km = float(self.settings.get("road_news_km", 0.5))
        home_km = float(self.settings.get("home_news_km", 3))
        news = []
        for d in roads:
            on = [t["title"] for t in trips if t.get("path") and _near(d["point"], t["path"], near_km)]
            if on or _km(d["point"], home) <= home_km:
                news.append({**{k: v for k, v in d.items() if k != "point"}, "on_route_to": on})
        news.sort(key=lambda d: (not d["on_route_to"], d["rank"]))
        for t in trips:
            t.pop("path", None)

        return {
            "tube": tube,
            "rail": rail,
            "trips": trips,
            "road_news": news[: int(self.settings.get("max_road_news", 4))],
            "errors": errors,
        }

    # --- Buses: the next ones at the local stops ----------------------------------

    async def _stop(self, sid: str) -> dict[str, Any]:
        """The stop's letter ("FZ"), name and which way it goes, from TfL (once)."""
        if sid not in self._stops:
            r = await self.http.get(f"{TFL}/StopPoint/{sid}")
            r.raise_for_status()
            j = r.json()
            # Asked by its own id, TfL may answer with the stop's parent (the stops either side of
            # the road): the stop itself is the child with the same id.
            def find(o: dict[str, Any]) -> dict[str, Any] | None:
                if o.get("naptanId") == sid:
                    return o
                return next((f for c in o.get("children") or [] if (f := find(c))), None)
            me = find(j) or j
            props = {p.get("key"): p.get("value") for p in me.get("additionalProperties") or []}
            self._stops[sid] = {
                "letter": me.get("stopLetter") or me.get("indicator", "").replace("Stop ", "") or "?",
                "name": me.get("commonName") or "",
                "towards": (props.get("Towards") or "").replace(" Or ", " or ") or None,
            }
        return self._stops[sid]

    async def _buses(self) -> list[dict[str, Any]]:
        """Each stop in `bus_stops` (TfL ids, as config lists them) with its routes' next buses:
        [{letter, name, towards, routes: [{route, destination, at: [unix seconds]}]}], soonest route first."""
        ids = [str(x) for x in self.settings.get("bus_stops") or []]
        # Buses not worth showing (one at or near the end of its route, say): `skip_buses:` lists
        # {route, destination}, the destination matched as part of TfL's name, any case. Left out
        # here, so no screen, page or the speaker shows them.
        skip = [(str(x.get("route", "")).lower(), str(x.get("destination", "")).lower()) for x in self.settings.get("skip_buses") or []]

        def skipped(a: dict[str, Any]) -> bool:
            line, dest = str(a.get("lineName") or "").lower(), str(a.get("destinationName") or "").lower()
            return any((not r or r == line) and d and d in dest for r, d in skip)

        async def one(sid: str) -> dict[str, Any]:
            stop = await self._stop(sid)
            r = await self.http.get(f"{TFL}/StopPoint/{sid}/Arrivals")
            r.raise_for_status()
            now = time.time()
            routes: dict[str, dict[str, Any]] = {}
            for a in sorted(r.json(), key=lambda a: a.get("timeToStation", 0)):
                secs = int(a.get("timeToStation") or 0)
                if secs > BUS_AHEAD or skipped(a):
                    continue
                route = routes.setdefault(a.get("lineName") or "?", {"route": a.get("lineName") or "?", "destination": a.get("destinationName") or "", "at": []})
                at = round(now + secs)
                # TfL sometimes lists one bus twice (the 43 at FZ, 21 Dec 2026): within a minute is the same.
                if len(route["at"]) < BUS_PER_ROUTE and not (route["at"] and at - route["at"][-1] < 60):
                    route["at"].append(at)
            return {**stop, "routes": sorted(routes.values(), key=lambda x: x["at"][0])}

        return list(await asyncio.gather(*(one(s) for s in ids)))

    # --- Tube ------------------------------------------------------------------

    async def _tube(self) -> list[dict[str, Any]]:
        modes = ",".join(self.settings.get("tube_modes", ["tube"]))
        r = await self.http.get(f"{TFL}/Line/Mode/{modes}/Status")
        r.raise_for_status()
        return [_line_status(line) for line in r.json()]

    # --- Trains from the local station ------------------------------------------

    async def _rail(self) -> dict[str, Any]:
        st = self.settings.get("station", {})
        lines = st.get("lines", ["thameslink", "great-northern"])
        r = await self.http.get(f"{TFL}/Line/{','.join(lines)}/Status")
        r.raise_for_status()
        out: dict[str, Any] = {
            "station": st.get("name", ""),
            "lines": [_line_status(line) for line in r.json()],
            "departures": None,  # None = no live departures configured
            "messages": [],
        }
        key = st.get("api_key")
        if not key:
            return out

        url = st.get("api_url", RAIL_DEFAULT).format(crs=st.get("crs", "NSG"))
        d = await self.http.get(url, headers={"x-apikey": key}, params={"numRows": 15, "timeWindow": 120})
        if d.status_code in (401, 403):
            raise RuntimeError(f"Rail Data Marketplace refused the key ({d.status_code})")
        d.raise_for_status()
        board = d.json()
        wanted = {o.lower() for o in st.get("operators", [])}
        deps = []
        for s in board.get("trainServices") or []:
            if wanted and (s.get("operator") or "").lower() not in wanted:
                continue
            dest = s.get("destination") or [{}]
            calling = ((s.get("subsequentCallingPoints") or [{}])[0].get("callingPoint")) or []
            deps.append(
                {
                    "due": s.get("std"),
                    "expected": s.get("etd"),  # "On time", "Delayed", "Cancelled" or "HH:MM"
                    "destination": " & ".join(x.get("locationName", "") for x in dest),
                    "via": dest[0].get("via"),
                    "platform": s.get("platform"),
                    "operator": s.get("operator"),
                    "cancelled": bool(s.get("isCancelled")) or s.get("etd") == "Cancelled",
                    "reason": s.get("cancelReason") or s.get("delayReason"),
                    "stops": [c.get("locationName") for c in calling][:6],
                }
            )
        out["departures"] = deps[: int(st.get("max_departures", 5))]
        out["messages"] = [
            re.sub(r"<[^>]+>", "", m.get("Value") or m.get("value") or "").strip() for m in board.get("nrccMessages") or []
        ][:2]
        return out

    # --- Road disruptions (TfL, London roads) --------------------------------------

    async def _road_disruptions(self) -> list[dict[str, Any]]:
        r = await self.http.get(f"{TFL}/Road/all/Disruption")
        r.raise_for_status()
        body = r.json()
        if not isinstance(body, list):  # an error message, e.g. {"message": "..."}
            raise RuntimeError(f"TfL sent {str(body.get('message') if isinstance(body, dict) else body)[:120]!r} instead of the disruptions")
        rank = {"Severe": 0, "Serious": 1, "Moderate": 2, "Minimal": 3}
        out = []
        for d in body:
            if not isinstance(d, dict):
                continue
            sev = d.get("severity", "")
            closure = str(d.get("hasClosures")).lower() == "true"
            if sev not in ("Severe", "Serious", "Moderate") and not closure:
                continue
            try:
                lon, lat = (float(x) for x in d["point"].strip("[]").split(","))
            except (KeyError, ValueError):
                continue
            comment = re.sub(r"\s+", " ", d.get("comments") or "").strip()
            out.append(
                {
                    "severity": sev,
                    "rank": rank.get(sev, 3) - (0.5 if closure else 0),
                    "closure": closure,
                    "road": re.sub(r"\s*\(.*$", "", (d.get("location") or "")).strip().title(),
                    "summary": comment[:160],
                    "update": (d.get("currentUpdate") or "").strip() or None,
                    "point": (lat, lon),
                }
            )
        return out

    # --- Drive times to calendar places ---------------------------------------------

    async def _trips(self) -> list[dict[str, Any]]:
        key = self.settings.get("maps_api_key")
        cal = (self.hub.get("calendar") if self.hub else None) or {}
        events = (cal.get("data") or {}).get("events", [])
        now = datetime.now(timezone.utc)
        horizon = now + timedelta(hours=float(self.settings.get("hours_ahead", 24)))
        home = self.settings.get("home") or {"lat": self.config.location["lat"], "lon": self.config.location["lon"]}

        upcoming, seen = [], set()
        for e in events:
            loc = (e.get("location") or "").strip()
            if e.get("all_day") or not loc or ONLINE.search(loc):
                continue
            start = datetime.fromisoformat(e["start"])
            if not (now < start <= horizon) or loc.lower() in seen:
                continue
            seen.add(loc.lower())
            upcoming.append((start, e, loc))
        upcoming = upcoming[: int(self.settings.get("max_trips", 3))]

        trips = []
        for start, e, loc in upcoming:
            trip: dict[str, Any] = {"title": e["title"], "calendar": e.get("calendar"), "start": e["start"], "location": loc}
            if key:
                route = await self._route(key, home, loc, start, now)
                if route:
                    trip.update(route)
                    buffer = int(self.settings.get("buffer_minutes", 10))
                    leave = start - timedelta(seconds=route["duration_s"]) - timedelta(minutes=buffer)
                    trip["leave_by"] = leave.isoformat()
            trips.append(trip)
        return trips

    async def journey(self, location: str, start: datetime) -> dict[str, Any] | None:
        """The drive from home to `location` for something starting at `start`:
        {duration_s, km, live, leave_by}. None when unknown (online, past, no
        Maps key, or the place can't be found). Shares the route cache and cap."""
        key = self.settings.get("maps_api_key")
        now = datetime.now(timezone.utc)
        if not key or not location.strip() or ONLINE.search(location) or start <= now:
            return None
        home = self.settings.get("home") or {"lat": self.config.location["lat"], "lon": self.config.location["lon"]}
        route = await self._route(key, home, location.strip(), start, now)
        if not route:
            return None
        leave = start - timedelta(seconds=route["duration_s"]) - timedelta(minutes=int(self.settings.get("buffer_minutes", 10)))
        return {"duration_s": route["duration_s"], "km": route["km"], "live": route["live"], "leave_by": leave.isoformat()}

    async def _route(self, key: str, home: dict[str, Any], loc: str, start: datetime, now: datetime) -> dict[str, Any] | None:
        soon = start - now <= timedelta(hours=3)
        # Close to the trip use live traffic (leave now); further ahead, Google's
        # prediction for leaving about an hour before.
        depart = None if soon else start - timedelta(hours=1)
        max_age = 15 * 60 if soon else 2 * 3600
        cache_key = (loc.lower(), 0 if soon else int(start.timestamp()))
        hit = self._routes.get(cache_key)
        if hit and time.time() - hit[0] < max_age:
            return hit[1]

        # Hard daily cap, as a safety net for Google billing.
        day_ago = time.time() - 86400
        self._route_calls = [t for t in self._route_calls if t > day_ago]
        if len(self._route_calls) >= int(self.settings.get("max_route_calls_per_day", 150)):
            return hit[1] if hit else None
        self._route_calls.append(time.time())

        body: dict[str, Any] = {
            "origin": {"location": {"latLng": {"latitude": float(home["lat"]), "longitude": float(home["lon"])}}},
            "destination": {"address": loc},
            "travelMode": "DRIVE",
            "routingPreference": "TRAFFIC_AWARE",
            "regionCode": "GB",
            "units": "METRIC",
        }
        if depart:
            body["departureTime"] = depart.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        r = await self.http.post(
            ROUTES,
            headers={
                "X-Goog-Api-Key": key,
                "X-Goog-FieldMask": "routes.duration,routes.staticDuration,routes.distanceMeters,routes.description,routes.polyline.encodedPolyline",
            },
            json=body,
        )
        if r.status_code >= 400:
            msg = r.json().get("error", {}).get("message", r.text) if r.headers.get("content-type", "").startswith("application/json") else r.text
            raise RuntimeError(f"Google Routes {r.status_code}: {msg[:200]}")
        routes = r.json().get("routes") or []
        route = None
        if routes:
            g = routes[0]
            km = (g.get("distanceMeters") or 0) / 1000
            if km <= float(self.settings.get("max_km", 300)):  # a vague place name can resolve far away
                route = {
                    "duration_s": _seconds(g.get("duration")) or 0,
                    "typical_s": _seconds(g.get("staticDuration")),
                    "km": round(km, 1),
                    "via": g.get("description") or None,
                    "live": soon,
                    "path": _decode_polyline(g.get("polyline", {}).get("encodedPolyline", "")),
                }
        self._routes[cache_key] = (time.time(), route)
        return route
