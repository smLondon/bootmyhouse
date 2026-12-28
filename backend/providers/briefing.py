"""Morning briefing: the Today screen read out on an Amazon Echo, every
morning at a set time, through Voice Monkey (voicemonkey.io).

Setup, once:
  1. Enable the Voice Monkey skill in the Alexa app and sign up at
     app.voicemonkey.io.
  2. In the Voice Monkey console, Speakers > Add New Speaker (e.g. "Kitchen").
  3. In the Alexa app, add a Routine: When this happens > Smart Home >
     Voice Monkey > VM Speakers > Kitchen; action: Custom "open Voice Monkey";
     From: the Echo that should speak.
  4. Put the API token (Voice Monkey console > API) in .env as
     VOICEMONKEY_TOKEN, and the speaker's device ID under `device:`.

The words are put together here from the Today data, not by a model: the
times are the computed ones, and the rest is the screen's own wording.
It's sent once a day; a restart within the hour after the set time sends
it if it hasn't gone yet, and later than that it waits for tomorrow.
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request

from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core import voicemonkey
from ..core.storage import load_json, save_private_json
from .birthdays import ordinal

log = logging.getLogger(__name__)

STATE_PATH = DATA_DIR / "briefing.json"  # when it last went, so a restart doesn't send it again
WINDOW = timedelta(hours=1)  # how late it may still go (after a restart or a failed send)
MAX_ATTEMPTS = 3  # a day; the free plan allows 200 announcements a month
FRESH_SECONDS = 600  # Today's data older than this is fetched again before sending
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MAX_DONT_FORGET = 5
MAX_CHECKS = 3

router = APIRouter(prefix="/api/briefing", tags=["briefing"])


def spoken_time(t: datetime) -> str:
    """9 am, 2:30 pm, midday."""
    if t.hour == 12 and t.minute == 0:
        return "midday"
    h = t.hour % 12 or 12
    return f"{h}{f':{t.minute:02d}' if t.minute else ''} {'am' if t.hour < 12 else 'pm'}"


def clock_time(hhmm: str, day: date, tz: ZoneInfo) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=tz)


def and_list(words: list[str]) -> str:
    return " and ".join(words) if len(words) < 3 else f"{', '.join(words[:-1])} and {words[-1]}"


def sentence(s: str) -> str:
    s = s.strip()
    return s if s.endswith((".", "!", "?")) else s + "."


def parcel_line(p: dict[str, Any], day: date, tz: ZoneInfo) -> str:
    """The Today screen's parcel wording, for speaking."""
    shop = p.get("shop") or "A"
    if p.get("status") == "ready_to_collect":
        return f"{shop} parcel to collect" + (f" from {p['collect_from']}" if p.get("collect_from") else "")
    if p.get("status") == "missed":
        return f"Missed {shop} delivery: rearrange it or collect it" + (f" from {p['collect_from']}" if p.get("collect_from") else "")
    on = date.fromisoformat(p["date"]) if p.get("date") else None
    if p.get("status") == "out_for_delivery" and on in (None, day):
        verb = "out for delivery"
    elif on:
        verb = "arriving today" if on == day else "arriving tomorrow" if on == day + timedelta(days=1) else f"arriving on {on.strftime('%A')}"
    else:
        verb = "on its way"
    t = lambda s: spoken_time(clock_time(s, on or day, tz))  # noqa: E731
    if p.get("from_time") and p.get("to_time"):
        verb += f", between {t(p['from_time'])} and {t(p['to_time'])}"
    elif p.get("from_time"):
        verb += f", from {t(p['from_time'])}"
    elif p.get("to_time"):
        verb += f", by {t(p['to_time'])}"
    return f"{shop} parcel {verb}"


def compose(today: dict[str, Any], now: datetime, sign_off: str = "Have a lovely day!") -> str:
    """The briefing's words, from the Today screen's data for `now`'s day."""
    tz = now.tzinfo
    assert isinstance(tz, ZoneInfo)
    day = now.date()
    names = {m["id"]: m["name"] for m in today.get("members", [])}
    who = lambda ids: and_list([names[i] for i in ids if i in names])  # noqa: E731
    out = [f"Good morning! It's {now.strftime('%A')} the {ordinal(day.day)} of {now.strftime('%B')}."]

    if not today.get("calendar_ok", True):
        out.append("I couldn't read the calendar this morning, so check the dashboard.")

    events = [e for e in today.get("events", []) if not e.get("next_day")]
    if events:
        out.append("Today:" if len(events) > 1 else "On today:")
    for e in events:
        line = e["title"].replace(" - ", ", ")  # "Rugby Training - OGs": a pause, not "dash"
        if who(e.get("people", [])):
            line += f", for {who(e['people'])}"
        if e["all_day"]:
            out.append(sentence(f"{line}, all day"))
            continue
        start = datetime.fromisoformat(e["start"]).astimezone(tz)
        if e.get("location"):
            line += f", at {e['location'].split(',')[0].strip()}"
        out.append(sentence(f"At {spoken_time(start)}, {line}"))
        if e.get("journey"):
            leave = datetime.fromisoformat(e["journey"]["leave_by"]).astimezone(tz)
            leave -= timedelta(minutes=leave.minute % 5)  # "leave by 8:35" rather than 8:37
            if leave > now:
                out.append(f"Leave by {spoken_time(leave)}.")
    if not events:
        out.append("Nothing on the calendar today.")

    # Deadlines the screen lists, unless a reminder below already covers them.
    reminded = {r for it in today.get("dont_forget", []) for r in it.get("refs", [])}
    deadlines = {d["id"]: d for d in today.get("deadlines", [])}
    for it in today.get("today", []):
        d = deadlines.get(it["ref"])
        if not d or d["id"] in reminded:
            continue
        if not d.get("due"):
            when = "to do"
        else:
            diff = (date.fromisoformat(d["due"]) - day).days
            when = "overdue" if diff < 0 else "due today" if diff == 0 else f"due on {date.fromisoformat(d['due']).strftime('%A')}"
        out.append(sentence(f"{d['title']}, {when}"))

    reminders = [parcel_line(p, day, tz) for p in today.get("deliveries", [])]
    reminders += [it["text"] for it in today.get("dont_forget", [])]
    if reminders:
        out.append("Don't forget:")
        out += [sentence(r) for r in reminders[:MAX_DONT_FORGET]]

    titles = {e["id"]: e["title"] for e in today.get("events", [])} | {d["id"]: d["title"] for d in today.get("deadlines", [])}
    checks = []
    for c in today.get("clashes", [])[:MAX_CHECKS]:
        if c.get("text"):
            checks.append(c["text"])
        else:
            t = [titles[r] for r in c.get("refs", []) if r in titles]
            checks.append(f"{'Tight for time' if c.get('kind') == 'tight_journey' else 'Overlapping'}: {and_list(t)}")
    if checks:
        out.append("Worth checking:")
        out += [sentence(c) for c in checks]

    if sign_off:
        out.append(sign_off)
    return " ".join(out)


@register
class Briefing(Provider):
    id = "briefing"
    refresh = timedelta(minutes=15)
    router = router

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.config.location.get("timezone", "Europe/London"))

    def send_time(self, day: date) -> datetime | None:
        """When the briefing goes on `day`, or None if it doesn't that day."""
        days = [d.lower()[:3] for d in self.settings.get("days") or DAYS]
        if DAYS[day.weekday()] not in days:
            return None
        weekend = day.weekday() >= 5 and self.settings.get("weekend_time")
        return clock_time(str(weekend or self.settings.get("time", "07:30")), day, self.tz)

    def next_send(self, now: datetime, state: dict[str, Any]) -> datetime | None:
        for i in range(8):
            day = now.date() + timedelta(days=i)
            t = self.send_time(day)
            if t is None or state.get("sent_on") == day.isoformat():
                continue
            if t > now:
                return t
            tries = state.get("attempts", {})
            if now < t + WINDOW and not (tries.get("day") == day.isoformat() and tries.get("n", 0) >= MAX_ATTEMPTS):
                return now  # due now (or overdue within the window)
        return None

    async def today_data(self, now: datetime) -> dict[str, Any] | None:
        """The Today screen's data for now's day, fetched again if it's stale."""
        if not self.hub or "today" not in self.hub.providers:
            return None
        entry = self.hub.get("today") or {}
        data = entry.get("data") or {}
        if data.get("day") != now.date().isoformat() or time.time() - (entry.get("updated_at") or 0) > FRESH_SECONDS:
            entry = await self.hub.refresh_now("today")
            data = entry.get("data") or {}
        return data if data.get("day") == now.date().isoformat() else None

    def text(self, today: dict[str, Any] | None, now: datetime) -> str | None:
        if today is None:
            return None
        return compose(today, now, self.settings.get("sign_off", "Have a lovely day!"))

    async def announce(self, speech: str) -> None:
        token, device = self.settings.get("token"), self.settings.get("device")
        if not token or not device:
            raise RuntimeError("Set VOICEMONKEY_TOKEN in .env and the speaker's `device:` under briefing in config.yaml")
        await voicemonkey.announce(self.http, token, device, speech, **{k: self.settings.get(k) for k in ("voice", "language", "chime", "base_url")})

    async def fetch(self) -> dict[str, Any]:
        now = datetime.now(self.tz)
        state = load_json(STATE_PATH) or {}
        due = self.next_send(now, state)
        if due is not None and due <= now:
            today = now.date().isoformat()
            speech = self.text(await self.today_data(now), now)
            tries = state.get("attempts") if (state.get("attempts") or {}).get("day") == today else {"day": today, "n": 0}
            tries["n"] += 1
            state["attempts"] = tries
            try:
                if speech is None:
                    raise RuntimeError("the Today screen has no data for today")
                await self.announce(speech)
                state["sent_on"] = today
                state["last"] = {"at": time.time(), "ok": True, "text": speech}
                log.info("briefing: sent (%d characters)", len(speech))
            except Exception as e:
                state["last"] = {"at": time.time(), "ok": False, "error": str(e), "text": speech}
                log.warning("briefing: couldn't send (try %d of %d): %s", tries["n"], MAX_ATTEMPTS, e)
            save_private_json(STATE_PATH, state)
            due = self.next_send(now, state)

        entry = self.hub.get("today") if self.hub else None
        today_now = (entry or {}).get("data") or {}
        return {
            "configured": bool(self.settings.get("token") and self.settings.get("device")),
            "next": due.isoformat() if due else None,
            "last": state.get("last"),
            # What it would say now (only once Today is planning today, not tomorrow).
            "preview": self.text(today_now, now) if today_now.get("day") == now.date().isoformat() else None,
        }

    def next_refresh(self, data: dict[str, Any]) -> timedelta:
        if not data.get("next"):
            return self.refresh
        wait = datetime.fromisoformat(data["next"]) - datetime.now(self.tz)
        if wait <= timedelta(0):
            return timedelta(minutes=2)  # a failed send, tried again
        return max(timedelta(seconds=5), min(wait, self.refresh))


@router.post("/send", dependencies=admin)
async def send_now(request: Request):
    """Say it now (a test: it doesn't count as the day's briefing)."""
    b: Briefing = request.app.state.hub.providers.get("briefing")
    if b is None:
        raise HTTPException(404, "The briefing isn't enabled in config.yaml")
    now = datetime.now(b.tz)
    speech = b.text(await b.today_data(now), now)
    if speech is None:
        raise HTTPException(409, "The Today screen has no data for today yet")
    try:
        await b.announce(speech)
    except RuntimeError as e:
        raise HTTPException(502, str(e))
    return {"ok": True, "text": speech}
