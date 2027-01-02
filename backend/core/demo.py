"""Demo mode: the screens with nothing personal on them, for filming the house for social media.

While it's on, what the screens are sent is changed on its way out; the providers, the logbook
and the stream keep the real thing, and nothing else in the house behaves differently:

  - names: the family's names (and the surname) become stand-ins, and local places (the area,
    the station, streets, postcodes) made-up ones: `demo:` in config.yaml lists them. Applied to
    every JSON answer under /api/ (not /api/admin/) and to the live updates (/api/events);
  - personal things become a fixed set of believable made-up ones, dated from today: calendar
    events, the family's week, Today, birthdays (and the dates of birth), the to-dos from email,
    the shopping list, the morning briefing, the drive times and bus stops. The photo frame
    and the family's portraits are left out, and so are the doorbell's pictures;
  - the DOS stream (and the car display and Teletext, which show it) leaves out its email,
    parcel, calendar, birthday, school, briefing, police, fire and roads lines, and the local
    police and fire screens' data is emptied.

Simulations, for filming (only while demo mode is on; Claude sends them, there's no button):

    GET  /api/admin/demo                     {"on": bool, "since": t}
    POST /api/admin/demo        {"on": true}  on or off: the screens reload; off clears the
                                              simulated lines from the stream
    POST /api/admin/demo/line   {"kind": "CRICKET", "text": "Wicket! ...", "level": "good"}
                                              a line in the DOS stream (car, Teletext too)
    POST /api/admin/demo/goal   {"scorer": "Saka", "minute": "23'", "us": 2, "them": 1,
                                 "opponent": "Chelsea", "home": true, "kind": "goal"}
                                              as a real Arsenal goal: the GOAL! card on the
                                              screens, the speaker's fanfare, the DOS line;
                                              "kind": "fulltime" for the final whistle
    POST /api/admin/demo/doorbell {"kind": "ding"}   as a real ring (or "motion")
"""

from __future__ import annotations

import copy
import json
import logging
import re
import time
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .admin import admin
from .config import DATA_DIR, Config
from .storage import load_json, save_private_json

log = logging.getLogger(__name__)

STATE = DATA_DIR / "demo.json"

# The stream's lines left out (real ones; simulated ones always show).
HIDDEN_KINDS = {"EMAIL", "PARCEL", "CALENDAR", "LEAVE", "BIRTHDAY", "DUE", "TOMORROW", "WEEK",
                "SCHOOL", "BRIEFING", "POLICE", "FIRE", "ROADS"}

_state: dict[str, Any] | None = None
_cfg: dict[str, Any] = {}
_members: list[dict[str, Any]] = []  # config's family members, in order
_tz = ZoneInfo("Europe/London")
_word_re: re.Pattern[str] | None = None
_words: dict[str, str] = {}
_post_re: re.Pattern[str] | None = None


def setup(config: Config) -> None:
    """Read `demo:` from config.yaml (app start)."""
    global _cfg, _members, _tz, _word_re, _post_re
    _cfg = config.raw.get("demo") or {}
    _members = list(((config.raw.get("providers") or {}).get("family") or {}).get("members") or [])
    _tz = ZoneInfo(config.location.get("timezone") or "Europe/London")
    _words.clear()
    for src in (_cfg.get("names") or {}, _cfg.get("places") or {}):
        for real, fake in src.items():
            real, fake = str(real), str(fake)
            for a, b in ((real, fake), (real.lower(), fake.lower()), (real.upper(), fake.upper())):
                _words.setdefault(a, b)
    keys = sorted(_words, key=len, reverse=True)
    _word_re = re.compile(r"(?<![\w])(" + "|".join(re.escape(k) for k in keys) + r")(?![\w])") if keys else None
    codes = [re.escape(str(c)) for c in _cfg.get("postcodes") or []]
    # A full postcode (SW1A 1AA, EC1A 1BB), or one of the house's districts on its own (NW5).
    full = r"[A-Z]{1,2}\d[A-Z\d]? ?\d[ABD-HJLNP-UW-Z]{2}"
    _post_re = re.compile(r",? ?\b(?:" + "|".join([full, *codes]) + r")\b")


def on() -> bool:
    global _state
    if _state is None:
        _state = load_json(STATE) or {"on": False}
    return bool(_state.get("on"))


def set_on(value: bool, hub: Any) -> dict[str, Any]:
    global _state
    was = on()
    _state = {"on": value, "since": time.time() if value else None}
    save_private_json(STATE, _state)
    if was and not value:
        from . import stream
        stream.purge_demo()
        _rings.clear()
    from . import car
    car._cache["body"] = None
    if was != value:
        log.info("demo mode %s", "on" if value else "off")
        # The Svelte screens have the data already: start again (the DOS page sees "demo" change).
        hub.events.publish("control", {"action": "reload"})
    return _state


# --- names and places --------------------------------------------------------


def text(s: str) -> str:
    if _word_re is not None:
        s = _word_re.sub(lambda m: _words[m.group(1)], s)
    if _post_re is not None and any(c.isdigit() for c in s):
        s = _post_re.sub("", s)
    return s


def scrub(o: Any) -> Any:
    """Names and places swapped everywhere in a JSON-shaped value (a new copy)."""
    if isinstance(o, str):
        return text(o)
    if isinstance(o, dict):
        return {(text(k) if isinstance(k, str) else k): scrub(v) for k, v in o.items()}
    if isinstance(o, list):
        return [scrub(v) for v in o]
    return o


def name(i: int) -> str:
    """The stand-in name of the family's i-th member (config order)."""
    if i >= len(_members):
        return ["Adam", "Sara", "Zara", "Rayan", "Layla", "Noor"][i % 6]
    real = str(_members[i].get("name"))
    return (_cfg.get("names") or {}).get(real, real)


def mid(i: int) -> str:
    """The family's i-th member's id (the real one: scrub() then makes it the stand-in's)."""
    if i >= len(_members):
        return f"member{i}"
    return str(_members[i].get("id") or _members[i].get("name", "")).lower()


def fmt(s: str) -> str:
    return s.format(*[name(i) for i in range(6)])


# --- the made-up personal things ----------------------------------------------

# (days from today, start or None for all day, minutes, title, location, calendar, who)
EVENTS = [
    (0, "17:30", 60, "Kickboxing – {2}", "Oakfield Leisure Centre", "Family", [2]),
    (0, "19:00", 90, "Rugby training – {3}", "Oakfield RFC", "Rugby", [3]),
    (1, "08:40", 30, "Dentist – {5}", "High Street Dental", "Family", [5]),
    (1, "19:30", 150, "Dinner with the Parkers", "The Olive Tree, Market Street", "Personal", [0, 1]),
    (2, "16:00", 60, "Chess club – {4}", None, "Family", [4]),
    (2, "18:00", 60, "Parents' evening", "Oakfield Primary School", "Family", [1]),
    (3, None, 0, "{4} & {5} – school trip to the Science Museum", None, "Family", [4, 5]),
    (3, "11:00", 120, "Ella's 6th birthday party", "Play Barn, Mill Lane", "Family", [5]),
    (4, "10:00", 90, "Rugby match – {3}", "Ashby Park", "Rugby", [3]),
    (4, "13:00", 150, "Lunch at Grandma's", None, "Family", [0, 1, 2, 3, 4, 5]),
    (5, "09:30", 60, "Swimming – {4} & {5}", "Oakfield Leisure Centre", "Family", [4, 5]),
    (6, "15:00", 60, "Haircut – {0}", None, "Personal", [0]),
]
PARTY = "Ella's 6th birthday party"
SCHOOL = [(18, 9, "{4} & {5} – Half term")]  # (days from today, days long, title)


def _event(today: date, ev: tuple, n: int) -> dict[str, Any]:
    off, start, mins, title, where, cal, who = ev
    day = today + timedelta(days=off)
    if start is None:
        s, e, all_day = day.isoformat(), (day + timedelta(days=1)).isoformat(), True
    else:
        st = datetime.combine(day, datetime.strptime(start, "%H:%M").time(), _tz)
        s, e, all_day = st.isoformat(), (st + timedelta(minutes=mins)).isoformat(), False
    return {"id": f"E{n}", "title": fmt(title), "location": where, "start": s, "end": e, "all_day": all_day,
            "calendar": cal, "people": [mid(i) for i in who]}


def events(today: date, days: int = 7) -> list[dict[str, Any]]:
    return [_event(today, ev, n) for n, ev in enumerate(EVENTS, 1) if ev[0] < days]


def born(i: int, today: date) -> str:
    """Made-up dates of birth: one of the children has a birthday in 9 days, for the countdown."""
    if i == 4:
        d = today + timedelta(days=9)
        try:
            return d.replace(year=d.year - 8).isoformat()
        except ValueError:  # 29 February
            return (d - timedelta(days=1)).replace(year=d.year - 8).isoformat()
    return ["1980-03-14", "1983-07-22", "2008-11-03", "2012-05-30", "", "2019-09-12"][i % 6] or "2015-01-01"


def _today_d() -> date:
    return datetime.now(_tz).date()


def calendar(d: dict[str, Any]) -> dict[str, Any]:
    today = _today_d()
    evs = [{k: v for k, v in e.items() if k not in ("id", "people")} for e in events(today, int(d.get("days") or 5))]
    school = []
    for off, length, title in SCHOOL:
        s = today + timedelta(days=off)
        school.append({"title": fmt(title), "location": None, "start": s.isoformat(),
                       "end": (s + timedelta(days=length)).isoformat(), "all_day": True, "calendar": "Family"})
    return {**d, "failed": [], "events": evs, "birthday_events": [e for e in evs if e["title"] == PARTY], "school_events": school}


def family(d: dict[str, Any]) -> dict[str, Any]:
    today = _today_d()
    evs = events(today, int(d.get("days") or 7))
    out = []
    for i, m in enumerate(d.get("members") or []):
        mine = [{k: e[k] for k in ("title", "start", "end", "all_day")} for e in evs if m.get("id") in e["people"]]
        b = m.get("birthday") or {}
        out.append({**m, "photo": None, "events": mine, "notes": [],
                    "birthday": {**b, "date": born(i, today)} if b else b})
    return {**d, "members": out}


def today(d: dict[str, Any]) -> dict[str, Any]:
    now = datetime.now(_tz)
    day = date.fromisoformat(d["day"]) if d.get("day") else now.date()
    evs = [e for e in events(now.date(), 8) if e["start"][:10] == day.isoformat()]
    for e in evs:
        e["full_title"] = e["title"]
        e["next_day"] = False
        e["journey"] = None
        if e.get("location") and not e["all_day"]:
            st = datetime.fromisoformat(e["start"])
            e["journey"] = {"duration_s": 1260, "km": 7.8, "live": False, "leave_by": (st - timedelta(minutes=31)).isoformat()}
    deadlines = [
        {"id": "D1", "title": fmt("Pay for {4}'s school trip"), "detail": "£12 on the school's payments app", "from": "Oakfield Primary School",
         "category": "school", "due": (now.date() + timedelta(days=2)).isoformat(), "people": [mid(4)]},
        {"id": "D2", "title": "Book the car's MOT", "detail": "Due by the end of the month", "from": "Oakfield Motors",
         "category": "other", "due": None, "people": [mid(0)]},
    ]
    return {
        **d,
        "members": [{**m, "photo": None} for m in d.get("members") or []],
        "events": evs,
        "deadlines": deadlines,
        "today": [{"ref": e["id"], "text": e["title"]} for e in evs] + [{"ref": "D1", "text": deadlines[0]["title"]}],
        "dont_forget": [{"text": fmt("Rugby kit for {3}"), "people": [mid(3)], "refs": []},
                        {"text": "Library books back", "people": [mid(4)], "refs": []}],
        "clashes": [],
        "deliveries": [],
    }


def birthdays(d: dict[str, Any]) -> dict[str, Any]:
    today = _today_d()
    party = next((e for e in events(today) if e["title"] == PARTY), None)
    parties = [{k: party[k] for k in ("title", "start", "end", "all_day", "location", "people")}] if party else []
    members = []
    for i, m in enumerate(d.get("members") or []):
        members.append({**m, "photo": None, "born": born(i, today) if m.get("born") or m.get("calendar_date") else m.get("born"),
                        "calendar_date": None, "parties": [p for p in parties if m.get("id") in p["people"]]})
    return {**d, "members": members, "parties": parties}


def inbox(d: dict[str, Any]) -> dict[str, Any]:
    now = datetime.now(_tz)
    items = [
        {"id": "demo1", "title": fmt("Pay for {4}'s school trip"), "detail": "£12 by Friday, on the school's payments app.",
         "from": "Oakfield Primary School", "category": "school", "urgency": "high",
         "due": (now.date() + timedelta(days=2)).isoformat(), "received": (now - timedelta(hours=3)).isoformat()},
        {"id": "demo2", "title": "Renew the home insurance", "detail": "Renewal quote is in: due in 3 weeks.",
         "from": "Insurer", "category": "bills", "urgency": "low", "due": (now.date() + timedelta(days=21)).isoformat(),
         "received": (now - timedelta(days=1)).isoformat()},
        {"id": "demo3", "title": fmt("Rugby tour form for {3}"), "detail": "Sign and send back the consent form.",
         "from": "Oakfield RFC", "category": "other", "urgency": "low", "due": None, "received": (now - timedelta(days=2)).isoformat()},
    ]
    return {**d, "headline": "A school trip to pay for and the insurance renewal", "items": items, "deliveries": []}


def shopping(d: dict[str, Any]) -> dict[str, Any]:
    groups = [
        ("Fruit & veg", ["Bananas", "Apples", "Spinach", "Tomatoes", "Onions"]),
        ("Dairy", [("Milk", "2 litres"), "Greek yoghurt", "Cheddar"]),
        ("Bakery", ["Sourdough", ("Wraps", "×2")]),
        ("Household", ["Washing-up liquid", "Bin bags"]),
    ]
    out = [{"name": g, "items": [{"id": f"demo{g[:3]}{n}", "text": it if isinstance(it, str) else it[0],
                                   "amount": None if isinstance(it, str) else it[1]} for n, it in enumerate(items)]} for g, items in groups]
    lists = d.get("lists") or [{}]
    first = {**lists[0], "title": lists[0].get("title") or "Shopping List", "emoji": lists[0].get("emoji") or "🛒",
             "groups": out, "count": sum(len(g["items"]) for g in out), "ticked": 3,
             "updated_at": (datetime.now() - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")}
    return {**d, "lists": [first]}


def travel(d: dict[str, Any]) -> dict[str, Any]:
    d = copy.deepcopy(d)
    rail = d.get("rail") or {}
    for dep in rail.get("departures") or []:
        dep["stops"] = []
    now = datetime.now(_tz)
    trips = []
    for e in events(now.date(), 2):
        if e["location"] and not e["all_day"]:
            st = datetime.fromisoformat(e["start"])
            if timedelta(0) < st - now < timedelta(hours=24):
                trips.append({"title": e["title"], "calendar": e["calendar"], "start": e["start"], "location": e["location"],
                              "duration_s": 1260, "typical_s": 1140, "km": 7.8, "via": "High Street", "live": False,
                              "leave_by": (st - timedelta(minutes=31)).isoformat()})
    d["trips"] = trips[:2]
    t = int(time.time())
    if d.get("buses"):
        d["buses"] = [
            {"letter": "A", "name": "Church Road", "towards": "Town Centre",
             "routes": [{"route": "47", "destination": "Riverside", "at": [t + 190, t + 960]},
                        {"route": "218", "destination": "Oakfield Park Station", "at": [t + 430, t + 1330]}]},
            {"letter": "B", "name": "High Street", "towards": "Ashby Green",
             "routes": [{"route": "47", "destination": "Ashby Green", "at": [t + 320, t + 1150]},
                        {"route": "N47", "destination": "Ashby Green", "at": [t + 2400]}]},
        ]
    d["road_news"] = []
    return d


def briefing(d: dict[str, Any]) -> dict[str, Any]:
    last = d.get("last")
    if not last:
        return d
    day = datetime.fromtimestamp(float(last.get("at") or time.time()), _tz)
    n = day.day
    nth = f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"
    words = fmt(f"Good morning! It's {day:%A} the {nth} of {day:%B}. Kickboxing for {{2}} at half past five, "
                "and rugby training for {3} at seven. Don't forget: rugby kit for {3}. Have a lovely day!")
    return {**d, "last": {**last, "text": words}, "preview": None}


_rings: list[dict[str, Any]] = []  # the simulated rings (POST /doorbell), newest first, till demo mode ends


def ring(d: dict[str, Any]) -> dict[str, Any]:
    bells = [{**b, "image": None} for b in d.get("doorbells") or []]
    if bells and _rings:  # in the first doorbell's history, so Teletext (which watches it) takes over too
        bells[0] = {**bells[0], "events": _rings + list(bells[0].get("events") or [])}
    return {**d, "doorbells": bells}


FAKES = {
    "calendar": calendar,
    "family": family,
    "today": today,
    "birthdays": birthdays,
    "inbox": inbox,
    "shopping": shopping,
    "travel": travel,
    "briefing": briefing,
    "ring": ring,
    "photos": lambda d: {**d, "photos": []},
    "incidents": lambda d: {**d, "fires": [], "police": []},
    "police": lambda d: {**d, "neighbourhoods": []},
}


def data(pid: str, d: Any) -> Any:
    """A provider's data as the screens get it in demo mode."""
    if isinstance(d, dict) and pid in FAKES:
        try:
            d = FAKES[pid](d)
        except Exception as e:  # a made-up version that fails: better nothing than the real thing
            log.warning("demo: %s: %s", pid, e)
            d = None
    return scrub(d)


def entry(e: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(e, dict) or "id" not in e:
        return scrub(e)
    return {**e, "data": data(e["id"], e.get("data")), "error": scrub(e.get("error"))}


class View:
    """The hub as the screens see it in demo mode: get() and entries give the demo data, the
    rest (providers, config, events) is the real hub's."""

    def __init__(self, hub: Any):
        self._hub = hub

    def get(self, pid: str) -> dict[str, Any] | None:
        e = self._hub.get(pid)
        return entry(e) if e is not None else None

    @property
    def entries(self) -> dict[str, Any]:
        return {pid: entry(e) for pid, e in self._hub.entries.items()}

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._hub, attr)


def view(hub: Any) -> Any:
    return View(hub) if hub is not None and on() and not isinstance(hub, View) else hub


def shows(row: dict[str, Any]) -> bool:
    """Whether a stream line is shown just now."""
    if row.get("demo"):
        return on()
    return not (on() and row.get("kind") in HIDDEN_KINDS)


def scrub_json(body: bytes) -> bytes | None:
    try:
        return json.dumps(scrub(json.loads(body)), ensure_ascii=False).encode()
    except ValueError:
        return None


# --- the switch and the simulations ------------------------------------------

router = APIRouter(prefix="/api/admin/demo", tags=["demo"], dependencies=admin)


class Switch(BaseModel):
    on: bool


class Line(BaseModel):
    kind: str
    text: str
    level: str = "info"  # info | good | warn | alert


class Goal(BaseModel):
    kind: str = "goal"  # or "fulltime"
    scorer: str = "Bukayo Saka"
    minute: str = "23'"
    us: int = 1
    them: int = 0
    opponent: str = "Chelsea"
    home: bool = True
    penalty: bool = False
    competition: str = "Premier League"


class Ring(BaseModel):
    kind: str = "ding"  # or "motion"


def _need_on() -> None:
    if not on():
        raise HTTPException(409, "Demo mode is off: switch it on first (POST /api/admin/demo {\"on\": true})")


@router.get("")
def get_state():
    return {"on": on(), "since": (_state or {}).get("since")}


@router.post("")
def switch(body: Switch, request: Request):
    return set_on(body.on, request.app.state.hub)


@router.post("/line")
def line(body: Line):
    _need_on()
    from . import car, stream
    stream.add(body.kind, body.text, body.level if body.level in ("info", "good", "warn", "alert") else "info", demo=True)
    car._cache["body"] = None
    return {"ok": True}


@router.post("/goal")
def goal(body: Goal, request: Request):
    _need_on()
    from . import car, stream
    g = request.app.state.hub.providers.get("goals")
    if g is None:
        raise HTTPException(404, "The goals provider isn't enabled")
    us = {"name": g.team, "full": g.team, "logo": "https://a.espncdn.com/i/teamlogos/soccer/500/359.png", "score": body.us, "home": body.home}
    them = {"name": body.opponent, "full": body.opponent, "logo": None, "score": body.them, "home": not body.home}
    home, away = (us, them) if body.home else (them, us)
    short = body.scorer.split()[-1] if body.scorer else None
    scorers = [{"by_us": True, "name": None, "short": None, "minute": None, "penalty": False, "own_goal": False}] * max(body.us - 1, 0)
    scorers.append({"by_us": True, "name": body.scorer or None, "short": short, "minute": body.minute, "penalty": body.penalty, "own_goal": False})
    p = {"state": "post" if body.kind == "fulltime" else "in", "completed": body.kind == "fulltime", "clock": body.minute,
         "us": us, "them": them, "home": home, "away": away, "scorers": scorers}
    score = f"{home['name']} {home['score']}-{away['score']} {away['name']}"
    if body.kind == "fulltime":
        g.full_time(p, record=False)
        stream.add("RESULT", f"Full time: {score}, {body.competition}.", "good", demo=True)
    else:
        g.goal(f"demo-{int(time.time())}", p, body.us, record=False)
        g.request_refresh()  # into the data now: the iPad and the girls' display see it
        who = f"{short} {body.minute}" + (" pen" if body.penalty else "") if short else ""
        stream.add("GOAL", score + (f" ({who})" if who else "") + f", {body.competition}.", "good", demo=True)
    car._cache["body"] = None
    return {"ok": True}


@router.post("/doorbell")
def doorbell(body: Ring, request: Request):
    _need_on()
    from . import car, stream
    r = request.app.state.hub.providers.get("ring")
    if r is None:
        raise HTTPException(404, "The Ring provider isn't enabled")
    bell = next(iter(((request.app.state.hub.get("ring") or {}).get("data") or {}).get("doorbells") or []), {})
    r.alert(body.kind, bell.get("name") or "Front Door")
    _rings.insert(0, {"kind": body.kind, "at": time.time(), "demo": True})
    del _rings[8:]
    stream.add("DOOR", "The doorbell rang" if body.kind == "ding" else "Someone at the front door", "warn" if body.kind == "ding" else "info", demo=True)
    car._cache["body"] = None
    return {"ok": True}
