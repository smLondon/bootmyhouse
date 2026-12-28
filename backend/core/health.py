"""The house's health log (data/energy/health.jsonl): what the daily triage
(providers/triage.py) needs that the logbook doesn't keep.

One JSON line each, with "t" and "kind":
- alert:    a device alert started or ended ("id": "motion:Kitchen", "event": start|end, "title")
- zigbee:   Zigbee2MQTT news about a device ("event": device_announce|device_leave|device_joined|
            offline|online, "device")
- humidity: a humidity sensor moved 3 points or more since the last line ("device", "h")
- snapshot: hourly, each Zigbee device's battery, signal and minutes since heard
            ("devices": {name: {"b", "lq", "age"}})
- ir:       a power button sent by IR, and whether the TV followed ("room", "action": on|off, "ok")

Kept for KEEP_DAYS. Writing never raises: it mustn't stop a lamp or the TV.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from .config import DATA_DIR
from .storage import write_atomic

log = logging.getLogger(__name__)

PATH = DATA_DIR / "energy" / "health.jsonl"
KEEP_DAYS = 60


def record(kind: str, **fields: Any) -> None:
    try:
        PATH.parent.mkdir(parents=True, exist_ok=True)
        with PATH.open("a") as f:
            f.write(json.dumps({"t": round(time.time(), 1), "kind": kind, **fields}) + "\n")
    except Exception as e:
        log.warning("health: couldn't record %s: %s", kind, e)


def read(since: float) -> list[dict[str, Any]]:
    if not PATH.exists():
        return []
    out = []
    for line in PATH.read_text().splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("t", 0) >= since:
            out.append(row)
    return out


def trim() -> None:
    """Drop lines older than KEEP_DAYS (the triage calls it once a day)."""
    if PATH.exists():
        keep = read(time.time() - KEEP_DAYS * 86400)
        write_atomic(PATH, "".join(json.dumps(r) + "\n" for r in keep))
