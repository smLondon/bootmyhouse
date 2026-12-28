"""The family screen: everyone's photo, what's in the calendar for them this
week, and notes (things to do) typed in on the admin page.

Calendar events are matched to a person when the title mentions their name,
or one of their `match:` words ("Rayan rugby", "Dad: dentist"). A whole
calendar can also belong to someone (`calendars: [Rugby]`).

Photos are uploaded from /admin (resized in the browser first) and kept in
data/family/<id>.jpg. Notes and birthdays are kept in data/family.json.
"""

from __future__ import annotations

import re
import time
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

PHOTOS = DATA_DIR / "family"
NOTES_PATH = DATA_DIR / "family.json"
MAX_PHOTO_BYTES = 3_000_000
MAX_NOTES = 8
MAX_NOTE_CHARS = 120

router = APIRouter(prefix="/api/family", tags=["family"])


def member_id(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _matcher(words: list[str]) -> re.Pattern[str] | None:
    words = [w.strip() for w in words if w and w.strip()]
    if not words:
        return None
    return re.compile(r"(?<!\w)(" + "|".join(map(re.escape, words)) + r")(?:'s)?(?!\w)", re.I)


# Joins between names at the start of a title: "Layla & Noor – ...".
_LEAD_SEP = re.compile(r"^(?:[\s:–—\-,|/&+]|and\b)+", re.I)
_TRAILING = re.compile(r"\s+[–—\-|:]\s+([\w'&, ]+?)\s*$")
_JOIN = re.compile(r"\s*(?:&|,|\band\b)\s*", re.I)


def strip_names(title: str, names: re.Pattern[str]) -> str:
    """Drop the people's names from the start of a title, since the card
    already says whose it is: "Rayan Rugby - AWAY" -> "Rugby - AWAY"."""
    rest = title
    while m := names.match(rest):
        rest = _LEAD_SEP.sub("", rest[m.end() :])
    # ...and from the end: "Kickboxing - Zara" -> "Kickboxing".
    while (m := _TRAILING.search(rest)) and all(names.fullmatch(n) for n in _JOIN.split(m[1])):
        rest = rest[: m.start()]
    if not rest or rest == title:
        return title
    return rest[:1].upper() + rest[1:]


def _event_day(e: dict[str, Any], tz: ZoneInfo) -> date:
    if e["all_day"]:
        return date.fromisoformat(e["start"][:10])
    return datetime.fromisoformat(e["start"]).astimezone(tz).date()


def events_for(
    member: dict[str, Any],
    events: list[dict[str, Any]],
    now: datetime,
    days: int,
    tz: ZoneInfo,
    everyone: re.Pattern[str] | None = None,
) -> list[dict[str, Any]]:
    """The member's calendar events that haven't finished, within `days`.
    `everyone` matches any family member's name, for tidying titles."""
    pattern = _matcher([member["name"], *member.get("match", [])])
    own_calendars = set(member.get("calendars", []))
    last_day = now.date() + timedelta(days=days - 1)
    out = []
    for e in events:
        mentioned = pattern.search(e["title"]) if pattern else None
        if not mentioned and e.get("calendar") not in own_calendars:
            continue
        if e["all_day"]:
            if date.fromisoformat(e["end"][:10]) <= now.date():
                continue
        elif datetime.fromisoformat(e["end"]) <= now:
            continue
        if _event_day(e, tz) > last_day:
            continue
        names = everyone or pattern
        title = strip_names(e["title"], names) if names else e["title"]
        out.append({"title": title, "start": e["start"], "end": e["end"], "all_day": e["all_day"]})
    return out


@register
class Family(Provider):
    id = "family"
    refresh = timedelta(minutes=5)  # picks up calendar changes
    router = router

    def members(self) -> list[dict[str, Any]]:
        out = []
        for m in self.settings.get("members", []):
            m = {"name": m} if isinstance(m, str) else dict(m)
            m["id"] = member_id(m["name"])
            # The role ("Dad", "Mama") counts as a name for matching events.
            m["match"] = [*([m["role"]] if m.get("role") else []), *m.get("match", [])]
            out.append(m)
        return out

    def member(self, mid: str) -> dict[str, Any]:
        for m in self.members():
            if m["id"] == mid:
                return m
        raise HTTPException(404, f"No family member {mid!r} in config.yaml")

    async def fetch(self) -> dict[str, Any]:
        return self.build()

    def build(self) -> dict[str, Any]:
        tz = ZoneInfo(self.config.location.get("timezone", "Europe/London"))
        now = datetime.now(tz)
        days = int(self.settings.get("days", 7))
        cal = (self.hub.get("calendar") if self.hub else None) or {}
        events = (cal.get("data") or {}).get("events", [])
        stored = load_json(NOTES_PATH) or {}
        notes = stored.get("notes", {})
        birthdays = stored.get("birthdays", {})

        everyone = _matcher([w for m in self.members() for w in (m["name"], *m["match"])])
        members = []
        for m in self.members():
            photo = PHOTOS / f"{m['id']}.jpg"
            members.append(
                {
                    "id": m["id"],
                    "name": m["name"],
                    "role": m.get("role"),
                    "photo": f"/api/family/photo/{m['id']}?v={int(photo.stat().st_mtime)}" if photo.exists() else None,
                    "events": events_for(m, events, now, days, tz, everyone),
                    "notes": notes.get(m["id"], []),
                    "birthday": birthdays.get(m["id"]),
                }
            )
        return {"days": days, "calendar_ok": bool(cal.get("data")), "members": members}

    def rebuild(self) -> None:
        if self.hub:
            self.hub.set_data(self.id, self.build())
            if birthdays := self.hub.providers.get("birthdays"):
                birthdays.request_refresh()


def _provider(request: Request) -> Family:
    p = request.app.state.hub.providers.get("family")
    if p is None:
        raise HTTPException(404, "family is not enabled under providers in config.yaml")
    return p


@router.get("/photo/{mid}")
def photo(mid: str):
    path = PHOTOS / f"{mid}.jpg"
    if not re.fullmatch(r"[a-z0-9-]+", mid) or not path.exists():
        raise HTTPException(404, "No photo")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "max-age=604800"})


@router.post("/{mid}/photo", dependencies=admin)
async def upload_photo(mid: str, request: Request):
    """The body is the JPEG itself (the admin page crops and shrinks it first)."""
    p = _provider(request)
    p.member(mid)
    body = await request.body()
    if not body.startswith(b"\xff\xd8\xff"):
        raise HTTPException(400, "Please choose a JPEG photo")
    if len(body) > MAX_PHOTO_BYTES:
        raise HTTPException(413, "Photo is too large")
    PHOTOS.mkdir(parents=True, exist_ok=True)
    tmp = PHOTOS / f"{mid}.tmp"
    tmp.write_bytes(body)
    tmp.replace(PHOTOS / f"{mid}.jpg")
    p.rebuild()
    return {"ok": True}


@router.delete("/{mid}/photo", dependencies=admin)
def delete_photo(mid: str, request: Request):
    p = _provider(request)
    p.member(mid)
    (PHOTOS / f"{mid}.jpg").unlink(missing_ok=True)
    p.rebuild()
    return {"ok": True}


class Notes(BaseModel):
    notes: list[str]


@router.put("/{mid}/notes", dependencies=admin)
def save_notes(mid: str, body: Notes, request: Request):
    p = _provider(request)
    p.member(mid)
    lines = [n.strip()[:MAX_NOTE_CHARS] for n in body.notes if n.strip()][:MAX_NOTES]
    stored = load_json(NOTES_PATH) or {}
    stored.setdefault("notes", {})[mid] = lines
    stored.setdefault("updated", {})[mid] = time.time()
    save_private_json(NOTES_PATH, stored)
    p.rebuild()
    return {"ok": True, "notes": lines}


class Birthday(BaseModel):
    dob: date | None  # None clears it
    show_age: bool = True


@router.put("/{mid}/birthday", dependencies=admin)
def save_birthday(mid: str, body: Birthday, request: Request):
    p = _provider(request)
    p.member(mid)
    if body.dob and not date(1900, 1, 1) <= body.dob <= date.today():
        raise HTTPException(400, "That date of birth doesn't look right")
    stored = load_json(NOTES_PATH) or {}
    birthdays = stored.setdefault("birthdays", {})
    if body.dob:
        birthdays[mid] = {"date": body.dob.isoformat(), "show_age": body.show_age}
    else:
        birthdays.pop(mid, None)
    save_private_json(NOTES_PATH, stored)
    p.rebuild()
    return {"ok": True, "birthday": birthdays.get(mid)}
