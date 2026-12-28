"""The logbook: one time-ordered list of what's happened in the house, for the phone page.

Most of it is read from the logs the providers already keep (data/energy/*.jsonl: comings
and goings, away mode, the Blink cameras, the heating assistant, the dishwasher, the
heating's own 5-minute samples) and the doorbell's events. Things nothing else logged
(lamps, movement in a room, the morning TV, music) are written here with `record()`, to
data/energy/logbook.jsonl.

    GET /api/logbook?hours=24  ->  {"events": [{"t", "cat", "icon", "text", "until"?}, ...]}  (newest first)

Movement is most of what's logged (about three lines in four), so it's tidied as it's read: see
`tidy()`. The files keep every line: the stats and the heating count them.

The car on the drive (ring.py) goes under people.

Categories: people, security, lights, heating, appliances, music, speaker, warnings (alerts.py: a warning starting and going).
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request

from . import demo
from .admin import admin
from .config import DATA_DIR
from .storage import write_atomic

log = logging.getLogger(__name__)

ENERGY = DATA_DIR / "energy"
LOG_PATH = ENERGY / "logbook.jsonl"
KEEP_DAYS = 31
MAX_HOURS = 24 * 7
SPELL_GAP = 15 * 60  # seconds: movement in a room again within this is the same spell
SHORT_STOP = 2 * 60  # seconds: someone in a room for less than this was passing, or misheard by Bluetooth

router = APIRouter(prefix="/api/logbook", tags=["logbook"])


def record(cat: str, text: str, icon: str | None = None, **extra: Any) -> None:
    """Add a line to the logbook (lights, movement, TV, music). Never raises."""
    try:
        ENERGY.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a") as f:
            f.write(json.dumps({"t": time.time(), "cat": cat, "icon": icon or cat, "text": text, **extra}) + "\n")
        _trim()
    except Exception as e:  # the logbook mustn't stop a lamp switching
        log.warning("logbook: couldn't record %r: %s", text, e)


_trimmed_at = 0.0


def _trim() -> None:
    """Once a day, drop entries older than KEEP_DAYS."""
    global _trimmed_at
    if time.time() - _trimmed_at < 86400:
        return
    _trimmed_at = time.time()
    cut = time.time() - KEEP_DAYS * 86400
    lines = [l for l in LOG_PATH.read_text().splitlines() if _t(l) >= cut]
    write_atomic(LOG_PATH, "".join(l + "\n" for l in lines))  # a power cut mid-trim mustn't lose the month


def _t(line: str) -> float:
    try:
        return float(json.loads(line).get("t") or 0)
    except ValueError:
        return 0


def _read(path: Path, since: float, key: str = "t") -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    with path.open() as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if (e.get(key) or 0) >= since:
                out.append(e)
    return out


def _data(hub: Any, pid: str) -> dict[str, Any]:
    return ((hub.get(pid) or {}).get("data")) or {}


def tidy(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Movement made readable. "Movement in the Kitchen" over and over becomes one line, with `until`
    (the last of it); and a person's short stops go, along with the "moved back" after each."""
    out: list[dict[str, Any]] = []
    spells: dict[str, dict[str, Any]] = {}  # text -> the room's latest spell
    moves: dict[str, list[dict[str, Any]]] = {}  # person -> their moves
    for e in sorted(entries, key=lambda e: e["t"]):
        who, moved, _ = e["text"].partition(" moved to ")
        if e["icon"] == "room" and moved:
            moves.setdefault(who, []).append(e)
        elif e["cat"] == "lights" and e["icon"] == "motion":
            spell = spells.get(e["text"])
            if spell and e["t"] - spell.get("until", spell["t"]) <= SPELL_GAP:
                spell["until"] = e["t"]
            else:
                spells[e["text"]] = e = dict(e)
                out.append(e)
        else:
            out.append(e)
    for theirs in moves.values():
        last = None
        for e, after in zip(theirs, [*theirs[1:], None]):
            if (after and after["t"] - e["t"] < SHORT_STOP) or e["text"] == last:
                continue
            last = e["text"]
            out.append(e)
    return out


def events(hub: Any, since: float) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def add(t: float, cat: str, icon: str, text: str) -> None:
        out.append({"t": t, "cat": cat, "icon": icon, "text": text})

    # Comings and goings
    family = hub.providers.get("family")
    names = {m["id"]: m["name"] for m in family.members()} if family else {}
    for e in _read(ENERGY / "presence.jsonl", since):
        who = names.get(e.get("person"), str(e.get("person", "Someone")).title())
        add(e["t"], "people", "home" if e.get("event") == "arrived" else "out", f"{who} came home" if e.get("event") == "arrived" else f"{who} went out")

    # Away mode, and the Blink cameras
    armed_motion: list[tuple[float, str]] = []  # (when, camera) away mode logged already
    for e in _read(ENERGY / "security.jsonl", since):
        k = e.get("kind")
        add(e["t"], "security", {"armed": "shield", "disarmed": "shield-off", "alarm": "siren"}.get(k, "motion"), e.get("text") or k)
        m = re.match(r"^Movement: (.+) camera$", e.get("text") or "")
        if k == "motion" and m:
            armed_motion.append((e["t"], m.group(1).lower()))
    for e in _read(ENERGY / "blink.jsonl", since):
        k = e.get("kind")
        if k == "motion" and any(abs(e["t"] - t) < 120 and cam == str(e.get("camera", "")).lower() for t, cam in armed_motion):
            continue  # the same movement, already in as away mode's
        add(e["t"], "security", {"motion": "camera", "armed": "shield", "disarmed": "shield-off"}.get(k, "note"), f"Blink: {e.get('text')}" if k != "motion" else f"Camera: {e.get('text')}")

    # The doorbell: its recent events, and its saved pictures' times (older ones)
    seen: list[float] = []
    for b in _data(hub, "ring").get("doorbells") or []:
        for e in b.get("events") or []:
            if e.get("at", 0) >= since and e.get("kind") in ("ding", "motion"):
                seen.append(e["at"])
                add(e["at"], "security", "bell" if e["kind"] == "ding" else "door", "The doorbell rang" if e["kind"] == "ding" else "Someone at the front door")
    ring_dir = DATA_DIR / "ring"
    if ring_dir.exists():
        for f in ring_dir.glob("*-*-*.jpg"):
            m = re.match(r"^\d+-(\d+)-(ding|motion)\.jpg$", f.name)
            if not m:
                continue
            t = float(m.group(1))
            if t >= since and not any(abs(t - s) < 90 for s in seen):
                seen.append(t)
                add(t, "security", "bell" if m.group(2) == "ding" else "door", "The doorbell rang" if m.group(2) == "ding" else "Someone at the front door")

    # The heating assistant
    for e in _read(ENERGY / "actions.jsonl", since):
        text = e.get("text") or ""
        add(e["t"], "heating", "assistant", f"Heating assistant: {text}" if e.get("done") else f"Heating assistant would have: {text[:1].lower()}{text[1:]}")

    # The heating coming on and going off, from the 5-minute samples
    prev = None
    for f in sorted(ENERGY.glob("samples-*.jsonl"))[-2:]:
        for e in _read(f, since - 600):
            on = e.get("on")
            if prev is not None and on is not None and on != prev and e["t"] >= since:
                add(e["t"], "heating", "flame" if on else "flame-off", f"Heating came on ({e.get('in')}°, set to {e.get('target')}°)" if on else f"Heating went off ({e.get('in')}°)")
            if on is not None:
                prev = on

    # Appliances: each cycle's start and end
    def kind(name: str) -> str:
        return "dishwasher" if "dish" in name.lower() else "washer"

    for e in _read(ENERGY / "appliances.jsonl", since - 86400, key="end"):
        name = e.get("appliance", "Appliance")
        if e.get("start", 0) >= since:
            add(e["start"], "appliances", kind(name), f"{name} started")
        if e.get("end", 0) >= since:
            cost = f", {round(e['pence'])}p" if e.get("pence") is not None else ""
            add(e["end"], "appliances", kind(name), f"{name} finished ({e.get('minutes')} min{cost})")
    for a in _data(hub, "zigbee").get("appliances") or []:  # one running now
        if a.get("state") == "running" and (a.get("since") or 0) >= since:
            add(a["since"], "appliances", kind(a["name"]), f"{a['name']} started")

    # Lamps, movement, the TV, music
    for e in _read(LOG_PATH, since):
        add(e["t"], e.get("cat", "lights"), e.get("icon", "note"), e.get("text", ""))

    out = tidy(out)
    out.sort(key=lambda e: -e["t"])
    return out


@router.get("", dependencies=admin)
def logbook(request: Request, hours: float = 24):
    hours = max(1.0, min(hours, MAX_HOURS))
    since = time.time() - hours * 3600
    return {"events": events(demo.view(request.app.state.hub), since), "since": since, "now": time.time()}
