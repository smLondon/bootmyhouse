"""The last day of readings, for the phone page's little trend lines: each room's
temperature and humidity, outside, the thermostat, and the appliances' power.

It looks at the other providers' latest data every minute and keeps one point per
5 minutes (the average, or for power the highest, so a short burst still shows), for
25 hours, in data/history.json. The thermostat's and outside's first day come from
the heating assistant's samples (data/energy/samples-*.jsonl), so they don't start
empty.

    GET /api/history  ->  {"series": {key: {"label", "kind", "unit", "points": [[t, v], ...]}}}
"""

from __future__ import annotations

import json
import logging
import time
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

PATH = DATA_DIR / "history.json"
SAMPLES = DATA_DIR / "energy"
BUCKET = 300  # seconds per point
KEEP = 25 * 3600

router = APIRouter(prefix="/api/history", tags=["history"])


@register
class History(Provider):
    id = "history"
    refresh = timedelta(minutes=1)
    router = router

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        saved = load_json(PATH) or {}
        self.series: dict[str, dict[str, Any]] = saved.get("series") or {}
        self.pending: dict[str, list[float]] = {}  # this bucket's readings, per key
        self.bucket = int(time.time() // BUCKET)
        self.backfilled = bool(saved.get("backfilled"))

    def readings(self) -> list[tuple[str, str, str, str, float]]:
        """(key, label, kind, unit, value) for everything worth a line, now."""
        out: list[tuple[str, str, str, str, float]] = []
        hub = self.hub
        z = (hub.get("zigbee") or {}).get("data") or {}
        for r in z.get("rooms") or []:
            if r.get("stale"):
                continue
            if r.get("temperature") is not None:
                out.append((f"temp:{r['name']}", r["name"], "temp", "°", float(r["temperature"])))
            if r.get("humidity") is not None:
                out.append((f"hum:{r['name']}", r["name"], "hum", "%", float(r["humidity"])))
        for a in z.get("appliances") or []:
            if a.get("power") is not None:
                out.append((f"power:{a['name']}", a["name"], "power", "W", float(a["power"])))
        for zone in ((hub.get("hive") or {}).get("data") or {}).get("zones") or []:
            if zone.get("online") is not False and zone.get("current") is not None:
                out.append((f"zone:{zone['name']}", zone["name"], "temp", "°", float(zone["current"])))
        light = (((hub.get("rain") or {}).get("data") or {}).get("light")) or {}
        if light.get("lux") is not None:  # the rain sensor's light sensor, outside
            out.append(("light:Outside", "Outside light", "light", "lx", float(light["lux"])))
        w = ((hub.get("weather") or {}).get("data") or {}).get("current") or {}
        if w.get("temp") is not None:
            out.append(("temp:Outside", "Outside", "temp", "°", float(w["temp"])))
        return out

    def backfill(self) -> None:
        """The thermostat and outside, from the heating assistant's 5-minute samples."""
        zones = ((self.hub.get("hive") or {}).get("data") or {}).get("zones") or []
        if not zones:
            return  # Hive not in yet: next time
        since = time.time() - KEEP
        rows: list[dict[str, Any]] = []
        for f in sorted(SAMPLES.glob("samples-*.jsonl"))[-2:]:
            for line in f.read_text().splitlines():
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("t", 0) >= since:
                    rows.append(e)
        zone = zones[0]["name"]
        for key, label, field in ((f"zone:{zone}", zone, "in"), ("temp:Outside", "Outside", "out")):
            s = self.series.get(key)
            if s and s["points"]:
                continue
            pts = [[int(e["t"] // BUCKET * BUCKET), float(e[field])] for e in rows if e.get(field) is not None]
            if pts:
                self.series[key] = {"label": label, "kind": "temp", "unit": "°", "points": pts}
        self.backfilled = True
        log.info("history: the thermostat and outside filled in from the heating samples (%d points)", len(rows))

    def close_bucket(self, labels: dict[str, tuple[str, str, str]]) -> None:
        t = self.bucket * BUCKET
        for key, vals in self.pending.items():
            if not vals:
                continue
            meta = labels.get(key)
            s = self.series.get(key)
            if s is None:
                if meta is None:
                    continue
                s = self.series[key] = {"label": meta[0], "kind": meta[1], "unit": meta[2], "points": []}
            elif meta is not None:
                s.update(label=meta[0], kind=meta[1], unit=meta[2])
            v = max(vals) if s["kind"] == "power" else sum(vals) / len(vals)
            s["points"].append([t, round(v, 1)])
        cut = time.time() - KEEP
        for key in list(self.series):
            pts = [p for p in self.series[key]["points"] if p[0] >= cut]
            if pts:
                self.series[key]["points"] = pts
            else:
                del self.series[key]  # nothing for a day: gone (a sensor renamed or removed)
        self.pending = {}
        save_private_json(PATH, {"series": self.series, "backfilled": self.backfilled})

    async def fetch(self) -> dict[str, Any]:
        if not self.backfilled:
            self.backfill()
        now = time.time()
        b = int(now // BUCKET)
        current = self.readings()
        labels = {k: (label, kind, unit) for k, label, kind, unit, _ in current}
        if b != self.bucket:
            self.close_bucket(labels)
            self.bucket = b
        for key, _, _, _, v in current:
            self.pending.setdefault(key, []).append(v)
        # Small: the screens don't need the points (the phone page asks /api/history).
        return {"keys": sorted(self.series), "points": sum(len(s["points"]) for s in self.series.values())}


@router.get("", dependencies=admin)
def history(request: Request):
    p: History | None = request.app.state.hub.providers.get("history")
    if p is None:
        raise HTTPException(404, "History isn't enabled in config.yaml")
    return {"series": p.series, "now": time.time()}
