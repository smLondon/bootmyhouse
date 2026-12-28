"""Birthday countdown: the family's next birthdays, and birthday parties
from the calendar.

Dates of birth are entered per person on the admin page (they're kept in
data/family.json, not config.yaml). Calendar events with "birthday" in the
title are looked for up to `birthday_days` ahead (calendar setting, default
90). An event is someone's own when their name comes right before "birthday"
("Noor's Birthday Party"). Only names count, not roles: "Dad's birthday" in
a parent's calendar is usually their own dad's. Someone without a date of
birth gets their birthday from an own all-day event that isn't a party
(shown without an age). Other birthday events are other people's ("Mia's Birthday (Zara)"), shown with the
family members they mention or whose calendar they're in.

The screen counts down itself, so it ticks over at midnight.
"""

from __future__ import annotations

import calendar
import re
from datetime import date, timedelta
from typing import Any

from ..core.provider import Provider, register
from .family import _matcher, strip_names

MAX_PARTIES = 4
PARTY = re.compile(r"\b(party|parties|celebration|tea|bbq|dinner|lunch|meal|drinks)\b", re.I)


def birthday_in(born: date, year: int) -> date:
    """The birthday in `year`. 29 February falls on the 28th in other years."""
    if born.month == 2 and born.day == 29 and not calendar.isleap(year):
        return date(year, 2, 28)
    return born.replace(year=year)


def ordinal(n: int) -> str:
    """1st, 2nd, 3rd, 4th, 11th, 12th, 13th, 21st..."""
    suffix = "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def own_party(names: list[str]) -> re.Pattern[str]:
    """Matches "<name> birthday", "<name>'s bday party" and so on."""
    words = [re.escape(w) for w in names if w]
    return re.compile(r"(?<!\w)(" + "|".join(words) + r")(?:'?s)?\s+(?:\d+\w*\s+)?(birthday|bday|b-day)\b", re.I)


def party_title(title: str, everyone: re.Pattern[str] | None) -> str:
    """The photos say who's going, so drop the family's names from the start:
    "Noor Friend - Ella Birthday Party" -> "Friend - Ella Birthday Party".
    Not when that leaves only "Birthday" ("Dad's birthday" is Grandad's)."""
    short = strip_names(title, everyone) if everyone else title
    rest = re.sub(r"\b(birthday|bday|b-day|party)\b|[^\w]", "", short, flags=re.I)
    return short if rest else title


@register
class Birthdays(Provider):
    id = "birthdays"
    refresh = timedelta(minutes=10)  # follows calendar changes

    async def fetch(self) -> dict[str, Any]:
        family = self.hub.providers.get("family") if self.hub else None
        if family is None:
            raise RuntimeError("The birthdays screen needs `family:` under providers in config.yaml")
        get = lambda pid: ((self.hub.get(pid) if self.hub else None) or {}).get("data") or {}  # noqa: E731
        members = family.build()["members"]
        cal = get("calendar")
        # Until the calendar's first fetch (a restart starts from its cache), look again soon.
        self._waiting = "birthday_events" not in cal
        return build(members, family.members(), cal.get("birthday_events", []))

    def next_refresh(self, data: dict[str, Any]) -> timedelta:
        return timedelta(minutes=1) if getattr(self, "_waiting", False) else self.refresh


def build(members: list[dict[str, Any]], config: list[dict[str, Any]], events: list[dict[str, Any]]) -> dict[str, Any]:
    """`members` are the family provider's (with photo and birthday);
    `config` their settings (name and `match` words, for spotting parties)."""
    words = {m["id"]: [m["name"], *m.get("match", [])] for m in config}
    own = {m["id"]: own_party([m["name"]]) for m in config}
    mentions = {mid: _matcher(w) for mid, w in words.items()}
    calendars = {m["id"]: set(m.get("calendars", [])) for m in config}
    everyone = _matcher([w for ws in words.values() for w in ws])

    out_members = []
    for i, m in enumerate(members):
        b = m.get("birthday")
        out_members.append(
            {
                "id": m["id"],
                "name": m["name"],
                "role": m.get("role"),
                "photo": m.get("photo"),
                "index": i,  # for the person's colour, as on the family screen
                "born": b["date"] if b else None,
                "show_age": b.get("show_age", True) if b else False,
                "calendar_date": None,  # their birthday from the calendar, if no date of birth
                "parties": [],
            }
        )
    by_id = {m["id"]: m for m in out_members}

    parties = []
    for e in events:
        party = {k: e[k] for k in ("title", "start", "end", "all_day", "location")}
        hosts = [mid for mid, p in own.items() if p.search(e["title"])]
        if hosts:
            for mid in hosts:
                m = by_id[mid]
                if e["all_day"] and not PARTY.search(e["title"]):  # the birthday itself
                    if not m["born"] and not m["calendar_date"]:
                        m["calendar_date"] = e["start"][:10]
                else:
                    m["parties"].append(party)
            continue
        guests = [
            mid
            for mid, p in mentions.items()
            if (p and p.search(e["title"])) or e.get("calendar") in calendars[mid]
        ]
        parties.append({**party, "title": party_title(e["title"], everyone) if guests else e["title"], "people": guests})

    return {
        "members": out_members,
        "parties": parties[:MAX_PARTIES],  # other people's, soonest first
    }
