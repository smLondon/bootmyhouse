"""Builds the aircraft screen's map: London's rivers, parks, roads, railways, stations and places.

    .venv/bin/python -m backend.tools.flight_map            (on any machine; copy the file to the Pi's data/)

It asks OpenStreetMap's Overpass API for the whole of Greater London (never a box around the
house, so the service doesn't learn where it is), simplifies the shapes to about 10 m, and saves
them to data/flight_map.json in plain latitude and longitude. The Pi cuts out the part around the
screen's centre when it's asked (backend/providers/flights.py, GET /api/flights/map), in km.

Map data (c) OpenStreetMap contributors, ODbL: the screen says so in its corner.
"""

from __future__ import annotations

import json
import math
import sys
import time
from typing import Any

import httpx

from ..core.config import DATA_DIR

OUT = DATA_DIR / "flight_map.json"
OVERPASS = "https://overpass-api.de/api/interpreter"
AGENT = {"User-Agent": "home-dashboard/1.0"}  # no names or addresses sent
BBOX = "51.25,-0.56,51.73,0.36"  # Greater London and a little beyond (south, west, north, east)
TOLERANCE_KM = 0.01  # shapes simplified to about 10 m
MIN_AREA_KM2 = 0.02  # smaller parks and ponds are left out

# What's drawn, and the Overpass query for each. Areas (ways and multipolygon relations) or lines.
LAYERS: dict[str, tuple[str, str]] = {
    "water": ("area", 'nwr["natural"="water"]({b});nwr["waterway"="riverbank"]({b});nwr["landuse"="reservoir"]({b});'),
    "green": ("area", 'nwr["leisure"~"^(park|nature_reserve|golf_course|common)$"]({b});nwr["landuse"~"^(forest|recreation_ground|meadow|grass|cemetery|allotments)$"]({b});nwr["natural"~"^(wood|heath|scrub)$"]({b});'),
    "airfield": ("area", 'nwr["aeroway"="aerodrome"]({b});'),
    "motorway": ("line", 'way["highway"~"^(motorway|trunk)$"]({b});'),
    "primary": ("line", 'way["highway"="primary"]({b});'),
    "secondary": ("line", 'way["highway"="secondary"]({b});'),
    "rail": ("line", 'way["railway"~"^(rail|light_rail)$"]["service"!~"."]["tunnel"!~"yes"]({b});'),
    "canal": ("line", 'way["waterway"~"^(river|canal)$"]({b});'),
}


def overpass(query: str, out: str = "geom") -> list[dict[str, Any]]:
    q = f"[out:json][timeout:300];({query.format(b=BBOX)});out {out} qt;"
    for attempt in range(4):
        r = httpx.post(OVERPASS, data={"data": q}, headers=AGENT, timeout=360)
        if r.status_code in (429, 504):
            time.sleep(30 * (attempt + 1))  # busy: wait, then ask again
            continue
        r.raise_for_status()
        return r.json()["elements"]
    raise RuntimeError("Overpass stayed busy")


def km(lat0: float, pt: tuple[float, float]) -> tuple[float, float]:
    """(x km east, y km north) of a (lat, lon), near enough over London, for simplifying."""
    return pt[1] * 111.32 * math.cos(math.radians(lat0)), pt[0] * 110.57


def simplify(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Douglas-Peucker: drop the points that don't change the shape by more than TOLERANCE_KM."""
    if len(pts) < 3:
        return pts
    lat0 = pts[0][0]
    xy = [km(lat0, p) for p in pts]
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        (ax, ay), (bx, by) = xy[a], xy[b]
        dx, dy = bx - ax, by - ay
        length = math.hypot(dx, dy) or 1e-9
        far, at = 0.0, -1
        for i in range(a + 1, b):
            d = abs(dy * (xy[i][0] - ax) - dx * (xy[i][1] - ay)) / length if (dx or dy) else math.hypot(xy[i][0] - ax, xy[i][1] - ay)
            if d > far:
                far, at = d, i
        if far > TOLERANCE_KM and at > 0:
            keep[at] = True
            stack += [(a, at), (at, b)]
    return [p for p, k in zip(pts, keep) if k]


def area_km2(ring: list[tuple[float, float]]) -> float:
    lat0 = ring[0][0]
    xy = [km(lat0, p) for p in ring]
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(xy, xy[1:] + xy[:1]))) / 2


def rings(parts: list[list[tuple[float, float]]]) -> list[list[tuple[float, float]]]:
    """Joins a multipolygon's outer ways end to end into closed rings (OSM splits big ones up)."""
    parts = [p for p in parts if len(p) >= 2]
    out = []
    while parts:
        ring = parts.pop()
        grown = True
        while ring[0] != ring[-1] and grown:
            grown = False
            for i, p in enumerate(parts):
                if p[0] == ring[-1]:
                    ring += p[1:]
                elif p[-1] == ring[-1]:
                    ring += p[-2::-1]
                elif p[-1] == ring[0]:
                    ring = p[:-1] + ring
                elif p[0] == ring[0]:
                    ring = p[:0:-1] + ring
                else:
                    continue
                parts.pop(i)
                grown = True
                break
        if ring[0] == ring[-1] and len(ring) >= 4:
            out.append(ring)
    return out


def rnd(pts: list[tuple[float, float]]) -> list[float]:
    """Flat [lat, lon, lat, lon, ...], 5 decimals (about 1 m): smaller than pairs."""
    return [v for p in pts for v in (round(p[0], 5), round(p[1], 5))]


def geometry(el: dict[str, Any]) -> list[tuple[float, float]]:
    return [(g["lat"], g["lon"]) for g in el.get("geometry") or [] if g]


def build_layer(kind: str, elements: list[dict[str, Any]]) -> list[list[float]]:
    shapes = []
    for el in elements:
        if kind == "line":
            pts = geometry(el)
            if len(pts) >= 2:
                shapes.append(rnd(simplify(pts)))
            continue
        if el["type"] == "way":
            found = [geometry(el)] if geometry(el)[:1] == geometry(el)[-1:] else []
        elif el["type"] == "relation":
            found = rings([[(g["lat"], g["lon"]) for g in m.get("geometry") or []] for m in el.get("members") or [] if m.get("role") == "outer"])
        else:
            continue
        for ring in found:
            if len(ring) >= 4 and area_km2(ring) >= MIN_AREA_KM2:
                s = simplify(ring)
                if len(s) >= 4:
                    shapes.append(rnd(s))
    return shapes


def labels() -> dict[str, list[dict[str, Any]]]:
    """Places (towns, districts), stations and airports, as points with names."""
    q = (
        'node["place"~"^(town|suburb|village|quarter)$"]["name"]({b});'
        'nwr["railway"="station"]["name"]({b});'
        'nwr["aeroway"="aerodrome"]["name"]({b});'
    )
    out: dict[str, list[dict[str, Any]]] = {"places": [], "stations": [], "airports": []}
    seen: set[tuple[str, str]] = set()
    for el in overpass(q, "center"):
        t = el.get("tags") or {}
        c = el if el["type"] == "node" else el.get("center")
        if not c:
            continue
        lat, lon = c["lat"], c["lon"]
        name = t.get("name", "")
        if "aeroway" in t:
            kind, extra = "airports", {"iata": t.get("iata")}
        elif t.get("railway") == "station":
            kind = "stations"
            extra = {"tube": "subway" in (t.get("station", "") + t.get("network", "").lower()) or "Underground" in t.get("network", "")}
        else:
            kind, extra = "places", {"size": t["place"]}
        if (kind, name) in seen:
            continue
        seen.add((kind, name))
        out[kind].append({"name": name, "lat": round(lat, 5), "lon": round(lon, 5), **extra})
    return out


def main() -> None:
    result: dict[str, Any] = {"bbox": BBOX, "made": time.time(), "layers": {}}
    for name, (kind, query) in LAYERS.items():
        print(f"{name}...", end=" ", flush=True)
        els = overpass(query)
        result["layers"][name] = build_layer(kind, els)
        print(f"{len(els)} found, {len(result['layers'][name])} kept")
        time.sleep(5)  # gentle on a free service
    print("labels...", end=" ", flush=True)
    result.update(labels())
    print(", ".join(f"{len(result[k])} {k}" for k in ("places", "stations", "airports")))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, separators=(",", ":")))
    print(f"saved {OUT} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    sys.exit(main())
