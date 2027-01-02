"""Fuel prices: our usual station's, and the cheapest near home, from the government's Fuel Finder.

Since 1 May 2026 every UK forecourt must publish its prices within 30 minutes of a change, through
Fuel Finder (the Motor Fuel Price (Open Data) Regulations 2025). Reading them needs an account:
sign in at https://www.developer.fuel-finder.service.gov.uk with a GOV.UK One Login, create an
application ("Information Recipient"), and put its two keys in the Pi's .env:

    FUEL_FINDER_CLIENT_ID=...
    FUEL_FINDER_CLIENT_SECRET=...

The API (www.fuel-finder.service.gov.uk, OpenAPI at the developer site's /fuel-finder/api/openapi/):
POST /api/v1/oauth/generate_access_token {client_id, client_secret} gives an hour's token (and a
refresh token, two days); GET /api/v1/pfs?batch-number=N has the forecourts, 500 at a time (name,
brand, address, postcode, latitude, longitude, closures); GET /api/v1/pfs/fuel-prices?batch-number=N
their prices (E10, E5, B7_STANDARD, B7_PREMIUM, B10, HVO; pence a litre).

The whole country comes down (about 17 pages of each), and only what's near home is kept: home's
position never leaves the Pi. The forecourts are fetched once a day, the prices every 8 hours
(every_hours: in config.yaml; prices rarely change more than once a day; the service asks for no more than 100 calls a minute, one at a time; it suggests caching prices 15
minutes). Our usual station's prices are kept day by day in data/fuel_prices.json, so each car trip
is costed at that day's price (providers/trips.py).

    providers:
      fuel:
        station: "..."      # our usual station: words in its name, address or postcode
        near_miles: 3       # "the cheapest near home" looks this far from home (as the crow flies)
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import os
import time
from datetime import datetime, timedelta
from typing import Any

from ..core.config import DATA_DIR
from ..core.provider import Provider, register

log = logging.getLogger(__name__)

BASE = "https://www.fuel-finder.service.gov.uk"
UA = {"User-Agent": "home-dashboard/1.0", "Accept": "application/json"}
HISTORY_PATH = DATA_DIR / "fuel_prices.json"
STATIONS_EVERY = 86400
MAX_PAGES = 40  # 500 forecourts a page: the UK has about 8,300
GRADES = {"E10": "Unleaded (E10)", "E5": "Super unleaded (E5)", "B7_STANDARD": "Diesel", "B7_PREMIUM": "Premium diesel"}
GRADE_FOR = {"petrol": "E10", "diesel": "B7_STANDARD"}


def miles_between(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))


def _rows(body: Any) -> list[dict[str, Any]]:
    """A page of the API: a list, or {"data": [...]} (the token's answer is wrapped; pages may be)."""
    if isinstance(body, dict):
        body = body.get("data")
    return [r for r in body if isinstance(r, dict)] if isinstance(body, list) else []


def _nice(name: str) -> str:
    """'BP HIGH STREET' -> 'BP High Street': title case, short capitals (BP, MFG) kept."""
    if not name.isupper():
        return name
    return " ".join(w if len(w) <= 3 and w.isalpha() and w not in ("THE", "AND", "OF", "ON", "AT", "ST", "RD") else w.title() for w in name.split())


STREETISH = re.compile(r"\d|\b(road|rd|street|lane|avenue|way|hill|parade|broadway|close|drive|green|park|gate|row|place|crescent|terrace)\b", re.I)


def _street(loc: dict[str, Any], name: str) -> str:
    """The forecourt's street: the first part of its address that looks like one (some give the
    company's name first: "Tesco Stores Ltd"), else its town."""
    parts = [x.strip() for x in ",".join(str(loc.get(k) or "") for k in ("address_line_1", "address_line_2")).split(",") if x.strip()]
    for x in parts:
        if STREETISH.search(x) and x.lower() != name.lower():
            return _nice(x.upper())
    return _nice(str(loc.get("city") or (parts[0] if parts else "")).upper())


def _short_name(name: str) -> str:
    """"High Street Extra - Petrol Filling Station" -> "High Street Extra"."""
    head = name.split(" - ")[0].strip()
    return head if len(head) >= 3 else name


def _with_brand(name: str, brand: str) -> str:
    """"Riverside SF Connect", BP -> "BP Riverside SF Connect" (a brand already in the name isn't repeated)."""
    if not brand or len(brand) > 12 or brand.lower() in name.lower() or name.lower() in brand.lower():
        return name
    return f"{brand} {name}"


def _price(v: Any) -> float | None:
    try:
        p = float(v)
    except (TypeError, ValueError):
        return None
    if 0.5 < p < 5:  # in pounds: make it pence
        p *= 100
    return round(p, 1) if 50 < p < 500 else None


@register
class Fuel(Provider):
    id = "fuel"
    refresh = timedelta(hours=8)

    def next_refresh(self, data: dict[str, Any]) -> timedelta:
        try:
            h = float(self.settings.get("every_hours") or 8)
        except (TypeError, ValueError):
            h = 8
        return timedelta(hours=max(1.0, h))

    def __init__(self, *a: Any, **k: Any):
        super().__init__(*a, **k)
        self._token: str | None = None
        self._token_until = 0.0
        self._refresh: str | None = None
        self._refresh_until = 0.0
        self._stations: dict[str, dict[str, Any]] = {}  # near home (and ours), by node_id
        self._stations_at = 0.0
        self._ours: str | None = None
        self._lock = asyncio.Lock()  # one call at a time, as the service asks

    # --- the API -----------------------------------------------------------------------------

    def _keys(self) -> tuple[str, str]:
        return os.environ.get("FUEL_FINDER_CLIENT_ID", ""), os.environ.get("FUEL_FINDER_CLIENT_SECRET", "")

    async def _auth(self) -> str:
        now = time.time()
        if self._token and now < self._token_until - 120:
            return self._token
        cid, secret = self._keys()
        r = None
        if self._refresh and now < self._refresh_until - 120:  # the service asks for refreshes, not new sign-ins
            r = await self.http.post(f"{BASE}/api/v1/oauth/regenerate_access_token", json={"client_id": cid, "refresh_token": self._refresh}, headers=UA, timeout=30)
            if r.status_code != 200:
                r, self._refresh = None, None
        if r is None:
            r = await self.http.post(f"{BASE}/api/v1/oauth/generate_access_token", json={"client_id": cid, "client_secret": secret}, headers=UA, timeout=30)
        if r.status_code != 200:
            raise RuntimeError(f"Fuel Finder wouldn't sign in (HTTP {r.status_code}): check FUEL_FINDER_CLIENT_ID and _SECRET")
        d = r.json()
        d = d.get("data", d) if isinstance(d, dict) else {}
        self._token = d.get("access_token")
        if not self._token:
            raise RuntimeError("Fuel Finder's sign-in gave no token")
        self._token_until = now + float(d.get("expires_in") or 3600)
        if d.get("refresh_token"):
            self._refresh = d["refresh_token"]
            self._refresh_until = now + float(d.get("refresh_token_expires_in") or 172800)
        return self._token

    async def _pages(self, path: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        async with self._lock:
            for n in range(1, MAX_PAGES + 1):
                token = await self._auth()
                r = await self.http.get(f"{BASE}{path}", params={"batch-number": n}, headers={**UA, "Authorization": f"Bearer {token}"}, timeout=60)
                if r.status_code == 401:  # the token's gone stale: once more with a new one
                    self._token = None
                    token = await self._auth()
                    r = await self.http.get(f"{BASE}{path}", params={"batch-number": n}, headers={**UA, "Authorization": f"Bearer {token}"}, timeout=60)
                if r.status_code == 429:
                    await asyncio.sleep(30)
                    r = await self.http.get(f"{BASE}{path}", params={"batch-number": n}, headers={**UA, "Authorization": f"Bearer {token}"}, timeout=60)
                if r.status_code in (400, 404) and out:  # past the last page
                    break
                r.raise_for_status()
                rows = _rows(r.json())
                out += rows
                if len(rows) < 500:
                    break
                await asyncio.sleep(0.7)  # well under 100 a minute
        return out

    # --- which stations ---------------------------------------------------------------------------

    def _home(self) -> tuple[float, float] | None:
        loc = self.config.location
        try:
            return float(loc["lat"]), float(loc["lon"])
        except (KeyError, TypeError, ValueError):
            return None

    async def _load_stations(self) -> None:
        home = self._home()
        near = float(self.settings.get("near_miles") or 3)
        want = str(self.settings.get("station") or "").lower().split()
        keep: dict[str, dict[str, Any]] = {}
        ours = None
        for s in await self._pages("/api/v1/pfs"):
            loc = s.get("location") or {}
            nid = s.get("node_id")
            if not nid or s.get("permanent_closure"):
                continue
            try:
                pos = (float(loc["latitude"]), float(loc["longitude"]))
            except (KeyError, TypeError, ValueError):
                continue
            text = " ".join(str(x or "") for x in (s.get("trading_name"), s.get("brand_name"), loc.get("address_line_1"), loc.get("address_line_2"), loc.get("postcode"))).lower()
            is_ours = bool(want) and all(w in text for w in want)
            d = miles_between(home, pos) if home else None
            if not is_ours and (d is None or d > near):
                continue
            name = str(s.get("trading_name") or s.get("brand_name") or "?").strip()
            brand = str(s.get("brand_name") or "").strip()
            keep[nid] = {
                "id": nid,
                "name": _with_brand(_short_name(_nice(name)), _nice(brand)),
                "brand": _nice(brand),
                "street": _street(loc, name),
                "postcode": str(loc.get("postcode") or ""),
                "miles": round(d, 1) if d is not None else None,
                "closed": bool(s.get("temporary_closure")),
                "supermarket": bool(s.get("is_supermarket_service_station")),
            }
            if is_ours and (ours is None or (d or 99) < (keep[ours]["miles"] or 99)):
                ours = nid
        if not keep:
            raise RuntimeError("Fuel Finder gave no forecourts near home")
        if want and not ours:
            log.warning("fuel: no forecourt matches providers: fuel: station: %r", self.settings.get("station"))
        self._stations, self._ours, self._stations_at = keep, ours, time.time()
        log.info("fuel: %d forecourts within %s miles of home; ours: %s", len(keep), near, keep[ours]["name"] if ours else "none")

    # --- the prices --------------------------------------------------------------------------------

    async def fetch(self) -> dict[str, Any]:
        cid, secret = self._keys()
        if not cid or not secret:
            return {"configured": False}
        if not self._stations or time.time() - self._stations_at > STATIONS_EVERY:
            await self._load_stations()
        prices: dict[str, dict[str, Any]] = {}
        for row in await self._pages("/api/v1/pfs/fuel-prices"):
            nid = row.get("node_id")
            if nid not in self._stations:
                continue
            p = {}
            for f in row.get("fuel_prices") or []:
                g = str(f.get("fuel_type") or "").upper()
                v = _price(f.get("price"))
                if g in GRADES and v:
                    p[g] = {"p": v, "since": f.get("price_change_effective_timestamp") or f.get("price_last_updated")}
            prices[nid] = p
        stations = []
        for nid, s in self._stations.items():
            if nid in prices and not s["closed"]:
                stations.append({**s, "ours": nid == self._ours, "prices": {g: v["p"] for g, v in prices[nid].items()}, "since": {g: v["since"] for g, v in prices[nid].items()}})
        ours = next((s for s in stations if s["ours"]), None)
        if ours:
            self._note_history(ours["prices"])
            from . import trips  # trips kept before there were prices get theirs

            if (p := trips.provider()) and p.costs_again():
                p.hub.set_data(p.id, p.view())
        cheapest = {}
        for g in GRADES:
            have = sorted((s for s in stations if g in s["prices"]), key=lambda s: (s["prices"][g], s["miles"] or 99))
            if have:
                cheapest[g] = [{"id": s["id"], "name": s["name"], "street": s["street"], "miles": s["miles"], "p": s["prices"][g]} for s in have[:5]]
        return {
            "configured": True,
            "ours": ours,
            "cheapest": cheapest,
            "near_miles": float(self.settings.get("near_miles") or 3),
            "stations": len(stations),
            "grades": GRADES,
            "fetched": round(time.time()),
        }

    def _note_history(self, prices: dict[str, float]) -> None:
        h = load_history()
        day = datetime.now().strftime("%Y-%m-%d")
        if h.get(day) == prices:
            return
        h[day] = prices
        cutoff = (datetime.now() - timedelta(days=800)).strftime("%Y-%m-%d")
        h = {d: v for d, v in sorted(h.items()) if d >= cutoff}
        HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = HISTORY_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(h, indent=0))
        tmp.replace(HISTORY_PATH)


def load_history() -> dict[str, dict[str, float]]:
    try:
        d = json.loads(HISTORY_PATH.read_text())
        return d if isinstance(d, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def price_on(day: str, grade: str) -> float | None:
    """Our station's price for this grade on that day (pence a litre): that day's, else the last before, else the first after."""
    h = load_history()
    days = sorted(d for d, v in h.items() if isinstance(v, dict) and grade in v)
    if not days:
        return None
    before = [d for d in days if d <= day]
    return h[before[-1] if before else days[0]][grade]
