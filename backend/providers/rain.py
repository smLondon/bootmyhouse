"""Rain, from a Zigbee rain sensor outside, and the washing on the line.

Rain: the sensor (a HOBEIAN ZG-223Z raindrop sensor, by its name on the admin page) says when it
starts and stops raining. Rain counts as stopped once it's been dry 10 minutes, so a stop-start
shower is one spell. Each spell goes in the logbook ("It's started raining", then "Rain stopped,
40 min") and in data/energy/rain.jsonl. Its light sensor's reading (lux) is kept too: on the
phone's Rain card, and a line of the last day on the phone page (history.py).

The washing, from March to September (`months:`):
- "Washing out" on the phone pages says it's on the line. While it's out, the moment the sensor
  feels rain, or rain is forecast within the hour (Open-Meteo's chance of rain, `rain_pop:` %
  or more), everyone's told to bring it in: on the phones (ntfy), as a banner on the kitchen screen
  and the phones, as a pop-up on the TVs that are on, and on the Echo (not in its quiet hours).
  Each once (once per rain spell, once per forecast hour). It counts as in again at sunset, or
  with "In" on the phone.
- When the washing machine finishes in the daytime, a word on whether to hang it out: "good
  drying weather until sunset", "rain likely from 15:00: dry it indoors", or "too late to dry
  outside today". By the same channels, and the banner for 2 hours.

    rain: { sensor: Rain sensor, months: [3, 9], rain_pop: 50, soon_minutes: 60 }
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..core import logbook
from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

STATE_PATH = DATA_DIR / "rain.json"
RAIN_LOG = DATA_DIR / "energy" / "rain.jsonl"
DEFAULTS = {"sensor": "Rain sensor", "months": [3, 9], "rain_pop": 50, "soon_minutes": 60, "washer": "Washing machine", "intensity": 0}
ADVICE_SHOWS = 2 * 3600  # seconds the after-wash advice stays as a banner
LAST_DRYING = 90 * 60  # seconds before sunset: any later, too late to hang it out
DRY_FOR = 10 * 60  # seconds dry before the rain counts as stopped (a stop-start shower is one spell, one warning)
SENSOR_STALE = 26 * 3600  # a sensor this quiet isn't believed (some only report on a change, or daily)
# A sensor that's said "raining" this long while the weather service measured no rain at all (dew,
# or drops left on its plate: 9 Dec, wet all morning, 0 mm) is wet, not rain: the spell's dropped.
WET_CHECK = 3600
RAIN_CODES = set(range(51, 68)) | set(range(80, 83)) | set(range(95, 100))  # WMO: drizzle, rain, showers, storms

router = APIRouter(prefix="/api/rain", tags=["rain"])


def is_raining(r: dict[str, Any], intensity: float) -> bool | None:
    """What the sensor says: True, False, or None (it doesn't say). Tuya's report `rain`,
    `rainwater` or `water_leak` (the same chip as their leak sensors), as true/false or (ours,
    HOBEIAN's) "none"/"raining"; some a `rain_intensity`."""
    for k in ("rain", "raining", "rainwater", "water_leak", "rain_detected"):
        if isinstance(r.get(k), bool):
            return r[k]
        if isinstance(r.get(k), str):  # HOBEIAN ZG-223Z (ours): rainwater "none" or "raining"
            return r[k].lower() in ("raining", "rain", "wet", "true", "on")
    v = r.get("rain_intensity")
    if isinstance(v, (int, float)):
        return v > intensity
    return None


@register
class Rain(Provider):
    id = "rain"
    refresh = timedelta(seconds=30)
    router = router

    def __init__(self, *a: Any, **kw: Any):
        super().__init__(*a, **kw)
        self.state: dict[str, Any] = load_json(STATE_PATH) or {}
        self.s = DEFAULTS | (self.settings or {})

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.config.location.get("timezone", "Europe/London"))

    def d(self, pid: str) -> dict[str, Any]:
        if not self.hub:
            return {}
        return ((self.hub.get(pid) or {}).get("data")) or {}

    def save(self) -> None:
        save_private_json(STATE_PATH, self.state)

    def in_season(self, now: datetime) -> bool:
        a, b = self.s["months"]
        return a <= now.month <= b if a <= b else (now.month >= a or now.month <= b)

    def sunset(self, now: datetime) -> datetime | None:
        s = (self.d("weather").get("today") or {}).get("sunset")
        try:
            return datetime.fromisoformat(s).replace(tzinfo=self.tz) if s else None
        except ValueError:
            return None

    def rain_measured(self, since: float) -> bool | None:
        """Whether the weather service saw any rain here from `since` until now (None: it can't say)."""
        w = self.d("weather")
        recent = w.get("recent_rain")
        if recent is None:
            return None
        cur = w.get("current") or {}
        if (cur.get("precip") or 0) > 0 or cur.get("code") in RAIN_CODES:
            return True
        for h in recent:
            t = datetime.fromisoformat(h["time"]).replace(tzinfo=self.tz).timestamp()
            if t + 3600 > since and (h.get("mm") or 0) > 0:
                return True
        return False

    def rain_hours(self, now: datetime, until: datetime) -> list[dict[str, Any]]:
        """Forecast hours from now's (the hour under way) until `until` with a chance of rain."""
        out = []
        for h in self.d("weather").get("hourly") or []:
            t = datetime.fromisoformat(h["time"]).replace(tzinfo=self.tz)
            if t + timedelta(hours=1) <= now or t >= until:
                continue
            if (h.get("pop") or 0) >= self.s["rain_pop"]:
                out.append(h | {"at": t})
        return out

    # --- telling everyone ---------------------------------------------------------------
    async def tell(self, title: str, message: str, speech: str, urgent: bool) -> None:
        log.info("rain: %s: %s", title, message)
        logbook.record("lights", f"{title}: {message}", "rain")
        sec = self.hub.providers.get("security") if self.hub else None
        if sec:
            try:
                await sec.notify(title, message, priority=4 if urgent else 3, tags=["umbrella" if urgent else "shirt"], click=False)
            except Exception as e:
                log.warning("rain: couldn't push to the phones: %s", e)
        z = self.hub.providers.get("zigbee") if self.hub else None
        if z:
            await z.say(speech)  # the Echo, except in its quiet hours
        # The banner and the TVs' pop-ups come from self.alerts (alerts.py, tv.py)

    # --- the regular look ---------------------------------------------------------------
    async def fetch(self) -> dict[str, Any]:
        now_ts = time.time()
        now = datetime.now(self.tz)
        st = self.state
        z = self.hub.providers.get("zigbee") if self.hub else None
        reading = (z.readings.get(self.s["sensor"]) if z else None) or {}
        seen = reading.get("_at")
        raining = is_raining(reading, self.s["intensity"]) if seen and now_ts - seen < SENSOR_STALE else None

        # The sensor wet but no rain: not believed until it's dried (or the weather service sees rain)
        if raining is False:
            st.pop("wet_sensor", None)
        elif raining and st.get("wet_sensor"):
            if self.rain_measured(now_ts - 3600):
                st.pop("wet_sensor")
            else:
                raining = False
                st.pop("dry_from", None)
        if st.get("raining") and now_ts - st.get("rain_from", now_ts) >= WET_CHECK and self.rain_measured(st["rain_from"]) is False:
            frm = st.pop("rain_from")
            st.pop("dry_from", None)
            st.update(raining=False, wet_sensor=now_ts)
            log.info("rain: the sensor's said raining since %s, but no rain measured: wet, not rain", datetime.fromtimestamp(frm, self.tz).strftime("%H:%M"))
            logbook.record("lights", f"Rain sensor wet since {datetime.fromtimestamp(frm, self.tz):%H:%M}, but no rain measured: not counted as rain", "rain-off")
            raining = False

        # Rain spells: started at the first wet report; stopped once it's been dry DRY_FOR
        if raining:
            st.pop("dry_from", None)
            if not st.get("raining"):
                st.update(raining=True, rain_from=now_ts)
                logbook.record("lights", "It's started raining", "rain")
        elif raining is False and st.get("raining"):
            st.setdefault("dry_from", now_ts)
        if st.get("raining") and st.get("dry_from") and now_ts - st["dry_from"] >= DRY_FOR:
            end = st.pop("dry_from")
            mins = max(1, round((end - st.get("rain_from", end)) / 60))
            st.update(raining=False, last_rain={"start": st.get("rain_from"), "end": end, "minutes": mins})
            logbook.record("lights", f"Rain stopped ({mins} min)", "rain-off")
            try:
                RAIN_LOG.parent.mkdir(parents=True, exist_ok=True)
                with RAIN_LOG.open("a") as f:
                    f.write(json.dumps(st["last_rain"]) + "\n")
            except OSError as e:
                log.warning("rain: couldn't log the rain: %s", e)

        season = self.in_season(now)
        sunset = self.sunset(now)
        w = st.get("washing")

        # The washing in again at sunset
        if w and sunset and now >= sunset:
            logbook.record("lights", "The washing: counted as in (sunset)", "shirt")
            st["washing"] = w = None

        # The washing out: warn of rain
        if w and season:
            warned = set(w.get("warned", []))
            if st.get("raining") and f"rain:{st.get('rain_from')}" not in warned:
                warned.add(f"rain:{st.get('rain_from')}")
                w["warning"] = {"text": "It's raining: bring the washing in", "at": now_ts}
                await self.tell("Bring the washing in", "It's started raining", "It's started raining. Bring the washing in.", True)
            elif not st.get("raining"):
                soon = self.rain_hours(now, now + timedelta(minutes=self.s["soon_minutes"]))
                if soon:
                    h = soon[0]
                    key = f"forecast:{h['time']}"
                    if key not in warned:
                        warned.add(key)
                        at = "now" if h["at"] <= now else f"around {h['at']:%H:%M}"
                        w["warning"] = {"text": f"Rain likely {at} ({h['pop']}%): bring the washing in", "at": now_ts}
                        await self.tell("Bring the washing in", f"Rain likely {at} ({h['pop']}% chance)", f"Rain is likely {at}. Bring the washing in.", True)
            w["warned"] = sorted(warned)

        # The washing machine finished: hang it out?
        washer = next((a for a in self.d("zigbee").get("appliances") or [] if a.get("name") == self.s["washer"]), None)
        end = ((washer or {}).get("last") or {}).get("end")
        if end and end != st.get("advised_end"):
            first = "advised_end" not in st
            st["advised_end"] = end
            if not first and season and now_ts - end < 15 * 60 and (washer or {}).get("state") == "finished":
                await self.advise(now, now_ts, sunset)

        self.save()
        lux = reading.get("illuminance")
        light = {"lux": lux, "at": seen} if isinstance(lux, (int, float)) and seen and now_ts - seen < SENSOR_STALE else None
        return self.public(now_ts, season, raining, seen) | {"light": light, "light_today": self.light_today(now)}

    def light_today(self, now: datetime) -> list[list[float]]:
        """Today's light outside, every 15 minutes, from the history (5-minute points): the
        kitchen screen's line through the day."""
        hist = self.hub.providers.get("history") if self.hub else None
        pts = ((getattr(hist, "series", {}) or {}).get("light:Outside") or {}).get("points") or []
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        return [[int(t), round(v)] for t, v in pts if t >= midnight and int(t) % 900 == 0]

    async def advise(self, now: datetime, now_ts: float, sunset: datetime | None) -> None:
        sunrise_s = (self.d("weather").get("today") or {}).get("sunrise")
        sunrise = datetime.fromisoformat(sunrise_s).replace(tzinfo=self.tz) if sunrise_s else None
        if not sunset or (sunrise and now < sunrise):
            return  # the night: nothing to say
        if now >= sunset - timedelta(seconds=LAST_DRYING):
            text, speech = "Too late to dry outside today: dry it indoors", "The washing's done. It's too late to dry it outside today."
        elif self.state.get("raining"):
            text, speech = "It's raining: dry it indoors", "The washing's done, but it's raining. Dry it indoors."
        else:
            wet = self.rain_hours(now, sunset)
            if not wet:
                temp = (self.d("weather").get("current") or {}).get("temp")
                text = f"Good drying weather: dry until sunset ({sunset:%H:%M}){f', {round(temp)}°' if temp is not None else ''}"
                speech = "The washing's done, and it's good drying weather. It should stay dry until sunset."
            else:
                h = wet[0]
                at = "now" if h["at"] <= now else f"from {h['at']:%H:%M}"
                text = f"Rain likely {at} ({h['pop']}%): dry it indoors"
                speech = f"The washing's done. Rain is likely {at}, so dry it indoors."
        self.state["advice"] = {"text": text, "at": now_ts}
        await self.tell("Washing done", text, speech, False)

    def public(self, now_ts: float, season: bool, raining: bool | None, seen: float | None) -> dict[str, Any]:
        st = self.state
        w = st.get("washing")
        alerts = []
        if w and w.get("warning") and season:
            alerts.append({"id": f"washing:in:{int(w['warning']['at'])}", "level": "warning", "icon": "rain", "title": w["warning"]["text"], "detail": "Tap In on the phone once it's in"})
        a = st.get("advice")
        if a and now_ts - a["at"] < ADVICE_SHOWS and season:
            alerts.append({"id": f"washing:advice:{int(a['at'])}", "level": "info", "icon": "shirt", "title": f"Washing done. {a['text']}", "detail": ""})
        return {
            "sensor": {"seen": seen, "known": raining is not None},
            "raining": bool(st.get("raining")),
            "wet_sensor": bool(st.get("wet_sensor")),  # it says raining, but there's no rain: not believed
            "since": st.get("rain_from") if st.get("raining") else None,
            "last_rain": st.get("last_rain"),
            "season": season,
            "washing": {"out": True, "since": w["since"]} if w else {"out": False},
            "alerts": alerts,
        }

    def set_washing(self, out: bool) -> None:
        if out:
            self.state["washing"] = {"since": time.time(), "warned": []}
            logbook.record("lights", "The washing: out on the line", "shirt")
        elif self.state.get("washing"):
            self.state["washing"] = None
            logbook.record("lights", "The washing: in", "shirt")
        self.save()
        self.request_refresh()


class Washing(BaseModel):
    out: bool


@router.post("/washing", dependencies=admin)
async def washing(body: Washing, request: Request):
    """The washing's out on the line (or in again)."""
    p: Rain | None = request.app.state.hub.providers.get("rain")
    if p is None:
        raise HTTPException(404, "The rain sensor isn't set up in config.yaml")
    p.set_washing(body.out)
    return {"ok": True, "out": body.out}
