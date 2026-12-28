"""The boiler's pressure top-ups, and how many hours of heating each lasted.

The boiler loses pressure slowly (16 Nov 2026, then 22 Dec: about 146 hours of heating apart).
Each top-up is recorded ("Topped up the boiler" on the phone page, POST /api/heating/topped-up),
and the hours the thermostat called for heat since are counted from the heating's 5-minute
samples (backend/providers/heating_model.py). The phone shows the count against the last
interval, and the "isn't warming" warning (alerts.py) says how it compares, so it's plain
whether that's the pressure again.
"""

from __future__ import annotations

import time
from typing import Any

from ..providers.heating_model import read_samples
from .config import DATA_DIR
from .storage import load_json, save_private_json

TOPUPS_PATH = DATA_DIR / "boiler_topups.json"  # [{"at": t, "heating_h": hours of heating since the one before}]
GAP = 900  # s: a longer gap in the samples counts as one reading's worth
_cache: dict[str, Any] = {}


def topups() -> list[dict[str, Any]]:
    return sorted(load_json(TOPUPS_PATH) or [], key=lambda e: e["at"])


def heating_hours(since: float, until: float | None = None) -> float:
    """Hours the thermostat called for heat between `since` and `until` (now)."""
    until = until or time.time()
    rows = [s for s in read_samples(since) if s["t"] <= until]
    total = 0.0
    for a, b in zip(rows, rows[1:]):
        if a.get("on"):
            dt = b["t"] - a["t"]
            total += dt if dt <= GAP else 300
    return total / 3600


def record(at: float | None = None) -> dict[str, Any]:
    at = at or time.time()
    past = [e for e in topups() if e["at"] < at]
    entry = {"at": at, "heating_h": round(heating_hours(past[-1]["at"], at), 1) if past else None}
    save_private_json(TOPUPS_PATH, sorted([e for e in topups() if abs(e["at"] - at) > 60] + [entry], key=lambda e: e["at"]))
    _cache.clear()
    return entry


def summary() -> dict[str, Any] | None:
    """{last, since_h, before_h}: the last top-up, the heating since, and how long the one before lasted.
    Worked out at most every 5 minutes (it reads weeks of samples)."""
    if _cache.get("at", 0) > time.time() - 300:
        return _cache["v"]
    t = topups()
    v = None
    if t:
        v = {"last": t[-1]["at"], "since_h": round(heating_hours(t[-1]["at"]), 1), "before_h": t[-1].get("heating_h")}
    _cache.update(at=time.time(), v=v)
    return v


def words() -> str:
    """For the warning: "147 h of heating since the boiler was topped up on 22 Dec (last time it lasted 146 h)"."""
    s = summary()
    if not s:
        return ""
    out = f"{s['since_h']:.0f} h of heating since it was topped up on {time.strftime('%-d %b', time.localtime(s['last']))}"
    if s.get("before_h"):
        out += f" (last time it lasted {s['before_h']:.0f} h)"
    return out
