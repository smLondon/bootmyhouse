"""The phone page's Stats tab: the last 7 or 30 days, from the logs the house already keeps.

    GET /api/phone/stats?days=7  ->  {"days", "movement", "rooms", "people", "heating", "energy"}

- movement: each time a room's motion sensor goes from clear to movement (the logbook's
  "Movement in the …" entries; kept 31 days), counted per room and hour of the day, and
  when the house usually wakes up and goes quiet (rooms other than bedrooms).
- front door: the doorbell's rings and motion per hour (data/energy/ring.jsonl; its motion
  faces the street, so it's shaded on its own), and the cars leaving and coming back to
  the drive (the logbook's, from the doorbell's pictures, so the times are approximate).
- rooms: how long each person spends in each room, from Bluetooth (providers/ble.py;
  data/energy/person_rooms.jsonl, from 14 Dec 2026). While their phone's quiet they count as
  where they were if that's where it's next heard (a night's sleep); otherwise as not known.
- people: comings and goings (data/energy/presence.jsonl): hours out per day, and the
  usual first time out and last time back. Phones on the Wi-Fi, so it's only as good as
  presence is.
- heating: the heating assistant's 5-minute samples: boiler hours a day, the average
  outside, the day's gas, and what turning down saved.
- energy: Octopus's daily cost per fuel (complete days only; readings arrive a day or so
  late), and the appliances' cycles (data/energy/appliances.jsonl).
"""

from __future__ import annotations

import re
import time
from collections import defaultdict
from datetime import datetime, timedelta
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request

from . import demo, logbook
from .admin import admin
from .config import DATA_DIR

router = APIRouter(prefix="/api/phone/stats", tags=["stats"])

CYCLES_LOG = DATA_DIR / "energy" / "appliances.jsonl"
PRESENCE_LOG = DATA_DIR / "energy" / "presence.jsonl"
ROOMS_LOG = DATA_DIR / "energy" / "person_rooms.jsonl"
RING_LOG = DATA_DIR / "energy" / "ring.jsonl"
CAR = re.compile(r"The (.+?) (left|arrived on) the drive")
# Rooms since renamed (config.yaml, stats: renamed: {old name: new name}): their old entries count under the new name.
MIN_TRIP = 3600  # shorter than this isn't a trip out (a phone dropping off the Wi-Fi)
QUIET_GAP = 12 * 3600  # a phone quiet for longer than this: no telling where they were
MORNING = (4 * 60 + 30, 12 * 60)  # first movement of the day is looked for in here
EVENING_FROM = 18 * 60  # and the last from here until MORNING's start the next day


def _data(hub: Any, pid: str) -> dict[str, Any]:
    return ((hub.get(pid) or {}).get("data")) or {}


def hhmm(m: float) -> str:
    m = int(round(m)) % (24 * 60)
    return f"{m // 60:02d}:{m % 60:02d}"


def _minute(d: datetime) -> int:
    return d.hour * 60 + d.minute


def _late_median(mins: list[int]) -> float:
    """Median of evening times where after midnight counts as later (00:30 > 23:00)."""
    return median(m + 24 * 60 if m < MORNING[0] else m for m in mins)


def movement(since: float, tz: ZoneInfo, renamed: dict[str, str] | None = None) -> dict[str, Any]:
    hours: dict[str, list[int]] = defaultdict(lambda: [0] * 24)
    first: dict[Any, int] = {}
    last: dict[Any, int] = {}
    for e in logbook._read(logbook.LOG_PATH, since):
        room = e.get("room")
        if e.get("icon") != "motion" or not room:
            continue
        room = (renamed or {}).get(room, room)
        d = datetime.fromtimestamp(e["t"], tz)
        hours[room][d.hour] += 1
        if "bedroom" in room.lower():
            continue
        m = _minute(d)
        if MORNING[0] <= m < MORNING[1]:
            first[d.date()] = min(first.get(d.date(), m), m)
        # The evening's last movement belongs to the day the evening started.
        if m >= EVENING_FROM or m < MORNING[0]:
            day = d.date() - timedelta(days=1) if m < MORNING[0] else d.date()
            late = m + 24 * 60 if m < MORNING[0] else m
            last[day] = max(last.get(day, late), late)
    rooms = sorted(({"name": r, "total": sum(h), "hours": h} for r, h in hours.items()), key=lambda r: -r["total"])
    overall = [sum(r["hours"][h] for r in rooms) for h in range(24)]
    return {
        "rooms": rooms,
        "busiest_hour": max(range(24), key=lambda h: overall[h]) if any(overall) else None,
        "first": hhmm(median(first.values())) if first else None,
        "last": hhmm(median(last.values())) if last else None,
    }


def front_door(since: float, tz: ZoneInfo) -> dict[str, Any] | None:
    if not RING_LOG.exists():
        return None
    rings, motion = [0] * 24, [0] * 24
    for e in logbook._read(RING_LOG, since):
        h = datetime.fromtimestamp(e["t"], tz).hour
        if e.get("kind") == "ding":
            rings[h] += 1
        elif e.get("kind") == "motion":
            motion[h] += 1
    return {
        "rings": rings,
        "motion": motion,
        "ring_peak": max(range(24), key=lambda h: rings[h]) if any(rings) else None,
        "motion_peak": max(range(24), key=lambda h: motion[h]) if any(motion) else None,
    }


def cars(since: float, tz: ZoneInfo) -> list[dict[str, Any]]:
    """Each car's trips off the drive: how many, and the usual time out and back."""
    out: dict[str, dict[str, Any]] = {}
    gone: dict[str, datetime] = {}
    for e in logbook._read(logbook.LOG_PATH, since):
        if e.get("icon") not in ("car", "car-off") or not (m := CAR.match(e.get("text", ""))):
            continue
        name, d = m[1], datetime.fromtimestamp(e["t"], tz)
        c = out.setdefault(name, {"name": name, "trips": 0, "out": [], "back": []})
        if m[2] == "left":
            c["trips"] += 1
            c["out"].append(_minute(d))
            gone[name] = d
        elif name in gone and gone.pop(name).date() == d.date():
            c["back"].append(_minute(d))
    return [
        {"name": c["name"], "trips": c["trips"], "leaves": hhmm(median(c["out"])) if c["out"] else None, "back": hhmm(median(c["back"])) if c["back"] else None}
        for c in sorted(out.values(), key=lambda c: -c["trips"])
    ]


def rooms_lived(hub: Any, since: float, now: float) -> dict[str, Any] | None:
    """Hours each person spent in each room, the most first."""
    events = logbook._read(ROOMS_LOG, 0)
    if not events:
        return None
    start = max(since, min(e["t"] for e in events))
    fam = hub.providers.get("family")
    names = {m["id"]: m["name"] for m in (fam.members() if fam else [])}
    by_person: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in sorted(events, key=lambda e: e["t"]):
        by_person[e["person"]].append(e)
    out = []
    for p, es in by_person.items():
        hours: dict[str, float] = defaultdict(float)
        unknown = 0.0
        for i, e in enumerate(es):
            end = es[i + 1]["t"] if i + 1 < len(es) else now
            secs = end - max(e["t"], start)
            if secs <= 0 or e.get("out"):
                continue
            room = e.get("room")
            if not room and 0 < i < len(es) - 1 and end - e["t"] <= QUIET_GAP and es[i - 1].get("room") == es[i + 1].get("room"):
                room = es[i - 1].get("room")
            if room:
                hours[room] += secs / 3600
            else:
                unknown += secs / 3600
        rooms = [{"name": r, "hours": round(h, 2)} for r, h in sorted(hours.items(), key=lambda kv: -kv[1])]
        out.append({"id": p, "name": names.get(p, p.title()), "rooms": rooms, "known": round(sum(hours.values()), 2), "unknown": round(unknown, 2)})
    order = list(names)
    out.sort(key=lambda x: order.index(x["id"]) if x["id"] in order else 99)
    return {"from": start, "partial": start > since, "days": round((now - start) / 86400, 2), "people": out}


def _read_presence(since: float) -> list[dict[str, Any]]:
    return logbook._read(PRESENCE_LOG, since)


def people(hub: Any, since: float, now: float, days: int, tz: ZoneInfo) -> list[dict[str, Any]]:
    # A day's lead-in, so someone already out when the window starts is counted.
    events = sorted(_read_presence(since - 86400), key=lambda e: e["t"])
    fam = hub.providers.get("family")
    names = {m["id"]: m["name"] for m in (fam.members() if fam else [])}
    trips: dict[str, list[tuple[float, float]]] = defaultdict(list)
    gone: dict[str, float] = {}
    for e in events:
        p = e.get("person")
        if e.get("event") == "left":
            gone[p] = e["t"]
        elif e.get("event") == "arrived" and p in gone:
            left = gone.pop(p)
            if e["t"] - left >= MIN_TRIP:
                trips[p].append((left, e["t"]))
    for p, left in gone.items():  # out now
        if now - left >= MIN_TRIP:
            trips[p].append((left, now))

    start_day = datetime.fromtimestamp(now, tz).date() - timedelta(days=days - 1)
    out = []
    for p in sorted(set(trips) | {e.get("person") for e in events if e.get("person")}):
        per_day: dict[Any, float] = defaultdict(float)
        leaves: dict[Any, int] = {}
        backs: dict[Any, int] = {}
        for left, back in trips[p]:
            if back < since:
                continue
            # Split the time out over the days it spans.
            t = max(left, since)
            while t < back:
                d = datetime.fromtimestamp(t, tz)
                midnight = datetime.combine(d.date() + timedelta(days=1), datetime.min.time(), tz).timestamp()
                per_day[d.date()] += (min(back, midnight) - t) / 3600
                t = midnight
            if left >= since:
                dl = datetime.fromtimestamp(left, tz)
                leaves[dl.date()] = min(leaves.get(dl.date(), 24 * 60), _minute(dl))
            if back < now:
                db = datetime.fromtimestamp(back, tz)
                if db.date() == datetime.fromtimestamp(left, tz).date():
                    backs[db.date()] = max(backs.get(db.date(), 0), _minute(db))
        daily = [round(per_day.get(start_day + timedelta(days=i), 0.0), 1) for i in range(days)]
        out.append(
            {
                "id": p,
                "name": names.get(p, p.title()),
                "daily": daily,
                "hours_a_day": round(sum(daily) / days, 1),
                "days_out": sum(1 for h in daily if h > 0),
                "leaves": hhmm(median(leaves.values())) if leaves else None,
                "back": hhmm(median(backs.values())) if backs else None,
            }
        )
    out.sort(key=lambda x: -x["hours_a_day"])
    return out


def heating(hub: Any, days: int, start: str, today: str) -> dict[str, Any] | None:
    h = hub.providers.get("heating")
    if not h:
        return None
    try:
        rep = h.report(days + 1)
    except Exception:  # no samples yet
        return None
    # Whole days only (today's still going), the same days as the energy's.
    rows = [r for r in rep["days"] if start <= r["date"] < today and r["coverage"] >= 0.5]
    if not rows:
        return None
    per, rate = rep.get("kwh_per_degree_hour"), rep.get("gas_rate")
    saved_dh = sum(r["saved_degree_hours"] for r in rows)
    on = [r["boiler_hours"] for r in rows]
    # Colder days against milder ones: how much the weather drives the boiler.
    outs = sorted(r["mean_outside"] for r in rows if r["mean_outside"] is not None)
    split = None
    if len(outs) >= 6:
        mid = median(outs)
        cold = [r["boiler_hours"] for r in rows if r["mean_outside"] is not None and r["mean_outside"] < mid]
        mild = [r["boiler_hours"] for r in rows if r["mean_outside"] is not None and r["mean_outside"] >= mid]
        if cold and mild:
            split = {"at": round(mid, 1), "cold": round(sum(cold) / len(cold), 1), "mild": round(sum(mild) / len(mild), 1)}
    return {
        "days": [
            {"date": r["date"], "on": r["boiler_hours"], "out": r["mean_outside"], "gas": round(r["gas_kwh"], 1) if r["gas_kwh"] else None, "down": r["turned_down_hours"]}
            for r in rows
        ],
        "on_a_day": round(sum(on) / len(on), 1),
        "down_hours": round(sum(r["turned_down_hours"] for r in rows), 1),
        "saved_kwh": round(saved_dh * per, 1) if per else None,
        "saved_pence": round(saved_dh * per * rate) if per and rate else None,
        "split": split,
    }


def energy(hub: Any, since: float, start: str, now: float, tz: ZoneInfo) -> dict[str, Any]:
    fuels = _data(hub, "octopus").get("fuels") or []
    by_date: dict[str, dict[str, Any]] = {}
    for f in fuels:
        for d in f.get("days", []):
            if d["date"] >= start and d.get("complete"):
                by_date.setdefault(d["date"], {"date": d["date"]})[f["fuel"]] = {"cost": d.get("cost"), "kwh": d.get("kwh")}
    names = [f["fuel"] for f in fuels]
    days = [by_date[k] for k in sorted(by_date) if all(n in by_date[k] for n in names)]
    priced = bool(days) and all(d[n]["cost"] is not None for d in days for n in names)
    total = {n: round(sum(d[n]["cost"] if priced else d[n]["kwh"] for d in days), 1) for n in names}

    cycles: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in logbook._read(CYCLES_LOG, since, key="start"):
        cycles[c.get("appliance") or "?"].append(c)
    zig = {a.get("name"): a for a in _data(hub, "zigbee").get("appliances", [])}
    month = logbook._read(CYCLES_LOG, now - 30 * 86400, key="start")
    apps = []
    for name, cs in sorted(cycles.items()):
        pence = [c["pence"] for c in cs if c.get("pence") is not None]
        mins = [c["minutes"] for c in cs if c.get("minutes")]
        a = {
            "name": name,
            "cycles": len(cs),
            "minutes": round(sum(mins) / len(mins)) if mins else None,
            "pence_each": round(sum(pence) / len(pence), 1) if pence else None,
            "pence": round(sum(pence), 1) if pence else None,
        }
        tablets = ((zig.get(name) or {}).get("supplies") or {}).get("tablets")
        runs_30 = sum(1 for c in month if c.get("appliance") == name)
        if tablets is not None and runs_30 >= 3:
            a["tablets"] = tablets
            a["tablets_days"] = round(tablets / (runs_30 / 30))
        apps.append(a)
    return {
        "fuels": names,
        "priced": priced,
        "days": [{"date": d["date"], **{n: (d[n]["cost"] if priced else d[n]["kwh"]) for n in names}} for d in days],
        "total": total,
        "appliances": apps,
    }


@router.get("", dependencies=admin)
def stats(request: Request, days: int = 7):
    days = 30 if days > 7 else 7
    hub = demo.view(request.app.state.hub)
    tz = ZoneInfo(hub.config.location.get("timezone", "Europe/London"))
    now = time.time()
    today = datetime.fromtimestamp(now, tz).date()
    first_day = today - timedelta(days=days - 1)
    since = datetime.combine(first_day, datetime.min.time(), tz).timestamp()
    # Octopus is a day or so behind, so energy and heating cover the days before today.
    start = (today - timedelta(days=days)).isoformat()
    return {
        "now": now,
        "days": days,
        "from": first_day.isoformat(),
        "movement": movement(since, tz, (hub.config.raw.get("stats") or {}).get("renamed")),
        "front_door": front_door(since, tz),
        "cars": cars(since, tz),
        "rooms": rooms_lived(hub, since, now),
        "people": people(hub, since, now, days, tz),
        "heating": heating(hub, days, start, today.isoformat()),
        "energy": energy(hub, since, start, now, tz),
    }
