"""The DOS dashboard's messages (core/stream.py has the page and the list): every 15 seconds,
what's new in the house and in the other providers' data, as one line each.

    the logbook      the office speaker (what was asked and answered, the athaan), the door and the alarm, warnings, the grown-ups coming and going, a car
                     on or off the drive, what's playing on Spotify (music and podcasts), a wash
                     finished, rain and the washing, the boiler
    prayer           each prayer as it starts, with its jamaat
    outside          rain starting and stopping, getting light and dark (the rain sensor's light
                     reading), London's air quality (TfL) at 07:00 and when it changes
    bins             a reminder on bin night (bins: under stream:)
    travel           a Tube or rail line's trouble (and when it's over; several at once in one line), a cancelled train at
                     the station, road works or closures on the way somewhere or near home
    calendar         when to leave for an event with a place (30 minutes before, and then),
                     and anything else 15 minutes before it starts
    birthdays        on the day, the day before and a week before; parties the day before and on
                     the day
    email            each new thing to deal with, and each parcel on its way
    weather          the day's forecast at 07:00; rain likely within two hours
    news             BBC News's and BBC Sport's top stories when they change (each at most every
                     30 minutes)
    energy           each day's electricity and gas as soon as Octopus has it
    calendar (new)   an event newly added to the calendar (in the coming week)
    reminders        Blink cameras offline or low; email to-dos due tomorrow and today; tomorrow at
                     21:00; the week ahead on Sunday at 19:00; frost tonight, strong wind, heat and
                     high UV; days off school; bank holidays (GOV.UK); the clocks changing; a day's
                     energy well above the usual
    ramadan          the days until Ramadan each morning; in Ramadan, the day and the fast's times
    briefing         the morning briefing, as it's sent to the Alexa
    football         Arsenal's next match on the day (the scores themselves: providers/scores.py)

What's been said is kept in data/stream_state.json, so a restart doesn't say it again.

Config (config.yaml, under providers:):
    stream:
      people: [Adam, Sara]   # whose comings and goings go in
"""

from __future__ import annotations

import math
import re
import time
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ..core import logbook, stream
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

STATE_PATH = DATA_DIR / "stream_state.json"
ALERT_ICONS = {"bell", "door", "siren", "camera", "face"}
NEWS_EVERY = 30 * 60
TFL_HOLD = 3 * 60  # line changes are held this long and said together
DARK_LUX, LIGHT_LUX, LIGHT_HOLD = 5, 20, 10 * 60
FROST_C, HOT_C, UV_HIGH, WIND_GUST = 0, 28, 6, 40  # °C, °C, UV index, mph
ENERGY_HIGH = 1.5  # a day this many times the last fortnight's average is pointed out
BANK_HOLIDAYS = "https://www.gov.uk/bank-holidays.json"
SAID_KEEP = 3 * 86400  # how long a "said" key is remembered


@register
class Stream(Provider):
    id = "stream"
    refresh = timedelta(seconds=15)

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.state: dict[str, Any] = load_json(STATE_PATH) or {}
        self.state.setdefault("said", {})  # key -> when it was said
        self.state.setdefault("lines", {})  # travel and such: key -> what it last said

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.config.location.get("timezone", "Europe/London"))

    def d(self, pid: str) -> dict[str, Any]:
        return ((self.hub.get(pid) if self.hub else None) or {}).get("data") or {}

    def once(self, key: str, kind: str, text: str, level: str = "info") -> bool:
        """Says it unless it's been said (by key). True if it was said now."""
        if key in self.state["said"]:
            return False
        self.state["said"][key] = time.time()
        stream.add(kind, text, level)
        return True

    def changed(self, key: str, value: str | None) -> tuple[bool, str | None]:
        """(whether it's different from last time, what it was), remembering the new value."""
        was = self.state["lines"].get(key)
        if value == was:
            return False, was
        if value is None:
            self.state["lines"].pop(key, None)
        else:
            self.state["lines"][key] = value
        return True, was

    async def fetch(self) -> dict[str, Any]:
        now = datetime.now(self.tz)
        await self.get_bank_holidays()
        first = not self.state.get("started")  # the very first run: what's already so isn't news
        for part in (self.new_day, self.from_logbook, self.prayers, self.travel, self.tfl_flush, self.leaving,
                     self.birthdays, self.email, self.weather, self.light, self.air, self.bins, self.news,
                     self.energy, self.football, self.briefing, self.calendar_new, self.devices, self.heating, self.due,
                     self.tomorrow, self.week_ahead, self.weather_warnings, self.school, self.holidays,
                     self.clocks, self.ramadan):
            try:
                part(now, first)
            except Exception as e:  # one source's surprise shouldn't stop the rest
                self.state.setdefault("errors", {})[part.__name__] = f"{type(e).__name__}: {e}"
            else:
                self.state.get("errors", {}).pop(part.__name__, None)
        self.state["started"] = True
        cut = time.time() - SAID_KEEP
        self.state["said"] = {k: v for k, v in self.state["said"].items() if v >= cut}
        save_private_json(STATE_PATH, self.state)
        return {"lines": len(stream.after(0)), "errors": self.state.get("errors") or None}

    # --- the parts -----------------------------------------------------------

    def new_day(self, now: datetime, first: bool) -> None:
        self.once(f"day:{now.date()}", "DATE", now.strftime("---- %A %d %B %Y ----"), "good")

    def from_logbook(self, now: datetime, first: bool) -> None:
        last = float(self.state.get("logbook_t") or time.time() - 600)
        people = [p.lower() for p in self.settings.get("people", [])]
        events = sorted(logbook.events(self.hub, last - 300), key=lambda e: e["t"])
        newest = last
        for e in events:
            cat, icon, text = e.get("cat"), e.get("icon", ""), e.get("text", "")
            key = f"log:{int(e['t'])}:{text[:60]}"
            if key in self.state["said"]:
                continue
            kind = level = None
            if cat == "security" and icon not in ("car", "car-off"):
                kind, level = "HOUSE", "alert" if icon in ALERT_ICONS or "alarm" in text.lower() else "info"
                if icon in ("bell", "door", "face"):
                    kind = "DOOR"
                if text.startswith("Ring:"):  # the doorbell's connection, not someone at the door
                    kind, level = "HOUSE", "info"
            elif cat == "warnings":
                kind, level = "WARNING", {"siren": "alert", "warn": "warn", "ok": "good"}.get(icon, "warn")
                text = re.sub(r"^(WARNING|ALERT|Note): ", "", text)  # the kind says it
                if icon == "ok":
                    kind = "OK"
            elif cat == "people" and icon in ("home", "out") and text.split(" ")[0].lower() in people:
                kind, level = "PEOPLE", "info"
            elif cat == "people" and icon in ("car", "car-off"):
                kind, level = "DRIVE", "info"
            elif cat == "music":
                kind, level = "SPOTIFY", "info"
            elif cat == "appliances" and icon == "bike" and "battery" in text:
                kind, level = "BATTERY", "warn"
            elif cat == "appliances" and "finished" in text:
                kind, level = "HOME", "info"
            elif cat == "lights" and icon in ("rain", "rain-off", "shirt"):
                kind, level = "WEATHER", "warn" if icon == "rain" else "info"
                if text.startswith("Rain sensor wet"):  # (a false alarm, not rain)
                    kind = None
            elif cat == "speaker":
                kind, level = "SPEAKER", "info"
            elif cat == "heating" and icon == "flame-off" and ("boiler" in text or "warming" in text):
                kind, level = "HEATING", "warn"
            if kind:
                self.state["said"][key] = time.time()  # (on the very first run, remembered but not said)
                if not first:
                    stream.add(kind, text, level, t=e["t"])
            newest = max(newest, e["t"])
        self.state["logbook_t"] = newest

    def prayers(self, now: datetime, first: bool) -> None:
        day = next((x for x in self.d("prayer").get("days") or [] if x.get("date") == now.date().isoformat()), None)
        hhmm = now.strftime("%H:%M")
        for p in (day or {}).get("prayers") or []:
            if p.get("id") == "sunrise" or not p.get("start"):
                continue
            if p["start"] <= hhmm < (datetime.strptime(p["start"], "%H:%M") + timedelta(minutes=10)).strftime("%H:%M"):
                jamaat = f" Jamaat {p['jamaat']}." if p.get("jamaat") else ""
                self.once(f"prayer:{now.date()}:{p['id']}", "PRAYER", f"{p['name']} has started ({p['start']}).{jamaat}", "good")

    def travel(self, now: datetime, first: bool) -> None:
        t = self.d("travel")
        if not t:
            return
        for kind, lines in (("TFL", t.get("tube") or []), ("RAIL", (t.get("rail") or {}).get("lines") or [])):
            for line in lines:
                bad = line.get("level") not in (None, "good")
                reason = re.sub(r"^[A-Z&' ]+(LINE|RAILWAY)?:\s*", "", (line.get("reason") or "").strip())  # "BAKERLOO LINE: Minor delays..."
                reason = re.split(r"(?<=[.!])\s", reason)[0]
                value = f"{line.get('status')}|{reason}" if bad else None
                changed, was = self.changed(f"line:{line.get('id')}", value)
                if not changed or first:
                    continue
                name = line.get("name", "")
                name += " line" if kind == "TFL" and "line" not in name.lower() else ""
                # Held for a few minutes and said together (TfL often changes several lines at once,
                # and flips a line back and forth): see tfl_flush
                pend = self.state.setdefault("tfl_pending", {})
                key = f"{kind}:{line.get('id')}"
                before = pend[key]["was"] if key in pend else was
                if value == before:
                    pend.pop(key, None)  # back as it was: nothing to say
                    continue
                pend[key] = {"kind": kind, "name": name, "status": line.get("status") if bad else None, "reason": reason,
                             "was": before, "at": pend.get(key, {}).get("at", time.time())}
        rail = t.get("rail") or {}
        for dep in rail.get("departures") or []:
            if dep.get("cancelled"):
                self.once(f"cancel:{now.date()}:{dep.get('due')}:{dep.get('destination')}", "RAIL",
                          f"{dep.get('due')} from {rail.get('station', 'the station')} to {dep.get('destination')} cancelled" + (f": {dep['reason']}" if dep.get("reason") else ""), "warn")
        for r in t.get("road_news") or []:
            where = f" on the way to {', '.join(r['on_route_to'])}" if r.get("on_route_to") else " near home"
            what = "closure" if r.get("closure") else f"{(r.get('severity') or '').lower()} disruption"
            key = f"road:{r.get('road')}:{(r.get('summary') or '')[:40]}"
            if not first:
                self.once(key, "ROADS", f"{r.get('road')}: {what}{where}. {r.get('summary') or ''}", "warn")
            else:
                self.state["said"].setdefault(key, time.time())

    def tfl_flush(self, now: datetime, first: bool) -> None:
        """The held line changes, once the first has waited TFL_HOLD seconds: one line for one
        change, otherwise one line for all ("Minor Delays: Bakerloo, Central. Good service again:
        Victoria.")."""
        pend = self.state.get("tfl_pending") or {}
        if not pend or time.time() - min(p["at"] for p in pend.values()) < TFL_HOLD:
            return
        items = list(pend.values())
        self.state["tfl_pending"] = {}
        if len(items) == 1:
            p = items[0]
            if p["status"]:
                stream.add(p["kind"], f"{p['name']}: {p['status']}" + (f". {p['reason']}" if p["reason"] else ""), "warn")
            elif p["was"]:
                stream.add(p["kind"], f"{p['name']}: good service again", "good")
            return
        groups: dict[str, list[str]] = {}
        for p in items:
            if p["status"] or p["was"]:
                short = re.sub(r" line$", "", p["name"])
                groups.setdefault(p["status"] or "Good service again", []).append(short)
        bad = [g for g in groups if g != "Good service again"]
        parts = [f"{g}: {', '.join(sorted(groups[g]))}" for g in sorted(bad)]
        if "Good service again" in groups:
            parts.append(f"Good service again: {', '.join(sorted(groups['Good service again']))}")
        kind = "TFL" if any(p["kind"] == "TFL" for p in items) else "RAIL"
        if parts:
            stream.add(kind, ". ".join(parts) + ".", "warn" if bad else "good")

    def light(self, now: datetime, first: bool) -> None:
        """Getting light and getting dark, from the rain sensor's light reading: under DARK_LUX for
        LIGHT_HOLD seconds is dark, over LIGHT_LUX that long is light (the gap between them, and
        the wait, so a passing cloud or a car's lights don't count). Only around sunrise and sunset:
        see below."""
        lux = (self.d("rain").get("light") or {}).get("lux")
        if not isinstance(lux, (int, float)):
            return
        was = self.state.get("light_now")
        seems = "dark" if lux <= DARK_LUX else "light" if lux >= LIGHT_LUX else was
        # The sensor's on the ledge outside the Office window: a light on in the Office or the
        # Bathroom reaches it. So light only counts from an hour before sunrise until sunset, and
        # dark only from an hour before sunset until sunrise (from the weather's times for today).
        t = self.d("weather").get("today") or {}
        try:
            rise = datetime.fromisoformat(t["sunrise"]).replace(tzinfo=now.tzinfo)
            sets = datetime.fromisoformat(t["sunset"]).replace(tzinfo=now.tzinfo)
        except (KeyError, TypeError, ValueError):
            rise = sets = None
        if rise and sets:
            if seems == "light" and not (rise - timedelta(hours=1) <= now < sets):
                seems = was
            elif seems == "dark" and sets - timedelta(hours=1) > now >= rise:
                seems = was
        if seems is None:
            return
        if was is None or first:
            self.state["light_now"] = seems
            return
        if seems == was:
            self.state.pop("light_since", None)
            return
        since = self.state.setdefault("light_since", time.time())
        if time.time() - since >= LIGHT_HOLD:
            self.state["light_now"] = seems
            self.state.pop("light_since", None)
            stream.add("OUTSIDE", "It's getting light outside." if seems == "light" else "It's got dark outside.", "info")

    def air(self, now: datetime, first: bool) -> None:
        a = self.d("air").get("current") or {}
        band = a.get("band")
        if not band:
            return
        names = {"nO2": "nitrogen dioxide", "o3": "ozone", "pM10": "PM10", "pM25": "PM2.5", "sO2": "sulphur dioxide"}
        worst = [names[k] for k, v in (a.get("pollutants") or {}).items() if v and v != "Low" and k in names]
        what = f" ({', '.join(worst)})" if worst else ""
        if now.hour >= 7:
            self.once(f"air:{now.date()}", "AIR", f"Air quality today: {band}{what}.", "info" if band == "Low" else "warn")
        changed, was = self.changed("air_band", band)
        if changed and was and not first and f"air:{now.date()}" in self.state["said"] and band != was:
            self.once(f"air:{now.date()}:{band}", "AIR", f"Air quality now {band}{what} (was {was}).",
                      "good" if band == "Low" else "warn")

    def bins(self, now: datetime, first: bool) -> None:
        b = self.settings.get("bins") or {}
        day, at = (b.get("day") or "").lower(), b.get("at", "19:00")
        if day and now.strftime("%A").lower() == day and now.strftime("%H:%M") >= at:
            self.once(f"bins:{now.date()}", "BINS", b.get("text", "Bins out tonight."), "warn")

    def leaving(self, now: datetime, first: bool) -> None:
        for trip in self.d("travel").get("trips") or []:
            if not trip.get("leave_by"):
                continue
            leave = datetime.fromisoformat(trip["leave_by"]).astimezone(self.tz)
            start = datetime.fromisoformat(trip["start"]).astimezone(self.tz)
            mins = round((trip.get("duration_s") or 0) / 60)
            key = f"leave:{trip['title']}:{trip['start']}"
            if leave - timedelta(minutes=30) <= now < leave:
                self.once(key + ":soon", "LEAVE", f"Leave by {leave:%H:%M} for {trip['title']} at {start:%H:%M} ({mins} min drive).", "warn")
            elif leave <= now < leave + timedelta(minutes=10):
                self.once(key + ":now", "LEAVE", f"Time to leave for {trip['title']} ({start:%H:%M}, {mins} min drive).", "alert")
        trips = {t["title"] for t in self.d("travel").get("trips") or [] if t.get("leave_by")}
        for e in self.d("calendar").get("events") or []:
            if e.get("all_day") or e.get("title") in trips:
                continue
            start = datetime.fromisoformat(e["start"]).astimezone(self.tz)
            if start - timedelta(minutes=15) <= now < start:
                where = f" at {e['location'].split(',')[0]}" if e.get("location") else ""
                self.once(f"event:{e['title']}:{e['start']}", "CALENDAR", f"{e['title']} at {start:%H:%M}{where}.", "info")

    def birthdays(self, now: datetime, first: bool) -> None:
        if now.hour < 7:
            return
        today = now.date()
        b = self.d("birthdays")
        for m in b.get("members") or []:
            if not m.get("born"):
                continue
            born = date.fromisoformat(m["born"])
            try:
                this = born.replace(year=today.year)
            except ValueError:  # 29 February
                this = date(today.year, 3, 1)
            if this < today:
                this = this.replace(year=today.year + 1) if not (born.month == 2 and born.day == 29) else date(today.year + 1, 3, 1)
            days = (this - today).days
            age = this.year - born.year
            age_s = f" {age} today!" if m.get("show_age", True) else ""
            if days == 0:
                self.once(f"bday:{m['name']}:{this}:0", "BIRTHDAY", f"Happy birthday {m['name']}!{age_s}", "good")
            elif days in (1, 7):
                when = "tomorrow" if days == 1 else f"in a week ({this:%A %d %B})"
                self.once(f"bday:{m['name']}:{this}:{days}", "BIRTHDAY", f"{m['name']}'s birthday is {when}.", "info")
        for p in b.get("parties") or []:
            start = datetime.fromisoformat(p["start"]).astimezone(self.tz) if "T" in p["start"] else datetime.fromisoformat(p["start"]).replace(tzinfo=self.tz)
            days = (start.date() - today).days
            who = f" ({', '.join(p['people'])})" if p.get("people") else ""
            where = f" at {p['location'].split(',')[0]}" if p.get("location") else ""
            if days in (0, 1):
                when = f"today at {start:%H:%M}" if days == 0 else f"tomorrow at {start:%H:%M}"
                if p.get("all_day"):
                    when = "today" if days == 0 else "tomorrow"
                self.once(f"party:{p['title']}:{p['start']}:{days}", "BIRTHDAY", f"{p['title']} {when}{where}{who}.", "info")

    def email(self, now: datetime, first: bool) -> None:
        inbox = self.d("inbox")
        for it in inbox.get("items") or []:
            key = f"mail:{it.get('id') or it.get('title')}"
            text = f"{it.get('title')}" + (f": {it['detail']}" if it.get("detail") else "")
            self.once(key, "EMAIL", text, "warn" if it.get("urgency") == "high" else "info")
        for p in inbox.get("deliveries") or []:
            shop = p.get("shop") or "A parcel"
            status = (p.get("status") or "").replace("_", " ")
            when = ""
            if p.get("date"):
                d = date.fromisoformat(p["date"])
                when = " today" if d == now.date() else " tomorrow" if d == now.date() + timedelta(days=1) else f" {d:%a %d %b}"
                if p.get("from_time"):
                    when += f" {p['from_time']}" + (f"-{p['to_time']}" if p.get("to_time") else "")
            via = f" ({p['courier']})" if p.get("courier") else ""
            where = f", collect from {p['collect_from']}" if p.get("collect_from") else ""
            # A new line when its status changes (on the way, out for delivery, delivered...)
            self.once(f"parcel:{shop}:{p.get('email')}:{status}", "PARCEL", f"{shop}{via}: {status}{when}{where}.", "info")

    def weather(self, now: datetime, first: bool) -> None:
        w = self.d("weather")
        if not w:
            return
        if now.hour >= 7:
            day = next((x for x in w.get("daily") or [] if x.get("date") == now.date().isoformat()), None)
            if day:
                t = w.get("today") or {}
                sun = f" Sunrise {t['sunrise'][11:16]}, sunset {t['sunset'][11:16]}." if t.get("sunrise") and t.get("sunset") else ""
                self.once(f"wx:{now.date()}", "WEATHER", f"Today {day['low']}-{day['high']}°C, {day.get('pop', 0)}% chance of rain.{sun}", "info")
        raining = self.d("rain").get("raining")
        soon = [h for h in w.get("hourly") or [] if (h.get("pop") or 0) >= 60 and now <= datetime.fromisoformat(h["time"]).replace(tzinfo=self.tz) <= now + timedelta(hours=2)]
        if soon and not raining and time.time() - float(self.state.get("rain_said", 0)) > 6 * 3600:
            self.state["rain_said"] = time.time()
            stream.add("WEATHER", f"Rain likely around {soon[0]['time'][11:16]} ({soon[0]['pop']}%).", "warn")

    def news(self, now: datetime, first: bool) -> None:
        for feed, kind, label in (("news", "NEWS", "BBC News"), ("sport", "SPORT", "BBC Sport")):
            items = ((self.d("news").get("feeds") or {}).get(feed) or {}).get("items") or []
            if not items or time.time() - float(self.state.get(f"{feed}_at", 0)) < NEWS_EVERY:
                continue
            title = items[0].get("title", "")
            if title and title != self.state.get(f"{feed}_top"):
                self.state.update({f"{feed}_top": title, f"{feed}_at": time.time()})
                stream.add(kind, f"{label}: {title}", "info")

    def energy(self, now: datetime, first: bool) -> None:
        """Each day's electricity and gas as soon as Octopus has the whole day (often a day or two
        late, and the two fuels at different times): one line for whatever's newly complete."""
        new: dict[str, list[str]] = {}
        for f in self.d("octopus").get("fuels") or []:
            for day in f.get("days") or []:
                if not day.get("complete") or day["date"] < (now.date() - timedelta(days=2)).isoformat():
                    continue
                key = f"energy:{f['fuel']}:{day['date']}"
                if key in self.state["said"]:
                    continue
                self.state["said"][key] = time.time()
                if not first:
                    usual = [x["kwh"] for x in f.get("days") or [] if x.get("complete") and x["date"] < day["date"]][-14:]
                    avg = sum(usual) / len(usual) if len(usual) >= 7 else None
                    note = f", {day['kwh'] / avg:.1f}x the usual" if avg and day["kwh"] >= ENERGY_HIGH * avg else ""
                    new.setdefault(day["date"], []).append(f"{f['fuel']} {day['kwh']:.1f} kWh (£{day['cost'] / 100:.2f}){note}")
        for d, parts in sorted(new.items()):
            dd = date.fromisoformat(d)
            when = "Yesterday" if dd == now.date() - timedelta(days=1) else f"{dd:%A %d %B}"
            stream.add("ENERGY", f"{when}: " + ", ".join(parts) + ".", "warn" if any("the usual" in x for x in parts) else "info")

    async def get_bank_holidays(self) -> None:
        """GOV.UK's bank holidays for England and Wales (gov.uk/bank-holidays.json, nothing sent),
        once a day."""
        if time.time() - float(self.state.get("bank_at", 0)) < 86400:
            return
        try:
            r = await self.http.get(BANK_HOLIDAYS, headers={"User-Agent": "home-dashboard/1.0"}, timeout=20)
            r.raise_for_status()
            self.state["bank"] = {e["date"]: e["title"] for e in r.json()["england-and-wales"]["events"] if e["date"] >= date.today().isoformat()}
            self.state["bank_at"] = time.time()
        except Exception as e:
            self.state.setdefault("errors", {})["bank holidays"] = str(e)[:120]
            self.state["bank_at"] = time.time() - 86400 + 3600  # try again in an hour

    def events_on(self, day: date) -> list[dict[str, Any]]:
        out = []
        for e in self.d("calendar").get("events") or []:
            if not e.get("start"):
                continue
            if e.get("all_day"):
                s, end = date.fromisoformat(e["start"][:10]), date.fromisoformat((e.get("end") or e["start"])[:10])
                if s <= day < max(end, s + timedelta(days=1)):
                    out.append(e)
            elif datetime.fromisoformat(e["start"]).astimezone(self.tz).date() == day:
                out.append(e)
        return sorted(out, key=lambda e: (not e.get("all_day"), e["start"]))

    def describe(self, e: dict[str, Any]) -> str:
        if e.get("all_day"):
            return e["title"]
        return f"{datetime.fromisoformat(e['start']).astimezone(self.tz):%H:%M} {e['title']}"

    def devices(self, now: datetime, first: bool) -> None:
        """Blink cameras offline or low on battery (the doorbell, the sensors and the bike already
        come through the warnings and the logbook). Said once per spell, the first time too."""
        for c in self.d("blink").get("cameras") or []:
            name = (c.get("name") or "").strip()
            for bad, key, text in ((c.get("online") is False, "offline", f"Blink {name} camera is offline."),
                                   (bool(c.get("battery_low")), "battery", f"Blink {name} camera battery is low.")):
                k = f"dev:blink:{name}:{key}"
                if bad and not self.state["lines"].get(k):
                    self.state["lines"][k] = "1"
                    stream.add("BATTERY" if key == "battery" else "DEVICE", text, "warn")
                elif not bad and self.state["lines"].pop(k, None):
                    stream.add("DEVICE", f"Blink {name} camera is {'back online' if key == 'offline' else 'charged'}.", "good")

    def heating(self, now: datetime, first: bool) -> None:
        """The boiler starting and stopping for heat (Hive's "working"), and the mode changing
        (off, schedule, manual, boost). Quiet on the very first run."""
        for z in self.d("hive").get("zones") or []:
            if z.get("online") is False:
                continue
            zid, name = z.get("id"), z.get("name") or "Heating"
            label = "" if name.lower() == "heating" else f" ({name})"
            bits = ([f"inside {z['current']:g}°"] if z.get("current") is not None else []) + \
                   ([f"set to {z['target']:g}°"] if z.get("target") is not None else [])
            temps = f" {', '.join(bits)[:1].upper()}{', '.join(bits)[1:]}." if bits else ""
            mode = z.get("mode")
            changed, was = self.changed(f"heat:mode:{zid}", mode)
            if changed and was and not first and mode:
                words = {"OFF": "switched off", "SCHEDULE": "back on its schedule", "MANUAL": "set to manual",
                         "BOOST": f"boosted for {z.get('boost_minutes') or ''} min".replace("for  min", "")}
                stream.add("HEATING", f"Heating{label} {words.get(mode, mode.lower())}.{temps}", "info")
            on = "on" if z.get("heating") else "off"
            changed, was = self.changed(f"heat:on:{zid}", on)
            if changed and was and not first:
                text = f"Heating{label} {'on: the boiler is firing' if on == 'on' else 'off: the boiler has stopped'}.{temps}"
                stream.add("HEATING", text, "info")

    def due(self, now: datetime, first: bool) -> None:
        """Email to-dos with a due date: the day before (from 18:00) and on the morning."""
        for it in self.d("inbox").get("items") or []:
            if not it.get("due"):
                continue
            try:
                d = date.fromisoformat(it["due"][:10])
            except ValueError:
                continue
            days = (d - now.date()).days
            title = it.get("title", "")
            if days == 1 and now.hour >= 18:
                self.once(f"due:{title}:{d}:1", "DUE", f"Due tomorrow: {title}.", "warn")
            elif days == 0 and now.hour >= 7:
                self.once(f"due:{title}:{d}:0", "DUE", f"Due today: {title}.", "warn")

    def tomorrow(self, now: datetime, first: bool) -> None:
        """At 21:00, tomorrow at a glance: what's on, and what not to forget."""
        if now.hour < 21:
            return
        tmw = now.date() + timedelta(days=1)
        evs = [self.describe(e) for e in self.events_on(tmw)]
        bits = ["Tomorrow: " + ("; ".join(evs[:6]) + (f" (+{len(evs) - 6} more)" if len(evs) > 6 else "") if evs else "nothing on the calendar") + "."]
        t = self.d("today")
        if t.get("is_tomorrow") and t.get("dont_forget"):
            bits.append("Don't forget: " + "; ".join(x["text"] for x in t["dont_forget"][:5]) + ".")
        self.once(f"tomorrow:{tmw}", "TOMORROW", " ".join(bits), "info")

    def week_ahead(self, now: datetime, first: bool) -> None:
        """On Sunday at 19:00, the week ahead, a day at a time (from the calendar)."""
        if now.weekday() != 6 or now.hour < 19:
            return
        parts = []
        for i in range(1, 8):
            day = now.date() + timedelta(days=i)
            evs = [self.describe(e) for e in self.events_on(day)]
            if evs:
                parts.append(f"{day:%a}: " + ", ".join(evs[:3]) + (f" +{len(evs) - 3}" if len(evs) > 3 else ""))
        self.once(f"week:{now.date()}", "WEEK", "The week ahead. " + ("; ".join(parts) + "." if parts else "Nothing on the calendar."), "info")

    def weather_warnings(self, now: datetime, first: bool) -> None:
        """Frost tonight (said at 18:00), strong wind and, in the morning, heat and high UV."""
        w = self.d("weather")
        if not w:
            return
        daily = {x.get("date"): x for x in w.get("daily") or []}
        tmw = daily.get((now.date() + timedelta(days=1)).isoformat())
        if now.hour >= 18 and tmw and tmw.get("low") is not None and tmw["low"] <= FROST_C:
            self.once(f"frost:{now.date()}", "WEATHER", f"Frost tonight (down to {tmw['low']}°C): cover the car windscreen, mind the paths.", "warn")
        today = daily.get(now.date().isoformat())
        if now.hour >= 7 and today:
            if (today.get("high") or 0) >= HOT_C:
                self.once(f"heat:{now.date()}", "WEATHER", f"Hot today: up to {today['high']}°C. Water, shade, and windows shut in the sun.", "warn")
            uv = (w.get("today") or {}).get("uv") or 0
            if uv >= UV_HIGH:
                self.once(f"uv:{now.date()}", "WEATHER", f"UV high today ({uv:.0f}): sun cream and hats.", "warn")
        gusts = [h for h in w.get("hourly") or [] if (h.get("gusts") or 0) >= WIND_GUST
                 and now <= datetime.fromisoformat(h["time"]).replace(tzinfo=self.tz) <= now + timedelta(hours=12)]
        if gusts:
            g = gusts[0]
            self.once(f"wind:{now.date()}:{now.hour < 12}", "WEATHER",
                      f"Strong wind from about {g['time'][11:16]} (gusts {g['gusts']} mph): bins and garden things.", "warn")

    def school(self, now: datetime, first: bool) -> None:
        """Days off school from the calendar's school events: the evening before (18:00), and on
        Friday evening for a Monday."""
        if now.hour < 18:
            return
        for e in self.d("calendar").get("school_events") or []:
            start = date.fromisoformat(e["start"][:10])
            days = (start - now.date()).days
            if days == 1 or (now.weekday() == 4 and days == 3):
                when = "tomorrow" if days == 1 else "on Monday"
                self.once(f"school:{e['title']}:{start}", "SCHOOL", f"{e['title']} {when}.", "info")

    def holidays(self, now: datetime, first: bool) -> None:
        """Bank holidays (GOV.UK): the evening before (18:00) and on the morning."""
        for d, title in (self.state.get("bank") or {}).items():
            days = (date.fromisoformat(d) - now.date()).days
            if days == 1 and now.hour >= 18:
                self.once(f"bank:{d}:1", "HOLIDAY", f"Tomorrow is a bank holiday: {title}.", "info")
            elif days == 0 and now.hour >= 7:
                self.once(f"bank:{d}:0", "HOLIDAY", f"Bank holiday today: {title}.", "good")

    def clocks(self, now: datetime, first: bool) -> None:
        """The clocks going forward or back tonight (worked out here from the time zone), at 18:00."""
        if now.hour < 18:
            return
        tonight = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), self.tz) + timedelta(hours=4)
        before = (now.utcoffset() or timedelta()).total_seconds()
        after = (tonight.utcoffset() or timedelta()).total_seconds()
        if after > before:
            self.once(f"clocks:{now.date()}", "CLOCKS", "The clocks go forward an hour tonight (01:00 becomes 02:00): an hour less sleep.", "info")
        elif after < before:
            self.once(f"clocks:{now.date()}", "CLOCKS", "The clocks go back an hour tonight (02:00 becomes 01:00): an extra hour in bed.", "info")

    def ramadan_dates(self, today: date) -> tuple[date, date]:
        """The next (or current) Ramadan: its first day and Eid ul-Fitr. Worked out from the
        Umm al-Qura-style tabular calendar, which can be a day out from the moon sighting; set
        `ramadan: {start: YYYY-MM-DD, eid: YYYY-MM-DD}` under stream: once it's announced."""
        cfg = self.settings.get("ramadan") or {}
        if cfg.get("start"):
            start = date.fromisoformat(str(cfg["start"]))
            eid = date.fromisoformat(str(cfg["eid"])) if cfg.get("eid") else start + timedelta(days=30)
            if eid >= today:
                return start, eid
        epoch = date(622, 7, 19).toordinal()

        def islamic(y: int, m: int, d: int) -> date:
            return date.fromordinal(d + math.ceil(29.5 * (m - 1)) + (y - 1) * 354 + (3 + 11 * y) // 30 + epoch - 1)

        y = int((today.toordinal() - epoch) / 354.367) + 1
        for year in range(y - 1, y + 2):
            start, eid = islamic(year, 9, 1), islamic(year, 10, 1)
            if eid >= today:
                return start, eid
        return start, eid

    def prayer_on(self, day: date, pid: str) -> str | None:
        d = next((x for x in self.d("prayer").get("days") or [] if x.get("date") == day.isoformat()), None)
        return next((p["start"] for p in (d or {}).get("prayers") or [] if p.get("id") == pid), None)

    def ramadan(self, now: datetime, first: bool) -> None:
        """Every morning (07:00) the days until Ramadan; the evening before, the first suhoor; in
        Ramadan, at 03:00 (before suhoor), the day of Ramadan and the fast's times (Fajr to Maghrib
        from the mosque's timetable); the evening before Eid."""
        today = now.date()
        start, eid = self.ramadan_dates(today)
        day = f"{start:%A} {start.day} {start:%B}"
        confirmed = bool((self.settings.get("ramadan") or {}).get("start"))
        expected = "" if confirmed else ", depending on the moon sighting"
        if today < start:
            days = (start - today).days
            if now.hour >= 7:
                text = (f"Ramadan expected tomorrow ({day}{expected})." if days == 1
                        else f"{days} days until Ramadan (expected {day} {start.year}{expected}).")
                self.once(f"ramadan:count:{today}", "RAMADAN", text, "good")
            if days == 1 and now.hour >= 18:
                fajr = self.prayer_on(start, "fajr")
                self.once(f"ramadan:eve:{today}", "RAMADAN", "Ramadan Mubarak! The first fast is tomorrow" +
                          (f": suhoor before Fajr at {fajr}." if fajr else "."), "good")
            return
        if today >= eid:
            if now.hour >= 7:
                self.once(f"ramadan:eidday:{today}", "RAMADAN", "Eid Mubarak!", "good")
            return
        n = (today - start).days + 1
        if now.hour >= 3:
            fajr, maghrib = self.prayer_on(today, "fajr"), self.prayer_on(today, "maghrib")
            times = f" Fast from Fajr {fajr} to Maghrib {maghrib}." if fajr and maghrib else ""
            self.once(f"ramadan:day:{today}", "RAMADAN", f"Ramadan day {n}.{times}", "good")
        if eid == today + timedelta(days=1) and now.hour >= 18:
            self.once(f"ramadan:eid:{today}", "RAMADAN", f"Eid ul-Fitr expected tomorrow{expected}.", "good")

    def calendar_new(self, now: datetime, first: bool) -> None:
        """An event newly added to the calendar. The calendar's data looks a week ahead, so an event
        only coming into view at the far end of the week isn't new: those are noted quietly. Seen
        events are remembered until they're past (not while missing), so a calendar that fails
        for a while and comes back doesn't announce everything again."""
        cal = self.d("calendar")
        events = cal.get("events")
        if events is None:
            return
        ahead = int(self.config.providers.get("calendar", {}).get("lookahead_days", 7) or 7)
        horizon = now + timedelta(days=max(ahead, int(self.config.providers.get("calendar", {}).get("days", 5) or 5)) - 1)
        seen = self.state.setdefault("cal_seen", {})  # key -> its start (ISO), kept until then
        quiet = first or not seen
        for e in events:
            if not e.get("start") or not e.get("title"):
                continue
            key = f"{e['title']}|{e['start']}"
            if key in seen:
                continue
            seen[key] = e.get("end") or e["start"]
            start = datetime.fromisoformat(e["start"]) if "T" in e["start"] else datetime.fromisoformat(e["start"]).replace(tzinfo=self.tz)
            if start.tzinfo is None:
                start = start.replace(tzinfo=self.tz)
            start = start.astimezone(self.tz)
            if quiet or start >= horizon or start < now:
                continue
            day = "today" if start.date() == now.date() else "tomorrow" if start.date() == now.date() + timedelta(days=1) else f"{start:%A %d %B}"
            when = day if e.get("all_day") else f"{day} at {start:%H:%M}"
            where = f", {e['location'].split(',')[0]}" if e.get("location") else ""
            who = f" ({e['calendar']})" if e.get("calendar") else ""
            stream.add("CALENDAR", f"New: {e['title']}, {when}{where}{who}.", "info")
        cut = (now.date() - timedelta(days=1)).isoformat()
        self.state["cal_seen"] = {k: v for k, v in seen.items() if v[:10] >= cut}

    def briefing(self, now: datetime, first: bool) -> None:
        """The morning briefing, as the Alexa said it (providers/briefing.py, through Voice Monkey)."""
        last = self.d("briefing").get("last") or {}
        if not last.get("ok") or not last.get("text"):
            return
        key = f"briefing:{int(last.get('at') or 0)}"
        if first:
            self.state["said"].setdefault(key, time.time())
        else:
            self.once(key, "BRIEFING", last["text"], "good")

    def football(self, now: datetime, first: bool) -> None:
        m = self.d("goals").get("match") or {}
        away, _, home = (m.get("name") or "").partition(" at ")  # ESPN's "Arsenal at Crystal Palace": Palace at home
        name = f"{home} v {away}" if home else m.get("name", "")
        if m.get("state") != "pre" or not m.get("utc"):
            return
        ko = datetime.fromisoformat(m["utc"].replace("Z", "+00:00")).astimezone(self.tz)
        if ko.date() == now.date() and now.hour >= 8 and now < ko:
            self.once(f"match:{m.get('id')}:day", "FOOTBALL", f"Today: {name} at {ko:%H:%M}.", "good")
        if ko - timedelta(minutes=30) <= now < ko:
            self.once(f"match:{m.get('id')}:soon", "FOOTBALL", f"Kick-off in 30 minutes: {name}.", "good")
