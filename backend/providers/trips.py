"""Car trips: the car display reads the car through an OBD adapter, and sends each trip here.

The car display (devices/car/) talks to an ELM327-type Bluetooth LE adapter in the car's OBD port
(a Veepeak OBDCheck BLE). While the engine runs it shows the car's gauges, adds up the trip, and
keeps it in its own flash, so a trip survives the power going off with the ignition. It sends:

- every 15 s while it can see the car, how things are now ("live"): speed, revs, temperatures,
  fuel, the battery, the trip so far, any fault codes;
- each finished trip, once (the Pi answers with its id, and the display then forgets it).

Both ride on its usual ask (POST /api/car, core/car.py), so they cost no extra connections over
mobile data. Trips are kept in data/trips.jsonl, one per line. The "trips" data has the live
state, the latest trips and totals for the week, month and year, for the dashboard's Car screen
and the phone's "The car" page. Each trip's end goes in the logbook and the DOS stream.

Fuel: a diesel can't be judged by its airflow alone (it runs lean, by changing amounts), so the
display uses, in turn: the engine's own fuel rate (PID 5E) if the car gives it; the airflow and
the measured air-fuel ratio (lambda); or nothing. Failing those, a trip's fuel here is the fall in
the fuel gauge times the tank's size (rough for one trip; fair over many).

Fault codes: the display reads the engine's standard list (stored, pending, permanent) and every
other control unit's own codes (the 4WD, ABS, gearbox...: UDS, as a garage's tool), each with its
unit's CAN address ("760"; "" for the engine's standard list). Each code's history is kept in
data/car_faults.json: when first and last seen, whether it's failing now, and when it went (once
every unit has been read and it's no longer there). New codes aren't logged as they turn up: at
the trip's end, one line in the logbook and the DOS stream says how many ("3 new fault codes"),
counting only those still there. Names for the units: what each says it is, or `units:` here ("760": ABS).

The time: the display only knows it from the internet. A trip that never knew it says how long
ago it ended (same power-on), or the last time the display knew ("after"): it's placed just
after that (and after the trip before), marked rough_time.

    providers:
      trips:
        cars:
          - id: suv            # as under ring: drive: cars: (its name comes from there)
            vin: ""            # the car's VIN; empty: learned (see car_for)
            sig: ""            # for a car that gives no VIN: its signature (the Pi logs it); empty: learned
            fuel: diesel       # or petrol: the display's told, for a car that doesn't say
            tank_litres: 65
        units: {}              # optional names for control units by CAN address, "760": ABS (or under a car)
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter

from ..core import logbook, stream
from . import fuel as fuel_prices
from ..core.config import DATA_DIR
from ..core.provider import Provider, register

log = logging.getLogger(__name__)

TRIPS_PATH = DATA_DIR / "trips.jsonl"
FAULTS_PATH = DATA_DIR / "car_faults.json"
IDS_PATH = DATA_DIR / "car_ids.json"  # learned: which VIN and which signature is which car
KIND = {1: "stored", 2: "pending", 4: "permanent", 8: "now"}  # the display's bits
LIVE_FRESH_S = 60  # live data older than this: no longer "driving now"
RECENT = 30  # trips in the data
KM_PER_MILE = 1.609344
LITRES_PER_GALLON = 4.54609  # imperial
MIN_KM = 0.2  # shorter (moving the car on the drive): kept, but not announced
SAMPLES_MAX = 720
SAMPLED = 5  # trips sent with their speed graph

router = APIRouter(prefix="/api/trips", tags=["trips"])
_lock = threading.Lock()
_provider: "Trips | None" = None


def miles(km: float | None) -> float | None:
    return None if km is None else km / KM_PER_MILE


def mpg(km: float | None, litres: float | None) -> float | None:
    """Miles per (imperial) gallon; None without both, or with too little fuel to judge."""
    if not km or not litres or litres < 0.05:
        return None
    return (km / KM_PER_MILE) / (litres / LITRES_PER_GALLON)


def _num(v: Any, lo: float, hi: float) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if lo <= x <= hi else None


def _nums(v: Any, lo: float, hi: float) -> list[float | None]:
    return [_num(x, lo, hi) for x in v[:SAMPLES_MAX]] if isinstance(v, list) else []


def _code_ok(c: str) -> bool:
    return len(c) in (5, 8) and c[0] in "PCBU" and all(x in "0123456789ABCDEF-" for x in c[1:])


def _faults(v: Any) -> list[dict[str, Any]]:
    """Fault codes as the display sends them: {c: code, m: unit address ("000": the engine's
    standard list), k: bits}; or plain strings (the first firmware)."""
    out = []
    for x in v[:48] if isinstance(v, list) else []:
        if isinstance(x, str):
            x = {"c": x, "m": "000", "k": 1}
        if not isinstance(x, dict):
            continue
        code = str(x.get("c") or "").upper()[:8]
        unit = str(x.get("m") or "").upper()[:3]
        if not _code_ok(code):
            continue
        out.append({"code": code, "unit": "" if unit in ("", "000", "0") else unit, "kind": int(_num(x.get("k"), 0, 255) or 0)})
    return out


def _kinds(k: int) -> list[str]:
    return [name for bit, name in KIND.items() if k & bit]


def matters(f: dict[str, Any]) -> bool:
    """A code worth showing on the screens: failing now, pending, or in the engine's standard list.
    (A unit's long-stored history codes are only on the phone's list.)"""
    k = f.get("kind") or 0
    return bool(k & 8 or k & 2 or not f.get("unit"))


def _codes(v: Any) -> list[str]:
    return [f["code"] for f in _faults(v)]


def _place(v: Any) -> list[float] | None:
    if not isinstance(v, list) or len(v) != 2:
        return None
    lat, lon = _num(v[0], -90, 90), _num(v[1], -180, 180)
    return None if lat is None or lon is None or (lat == 0 and lon == 0) else [round(lat, 5), round(lon, 5)]


def _gps(v: Any) -> dict[str, Any] | None:
    """The GPS part of a trip (devices/car/src/obd.cpp writeRoute): the route rebuilt from its
    steps, a [lat, lon] (or None: no position then) for each speed sample. Kept on the Pi only:
    the view the screens get (Trips.view) has none of it."""
    if not isinstance(v, dict) or not (start := _place(v.get("start"))):
        return None
    base = v.get("base") if isinstance(v.get("base"), list) and len(v["base"]) == 2 else None
    route: list[list[float] | None] = []
    if base and all(isinstance(b, int) for b in base):
        lat, lon = base
        dl, dn = v.get("dlat") or [], v.get("dlon") or []
        for a, b in zip(dl[:SAMPLES_MAX], dn[:SAMPLES_MAX]):
            if isinstance(a, int) and isinstance(b, int) and abs(a) < 32768 and abs(b) < 32768:
                lat, lon = lat + a, lon + b
                route.append([round(lat / 1e4, 4), round(lon / 1e4, 4)] if abs(lat) <= 900000 and abs(lon) <= 1800000 else None)
            else:
                route.append(None)
    alt = v.get("alt") if isinstance(v.get("alt"), list) else [None, None]
    return {
        "start": start,
        "end": _place(v.get("end")),
        "km": round(_num(v.get("km"), 0, 3000) or 0, 2),
        "max_kmh": _num(v.get("max_kmh"), 0, 400),
        "alt": [_num(alt[0] if alt else None, -500, 9000), _num(alt[1] if len(alt) > 1 else None, -500, 9000)],
        "route": route,
    }


def tidy_trip(raw: dict[str, Any], now: float, prev_end: float = 0) -> dict[str, Any] | None:
    """A trip as the display sent it, checked and in the Pi's terms (unix start and end)."""
    tid = str(raw.get("id") or "")[:40]
    secs = _num(raw.get("secs"), 0, 86400 * 2)
    if not tid or secs is None:
        return None
    start = _num(raw.get("start"), 1.7e9, now + 600)
    # No clock in the car for the whole trip (no hotspot): the display says how long ago it ended,
    # if it's still the same power-on; failing that, it was after the last time the display knew
    # (and after the trip before): just after that; failing that, it ended about when it arrived.
    placed = "clock"
    if start is None:
        ago = _num(raw.get("ended_ago"), 0, 86400 * 30)
        after = _num(raw.get("after"), 1.7e9, now)
        if ago is not None:
            end, placed = now - ago, "ended_ago"
        elif after and max(after, prev_end) + 60 + secs <= now:
            end, placed = max(after, prev_end) + 60 + secs, "after"
        else:
            end, placed = now, "arrival"
        start, rough = end - secs, True
    else:
        end, rough = start + secs, False
    pct = raw.get("fuel_pct") if isinstance(raw.get("fuel_pct"), list) else [None, None]
    volts = raw.get("volts") if isinstance(raw.get("volts"), list) else [None, None]
    return {
        "id": tid,
        "vin": str(raw.get("vin") or "")[:17],
        "sig": str(raw.get("sig") or "")[:8],
        "start": round(start),
        "end": round(end),
        "rough_time": rough,
        "placed": placed,
        "secs": round(secs),
        "idle_secs": round(_num(raw.get("idle"), 0, secs) or 0),
        "km": round(_num(raw.get("km"), 0, 3000) or 0, 2),
        "max_kmh": _num(raw.get("max_kmh"), 0, 300),
        "fuel_l": _num(raw.get("fuel_l"), 0, 200),
        "fuel_how": str(raw.get("fuel_how") or "")[:10],
        "fuel_pct": [_num(pct[0] if pct else None, 0, 100), _num(pct[1] if len(pct) > 1 else None, 0, 100)],
        "coolant_max": _num(raw.get("coolant_max"), -40, 200),
        "volts": [_num(volts[0] if volts else None, 5, 20), _num(volts[1] if len(volts) > 1 else None, 5, 20)],
        "rest_volts": _num(raw.get("rest_volts"), 5, 20),
        "brakes": int(_num(raw.get("brakes"), 0, 999) or 0),
        "accel": int(_num(raw.get("accel"), 0, 999) or 0),
        "ended": str(raw.get("ended") or "")[:20],
        "faults": _faults(raw.get("codes")),
        "events": [
            {"code": f["code"], "unit": f["unit"], "at": int(_num(e.get("at"), 0, 86400 * 2) or 0), "kmh": _num(e.get("kmh"), 0, 300)}
            for e in (raw.get("events") or [])[:8]
            if isinstance(e, dict) and (f := (_faults([e]) or [None])[0])
        ],
        "every": int(_num(raw.get("every"), 1, 3600) or 10),
        "kmh": _nums(raw.get("kmh"), 0, 300),
        "rpm": _nums(raw.get("rpm"), 0, 9000),
        "gps": _gps(raw.get("gps")),
        "got": round(now),
    }


def load_trips() -> list[dict[str, Any]]:
    out = []
    try:
        with TRIPS_PATH.open() as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except FileNotFoundError:
        pass
    return out


def _period_start(kind: str, now: datetime) -> float:
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if kind == "week":
        return (day - timedelta(days=day.weekday())).timestamp()
    if kind == "month":
        return day.replace(day=1).timestamp()
    if kind == "year":
        return day.replace(month=1, day=1).timestamp()
    return 0.0


def is_practice(raw: dict[str, Any]) -> bool:
    """A trip or reading from the car display's practice mode (made up: never kept or announced).
    Its finished trips carry the made-up VIN and signature rather than a flag."""
    return bool(raw.get("sim")) or str(raw.get("sig") or "").upper() == "SIM" or str(raw.get("vin") or "").upper().startswith("SIMULATED")


@register
class Trips(Provider):
    id = "trips"
    refresh = timedelta(minutes=15)  # nothing to fetch: trips arrive from the car display
    router = router

    def __init__(self, *a: Any, **k: Any):
        super().__init__(*a, **k)
        global _provider
        _provider = self
        self._live: dict[str, Any] | None = None
        self._live_at = 0.0
        self._ids = self._load_ids()
        self._faults = self._load_faults()  # {"names": {unit: name}, "codes": {"unit:code": {...}}}
        self._faults_saved = time.time()

    # --- the cars ---------------------------------------------------------------------------

    def cars(self) -> list[dict[str, Any]]:
        """config.yaml's cars (trips: cars:), with their names from ring: drive: cars:."""
        named = {}
        ring = self.config.providers.get("ring") or {}
        for c in (ring.get("drive") or {}).get("cars") or []:
            if isinstance(c, dict) and c.get("id"):
                named[c["id"]] = c.get("name") or c["id"]
        out = []
        for c in self.settings.get("cars") or []:
            if isinstance(c, dict) and c.get("id"):
                out.append({**c, "name": c.get("name") or named.get(c["id"]) or c["id"].title()})
        return out

    def car_for(self, vin: str, sig: str = "") -> dict[str, Any]:
        """Which car this is. By its VIN (config.yaml's, or learned); many older cars don't give
        one, so else by its signature (the display's hash of its protocol and the readings it has:
        config.yaml's `sig:`, or learned). A car never seen before is the first car in config.yaml
        that hasn't been seen yet, and is learned as that one (so take the display to each car in
        turn the first time, in config.yaml's order, or set `vin:` or `sig:`)."""
        cars = self.cars()
        by_id = {c["id"]: c for c in cars}
        vin, sig = vin.upper()[:17], sig.upper()[:8]
        if sig == "SIM" or vin.startswith("SIMULATED"):  # practice mode: no real car
            vin = sig = ""
        learned = self._ids
        for c in cars:
            if vin and str(c.get("vin") or "").upper() == vin:
                return self._learn(c, vin, sig)
        if vin and learned["vin"].get(vin) in by_id:
            return self._learn(by_id[learned["vin"][vin]], vin, sig)
        for c in cars:
            if sig and str(c.get("sig") or "").upper() == sig:
                return self._learn(c, vin, sig)
        if sig and learned["sig"].get(sig) in by_id:
            return self._learn(by_id[learned["sig"][sig]], vin, sig)
        if not vin and not sig:  # nothing to go on (the first firmware): the first car
            return cars[0] if cars else {"id": "car", "name": "The car"}
        known = set(learned["vin"].values()) | set(learned["sig"].values())
        for c in cars:
            if c["id"] not in known and not c.get("vin") and not c.get("sig"):
                log.info("trips: a car not seen before (VIN %s, signature %s) is taken to be %s", vin or "not given", sig or "-", c["name"])
                return self._learn(c, vin, sig)
        log.warning("trips: a car that isn't in config.yaml (VIN %s, signature %s): add it under trips: cars:", vin or "not given", sig or "-")
        tail = vin[-4:] if vin else sig[-4:]
        return {"id": f"car-{tail}", "name": f"Car ...{tail}"}

    def _learn(self, car: dict[str, Any], vin: str, sig: str) -> dict[str, Any]:
        changed = False
        for kind, key in (("vin", vin), ("sig", sig)):
            if key and self._ids[kind].get(key) != car["id"]:
                self._ids[kind][key] = car["id"]
                changed = True
        if changed:
            IDS_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = IDS_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._ids, indent=1))
            tmp.replace(IDS_PATH)
            log.info("trips: %s is VIN %s, signature %s", car["name"], vin or "(not given)", sig or "-")
        return car

    # --- arriving from the car display --------------------------------------------------------

    def live(self, raw: dict[str, Any]) -> dict[str, Any]:
        """The car's readings now. Which car it is (the display's told its fuel)."""
        now = time.time()
        car = self.car_for(str(raw.get("vin") or ""), "" if raw.get("sim") else str(raw.get("sig") or ""))
        trip = raw.get("trip") if isinstance(raw.get("trip"), dict) else {}
        faults = _faults(raw.get("codes"))
        sim = is_practice(raw)
        self._live = {
            "car": car["id"],
            "name": car["name"],
            "engine": bool(raw.get("engine")),
            "sim": sim,  # the display's practice mode
            "kmh": _num(raw.get("kmh"), 0, 300),
            "rpm": _num(raw.get("rpm"), 0, 9000),
            "coolant": _num(raw.get("coolant"), -40, 200),
            "fuel_pct": _num(raw.get("fuel_pct"), 0, 100),
            "volts": _num(raw.get("volts"), 5, 20),
            "ambient": _num(raw.get("ambient"), -40, 80),
            "boost_bar": _num(raw.get("boost_bar"), -1, 4),
            "mil": bool(raw.get("mil")),
            "codes": [f["code"] for f in faults if matters(f)],
            "trip": {
                "secs": _num(trip.get("secs"), 0, 86400 * 2),
                "km": _num(trip.get("km"), 0, 3000),
                "fuel_l": _num(trip.get("fuel_l"), 0, 200),
            } if trip else None,
        }
        self._live_at = now
        if not sim:  # practice mode's made-up fault isn't the car's
            if isinstance(raw.get("units"), dict):
                self._faults["names"].update({f"{car['id']}:{str(k).upper()[:3]}": str(v)[:24] for k, v in list(raw["units"].items())[:32] if str(v).strip()})
            self._note_faults(car, faults, bool(raw.get("faults_full")), bool(raw.get("mil")), now)
        self.hub.set_data(self.id, self.view())
        return car

    # --- fault codes ----------------------------------------------------------------------------

    def _load_ids(self) -> dict[str, dict[str, str]]:
        try:
            d = json.loads(IDS_PATH.read_text())
            return {"vin": dict(d.get("vin") or {}), "sig": dict(d.get("sig") or {})}
        except (FileNotFoundError, ValueError, AttributeError):
            return {"vin": {}, "sig": {}}

    def _load_faults(self) -> dict[str, Any]:
        try:
            d = json.loads(FAULTS_PATH.read_text())
            if isinstance(d, dict):
                return {"names": dict(d.get("names") or {}), "codes": dict(d.get("codes") or {}), "unsaid": dict(d.get("unsaid") or {})}
        except (FileNotFoundError, ValueError):
            pass
        return {"names": {}, "codes": {}, "unsaid": {}}

    def _save_faults(self) -> None:
        FAULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = FAULTS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._faults, indent=1))
        tmp.replace(FAULTS_PATH)
        self._faults_saved = time.time()

    def unit_name(self, unit: str, car_id: str = "") -> str:
        """config.yaml's name for it (trips: units:, by address; or a car's own units:), else what it says it is."""
        if not unit:
            return "Engine (standard list)"
        named = {str(k).upper(): v for k, v in (self.settings.get("units") or {}).items()}
        for c in self.cars():
            if c["id"] == car_id:
                named.update({str(k).upper(): v for k, v in (c.get("units") or {}).items()})
        return str(named.get(unit) or self._faults["names"].get(f"{car_id}:{unit}") or f"Unit {unit}")

    def _note_faults(self, car: dict[str, Any], faults: list[dict[str, Any]], full: bool, mil: bool, now: float) -> None:
        codes = self._faults["codes"]
        mine = {k: v for k, v in codes.items() if v.get("car") == car["id"]}
        new, changed = [], False
        here = set()
        for f in faults:
            key = f"{f['unit']}:{f['code']}"
            here.add(key)
            had = codes.get(key)
            if not had or had.get("cleared"):
                new.append(f)
                codes[key] = {"car": car["id"], "code": f["code"], "unit": f["unit"], "first": round(now), "last": round(now), "kind": f["kind"], "cleared": None}
                changed = True
            else:
                if had.get("kind") != f["kind"]:
                    if f["kind"] & 8 and not had.get("kind", 0) & 8:
                        new.append(f)  # an old one failing again
                    had["kind"] = f["kind"]
                    changed = True
                had["last"] = round(now)
        if full:  # every unit read: what's not there any more has gone
            for key, v in mine.items():
                if key not in here and not v.get("cleared"):
                    v["cleared"] = round(now)
                    v["kind"] = 0
                    changed = True
        if changed or now - self._faults_saved > 600:
            self._save_faults()
        if not new and not mil:
            return
        # Not logged now (a drive can turn up dozens, some a misread): kept for the trip's end (_say_faults)
        unsaid = self._faults["unsaid"].setdefault(car["id"], {"keys": [], "mil": False})
        before = (len(unsaid["keys"]), unsaid["mil"])
        for f in new:
            key = f"{f['unit']}:{f['code']}"
            if key not in unsaid["keys"]:
                unsaid["keys"].append(key)
        unsaid["mil"] = unsaid["mil"] or mil
        if (len(unsaid["keys"]), unsaid["mil"]) != before:
            self._save_faults()

    def _say_faults(self, car: dict[str, Any]) -> None:
        """The codes new since the last trip, in one line, if any are still there."""
        unsaid = self._faults["unsaid"].pop(car["id"], None)
        if not unsaid:
            return
        self._save_faults()
        codes = self._faults["codes"]
        still = [codes[k] for k in unsaid["keys"] if k in codes and not codes[k].get("cleared")]
        if not still and not unsaid["mil"]:
            return
        failing = [v for v in still if matters(v)]
        n = len(still)
        bits = [f"{n} new fault code{'s' if n != 1 else ''}"] if n else []
        bits += [f"{len(failing)} failing now or pending"] if failing else []
        bits += ["engine light on"] if unsaid["mil"] else []
        text = f"{car['name']}: " + ", ".join(bits) + (" (the phone's car page has them)" if n else "")
        logbook.record("security", text, icon="car")
        stream.add("car", text, level="warn" if failing or unsaid["mil"] else "info")

    def faults_view(self) -> list[dict[str, Any]]:
        """Every code seen: failing now first, then pending or stored, then gone (the last 90 days)."""
        out = []
        cutoff = time.time() - 90 * 86400
        names = {c["id"]: c["name"] for c in self.cars()}
        for v in self._faults["codes"].values():
            if v.get("cleared") and v["cleared"] < cutoff:
                continue
            k = v.get("kind") or 0
            out.append({
                "code": v["code"],
                "unit": v.get("unit") or "",
                "unit_name": self.unit_name(v.get("unit") or "", v.get("car") or ""),
                "car": names.get(v.get("car"), v.get("car")),
                "kinds": _kinds(k),
                "now": bool(k & 8),
                "first": v.get("first"),
                "last": v.get("last"),
                "cleared": v.get("cleared"),
            })
        rank = lambda f: (bool(f["cleared"]), not f["now"], "pending" not in f["kinds"], f["unit"] != "", -(f["last"] or 0))
        return sorted(out, key=rank)

    def add_trip(self, raw: dict[str, Any]) -> str | None:
        """Keep a trip (once: the display may send it again if it missed the answer). Its id, to say it's safe."""
        now = time.time()
        if is_practice(raw):  # the display's practice mode: acknowledged, never kept (no logbook, no stream)
            log.info("trips: a practice trip from the car display (%s), not kept", raw.get("id"))
            return str(raw.get("id") or "")
        trips = load_trips()
        prev_end = max((x.get("end") or 0 for x in trips if str(x.get("id", "")).split("-")[0] == str(raw.get("id", "")).split("-")[0]), default=0)
        t = tidy_trip(raw, now, prev_end)
        if not t:
            log.warning("trips: a trip that doesn't make sense: %s", str(raw)[:200])
            return None
        car = self.car_for(t["vin"], t["sig"])
        t["car"] = car["id"]
        if t["fuel_l"] is None:
            t.update(self._fuel_by_gauge(t, car))
        t.update(self._cost(t, car))
        with _lock:
            if any(x.get("id") == t["id"] for x in trips):
                return t["id"]
            TRIPS_PATH.parent.mkdir(parents=True, exist_ok=True)
            with TRIPS_PATH.open("a") as f:
                f.write(json.dumps(t, separators=(",", ":")) + "\n")
        self._announce(t, car)
        self._say_faults(car)
        self.hub.set_data(self.id, self.view())
        return t["id"]

    def _fuel_by_gauge(self, t: dict[str, Any], car: dict[str, Any]) -> dict[str, Any]:
        a, b = t["fuel_pct"]
        tank = _num(car.get("tank_litres"), 10, 200)
        if a is None or b is None or not tank or a - b <= 0 or a - b > 60:
            return {}
        return {"fuel_l": round((a - b) / 100 * tank, 2), "fuel_how": "gauge"}

    def _cost(self, t: dict[str, Any], car: dict[str, Any]) -> dict[str, Any]:
        """What the trip's fuel cost at our station's price that day (providers/fuel.py)."""
        if not t.get("fuel_l"):
            return {}
        grade = str(car.get("grade") or fuel_prices.GRADE_FOR.get(str(car.get("fuel") or "diesel"), "B7_STANDARD"))
        ppl = fuel_prices.price_on(datetime.fromtimestamp(t["start"]).strftime("%Y-%m-%d"), grade)
        if not ppl:
            return {}
        return {"ppl": ppl, "grade": grade, "cost": round(t["fuel_l"] * ppl / 100, 2)}

    def costs_again(self) -> int:
        """Cost the trips that have no price yet (kept before prices came): when prices arrive."""
        trips, n = load_trips(), 0
        for t in trips:
            if t.get("cost") is None and t.get("fuel_l"):
                c = self._cost(t, next((x for x in self.cars() if x["id"] == t.get("car")), {}))
                if c:
                    t.update(c)
                    n += 1
        if n:
            log.info("trips: %d trips costed now that there are fuel prices", n)
            with _lock:
                tmp = TRIPS_PATH.with_suffix(".tmp")
                tmp.write_text("".join(json.dumps(t, separators=(",", ":")) + "\n" for t in trips))
                tmp.replace(TRIPS_PATH)
        return n

    def _km_per_litre(self, car_id: str) -> float | None:
        """The car's own, from its last 90 days (the engine's fuel figure; else the gauge, over 50 km at least)."""
        since = time.time() - 90 * 86400
        ts = [t for t in load_trips() if t.get("car") == car_id and (t.get("start") or 0) >= since and t.get("fuel_l")]
        best = [t for t in ts if t.get("fuel_how") != "gauge"] or ts
        km, litres = sum(t["km"] for t in best), sum(t["fuel_l"] for t in best)
        if km < (5 if best is not ts or not ts else 50) or litres < 0.5:
            return None
        return km / litres

    def for_display(self, car: dict[str, Any]) -> dict[str, Any]:
        """What the car display's told with its answer: the car's fuel, its range per 1% of fuel
        (km), and when fuel's low, the cheapest near home (a short line)."""
        out: dict[str, Any] = {}
        if car.get("fuel") in ("petrol", "diesel"):
            out["fuel"] = car["fuel"]
        tank = _num(car.get("tank_litres"), 10, 200)
        kpl = self._km_per_litre(car["id"])
        if tank and kpl:
            out["km_pct"] = round(tank / 100 * kpl, 2)
        pct = (self._live or {}).get("fuel_pct") if self._live and self._live.get("car") == car["id"] else None
        low_pct = float(self.settings.get("low_fuel_pct") or 20)
        range_mi = pct * out["km_pct"] / KM_PER_MILE if pct is not None and "km_pct" in out else None
        if pct is not None and (pct <= low_pct or (range_mi is not None and range_mi < 40)):
            tip = self.cheapest_for(car)
            if tip:
                out["fill"] = tip["short"]
        return out

    def cheapest_for(self, car: dict[str, Any]) -> dict[str, Any] | None:
        """The cheapest open forecourt near home for this car's fuel, and how it compares with ours."""
        f = ((self.hub.get("fuel") if self.hub else None) or {}).get("data")
        if not isinstance(f, dict) or not f.get("configured"):
            return None
        grade = str(car.get("grade") or fuel_prices.GRADE_FOR.get(str(car.get("fuel") or "diesel"), "B7_STANDARD"))
        best = (f.get("cheapest") or {}).get(grade) or []
        if not best:
            return None
        b = best[0]
        ours_st = f.get("ours") or {}
        ours = ours_st.get("prices", {}).get(grade)
        if ours is not None and ours <= b["p"]:  # ours is as cheap as any: say ours
            b = {"id": ours_st.get("id"), "name": ours_st.get("name") or "ours", "street": ours_st.get("street") or "", "miles": ours_st.get("miles"), "p": ours}
        tank = _num(car.get("tank_litres"), 10, 200) or 50
        pct = (self._live or {}).get("fuel_pct") or 20
        fill_l = tank * (100 - pct) / 100
        saving = (ours - b["p"]) * fill_l / 100 if ours else None
        is_ours = ours is not None and b["p"] >= ours
        name = b["name"] if len(b["name"]) <= 22 else b["name"][:23].rsplit(" ", 1)[0]  # the display's line: whole words
        short = f"{name} {b['p']:.1f}p" + (f" {b['miles']:.1f}mi" if b.get("miles") is not None else "")
        return {**b, "grade": grade, "ours_p": ours, "fill_litres": round(fill_l, 1), "saving": round(saving, 2) if saving and saving > 0.2 else None, "is_ours": is_ours, "short": short}

    def _fuel_view(self, live: dict[str, Any] | None) -> dict[str, Any] | None:
        """For the phone: our station's prices, and for each car its range now (or when last seen) and the cheapest near home."""
        f = ((self.hub.get("fuel") if self.hub else None) or {}).get("data")
        if not isinstance(f, dict) or not f.get("configured"):
            return None
        ours = f.get("ours") or {}
        cars = []
        for c in self.cars():
            tip = self.cheapest_for(c)
            seen = self._live if self._live and self._live.get("car") == c["id"] else None
            info = self.for_display(c)
            rng = seen["fuel_pct"] * info["km_pct"] / KM_PER_MILE if seen and seen.get("fuel_pct") is not None and "km_pct" in info else None
            cars.append({"car": c["name"], "grade": tip["grade"] if tip else None, "range_mi": round(rng) if rng is not None else None,
                         "fuel_pct": seen.get("fuel_pct") if seen else None, "cheapest": tip, "ours_p": tip["ours_p"] if tip else None})
        return {"ours": {"name": ours.get("name"), "street": ours.get("street"), "prices": ours.get("prices") or {}, "since": ours.get("since") or {}} if ours else None,
                "cars": cars, "grades": f.get("grades") or {}, "near_miles": f.get("near_miles"), "cheapest": f.get("cheapest") or {}, "fetched": f.get("fetched")}

    def _announce(self, t: dict[str, Any], car: dict[str, Any]) -> None:
        if t["km"] < MIN_KM:
            return
        mi = miles(t["km"]) or 0
        mins = max(1, round(t["secs"] / 60))
        dur = f"{mins} min" if mins < 60 else f"{mins // 60} h {mins % 60:02d} min"
        m = mpg(t["km"], t["fuel_l"]) if t.get("fuel_how") != "gauge" else None  # one trip's gauge fall is too rough to quote
        text = f"{car['name']}: {mi:.1f} miles in {dur}" + (f", {m:.0f} mpg" if m else "") + (f", about £{t['cost']:.2f} of fuel" if t.get("cost") else "")
        logbook.record("people", text, icon="car")
        stream.add("car", text)

    # --- the numbers ---------------------------------------------------------------------------

    def view(self) -> dict[str, Any]:
        now = datetime.now()
        trips = sorted(load_trips(), key=lambda t: t.get("start") or 0)
        names = {c["id"]: c["name"] for c in self.cars()}

        def totals(since: float) -> dict[str, Any]:
            ts = [t for t in trips if (t.get("start") or 0) >= since]
            km = sum(t.get("km") or 0 for t in ts)
            fuelled = [t for t in ts if t.get("fuel_l")]
            fkm, fl = sum(t["km"] for t in fuelled), sum(t["fuel_l"] for t in fuelled)
            return {
                "trips": len(ts),
                "miles": round(miles(km) or 0, 1),
                "hours": round(sum(t.get("secs") or 0 for t in ts) / 3600, 1),
                "litres": round(fl, 1) if fuelled else None,
                "mpg": round(m, 1) if (m := mpg(fkm, fl)) else None,
                "idle_pct": round(100 * sum(t.get("idle_secs") or 0 for t in ts) / max(1, sum(t.get("secs") or 0 for t in ts))) if ts else None,
                # the fuel's cost, at our station's price each day (trips with a fuel figure)
                "cost": round(sum(t["cost"] for t in costed), 2) if (costed := [t for t in ts if t.get("cost") is not None]) else None,
                "p_per_mile": round(100 * sum(t["cost"] for t in costed) / (miles(sum(t["km"] for t in costed)) or 1), 1) if costed and sum(t["km"] for t in costed) > 1 else None,
            }

        days = []
        for back in range(29, -1, -1):
            d0 = (now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=back)).timestamp()
            km = sum(t.get("km") or 0 for t in trips if d0 <= (t.get("start") or 0) < d0 + 86400)
            days.append({"day": datetime.fromtimestamp(d0).strftime("%Y-%m-%d"), "miles": round(miles(km) or 0, 1)})

        def brief(t: dict[str, Any], samples: bool) -> dict[str, Any]:
            return {
                "id": t["id"],
                "car": names.get(t.get("car"), t.get("car")),
                "start": t.get("start"),
                "end": t.get("end"),
                "rough_time": t.get("rough_time"),
                "placed": t.get("placed"),
                "mins": round((t.get("secs") or 0) / 60),
                "miles": round(miles(t.get("km")) or 0, 1),
                "mpg": round(m, 1) if (m := mpg(t.get("km"), t.get("fuel_l"))) and t.get("fuel_how") != "gauge" else None,
                "cost": t.get("cost"),
                "cost_rough": t.get("fuel_how") == "gauge",
                "ppl": t.get("ppl"),
                "max_mph": round(miles(t["max_kmh"])) if t.get("max_kmh") is not None else None,
                "avg_mph": round((miles(t.get("km")) or 0) / max(1, (t.get("secs") or 0) - (t.get("idle_secs") or 0)) * 3600) if t.get("secs") else None,
                "idle_pct": round(100 * (t.get("idle_secs") or 0) / max(1, t.get("secs") or 1)),
                "brakes": t.get("brakes") or 0,
                "accel": t.get("accel") or 0,
                "coolant_max": t.get("coolant_max"),
                "volts": t.get("volts"),
                "rest_volts": t.get("rest_volts"),
                "codes": [f["code"] for f in t["faults"] if matters(f)] if "faults" in t else (t.get("codes") or []),
                "events": [
                    {**e, "unit_name": self.unit_name(e.get("unit") or "", t.get("car") or ""), "mph": round(miles(e["kmh"])) if e.get("kmh") is not None else None}
                    for e in t.get("events") or []
                ],
                "ended": t.get("ended"),
                "every": t.get("every") or 10,
                # The speed through the trip, for its graph: the newest few only (the data goes to every screen).
                "mph": [None if v is None else round(v / KM_PER_MILE) for v in (t.get("kmh") or [])] if samples else [],
            }

        live = self._live if self._live and time.time() - self._live_at < LIVE_FRESH_S else None
        if live:
            latest_codes = live.get("codes")
        else:  # since the car was last seen: what's in the fault history, not gone
            latest_codes = [f["code"] for f in self.faults_view() if not f["cleared"] and (f["now"] or "pending" in f["kinds"] or not f["unit"])]
        return {
            "cars": [{"id": c["id"], "name": c["name"]} for c in self.cars()],
            "live": live,
            "seen": round(self._live_at) if self._live_at else None,
            "last_seen": {k: (self._live or {}).get(k) for k in ("fuel_pct", "volts", "coolant", "mil")} if self._live else None,
            "codes": latest_codes or [],
            "faults": self.faults_view(),
            "fuel": self._fuel_view(live),
            "week": totals(_period_start("week", now)),
            "month": totals(_period_start("month", now)),
            "year": totals(_period_start("year", now)),
            "all": totals(0),
            "days": days,
            "recent": [brief(t, i < SAMPLED) for i, t in enumerate(reversed(trips[-RECENT:]))],
        }

    async def fetch(self) -> dict[str, Any]:
        return self.view()


@router.get("")
def get_trips():
    return _provider.view() if _provider else {"recent": []}


def provider() -> "Trips | None":
    return _provider
