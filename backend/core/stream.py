"""The DOS dashboard: a stream of messages typed out at a prompt, for the office TV (/dos).

Messages come from the stream provider (providers/stream.py: the logbook, prayer times, travel,
the calendar, birthdays, email, the weather, the news) and the scores provider (providers/scores.py:
football and cricket), through `add()`. They're kept in data/stream.jsonl (the last 3 days) and
numbered, so the page asks only for what's new:

    GET /dos                       the page (open on the home network, as the dashboard is)
    GET /api/stream?since=<id>     {"lines": [{"id", "t", "kind", "level", "text"}], "status": {...}}

A line's level: "info" (green), "good" (bright), "warn" (amber), "alert" (red).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from . import demo
from .config import DATA_DIR

log = logging.getLogger(__name__)

PATH = DATA_DIR / "stream.jsonl"
KEEP_S = 3 * 86400
FIRST = 60  # lines a page gets when it first opens
TEXT_MAX = 600  # (the morning briefing is the longest)
PAGE = Path(__file__).resolve().parent.parent / "phone" / "dos.html"
FONT = Path(__file__).resolve().parent.parent / "phone" / "fonts" / "PxPlus_IBM_VGA_8x16.ttf"

_lock = threading.Lock()
_lines: list[dict[str, Any]] | None = None


def _load() -> list[dict[str, Any]]:
    global _lines
    if _lines is None:
        _lines = []
        if PATH.exists():
            for row in PATH.read_text().splitlines():
                try:
                    _lines.append(json.loads(row))
                except ValueError:
                    continue
    return _lines


def plain(text: str) -> str:
    """One line, no control characters, not too long."""
    text = re.sub(r"\s+", " ", str(text)).strip()
    return text if len(text) <= TEXT_MAX else text[: TEXT_MAX - 1].rstrip() + "…"


def add(kind: str, text: str, level: str = "info", t: float | None = None, demo: bool = False) -> None:
    """A message for the stream. Never raises. demo: a simulated line (core/demo.py), shown only in
    demo mode and taken out when it ends."""
    try:
        with _lock:
            lines = _load()
            row = {"id": (lines[-1]["id"] + 1) if lines else 1, "t": t or time.time(), "kind": kind.upper()[:8], "level": level, "text": plain(text)}
            if demo:
                row["demo"] = 1
            lines.append(row)
            cut = time.time() - KEEP_S
            if lines[0]["t"] < cut:
                lines[:] = [r for r in lines if r["t"] >= cut]
                PATH.write_text("".join(json.dumps(r) + "\n" for r in lines))
            else:
                PATH.parent.mkdir(parents=True, exist_ok=True)
                with PATH.open("a") as f:
                    f.write(json.dumps(row) + "\n")
    except Exception as e:
        log.warning("stream: couldn't add a line: %s", e)


def after(n: int) -> list[dict[str, Any]]:
    """The lines after id n (the newest FIRST on a first look), as shown just now: demo mode
    leaves some out (core/demo.py)."""
    with _lock:
        lines = _load()
        if n <= 0 or (lines and n < lines[0]["id"] - 1) or (lines and n > lines[-1]["id"]):
            return [r for r in lines if demo.shows(r)][-FIRST:]  # first look (or ids from before a trim, or a reset): the newest
        return [r for r in lines if r["id"] > n and demo.shows(r)]


def purge_demo() -> None:
    """Demo mode over: its simulated lines out of the stream (and the file)."""
    with _lock:
        lines = _load()
        if any(r.get("demo") for r in lines):
            lines[:] = [r for r in lines if not r.get("demo")]
            PATH.write_text("".join(json.dumps(r) + "\n" for r in lines))


_DAY = re.compile(r"\b(Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day\b")


def art(line: dict[str, Any]) -> str | None:
    """The ASCII art a line gets, for the car display (the DOS page has the same rules in
    artFor(), phone/dos.html): "goal", "wicket", "bell", "cake", "bin", "rain", "moon" (a
    picture), or a word in big letters ("SUNDAY" for a new day, "ALERT!" for the alarm)."""
    k, t = line.get("kind"), line.get("text") or ""
    if k == "DATE":
        m = _DAY.search(t)
        return m.group(0).upper() if m else None
    if k == "GOAL" and "Arsenal" in t:
        return "goal"
    if k == "CRICKET" and t.startswith("Wicket!"):
        return "wicket"
    if k == "DOOR" and "doorbell rang" in t.lower():
        return "bell"
    if k == "HOUSE" and line.get("level") == "alert" and "alarm" in t.lower():
        return "ALERT!"
    if k == "BIRTHDAY" and t.startswith("Happy birthday"):
        return "cake"
    if k == "BINS":
        return "bin"
    if k == "WEATHER" and "started raining" in t.lower():
        return "rain"
    if k == "RAMADAN" and ("Ramadan Mubarak" in t or "Eid Mubarak" in t):
        return "moon"
    return None


def status(hub: Any) -> dict[str, Any]:
    """The top line: outside (the weather) and inside (the thermostat), the next prayer, the house's state."""
    d = lambda pid: ((hub.get(pid) or {}).get("data")) or {}  # noqa: E731
    out: dict[str, Any] = {}
    cur = d("weather").get("current") or {}
    parts = []
    if cur.get("temp") is not None:
        parts.append(f"OUT {round(cur['temp'])}°C")
    zone = next(iter(d("hive").get("zones") or []), None)  # the thermostat (Hive)
    if zone and isinstance(zone.get("current"), (int, float)):
        parts.append(f"IN {zone['current']:.1f}°C")
    if parts:
        out["weather"] = " ".join(parts)
    now = datetime.now().strftime("%H:%M")
    for day in (d("prayer").get("days") or [])[:2]:
        nxt = next((p for p in day.get("prayers") or [] if p.get("id") != "sunrise" and (day.get("date") != datetime.now().date().isoformat() or p.get("start", "") > now)), None)
        if nxt:
            out["prayer"] = f"{nxt['name']} {nxt['start']}"
            break
    sec = hub.providers.get("security") if hub else None
    if sec:
        p = sec.public()
        out["house"] = "ALARM" if p.get("siren") else "NIGHT" if p.get("night") else "ARMED" if p.get("armed") else "DISARMED"
    return out


router = APIRouter(tags=["stream"])


@router.get("/dos")
def page():
    return FileResponse(PAGE, headers={"Cache-Control": "no-cache"})


@router.get("/dos/font.ttf")
def font():
    return FileResponse(FONT, media_type="font/ttf", headers={"Cache-Control": "max-age=604800"})


@router.get("/api/stream")
def get_stream(request: Request, since: int = 0):
    return {"lines": after(since), "status": status(demo.view(request.app.state.hub)), "now": time.time(), "demo": demo.on()}
