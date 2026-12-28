"""What the heating assistant learns from its logs: how quickly the house
loses and gains heat, when each person usually comes home, and daily
figures (time empty, time turned down, gas used) for the insights.

All plain arithmetic on the logs; no model calls. See heating.py.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

from ..core.config import DATA_DIR

ENERGY_DIR = DATA_DIR / "energy"

# Until there's enough history: a typical British house loses about 5% of
# the inside-outside difference an hour, and a boiler warms it ~2.5°C an hour
# (less the losses: about 1.8°C an hour at 19°C inside and 5°C outside).
DEFAULT_LOSS = 0.05  # per hour
DEFAULT_GAIN = 2.5  # °C per hour, before losses
MIN_COOLING_PAIRS = 24  # two hours of readings with the heating off
MIN_HEATING_PAIRS = 12  # one hour with the boiler firing
MAX_WARMUP = 300  # minutes; beyond this the house can't usefully warm up
LEARN_DAYS = 30
PATTERN_WEEKS = 8
MIN_ABSENCE = 60 * 60  # an absence shorter than this (s) isn't a trip out


def samples_path(t: float) -> Path:
    return ENERGY_DIR / f"samples-{datetime.fromtimestamp(t).strftime('%Y-%m')}.jsonl"


def append_sample(sample: dict[str, Any]) -> None:
    path = samples_path(sample["t"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(sample) + "\n")


def read_samples(since: float) -> list[dict[str, Any]]:
    months = sorted(ENERGY_DIR.glob("samples-*.jsonl")) if ENERGY_DIR.exists() else []
    first = datetime.fromtimestamp(since).strftime("%Y-%m")
    out = []
    for path in months:
        if path.stem.removeprefix("samples-") < first:
            continue
        for line in path.read_text().splitlines():
            try:
                s = json.loads(line)
            except ValueError:
                continue
            if s.get("t", 0) >= since:
                out.append(s)
    return sorted(out, key=lambda s: s["t"])


def pairs(samples: list[dict[str, Any]]):
    """Consecutive readings close enough together to give a rate (°C/hour)."""
    for a, b in zip(samples, samples[1:]):
        dt = b["t"] - a["t"]
        if 120 <= dt <= 900 and None not in (a.get("in"), b.get("in"), a.get("out")):
            yield a, b, (b["in"] - a["in"]) / dt * 3600


def fit(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Newton's law of cooling, dT/dt = gain·(boiler on) - loss·(T_in - T_out),
    fitted to the readings: `loss` from spells with the boiler off and the
    thermostat satisfied, then `gain` from spells with it firing."""
    cooling, heating = [], []
    for a, b, rate in pairs(samples):
        diff = a["in"] - a["out"]
        if not a.get("on") and not b.get("on") and (a.get("target") or 0) < a["in"] - 0.3 and diff > 3:
            cooling.append((rate, diff))
        elif a.get("on") and b.get("on"):
            heating.append((rate, diff))
    model = {"loss": DEFAULT_LOSS, "gain": DEFAULT_GAIN, "cooling_hours": len(cooling) / 12, "heating_hours": len(heating) / 12, "learned": []}
    if len(cooling) >= MIN_COOLING_PAIRS:
        loss = -sum(r * d for r, d in cooling) / sum(d * d for _, d in cooling)
        model["loss"] = round(min(max(loss, 0.005), 0.5), 4)
        model["learned"].append("loss")
    if len(heating) >= MIN_HEATING_PAIRS:
        gain = median(r + model["loss"] * d for r, d in heating)
        model["gain"] = round(min(max(gain, 0.3), 6.0), 2)
        model["learned"].append("gain")
    return model


def warmup_minutes(start: float, target: float, outside: float, model: dict[str, Any]) -> float:
    """Minutes for the boiler to bring the house from `start` to `target`."""
    if target <= start:
        return 0.0
    k, p = model["loss"], model["gain"]
    ceiling = outside + p / k  # where the house would settle with the boiler on all the time
    if target >= ceiling - 0.1:
        return MAX_WARMUP
    return min(MAX_WARMUP, math.log((ceiling - start) / (ceiling - target)) / k * 60)


def lead_minutes(target: float, setback: float, outside: float, minutes_away: float, model: dict[str, Any]) -> float:
    """How long before the expected return to start warming up. The house
    won't have cooled all the way to the set-back temperature by then, so
    the start temperature depends on when warming starts: a few rounds of
    working out one from the other settle it."""
    lead = warmup_minutes(setback, target, outside, model)
    for _ in range(5):
        start = cooled(target, outside, max(0.0, minutes_away - lead) / 60, model, setback)
        lead = warmup_minutes(start, target, outside, model)
    return lead


def cooled(start: float, outside: float, hours: float, model: dict[str, Any], floor: float) -> float:
    """The inside temperature after `hours` with the heating held at `floor`."""
    return max(floor, outside + (start - outside) * math.exp(-model["loss"] * hours))


def _minute(t: float, tz: ZoneInfo) -> int:
    d = datetime.fromtimestamp(t, tz)
    return d.hour * 60 + d.minute


def trips(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each person's trips out (left, back), at least MIN_ABSENCE long."""
    out, gone = [], {}
    for e in sorted(events, key=lambda e: e["t"]):
        if e["event"] == "left":
            gone[e["person"]] = e["t"]
        elif e["event"] == "arrived" and e["person"] in gone:
            left = gone.pop(e["person"])
            if e["t"] - left >= MIN_ABSENCE:
                out.append({"person": e["person"], "left": left, "back": e["t"]})
    return out


def expected_return(person: str, left: float, now: float, events: list[dict[str, Any]], tz: ZoneInfo) -> float | None:
    """When `person` (out since `left`) will probably be back, from the same
    weekday in past weeks: on each past day they were out at this time,
    when they got back. The early end of those (25th percentile), so the
    house is warm for the earlier returns. None with fewer than 2 such days."""
    today = datetime.fromtimestamp(now, tz)
    now_min, left_min = _minute(now, tz), _minute(left, tz)
    backs: dict[date, int] = {}
    for trip in trips(events):
        if trip["person"] != person:
            continue
        d = datetime.fromtimestamp(trip["back"], tz)
        if d.weekday() != today.weekday() or d.date() >= today.date():
            continue
        # Out at this time of day on that day, having left around when they left today (within 3 h).
        if _minute(trip["left"], tz) <= now_min < _minute(trip["back"], tz) and abs(_minute(trip["left"], tz) - left_min) <= 180:
            backs.setdefault(d.date(), _minute(trip["back"], tz))
    if len(backs) < 2:
        return None
    mins = sorted(backs.values())
    m = mins[int(0.25 * (len(mins) - 1))]
    at = today.replace(hour=m // 60, minute=m % 60, second=0, microsecond=0)
    return at.timestamp() if at.timestamp() > now else None


def routines(events: list[dict[str, Any]], tz: ZoneInfo) -> dict[str, dict[str, Any]]:
    """Per person and weekday: usual time out and back (medians) and how many days that's from."""
    by: dict[tuple[str, int], list[tuple[int, int]]] = defaultdict(list)
    for trip in trips(events):
        d = datetime.fromtimestamp(trip["left"], tz)
        if datetime.fromtimestamp(trip["back"], tz).date() == d.date():
            by[(trip["person"], d.weekday())].append((_minute(trip["left"], tz), _minute(trip["back"], tz)))
    out: dict[str, dict[str, Any]] = defaultdict(dict)
    hm = lambda m: f"{int(m) // 60:02d}:{int(m) % 60:02d}"  # noqa: E731
    for (person, wd), ts in by.items():
        out[person][wd] = {"out": hm(median(t[0] for t in ts)), "back": hm(median(t[1] for t in ts)), "trips": len(ts)}
    return dict(out)


def daily(samples: list[dict[str, Any]], gas: dict[str, float], tz: ZoneInfo) -> list[dict[str, Any]]:
    """One row per day: hours empty, hours turned down, boiler hours, mean
    outside, the inside-outside degree-hours, and the day's gas (kWh)."""
    days: dict[date, dict[str, Any]] = {}
    for a, b in zip(samples, samples[1:]):
        dt = (b["t"] - a["t"]) / 3600
        if dt <= 0 or dt > 0.25:
            continue
        d = days.setdefault(
            datetime.fromtimestamp(a["t"], tz).date(),
            {"hours": 0.0, "empty": 0.0, "down": 0.0, "boiler": 0.0, "out": 0.0, "deg_hours": 0.0, "saved_deg_hours": 0.0},
        )
        d["hours"] += dt
        d["empty"] += dt * (not a.get("home"))
        d["down"] += dt * (a.get("phase") == "setback")
        d["boiler"] += dt * bool(a.get("on"))
        if a.get("out") is not None and a.get("in") is not None:
            d["out"] += dt * a["out"]
            d["deg_hours"] += dt * max(0.0, a["in"] - a["out"])
        d["saved_deg_hours"] += dt * a.get("saved", 0.0)
    rows = []
    for day, d in sorted(days.items()):
        rows.append(
            {
                "date": day.isoformat(),
                "coverage": round(d["hours"] / 24, 2),
                "empty_hours": round(d["empty"], 1),
                "turned_down_hours": round(d["down"], 1),
                "boiler_hours": round(d["boiler"], 1),
                "mean_outside": round(d["out"] / d["hours"], 1) if d["hours"] else None,
                "degree_hours": round(d["deg_hours"], 1),
                "saved_degree_hours": round(d["saved_deg_hours"], 1),
                "gas_kwh": gas.get(day.isoformat()),
            }
        )
    return rows


def kwh_per_degree_hour(days: list[dict[str, Any]]) -> float | None:
    """Gas used per degree-hour of inside-outside difference, from whole days
    with readings and a meter figure. None with fewer than 3 such days."""
    good = [d for d in days if d["coverage"] >= 0.9 and d["gas_kwh"] and d["degree_hours"] > 24]
    if len(good) < 3:
        return None
    return round(sum(d["gas_kwh"] for d in good) / sum(d["degree_hours"] for d in good), 4)


def since_days(days: int) -> float:
    return (datetime.now() - timedelta(days=days)).timestamp()
