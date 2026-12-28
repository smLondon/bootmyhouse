"""A welcome on the Echo when someone's been out and comes home.

Presence (the phones on the Wi-Fi, presence.py) says who's back and how long they were out. Phones
drop off the Wi-Fi now and then, so it's only believed as a homecoming after `min_out_minutes`, and
it's only said once something's moved downstairs, so there's someone in to hear it (given up after
WAIT seconds). Two people back together get one welcome.

After the welcome, what they missed: the dishwasher or washing machine finishing and the doorbell
ringing, with the times (data/energy/appliances.jsonl and ring.jsonl; not the bell in the last few
minutes, which was probably them), and the temperature if it's cold, outside (`cold_outside` °C or
less) or indoors by the thermostat (`cold_inside` or less).

Nothing is said, then or later, when others may be asleep:
- in the `quiet` hours: by default from the girls' bedtime to their getting up (kidsroom: sleep and
  wake, 19:30 to 07:00 unless set),
- in night mode,
- while someone's on a bed with a bed sensor (`beds:`): a lie-in or a nap.
Nor while the house is armed (it waits for the disarming), nor more than `daily` times a day: Voice
Monkey's free plan has 200 announcements a month, shared with the alarm.

This is the only thing the phones' presence sets off, and it only talks.

    welcome:
      token: ${VOICEMONKEY_TOKEN}
      announce_on: [living-room-echo]
      people: [adam, sara]
      # min_out_minutes: 45
      # quiet: ["19:30", "07:00"]
      # daily: 6
      # beds: [Bed sensor]
      # rooms: [Living Room, Kitchen, Dining Room]     # where the movement has to be
      # cold_outside: 5
      # cold_inside: 17
      # messages: ["Welcome home, {names}."]           # one is picked each time

    POST /api/welcome/test   {person, hours}: says it now, whatever the time, as if they'd been
                             out that long; {quietly: true} only gives back the words (admin)
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..core import kidsroom, logbook, voicemonkey
from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register

log = logging.getLogger(__name__)

CYCLES_LOG = DATA_DIR / "energy" / "appliances.jsonl"
RING_LOG = DATA_DIR / "energy" / "ring.jsonl"
DEFAULTS: dict[str, Any] = {
    "cold_outside": 5,
    "cold_inside": 17,
    "people": [],
    "min_out_minutes": 45,
    "daily": 6,
    "beds": ["Bed sensor"],
    "rooms": ["Living Room", "Kitchen", "Dining Room"],
    "messages": ["Welcome home, {names}.", "Hello {names}, welcome home.", "Welcome back, {names}."],
}
DOORSTEP = 15  # seconds before saying it: the phone's on the Wi-Fi before its owner's through the door
WAIT = 5 * 60  # for movement downstairs, and for the house to be disarmed
LOOK = 5  # seconds between looks meanwhile
OWN_RING = 5 * 60  # the bell this soon before they're back: theirs
ONE_VISIT = 2 * 60  # rings this close together are the same caller
OLD_NEWS = 2 * 3600  # a temperature older than this isn't "now"
SETTLE = 10 * 60  # after a restart, or the Pi's own Wi-Fi coming back, everyone "comes home": not believed

router = APIRouter(prefix="/api/welcome", tags=["welcome"])


@register
class Welcome(Provider):
    id = "welcome"
    refresh = timedelta(hours=6)  # nothing to fetch: presence calls arrived()
    router = router

    def __init__(self, *a: Any, **kw: Any):
        super().__init__(*a, **kw)
        self.started = time.time()
        self.waiting: dict[str, tuple[str, float, float]] = {}  # person -> (name, back, left): not welcomed yet
        self.said: list[float] = []
        self._task: asyncio.Task | None = None

    def opt(self, key: str) -> Any:
        return self.settings.get(key, DEFAULTS.get(key))

    async def fetch(self) -> dict[str, Any]:
        return {"last": self.said[-1] if self.said else None}

    # --- when not to --------------------------------------------------------------------
    def asleep(self, now: float) -> str | None:
        """Why others may be asleep, or None."""
        kids = kidsroom.settings(self.hub)
        start, end = self.opt("quiet") or [kids["sleep"], kids["wake"]]
        hm = datetime.fromtimestamp(now, self.tz).strftime("%H:%M")
        if (hm >= start or hm < end) if start > end else start <= hm < end:
            return f"quiet hours ({start} to {end})"
        sec = self.hub.providers.get("security")
        if sec and sec.night:
            return "night mode"
        readings = getattr(self.hub.providers.get("zigbee"), "readings", None) or {}
        for bed in self.opt("beds") or []:
            if (readings.get(bed) or {}).get("occupancy") is True:
                return f"someone's in bed ({bed})"
        return None

    def moved(self, since: float) -> bool:
        """Anyone moving downstairs since then."""
        rooms = (((self.hub.get("lights") or {}).get("data")) or {}).get("rooms") or []
        return any(r.get("name") in self.opt("rooms") and (r.get("occupied") or (r.get("motion_at") or 0) >= since) for r in rooms)

    # --- someone's back -----------------------------------------------------------------
    def arrived(self, person: str, name: str, out_seconds: float, resumed_at: float = 0) -> None:
        """From presence.py, as someone comes home."""
        now = time.time()
        if person not in self.opt("people"):
            return
        why = None
        if out_seconds < float(self.opt("min_out_minutes")) * 60:
            why = f"only out {out_seconds / 60:.0f} min"
        elif now - max(self.started, resumed_at) < SETTLE:
            why = "just restarted"
        else:
            why = self.asleep(now)
        if why:
            log.info("welcome: not for %s: %s", name, why)
            return
        self.waiting[person] = (name, now, now - out_seconds)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.welcome_all())

    async def welcome_all(self) -> None:
        while self.waiting:  # again for anyone who came in while it was speaking
            await self.welcome(min(back for _, back, _ in self.waiting.values()))

    async def welcome(self, since: float) -> None:
        await asyncio.sleep(DOORSTEP)
        while True:
            now = time.time()
            sec = self.hub.providers.get("security")
            if self.moved(since - 60) and not (sec and sec.armed):
                break
            if now - since > WAIT:
                log.info("welcome: nobody moving downstairs (or still armed), so not said")
                self.waiting.clear()
                return
            await asyncio.sleep(LOOK)
        names = [n for n, _, _ in self.waiting.values()]
        left = min(went for _, _, went in self.waiting.values())
        self.waiting.clear()
        self.said = [t for t in self.said if now - t < 86400]
        why = self.asleep(now) or ("said enough today" if len(self.said) >= self.opt("daily") else None)
        if why:  # night mode or bed since they came in
            log.info("welcome: not for %s: %s", " and ".join(names), why)
            return
        if await self.say(self.words(names, left, since)):
            self.said.append(now)

    # --- what to say --------------------------------------------------------------------
    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.config.location.get("timezone", "Europe/London"))

    def at(self, t: float, now: float) -> str:
        """"at 2:15 PM", "yesterday at 2 PM", "on Friday at 9:05 AM"."""
        d, today = datetime.fromtimestamp(t, self.tz), datetime.fromtimestamp(now, self.tz).date()
        clock = f"{d.hour % 12 or 12}{f':{d.minute:02d}' if d.minute else ''} {'AM' if d.hour < 12 else 'PM'}"
        days = (today - d.date()).days
        return f"at {clock}" if days <= 0 else f"yesterday at {clock}" if days == 1 else f"on {d:%A} at {clock}" if days < 7 else f"on {d.day} {d:%B} at {clock}"

    def missed(self, left: float, back: float) -> list[str]:
        """What happened while they were out."""
        out = []
        last: dict[str, float] = {}
        for c in logbook._read(CYCLES_LOG, left, key="end"):
            if c["end"] <= back:
                last[c["appliance"]] = max(last.get(c["appliance"], 0), c["end"])
        for name, t in sorted(last.items(), key=lambda kv: kv[1]):
            out.append(f"The {name.lower()} finished {self.at(t, back)}.")
        rings: list[float] = []
        for t in sorted(e["t"] for e in logbook._read(RING_LOG, left) if e.get("kind") == "ding" and e["t"] <= back - OWN_RING):
            if not rings or t - rings[-1] > ONE_VISIT:
                rings.append(t)
        if len(rings) == 1:
            out.append(f"The doorbell rang {self.at(rings[0], back)}.")
        elif len(rings) == 2:
            out.append(f"The doorbell rang twice, {self.at(rings[0], back)} and {self.at(rings[1], back)}.")
        elif rings:
            out.append(f"The doorbell rang {len(rings)} times, the last {self.at(rings[-1], back)}.")
        return out

    def cold(self, now: float) -> str | None:
        """The temperature outside and indoors, whichever are cold."""
        def data(pid: str) -> dict[str, Any]:
            e = self.hub.get(pid) or {}
            return (e.get("data") or {}) if now - (e.get("updated_at") or 0) < OLD_NEWS else {}

        def degrees(t: float) -> str:
            n = round(t)
            return f"{'minus ' if n < 0 else ''}{abs(n)} degree{'' if abs(n) == 1 else 's'}"

        outside = (data("weather").get("current") or {}).get("temp")
        zones = [z["current"] for z in data("hive").get("zones") or [] if z.get("online") and z.get("current") is not None]
        parts = []
        if outside is not None and outside <= self.opt("cold_outside"):
            parts.append(f"{degrees(outside)} outside")
        if zones and min(zones) <= self.opt("cold_inside"):
            parts.append(f"{degrees(min(zones))} in the house")
        return f"It's {' and '.join(parts)}." if parts else None

    def words(self, names: list[str], left: float, back: float) -> str:
        said = [random.choice(self.opt("messages")).format(names=" and ".join(names))]
        try:
            said += self.missed(left, back)
            said.append(self.cold(back) or "")
        except Exception:  # the welcome still goes
            log.exception("welcome: couldn't put together what they missed")
        return " ".join(s for s in said if s)

    async def say(self, speech: str) -> bool:
        token, devices = self.settings.get("token"), self.opt("announce_on") or []
        if not token or not devices:
            log.info("welcome: no Voice Monkey token or announce_on speakers, so not said: %s", speech)
            return False
        ok = False
        for device in devices:
            try:
                await voicemonkey.announce(self.http, token, str(device), speech, voice=self.settings.get("voice"), chime=self.settings.get("chime"))
                ok = True
            except Exception as e:
                log.warning("welcome: couldn't speak on %s: %s", device, e)
        if ok:
            log.info("welcome: said: %s", speech)
        return ok


class Test(BaseModel):
    person: str
    hours: float = 3
    quietly: bool = False


@router.post("/test", dependencies=admin)
async def test(body: Test, request: Request):
    hub = request.app.state.hub
    w: Welcome | None = hub.providers.get("welcome")
    if w is None:
        raise HTTPException(404, "The welcome isn't enabled (welcome: under providers: in config.yaml)")
    family = hub.providers.get("family")
    name = next((m["name"] for m in (family.members() if family else []) if m["id"] == body.person), None)
    if name is None:
        raise HTTPException(400, "Unknown person")
    now = time.time()
    speech = w.words([name], now - body.hours * 3600, now)
    if body.quietly:
        return {"speech": speech}
    if not await w.say(speech):
        raise HTTPException(502, "Voice Monkey didn't take it: see the log")
    return {"ok": True, "speech": speech}
