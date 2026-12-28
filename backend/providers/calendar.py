"""Upcoming events from Google Calendar (or any calendar) via ICS feeds.

Use each calendar's "secret address in iCal format" (Google Calendar ->
Settings -> the calendar -> Integrate calendar). Those URLs grant read access
to the calendar, so keep them in .env, not config.yaml.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import icalendar
import recurring_ical_events

from ..core.provider import Provider, register

# Birthday events are looked for further ahead, for the birthdays screen.
BIRTHDAY = re.compile(r"\b(birthday|bday|b-day)\b", re.I)
# Days off school (all-day events), kept further ahead for the girls' room countdowns (kidsroom.py).
SCHOOL_OFF = re.compile(r"\b(half[- ]?term|holidays?|hols|inset|training day|school closed|bank holiday|break)\b", re.I)


def _events(ics: str, start: datetime, end: datetime, tz: ZoneInfo, cal: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for ev in recurring_ical_events.of(icalendar.Calendar.from_ical(ics)).between(start, end):
        if str(ev.get("STATUS", "")).upper() == "CANCELLED":
            continue
        s = ev["DTSTART"].dt
        e = ev["DTEND"].dt if "DTEND" in ev else None
        all_day = not isinstance(s, datetime)
        if all_day:
            e = e or s + timedelta(days=1)
            start_s, end_s = s.isoformat(), e.isoformat()  # end is exclusive
        else:
            s = s if s.tzinfo else s.replace(tzinfo=tz)  # floating times are local
            e = e or s
            e = e if e.tzinfo else e.replace(tzinfo=tz)
            start_s, end_s = s.astimezone(tz).isoformat(), e.astimezone(tz).isoformat()
        out.append(
            {
                "title": "Busy" if cal.get("hide_titles") else str(ev.get("SUMMARY", "(No title)")).strip(),
                "location": None if cal.get("hide_titles") else (str(ev.get("LOCATION", "")).strip() or None),
                "start": start_s,
                "end": end_s,
                "all_day": all_day,
                "calendar": cal["name"],
            }
        )
    return out


@register
class Calendar(Provider):
    id = "calendar"
    refresh = timedelta(minutes=10)

    async def fetch(self) -> dict[str, Any]:
        tz = ZoneInfo(self.config.location.get("timezone", "Europe/London"))
        days = int(self.settings.get("days", 5))  # shown on the calendar screen
        # Fetched further ahead than shown, for screens that look at the week (family).
        lookahead = max(days, int(self.settings.get("lookahead_days", 7)))
        today = datetime.now(tz).date()
        start = datetime.combine(today, time.min, tz)
        end = start + timedelta(days=lookahead)
        birthday_end = start + timedelta(days=max(lookahead, int(self.settings.get("birthday_days", 90))))
        school_end = start + timedelta(days=max(lookahead, int(self.settings.get("school_days", 180))))
        calendars: list[dict[str, Any]] = [c for c in self.settings.get("calendars", []) if c.get("url")]
        if not calendars:
            raise RuntimeError("No calendars configured (check the CAL_* URLs in .env)")

        async def one(cal: dict[str, Any]):
            r = await self.http.get(cal["url"], follow_redirects=True)
            r.raise_for_status()
            # Parsing big calendars takes a moment; keep it off the event loop.
            return await asyncio.to_thread(_events, r.text, start, max(end, birthday_end, school_end), tz, cal)

        results = await asyncio.gather(*(one(c) for c in calendars), return_exceptions=True)
        events, birthdays, school, failed = [], [], [], []
        last = end.date().isoformat()  # end is local midnight, so compare dates
        for cal, res in zip(calendars, results):
            if isinstance(res, BaseException):
                failed.append(cal["name"])
                continue
            for e in res:
                if e["start"][:10] < last:
                    events.append(e)
                if BIRTHDAY.search(e["title"]) and e["start"][:10] < birthday_end.date().isoformat():
                    birthdays.append(e)
                if e["all_day"] and SCHOOL_OFF.search(e["title"]):
                    school.append(e)
        if len(failed) == len(calendars):
            raise next(r for r in results if isinstance(r, BaseException))

        events.sort(key=lambda e: (e["start"][:10], not e["all_day"], e["start"]))
        birthdays.sort(key=lambda e: e["start"])
        return {
            "from": today.isoformat(),
            "days": days,
            "calendars": [{"name": c["name"], "color": c.get("color")} for c in calendars],
            "failed": failed,
            "events": events,
            "birthday_events": birthdays,
            "school_events": sorted(school, key=lambda e: e["start"]),
        }
