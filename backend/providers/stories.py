"""The story of the day: the logbook told as a few sentences each for the morning, the afternoon
and the evening, on the phone page's and the home view's Logbook ("Story of the day").

The small model on our own server writes them (core/ollama.py, never Gemini: the logbook stays
home). The parts:
    morning    midnight to 12:00 (the night's comings and goings too)
    afternoon  12:00 to 18:00
    evening    18:00 to midnight
A part's story is written as it goes ("so far", at most every `every` minutes, and only when
there are new lines), and once more just after it ends (final). An earlier day's story is written
when someone first looks at it (up to `keep_days` back; the logbook's files go back 31 days).
Only one is written at a time, newest first.

Each day is kept in data/stories/<YYYY-MM-DD>.json:
    {"date", "parts": {"morning": {"text", "at", "final", "lines", "source"}, ...}}

    GET /api/stories?date=2026-12-22  ->  {"date", "parts": [{"name", "from", "to", "text", "at", "final",
                                            "lines", "waiting"}], "first", "making"}
Config (config.yaml, under providers:):
    stories:
      every: 60        # minutes: how often the part in progress is written again
      keep_days: 30
"""

from __future__ import annotations

import logging
import re
import time
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request

from ..core import logbook, ollama
from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

DIR = DATA_DIR / "stories"
PARTS = [("morning", 0, 12), ("afternoon", 12, 18), ("evening", 18, 24)]
FINAL_AFTER = 5 * 60  # seconds after a part ends: its last lines are in (movement's tidied as it's read)
RETRY_AFTER = 30 * 60  # seconds after Ollama failed before that part's tried again
MAX_LINES = 220  # a part with more (a very busy one): movement's left out first

SYSTEM = """You write a short "story of the day" for a family's home dashboard, from the house's logbook.
The logbook lines are what the smart home noticed in the {part} of {day} ({hours}): people coming and going and
moving between rooms (the names are the family's), the doors and the alarm, lamps, the TVs, the heating,
the appliances, music, the speaker, warnings.

Write {length} in plain British English, in the past tense{so_far}: a friendly summary of how the
{part} went, in the order it happened. It's only about the {part}: don't call any of it another part of the day. Say who was in, who went out and came back and roughly when,
and anything out of the ordinary (the doorbell and who was at the door, the alarm, a warning, an
appliance). Sum up, don't list: many small lines become one phrase ("Sara spent most of the afternoon in
the Living Room"); use at most four or five times in the whole story. Use only what the lines say: never add a
person, a time or an event that isn't in them, and don't guess at reasons or feelings. "Office speaker: “...” → ..." lines are
someone in the Office asking the speaker something and its answer (the line doesn't say who asked). Leave out what the house did by itself (lamps on with movement, the TV on
for the athaan, the car display) unless nothing else happened. Call people by their names every time:
never "he", "she", "his" or "her". If very little happened, say so in one sentence.

Reply with the story alone: no heading, no notes."""



def part_bounds(day: date, start_h: int, end_h: int, tz: ZoneInfo) -> tuple[float, float]:
    start = datetime(day.year, day.month, day.day, tzinfo=tz) + timedelta(hours=start_h)
    end = datetime(day.year, day.month, day.day, tzinfo=tz) + timedelta(hours=end_h)
    return start.timestamp(), end.timestamp()


def is_movement(e: dict[str, Any]) -> bool:
    return (e.get("cat") == "lights" and e.get("icon") == "motion") or e.get("icon") == "room"


def lines_for(events: list[dict[str, Any]], start: float, end: float, tz: ZoneInfo) -> list[str]:
    """The part's logbook lines, oldest first, as "14:02 Adam came home (until 14:30)"."""
    part = sorted((e for e in events if start <= e["t"] < end), key=lambda e: e["t"])
    if len(part) > MAX_LINES:
        part = [e for e in part if not is_movement(e)][-MAX_LINES:]
    out = []
    for e in part:
        t = datetime.fromtimestamp(e["t"], tz).strftime("%H:%M")
        text = re.sub(r"\s+", " ", e.get("text", "")).strip()
        if e.get("until") and e["until"] - e["t"] >= 60:
            text += f" (until {datetime.fromtimestamp(e['until'], tz).strftime('%H:%M')})"
        out.append(f"{t} {text}")
    return out


PRONOUNS = re.compile(r"\b(he|she|his|her|him|hers|himself|herself)\b", re.I)


def made_up(story: str, lines: list[str], names: list[str] = ()) -> list[str]:
    """The times, and the family's names, in the story that aren't in the logbook's lines (a small
    model can invent them: on 22 Dec 2026 it put someone in a morning they weren't in the log for)."""
    text = "\n".join(lines)
    known = set(re.findall(r"\b\d{2}:\d{2}\b", text))
    wrong = [t for t in re.findall(r"\b\d{1,2}:\d{2}\b", story) if t.zfill(5) not in known]
    return wrong + [n for n in names if re.search(rf"\b{re.escape(n)}\b", story, re.I) and not re.search(rf"\b{re.escape(n)}\b", text, re.I)]


def ask(part: str, lines: list[str]) -> str:
    """The logbook's lines, then what to do with them (a small model needs telling last)."""
    return "The logbook:\n" + "\n".join(lines) + f"\n\nNow write the story of the {part}."


@register
class Stories(Provider):
    id = "stories"
    refresh = timedelta(minutes=5)

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.job = ollama.Fallback("stories")
        self.wanted: list[str] = []  # earlier days someone's looked at, to write
        self.failed: dict[str, float] = {}  # "2026-12-22/morning": when Ollama last failed on it

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.config.location.get("timezone", "Europe/London"))

    def names(self) -> list[str]:
        """The family's names (config.yaml, family: members:)."""
        fam = (getattr(self.config, "providers", None) or {}).get("family") or {}
        return [m["name"] for m in fam.get("members") or [] if isinstance(m, dict) and m.get("name")]

    def today(self) -> date:
        return datetime.now(self.tz).date()

    def oldest(self) -> date:
        return self.today() - timedelta(days=int(self.settings.get("keep_days", 30)))

    # Which part needs writing next ------------------------------------------

    def due(self, day: date, now: float) -> str | None:
        """The first part of `day` that wants (re)writing now, or None."""
        kept = (load_json(DIR / f"{day.isoformat()}.json") or {}).get("parts", {})
        every = float(self.settings.get("every", 60)) * 60
        for name, a, b in PARTS:
            start, end = part_bounds(day, a, b, self.tz)
            if now < start:
                break
            if now - self.failed.get(f"{day.isoformat()}/{name}", 0) < RETRY_AFTER:
                continue
            p = kept.get(name)
            if p and p.get("final"):
                continue
            if now >= end + FINAL_AFTER:
                return name  # over: its final story
            if now < end and (not p or now - p.get("at", 0) >= every):
                return name  # in progress: "so far" (write() skips it if nothing's new)
        return None

    async def fetch(self) -> dict[str, Any]:
        now = time.time()
        if ollama.settings(self.config) and not self.job.running:
            today = self.today()
            todo = [(d, p) for d in (today, today - timedelta(days=1)) if (p := self.due(d, now))]
            while not todo and self.wanted:
                d = date.fromisoformat(self.wanted[0])
                p = self.due(d, now)
                if p:
                    todo.append((d, p))
                else:
                    self.wanted.pop(0)
            if todo:
                d, p = todo[0]
                self.job.start(lambda: self.write(d, p), note=f"writing the story of {d.isoformat()}'s {p}")
        return {"making": self.job.running, "wanted": len(self.wanted)}

    # Writing one ------------------------------------------------------------

    async def write(self, day: date, name: str) -> None:
        a, b = next((a, b) for n, a, b in PARTS if n == name)
        start, end = part_bounds(day, a, b, self.tz)
        now = time.time()
        final = now >= end + FINAL_AFTER
        lines = lines_for(logbook.events(self.hub, start - 600), start, end, self.tz)
        path = DIR / f"{day.isoformat()}.json"
        kept = load_json(path) or {"date": day.isoformat(), "parts": {}}
        was = kept["parts"].get(name) or {}
        entry: dict[str, Any] = {"at": now, "final": final, "lines": len(lines)}
        if not lines:
            entry.update(text=None, source="none")
        elif was.get("text") and was.get("lines") == len(lines) and not final:
            entry.update(text=was["text"], source=was.get("source"))  # nothing new since: keep it (the final one's always written afresh)
        else:
            so_far = not final
            system = SYSTEM.format(
                part=name, day=day.strftime("%A %d %B"), hours=f"{a:02d}:00 to {b % 24:02d}:00",
                length="one or two sentences" if len(lines) < 25 else "three or four sentences",
                so_far=" (the part is still going: tell it so far)" if so_far else "",
            )
            text, usage = "", {}
            for attempt in (1, 2):  # a story that makes something up is written again, once
                try:
                    text, usage = await ollama.generate_text(self.http, ollama.settings(self.config), system, ask(name, lines))
                except Exception as e:
                    log.warning("stories: %s %s: %s", day, name, e)
                    break
                text = text.strip().strip('"')
                wrong = made_up(text, lines, self.names())
                if text and not wrong and (attempt == 2 or not PRONOUNS.search(text)):
                    break  # (he/she on the second try too: kept, it's only the wording)
                log.warning("stories: %s %s, try %d: %s", day, name, attempt,
                            f"not in the log: {wrong}" if wrong else "he/she" if text else "empty")
                if wrong or not text:
                    text = ""
            if not text:
                self.failed[f"{day.isoformat()}/{name}"] = time.time()
                return
            entry.update(text=text, source="ollama")
            log.info("stories: %s %s (%d lines, %s tokens in)", day, name, len(lines), usage["input_tokens"])
        kept["parts"][name] = entry
        DIR.mkdir(parents=True, exist_ok=True)
        save_private_json(path, kept)
        self.request_refresh()  # the next one, if any, straight away

    # For the pages ----------------------------------------------------------

    def day_view(self, day: date) -> dict[str, Any]:
        now = time.time()
        kept = (load_json(DIR / f"{day.isoformat()}.json") or {}).get("parts", {})
        parts, missing = [], False
        for name, a, b in PARTS:
            start, end = part_bounds(day, a, b, self.tz)
            if now < start:
                continue
            p = kept.get(name) or {}
            parts.append({
                "name": name, "from": start, "to": end, "text": p.get("text"), "at": p.get("at"),
                "final": bool(p.get("final")), "lines": p.get("lines"),
                "waiting": not p.get("final") and not (now < end and p),  # being written, or will be soon
            })
            missing = missing or (not p.get("final") and now >= end)
        iso = day.isoformat()
        if missing and day < self.today() - timedelta(days=1) and iso not in self.wanted:
            self.wanted.insert(0, iso)  # newest looked-at first
            self.request_refresh()
        return {"date": iso, "parts": parts, "first": self.oldest().isoformat(), "making": self.job.running}


router = APIRouter(prefix="/api/stories", tags=["stories"], dependencies=admin)
Stories.router = router


@router.get("")
def get_stories(request: Request, date: str | None = None):  # noqa: A002 (the query's name)
    p = request.app.state.hub.providers.get("stories")
    if p is None:
        raise HTTPException(404, "The story of the day isn't enabled in config.yaml")
    try:
        day = datetime.strptime(date, "%Y-%m-%d").date() if date else p.today()
    except ValueError:
        raise HTTPException(400, "date: YYYY-MM-DD")
    return p.day_view(min(max(day, p.oldest()), p.today()))
