"""The kids' room display: an ESP32-4848S040 (4" 480x480 touchscreen) for two children.

It's an "OK to wake" clock first: dark with a moon at night, an amber ring that shrinks in the
last minutes before wake-up, a sun when it's time to get up. In the day it shows the time, the
day, whether it's a school day, the weather and what to wear, and what's on for them today; a
second page has countdowns ("12 sleeps") and what to get ready for tomorrow.

All the thinking is done here; the device draws. Nothing about who's out, the alarm or night
mode is sent (asked for on 2026-12-04). Arsenal's goals are sent too (backend/providers/goals.py).

    GET /api/kidsroom                 -> everything it shows (plain ASCII: its fonts are small)
    GET /api/kidsroom/timetable       -> the kit timetable (admin)
    PUT /api/kidsroom/timetable       {"days": {"mon": ["PE kit"], ...}, "every_day": ["Reading book"]} (admin)

The timetable is typed in on the admin page; an item can start with a name ("Noor: PE kit")
when it's only one of theirs. School days are Monday to Friday, except days that an all-day
calendar event calls a holiday (half term, INSET, bank holiday...).

    kidsroom:            (config.yaml, top level; all optional)
      names: [Layla, Noor]  # required: the children, in the order of their colours
      sleep: "19:30"
      wake: "07:00"
      quiet_minutes: 15     # the amber "almost time" ring before wake
      wind_down_minutes: 30 # "bedtime soon" before sleep
      morning_minutes: 60   # the sun stays up this long after wake

It signs in with KIDSROOM_TOKEN from the Pi's .env (`Authorization: Bearer <key>`), or the admin
password from a browser.
"""

from __future__ import annotations

import os
import re
import secrets
import time
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from . import demo
from .admin import require_admin
from .bedside import POSIX_TZ, plain, prayers
from .config import DATA_DIR
from .storage import load_json, save_private_json

TIMETABLE_PATH = DATA_DIR / "kidsroom.json"
DAYS = ("mon", "tue", "wed", "thu", "fri")
MAX_ITEMS = 8  # per day
ITEM_CHARS = 40
EVENT_CHARS = 90  # an event's title: two lines on the display
MAX_TODAY = 8
MAX_TOMORROW = 6
MAX_COUNTDOWNS = 4
COUNTDOWN_DAYS = 120
TOMORROW_FROM = 15  # hour: the weather and "today" turn to tomorrow's in the evening
WEATHER_TOMORROW_FROM = 16

# All-day events that mean no school. "End of term" is still a school day.
SCHOOL_OFF = re.compile(
    r"\b(half[- ]?term|holidays?|hols|inset|training day|teacher training|school closed|bank holiday|"
    r"(christmas|easter|summer|winter|spring|october|february) break)\b",
    re.I,
)
# Ramadan and the Eids by the Umm al-Qura calendar; in the UK they can be a day later (moon sighting).
ISLAMIC_DAYS = [
    ("2027-02-08", "Ramadan", "moon"), ("2027-03-09", "Eid", "star"), ("2027-05-16", "Eid al-Adha", "star"),
    ("2028-01-28", "Ramadan", "moon"), ("2028-02-26", "Eid", "star"), ("2028-05-05", "Eid al-Adha", "star"),
    ("2029-01-16", "Ramadan", "moon"), ("2029-02-14", "Eid", "star"), ("2029-04-24", "Eid al-Adha", "star"),
]
# Words in a timetable item or event -> the icon the device draws (its font has these).
ICON_WORDS = [  # the first that matches wins: specific ones first
    (r"\b(football|soccer|fc|match)\b", "football"),
    (r"\b(swim|swimming|pool)\b", "swim"),
    (r"\b(birthday|party)\b", "gift"),
    (r"\b(nativity|play|show|assembly|concert|performance)\b", "masks"),
    (r"\b(reading|book|library)\b", "book"),
    (r"\bwater\b", "water"),
    (r"\b(lunch|snack|fruit|packed)\b", "apple"),
    (r"\b(homework|spelling|maths|times tables|worksheet|folder)\b", "pencil"),
    (r"\b(music|recorder|violin|piano|guitar|choir|singing)\b", "music"),
    (r"\b(art|craft|paint)\b", "palette"),
    (r"\b(money|cash|pound|coins)\b", "coins"),
    (r"\b(trip|visit|museum|zoo|outing)\b", "bus"),
    (r"\b(mufti|non[- ]uniform|dress up|costume|uniform)\b", "shirt"),
    (r"\b(quran|qur'an|madrasa|madrassa|mosque|islamic|arabic)\b", "mosque"),
    (r"\b(dance|ballet|gymnastics|gym)\b", "star"),
    (r"\b(doctor|dentist|optician|hospital)\b", "heart"),
    (r"\b(pe|p\.e\.|kit|sports?|multisport|running|athletics|club)\b", "run"),
    (r"\b(bag|backpack)\b", "bag"),
]
ICON_RES = [(re.compile(p, re.I), icon) for p, icon in ICON_WORDS]


def require_device(request: Request) -> None:
    token = os.environ.get("KIDSROOM_TOKEN", "")
    header = request.headers.get("authorization", "")
    if token and header.lower().startswith("bearer ") and secrets.compare_digest(header[7:].strip().encode(), token.encode()):
        return
    require_admin(request)


router = APIRouter(prefix="/api/kidsroom", tags=["kidsroom"])


def settings(hub: Any) -> dict[str, Any]:
    s = dict(hub.config.raw.get("kidsroom") or {})
    s.setdefault("names", [])
    s.setdefault("sleep", "19:30")
    s.setdefault("wake", "07:00")
    s.setdefault("quiet_minutes", 15)
    s.setdefault("wind_down_minutes", 30)
    s.setdefault("morning_minutes", 60)
    return s


def _data(hub: Any, pid: str) -> dict[str, Any]:
    return ((hub.get(pid) or {}).get("data")) or {}


def icon_for(text: str, default: str = "star") -> str:
    return next((icon for r, icon in ICON_RES if r.search(text)), default)


def timetable() -> dict[str, Any]:
    t = load_json(TIMETABLE_PATH) or {}
    return {"days": {d: list((t.get("days") or {}).get(d) or []) for d in DAYS}, "every_day": list(t.get("every_day") or [])}


def item(text: str, names: list[str]) -> dict[str, Any]:
    """'Noor: PE kit' -> one of theirs; anything else is for both."""
    who = None
    m = re.match(r"\s*([A-Za-z]+)\s*[:\-]\s*(.+)", text)
    if m and m.group(1).lower() in {n.lower() for n in names}:
        who, text = next(n for n in names if n.lower() == m.group(1).lower()), m.group(2)
    return {"icon": icon_for(text), "text": plain(text, ITEM_CHARS), "who": who}


# --- school days and holidays -----------------------------------------------------------------
def off_events(hub: Any) -> list[dict[str, Any]]:
    """All-day calendar events that mean no school, from the calendar's long look ahead."""
    cal = _data(hub, "calendar")
    seen, out = set(), []
    for e in (cal.get("school_events") or []) + (cal.get("events") or []):
        if not e.get("all_day") or not SCHOOL_OFF.search(e.get("title") or ""):
            continue
        key = (e["start"][:10], e.get("title"))
        if key in seen:
            continue
        seen.add(key)
        try:
            start = date.fromisoformat(e["start"][:10])
            end = date.fromisoformat((e.get("end") or e["start"])[:10])
        except ValueError:
            continue
        out.append({"title": e["title"], "start": start, "end": max(end, start + timedelta(days=1))})  # end exclusive
    return sorted(out, key=lambda e: e["start"])


def day_kind(d: date, offs: list[dict[str, Any]]) -> tuple[bool, str]:
    """(a school day?, its label)."""
    for e in offs:
        if e["start"] <= d < e["end"]:
            return False, plain(short_title(e["title"]), 20)
    if d.weekday() >= 5:
        return False, "Weekend"
    return True, "School day"


def short_title(title: str) -> str:
    m = SCHOOL_OFF.search(title)
    if m and re.match(r"half[- ]?term", m.group(0), re.I):
        return "Half term"
    if m and re.match(r"inset|training|teacher", m.group(0), re.I):
        return "No school (INSET)"
    if m and m.group(0).lower() == "bank holiday":
        return "Bank holiday"
    return re.sub(r"\s+", " ", title).strip()


# --- weather ----------------------------------------------------------------------------------
def weather_icon(code: int | None, is_day: bool = True) -> str:
    if code is None:
        return "cloud"
    if code in (0,):
        return "sun" if is_day else "moon"
    if code in (1, 2):
        return "cloud_sun" if is_day else "cloud_moon"
    if code == 3:
        return "cloud"
    if code in (45, 48):
        return "fog"
    if 71 <= code <= 77 or code in (85, 86):
        return "snow"
    if code >= 95:
        return "storm"
    return "rain"  # drizzle, rain, showers


def weather_words(code: int | None) -> str:
    return {
        "sun": "Sunny", "moon": "Clear", "cloud_sun": "Some sun", "cloud_moon": "Some cloud", "cloud": "Cloudy",
        "fog": "Foggy", "snow": "Snow", "storm": "Thunder", "rain": "Rain",
    }[weather_icon(code)]


def wear(code: int | None, high: float | None, low: float | None, pop: float | None) -> list[dict[str, str]]:
    """What to wear, in a few words a child can read, with a picture for one who can't yet."""
    icon = weather_icon(code)
    high = high if high is not None else 12
    low = low if low is not None else high - 5
    wet = icon != "snow" and (icon in ("rain", "storm") or (pop or 0) >= 50)
    out = []
    if icon == "snow":
        out.append({"icon": "snow", "text": "Snow! Coat, hat & gloves"})
    elif low <= 3 or high <= 7:
        out.append({"icon": "mitten", "text": "Big coat, hat & gloves"})
    elif high <= 13:
        out.append({"icon": "coat", "text": "Wear your coat"})
    elif high <= 17:
        out.append({"icon": "shirt", "text": "Jumper or hoodie"})
    elif high >= 22 and icon in ("sun", "cloud_sun"):
        out.append({"icon": "sun", "text": "Sun hat & sun cream"})
    else:
        out.append({"icon": "shirt", "text": "T-shirt weather"})
    if wet:
        out.append({"icon": "umbrella", "text": "Take an umbrella"})
    return out


def weather(hub: Any, now: datetime) -> dict[str, Any] | None:
    w = _data(hub, "weather")
    daily = w.get("daily") or []
    if not daily:
        return None
    tomorrow = now.hour >= WEATHER_TOMORROW_FROM
    day = next((d for d in daily if d["date"] == (now.date() + timedelta(days=1 if tomorrow else 0)).isoformat()), None)
    if day is None:
        return None
    cur = w.get("current") or {}
    return {
        "when": "Tomorrow" if tomorrow else "Today",
        "icon": weather_icon(day.get("code")),
        "words": weather_words(day.get("code")),
        "now": None if tomorrow else cur.get("temp"),
        "high": day.get("high"),
        "low": day.get("low"),
        "wear": wear(day.get("code"), day.get("high"), day.get("low"), day.get("pop")),
    }


# --- their events, countdowns -----------------------------------------------------------------
def their_events(hub: Any, names: list[str], tz: ZoneInfo) -> list[dict[str, Any]]:
    """Calendar events that mention either of them (the family screen's matching), with the day."""
    out, seen = [], set()
    for m in _data(hub, "family").get("members") or []:
        if m["name"].lower() not in {n.lower() for n in names}:
            continue
        for e in m.get("events") or []:
            try:
                start = datetime.fromisoformat(e["start"])
                day = start.date() if e.get("all_day") else start.astimezone(tz).date()
            except (KeyError, ValueError):
                continue
            key = (e["title"], e["start"])
            if key in seen:
                for o in out:  # both of them: no name on it
                    if (o["title"], o["start"]) == key:
                        o["who"] = None
                continue
            seen.add(key)
            at = None if e.get("all_day") else start.astimezone(tz).strftime("%H:%M")
            out.append({"title": e["title"], "start": e["start"], "day": day, "at": at, "who": m["name"]})
    return sorted(out, key=lambda e: (e["day"], e["at"] or ""))


def event_item(e: dict[str, Any]) -> dict[str, Any]:
    title = re.sub(r"^\([^)]*\)\s*[-:]\s*", "", plain(e["title"])) or plain(e["title"])  # "(School) - bring..."
    title = title[:1].upper() + title[1:]
    text = f"{e['at']} {title}" if e.get("at") else title
    return {"icon": icon_for(e["title"]), "text": plain(text, EVENT_CHARS), "who": e.get("who")}


def next_birthday(born: str, today: date) -> date | None:
    try:
        b = date.fromisoformat(born)
    except ValueError:
        return None
    for year in (today.year, today.year + 1):
        try:
            d = b.replace(year=year)
        except ValueError:  # 29 February
            d = date(year, 3, 1)
        if d >= today:
            return d
    return None


def countdowns(hub: Any, names: list[str], today: date, offs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Special days only, soonest first: birthdays (the family's), their parties, the next school
    holiday, Ramadan and the Eids. Not ordinary events: weekly clubs would crowd them out."""
    out: list[tuple[date, dict[str, Any]]] = []
    horizon = today + timedelta(days=COUNTDOWN_DAYS)
    lower = {n.lower() for n in names}

    b = _data(hub, "birthdays")
    for m in b.get("members") or []:
        when = m.get("born") or m.get("calendar_date")
        d = next_birthday(when, today) if when else None
        if d and d <= today + timedelta(days=365):
            title = f"{m.get('role') or m['name']}'s birthday"
            if m.get("born") and m.get("show_age") and not m.get("role"):
                title = f"{m['name']} turns {d.year - int(m['born'][:4])}"
            out.append((d, {"icon": "cake", "title": title}))
    ids = {re.sub(r"[^a-z0-9]+", "-", n.lower()).strip("-") for n in names}
    for p in b.get("parties") or []:
        if not set(p.get("people") or []) & ids:
            continue
        try:
            d = date.fromisoformat(p["start"][:10])
        except (KeyError, ValueError):
            continue
        if today <= d <= horizon:
            out.append((d, {"icon": "gift", "title": p["title"]}))

    shown_off = None
    for e in offs:  # the next holiday (the first day off that isn't just a weekend)
        if e["start"] > today and e["start"] <= horizon:
            shown_off = e
            break
    if shown_off:
        out.append((shown_off["start"], {"icon": "beach", "title": short_title(shown_off["title"])}))

    for d_iso, title, icon in ISLAMIC_DAYS:
        d = date.fromisoformat(d_iso)
        if today <= d <= horizon:
            out.append((d, {"icon": icon, "title": title}))

    out.sort(key=lambda x: x[0])
    seen, result = set(), []
    for d, c in out:
        key = (d, c["title"].lower())
        if key in seen:
            continue
        seen.add(key)
        sleeps = (d - today).days
        result.append({**c, "title": plain(c["title"], 30), "sleeps": sleeps, "date": d.strftime("%a %-d %b")})
        if len(result) == MAX_COUNTDOWNS:
            break
    return result


# --- the whole picture ------------------------------------------------------------------------
def snapshot(hub: Any) -> dict[str, Any]:
    s = settings(hub)
    names = list(s["names"])
    tzname = hub.config.location.get("timezone", "Europe/London")
    tz = ZoneInfo(tzname)
    now = datetime.now(tz)
    today = now.date()
    offs = off_events(hub)
    tt = timetable()
    events = their_events(hub, names, tz)

    school_today, label_today = day_kind(today, offs)
    today_items = [item(t, names) for t in tt["days"].get(DAYS[today.weekday()], [])] if school_today and today.weekday() < 5 else []
    today_items = [event_item(e) for e in events if e["day"] == today] + today_items

    tomorrow = today + timedelta(days=1)
    school_tomorrow, label_tomorrow = day_kind(tomorrow, offs)
    prep: list[dict[str, Any]] = []
    if school_tomorrow:
        prep += [item(t, names) for t in tt["days"].get(DAYS[tomorrow.weekday()], [])]
        prep += [item(t, names) for t in tt["every_day"]]
    prep = [event_item(e) for e in events if e["day"] == tomorrow] + prep

    p = prayers(hub, now)
    return {
        "t": time.time(),
        "tz": POSIX_TZ.get(tzname, "GMT0"),
        "names": [plain(n) for n in names],
        "sleep": s["sleep"],
        "wake": s["wake"],
        "quiet": int(s["quiet_minutes"]),
        "wind_down": int(s["wind_down_minutes"]),
        "morning": int(s["morning_minutes"]),
        "today": {"school": school_today, "label": label_today, "items": today_items[:MAX_TODAY]},
        "tomorrow": {
            "school": school_tomorrow,
            "label": label_tomorrow,
            "day": tomorrow.strftime("%A"),
            "items": prep[:MAX_TOMORROW],
        },
        "weather": weather(hub, now),
        "countdowns": countdowns(hub, names, today, offs),
        "prayer": (p or {}).get("next"),
        # An Arsenal goal in the last 2 minutes (the display shows it by day), and whether a match is
        # on (it asks every 15 s then, not every minute).
        "goal": goal_card(hub),
        "fast": live_match(hub),
    }


def goal_card(hub: Any) -> dict[str, str] | None:
    from ..providers.goals import fresh_goal

    g = fresh_goal(hub)
    if not g:
        return None
    h, a = g["home"], g["away"]
    who = " ".join(x for x in (g.get("scorer"), g.get("minute")) if x)
    return {"id": plain(g["id"]), "team": plain(g["team"], 20), "score": plain(f"{h['name']} {h['score']} - {a['score']} {a['name']}", 34), "who": plain(who, 34)}


def live_match(hub: Any) -> bool:
    from ..providers.goals import live

    return live(hub)


@router.get("", dependencies=[Depends(require_device)])
def kidsroom(request: Request):
    return snapshot(demo.view(request.app.state.hub))


class Timetable(BaseModel):
    days: dict[str, list[str]]
    every_day: list[str] = []


def _clean(lines: list[str]) -> list[str]:
    return [" ".join(line.split())[:ITEM_CHARS] for line in lines if line and line.strip()][:MAX_ITEMS]


@router.get("/timetable", dependencies=[Depends(require_admin)])
def get_timetable():
    return timetable()


@router.put("/timetable", dependencies=[Depends(require_admin)])
def put_timetable(body: Timetable):
    bad = set(body.days) - set(DAYS)
    if bad:
        raise HTTPException(400, f"Days are {', '.join(DAYS)}")
    t = {"days": {d: _clean(body.days.get(d) or []) for d in DAYS}, "every_day": _clean(body.every_day), "updated": time.time()}
    save_private_json(TIMETABLE_PATH, t)
    return timetable()
