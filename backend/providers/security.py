"""Away mode: the house armed from an NFC tag at the front door.

Scanning the tag opens a page on the dashboard (its address holds a secret,
so the tag works without the admin password) that arms the house, after an
exit delay to leave by. While it's armed:
- the Blink cameras are armed (blink.py arms them for as long as it lasts),
- movement on a camera, or a Zigbee motion sensor, sends an alert to the
  family's phones (ntfy: the free ntfy app, subscribed to a private topic),
- and if it's one of the alarm triggers, after the entry delay (time to
  disarm on the way in) the Echos sound an alarm, unless it's been disarmed.

In away mode (not night mode) the alarm is the full one (the family's choices, 22 Dec 2026): every
lamp on (Tapo colour lights flashing red), the office speaker's siren at full volume, the Echos
over and over, both TVs switched on and every dashboard and the iPad flashing a warning
(frontend/src/screens/alarm/), for `siren_minutes` (10) or until disarmed. After that the noise
and the TVs stop; the lamps stay on until it's disarmed. In night mode it's as before: the Echos
three times and `alarm_lights:`.

It's disarmed by scanning the tag again and pressing Disarm, or on the phone
or admin page. Whose phone is on the Wi-Fi doesn't arm or disarm it: phones
asleep come and go on the Wi-Fi all night.

Night mode: armed with everyone in bed. Sensors and cameras listed under
`upstairs:` are ignored (no alert, no alarm); downstairs works as in away
mode. It's switched on from the phone page or the admin page, or by itself
from `night_auto` (00:30) once nothing has moved downstairs for
`night_quiet_minutes` (10) and the downstairs TV is off (a motion sensor
can't see someone sitting still). It switches itself on once a night: if
someone disarms it, it stays off until the next. It ends at `night_until`
(06:00).
Arming and disarming are logged, and both send a phone alert.

Nobody about: when it isn't armed and no motion sensor (upstairs included) has seen anything
for `arm_hint_minutes` (45) between `arm_hint_hours` (09:00 to 22:00, counted from 09:00: asleep,
nobody moves),
and no presence sensor sees anyone, the phones get a nudge to arm it, which opens
the phone page (`phone_url`). Once per quiet spell: the next movement starts a new one. It
only suggests: the house may just be still (someone reading in a room without a sensor).

The tag's address only works on the home Wi-Fi (it's the dashboard's local
address). Write it to a tag with an app such as NFC Tools: Write > Add a
record > URL, then paste the address from the admin page.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import secrets
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from ..core import voicemonkey
from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

STATE_PATH = DATA_DIR / "security.json"  # the tag's secret, armed or not, recent events
EVENTS_LOG = DATA_DIR / "energy" / "security.jsonl"
NIGHT = {"night_auto": "00:30", "night_until": "06:00", "night_quiet_minutes": 10, "goodnight_from": "18:00"}
DEFAULTS = {
    "exit_delay": 120,  # seconds after arming before movement counts (time to leave)
    "entry_delay": 60,  # seconds from movement to the alarm (time to disarm on the way in)
    "alarm_repeats": 3,
    "alarm_gap": 20,  # seconds between repeats
    "siren_minutes": 10,  # away mode: the siren, the Echos, the TVs and the screens' warning this long
    "alert_gap": 120,  # at most one phone alert per source this often
    "ntfy_server": "https://ntfy.sh",
    "alarm_chime": "soundbank://soundlibrary/alarms/air_horns/air_horn_01",
    "alarm_speech": "Alarm. Movement detected by the {source}. This house is protected and you are being recorded.",
    **NIGHT,
    "arm_hint_minutes": 45,  # no movement anywhere for this long: suggest arming (null: never)
    "arm_hint_hours": ["09:00", "22:00"],  # ...only between these (at night, people asleep don't move)
}

router = APIRouter(tags=["security"])


@register
class Security(Provider):
    id = "security"
    refresh = timedelta(minutes=1)
    router = router

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.state: dict[str, Any] = load_json(STATE_PATH) or {}
        self.state.setdefault("mode", "off")
        self.state.setdefault("token", secrets.token_urlsafe(24))
        save_private_json(STATE_PATH, self.state)
        self._alarm: asyncio.Task | None = None
        self.siren: dict[str, Any] | None = None  # {source, at, until}: the away-mode alarm, going now
        # The last movement downstairs; unknown after a restart, so taken as just now (night mode waits).
        self.downstairs_at = time.time()
        self.moved_at = time.time()  # the last movement anywhere (motion sensors), likewise

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.config.location.get("timezone", "Europe/London"))

    def opt(self, key: str) -> Any:
        return self.settings.get(key, DEFAULTS.get(key))

    @property
    def armed(self) -> bool:
        """Armed in either mode (away or night)."""
        return self.state["mode"] in ("armed", "night")

    @property
    def night(self) -> bool:
        return self.state["mode"] == "night"

    def upstairs(self, name: str) -> bool:
        return name.lower() in {str(n).lower() for n in self.settings.get("upstairs") or []}

    def clock(self, now: float, hhmm: str) -> datetime:
        """The next `hhmm` (local time) after `now`."""
        h, m = (int(x) for x in str(hhmm).split(":"))
        local = datetime.fromtimestamp(now, self.tz)
        at = local.replace(hour=h, minute=m, second=0, microsecond=0)
        return at if at > local else at + timedelta(days=1)

    def night_time(self, now: float | None = None) -> bool:
        """Between `goodnight_from` (18:00) and `night_until` (06:00): when the iPad's Goodnight and
        Night mode buttons put night mode on. Outside it they don't: on 19 Dec Goodnight pressed at
        08:32 put it on until 06:00 the next day, and the alarm went off at the kitchen at 08:56."""
        local = datetime.fromtimestamp(time.time() if now is None else now, self.tz)
        m = local.hour * 60 + local.minute
        a, b = (int(x) * 60 + int(y) for x, y in (str(self.opt(k)).split(":") for k in ("goodnight_from", "night_until")))
        return (a <= m < b) if a <= b else (m >= a or m < b)

    def tag_url(self, request: Request | None = None) -> str:
        base = self.settings.get("url") or (str(request.base_url).rstrip("/") if request else "http://localhost")
        return f"{base}/tag/{self.state['token']}"

    # --- arming ----------------------------------------------------------------------

    async def arm(self, by: str, night: bool = False, auto: bool = False) -> None:
        if self.armed:
            return
        now = time.time()
        delay = 0 if auto else self.opt("exit_delay")  # night mode by itself: everyone's already upstairs
        self.state.update(mode="night" if night else "armed", armed_at=now, armed_by=by, armed_until=now + delay, last_alert={})
        for k in ("pending", "night_ends"):
            self.state.pop(k, None)
        if night:
            ends = self.clock(now, self.opt("night_until"))
            self.state["night_ends"] = ends.timestamp()
            self.state["night_done"] = ends.date().isoformat()  # it won't switch itself on again tonight
            self.note(now, "armed", f"Night mode on ({by})")
            self.save()
            counts = "now" if not delay else f"from {self.hhmm(self.state['armed_until'])}"
            await self.notify("Night mode on", f"Night mode on {by}. Movement downstairs counts {counts}; upstairs is ignored. It ends at {ends:%H:%M}.", priority=2 if auto else 3, tags=["crescent_moon"])
        else:
            self.note(now, "armed", f"Armed ({by})")
            self.save()
            await self.notify("House armed", f"Armed {by}. Movement counts from {self.hhmm(self.state['armed_until'])}.", priority=3, tags=["lock"])
        self.kick()

    async def disarm(self, by: str) -> None:
        if not self.armed:
            return
        now = time.time()
        was_night = self.night
        if self._alarm and not self._alarm.done():
            self._alarm.cancel()
        await self.siren_off()
        self.state.update(mode="off", disarmed_at=now)
        self.state.pop("pending", None)
        self.state.pop("night_ends", None)
        what = "Night mode off" if was_night else "Disarmed"
        self.note(now, "disarmed", f"{what} ({by})")
        self.save()
        await self.alarm_lights(False)
        morning = was_night and by == "in the morning"
        await self.notify(what if was_night else "House disarmed", f"{what} {by}.", priority=2 if morning else 3, tags=["unlock"])
        self.kick()

    async def alarm_lights(self, on: bool, every: bool = False) -> None:
        """`alarm_lights:` on (red, if they can) while the alarm sounds, and back as they were at disarming.
        `every`: every lamp in the house too (away mode)."""
        lights = self.hub.providers.get("lights") if self.hub else None
        lamps = list(self.settings.get("alarm_lights") or [])
        if lights is not None and (every or not on):
            lamps += [l for l in lights.all_lamps() if l not in lamps]
        if lights is not None and lamps:
            try:
                await lights.alarm(lamps, on)
            except Exception:
                log.exception("security: alarm lights")

    def siren_card(self) -> dict[str, Any] | None:
        """The screens' warning while the away-mode alarm's going (for a screen that connects late)."""
        return self.siren if self.siren and time.time() < self.siren["until"] else None

    async def siren_on(self, source: str) -> None:
        """The away-mode alarm's noise and pictures (see the top of this file), for siren_minutes."""
        now = time.time()
        secs = int(float(self.opt("siren_minutes")) * 60)
        self.siren = {"source": source, "at": now, "until": now + secs}
        self.events.publish("interrupt", {"screen": "alarm", "seconds": secs, "options": {"source": source, "at": now}})
        sp = self.hub.providers.get("speaker") if self.hub else None
        lights = self.hub.providers.get("lights") if self.hub else None
        loop = asyncio.get_running_loop()
        if sp:
            loop.create_task(sp.siren(now + secs))
        if lights:
            loop.create_task(lights.alarm_tvs(True))
        self.request_refresh()

    async def siren_off(self) -> None:
        """At disarming, or after siren_minutes: the siren, the screens' warning and the TVs it switched on."""
        if not self.siren:
            return
        self.siren = None
        self.events.publish("interrupt_end", {"screen": "alarm"})
        sp = self.hub.providers.get("speaker") if self.hub else None
        lights = self.hub.providers.get("lights") if self.hub else None
        if sp:
            sp.stop_siren()
        if lights:
            try:
                await lights.alarm_tvs(False)
            except Exception:
                log.exception("security: alarm TVs off")
        self.request_refresh()

    def kick(self) -> None:
        """Tell the Blink cameras (and the screen) straight away."""
        self.request_refresh()
        if self.hub and "blink" in self.hub.providers:
            self.hub.providers["blink"].request_refresh()

    # --- movement ----------------------------------------------------------------------

    def is_trigger(self, kind: str, name: str) -> bool:
        """Whether movement here sounds the alarm (every source alerts the phones).
        `alarm_triggers: {blink: all, zigbee: [Hall motion]}`; by default every camera and motion sensor."""
        triggers = self.settings.get("alarm_triggers") or {"blink": "all", "zigbee": "all"}
        names = triggers.get(kind)
        if names == "all":
            return True
        return name.lower() in {str(n).lower() for n in names or []}

    async def on_motion(self, kind: str, name: str, when: float) -> bool:
        """Movement on a camera ("blink") or a motion sensor ("zigbee"). True if it counted."""
        s = self.state
        if not self.upstairs(name):
            self.downstairs_at = max(self.downstairs_at, when)
        if kind == "zigbee":  # (cameras may be outdoors, seeing passers-by)
            self.moved_at = max(self.moved_at, when)
        if not self.armed or when < s.get("armed_until", 0) or when < s.get("armed_at", 0):
            return False
        if self.night and self.upstairs(name):
            return False  # people in bed
        now = time.time()
        label = f"{name} camera" if kind == "blink" else name if name.lower().endswith("sensor") else f"{name} sensor"
        trigger = self.is_trigger(kind, name)
        self.note(when, "motion", f"Movement: {label}", trigger=trigger)
        if trigger and not s.get("pending"):
            s["pending"] = {"source": label, "at": now, "alarm_at": now + self.opt("entry_delay")}
            self._alarm = asyncio.get_running_loop().create_task(self.alarm_after_delay())
        last = s.setdefault("last_alert", {})
        if now - last.get(label, 0) >= self.opt("alert_gap"):
            last[label] = now
            alarm = f" The alarm sounds at {self.hhmm(s['pending']['alarm_at'])} unless it's disarmed." if trigger and s.get("pending") else ""
            mode = "in night mode" if self.night else "armed"
            await self.notify(f"Movement: {label}", f"While the house is {mode} ({self.hhmm(when)}).{alarm}", priority=5 if trigger else 4, tags=["rotating_light"])
        self.save()
        return True

    async def alarm_after_delay(self) -> None:
        pending = self.state["pending"]
        await asyncio.sleep(max(0.0, pending["alarm_at"] - time.time()))
        if not self.armed:
            return
        self.note(time.time(), "alarm", f"Alarm sounded: {pending['source']}")
        self.save()
        away = not self.night
        if away:
            await self.siren_on(pending["source"])
        await self.alarm_lights(True, every=away)
        where = "everywhere: the Echos, the office speaker, the lamps, the TVs and the screens" if away else "on the Echos"
        await self.notify("ALARM sounding", f"Movement on the {pending['source']} and nobody disarmed. The alarm is sounding {where}.", priority=5, tags=["rotating_light", "warning"])
        until = self.siren["until"] if away and self.siren else 0
        i = 0
        while i < int(self.opt("alarm_repeats")) or time.time() < until:  # away: for siren_minutes
            if not self.armed:
                return
            await self.sound(self.opt("alarm_speech").format(source=pending["source"]))
            await asyncio.sleep(self.opt("alarm_gap"))
            i += 1
        if away:
            await self.siren_off()  # the noise and the TVs stop; the lamps stay on until disarmed
        # Ready for the next movement (which starts a new countdown).
        self.state.pop("pending", None)
        self.save()

    async def sound(self, speech: str) -> bool:
        token, devices = self.settings.get("token"), self.settings.get("alarm_on") or []
        if token and devices == "all":  # every Echo in Voice Monkey, so a new one joins in by itself
            try:
                devices = await voicemonkey.speakers(self.http, token)
            except Exception as e:
                log.warning("security: couldn't list the Voice Monkey speakers (%s); trying the last known ones", e)
                devices = self.state.get("speakers") or []
            else:
                if devices != self.state.get("speakers"):
                    self.state["speakers"] = devices
                    self.save()
        devices = [str(d) for d in devices] if isinstance(devices, list) else []
        if not token or not devices:
            log.warning("security: no Voice Monkey token or alarm_on speakers, so no alarm sound")
            return False
        try:
            await voicemonkey.announce(self.http, token, ",".join(devices[:10]), speech, chime=self.opt("alarm_chime"))
            return True
        except Exception as e:
            log.warning("security: alarm announcement failed: %s", e)
            return False

    async def notify(self, title: str, message: str, priority: int = 3, tags: list[str] | None = None, click: bool = True, click_url: str | None = None) -> bool:
        """A push notification to the family's phones, through ntfy."""
        topic = self.settings.get("ntfy_topic")
        if not topic:
            log.info("security: no ntfy_topic, so no phone alert: %s", title)
            return False
        body = {"topic": topic, "title": title, "message": message, "priority": priority, "tags": tags or []}
        if click and self.settings.get("click_url", True):
            body["click"] = self.tag_url() + "?view=1"  # opens the page without arming
        elif click_url:
            body["click"] = click_url
        try:
            r = await self.http.post(self.opt("ntfy_server"), json=body, timeout=15)
            r.raise_for_status()
            return True
        except Exception as e:
            log.warning("security: phone alert failed: %s", e)
            return False

    # --- the regular look -----------------------------------------------------------------

    async def fetch(self) -> dict[str, Any]:
        now = time.time()
        if self.armed and self.state.get("pending") and (self._alarm is None or self._alarm.done()):
            self._alarm = asyncio.get_running_loop().create_task(self.alarm_after_delay())  # a countdown from before a restart
        if self.night and now >= self.state.get("night_ends", now + 1):
            await self.disarm("in the morning")
        elif not self.armed:
            await self.night_by_itself(now)
            if not self.armed:
                await self.suggest_arming(now)
        return self.public()

    def downstairs_busy(self, now: float) -> str | None:
        """Why it isn't quiet downstairs (for night mode by itself), or None."""
        quiet = self.opt("night_quiet_minutes") * 60
        if now - self.downstairs_at < quiet:
            return f"movement downstairs at {self.hhmm(self.downstairs_at)}"
        return self.someone_still(now, downstairs=True)

    def someone_still(self, now: float, downstairs: bool) -> str | None:
        """Someone there without moving: a sensor that still sees them, or (for night mode) the
        downstairs TV on. Nobody about leaves the TV out: one left on doesn't mean anyone's in."""
        z = self.hub.providers.get("zigbee") if self.hub else None
        for name, r in (getattr(z, "readings", None) or {}).items():
            if downstairs and self.upstairs(name):
                continue
            # Night mode: only motion sensors (a presence sensor's radar sees fans and curtains).
            # Nobody about: presence sensors too (the bed strap, the desk), the surer sign of someone in.
            presence = "presence" in r or z.is_presence_sensor(name)
            if downstairs and presence:
                continue
            # A motion sensor's "someone here" not heard again for half an hour is one that's gone
            # quiet. A presence sensor only speaks when it changes, with a check-in now and then
            # (the bed's went 37 minutes on 22 Nov with someone in it, and the nudge went out), so
            # its last word stands for 3 hours.
            stale = 3 * 3600 if presence else 1800
            if r.get("occupancy") is True and now - (r.get("_at") or 0) < stale:
                return f"the {name} sensor still sees someone"
        if not downstairs:
            return None
        tvs = (((self.hub.get("tv") if self.hub else None) or {}).get("data") or {}).get("tvs") or []
        if any(t.get("on") and t.get("kind") == "lg" and not self.upstairs(t.get("name", "")) for t in tvs):
            return "the TV's on"
        return None

    def in_hours(self, now: float, hours: list[str]) -> bool:
        start, end = (self.clock(now, h) for h in hours)  # the next of each
        return end < start  # the end comes first: we're between them

    async def suggest_arming(self, now: float) -> None:
        """A nudge to the phones to arm, once nothing's moved for a while (once per quiet spell)."""
        minutes, hours = self.opt("arm_hint_minutes"), self.opt("arm_hint_hours")
        if not minutes or not self.state.get("token"):
            return
        if hours and not self.in_hours(now, hours):
            return
        moved = max(self.moved_at, self.state.get("disarmed_at") or 0)
        # A lie-in isn't an empty house: quiet only counts from the start of the hours.
        since = max(moved, (self.clock(now, hours[0]) - timedelta(days=1)).timestamp()) if hours else moved
        if now - since < minutes * 60 or self.state.get("hinted_for") == since:
            return
        if self.someone_still(now, downstairs=False):
            return
        self.state["hinted_for"] = since
        self.save()
        phones = ""
        p = ((self.hub.get("presence") if self.hub else None) or {}).get("data") or {}
        if p.get("tracked") and p.get("ok"):
            home = [x["name"] for x in p.get("people", []) if x.get("home")]
            phones = f" {' and '.join(home)}'s phone{'s are' if len(home) > 1 else ' is'} still on the home Wi-Fi." if home else " No one's phone is on the home Wi-Fi."
        log.info("security: nothing has moved since %s: suggesting arming", self.hhmm(since))
        await self.notify(
            "Nobody home? Arm the house",
            f"Nothing has moved in the house since {f'before {self.hhmm(since)}' if since > moved else f'{self.hhmm(since)} ({int((now - since) // 60)} minutes)'}.{phones} Tap to arm it from the phone page.",
            priority=3, tags=["house"], click=False, click_url=self.settings.get("phone_url") or f"{self.tag_url().rsplit('/tag/', 1)[0]}/phone",
        )

    async def night_by_itself(self, now: float) -> None:
        """Night mode on from `night_auto`, once downstairs has been quiet a while; once a night."""
        start, end = self.opt("night_auto"), self.opt("night_until")
        if not start:
            return
        ends = self.clock(now, end)  # the next 06:00
        began = self.clock(now, start) - timedelta(days=1)  # the last 00:30
        if began <= ends - timedelta(days=1):
            return  # 06:00 has come since 00:30: not night
        local = datetime.fromtimestamp(now, self.tz)
        if self.state.get("night_done") == ends.date().isoformat():
            return  # already on (and maybe disarmed) tonight
        why = self.downstairs_busy(now)
        if why:
            if self.state.get("night_waiting") != why.split(" at ")[0]:
                self.state["night_waiting"] = why.split(" at ")[0]
                log.info("security: night mode waits: %s", why)
            return
        self.state.pop("night_waiting", None)
        quiet = self.opt("night_quiet_minutes")
        await self.arm(f"by itself at {local:%H:%M}, nothing having moved downstairs for {quiet} minutes", night=True, auto=True)

    def public(self) -> dict[str, Any]:
        s = self.state
        now = time.time()
        return {
            "armed": self.armed,
            "night": self.night,
            "night_ends": s.get("night_ends") if self.night else None,
            "since": s.get("armed_at") if self.armed else s.get("disarmed_at"),
            "leaving": self.armed and now < s.get("armed_until", 0),
            "armed_until": s.get("armed_until") if self.armed else None,
            "pending": s.get("pending") if self.armed else None,
            "siren": self.siren_card(),
            "events": s.get("events", [])[:20],
            "night_time": self.night_time(now),
        }

    def note(self, t: float, kind: str, text: str, **more: Any) -> None:
        entry = {"t": t, "kind": kind, "text": text, **more}
        log.info("security: %s", text)
        self.state["events"] = ([entry] + self.state.get("events", []))[:50]
        EVENTS_LOG.parent.mkdir(parents=True, exist_ok=True)
        with EVENTS_LOG.open("a") as f:
            f.write(json.dumps(entry) + "\n")

    def save(self) -> None:
        save_private_json(STATE_PATH, self.state)

    def hhmm(self, t: float) -> str:
        return datetime.fromtimestamp(t, self.tz).strftime("%H:%M")


# --- the tag's page (no admin password: the secret in the address is the key) ---------------


def _security(request: Request) -> Security:
    s = request.app.state.hub.providers.get("security")
    if s is None:
        raise HTTPException(404, "Away mode isn't enabled in config.yaml")
    return s


def _check(s: Security, token: str) -> None:
    if not secrets.compare_digest(token.encode(), s.state["token"].encode()):
        raise HTTPException(404, "Not found")


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>House alarm</title>
<style>
:root {{ color-scheme: light dark; --bg: #f6f7f9; --ink: #111; --muted: #666; --on: #c62828; --off: #2e7d32; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg: #0d1117; --ink: #eee; --muted: #9aa; --on: #ef5350; --off: #66bb6a; }} }}
body {{ margin: 0; min-height: 100vh; display: grid; place-content: center; background: var(--bg); color: var(--ink);
  font: 18px/1.4 system-ui, sans-serif; text-align: center; padding: 16px; }}
h1 {{ font-size: 2.2rem; margin: 0 0 8px; color: {colour}; }}
p {{ color: var(--muted); margin: 0 0 24px; }}
button {{ font: inherit; font-size: 1.3rem; padding: 18px 40px; border-radius: 14px; border: 0; color: #fff;
  background: {button}; min-width: 240px; }}
</style></head><body>
<h1>{title}</h1><p>{detail}</p>
<form method="post" action="{action}"><button>{label}</button></form>
</body></html>"""


def _page(s: Security, token: str, note: str = "") -> HTMLResponse:
    now = time.time()
    if s.armed:
        leaving = now < s.state.get("armed_until", 0)
        detail = f"Movement counts from {s.hhmm(s.state['armed_until'])}: time to leave." if leaving else f"Since {s.hhmm(s.state['armed_at'])}."
        if s.state.get("pending"):
            detail = f"Movement on the {html.escape(s.state['pending']['source'])}: the alarm sounds at {s.hhmm(s.state['pending']['alarm_at'])}."
        body = PAGE.format(title="House armed", detail=note + detail, colour="var(--on)", button="var(--off)", action=f"/tag/{token}/disarm", label="Disarm")
    else:
        body = PAGE.format(title="House disarmed", detail=note + "Cameras back to normal.", colour="var(--off)", button="var(--on)", action=f"/tag/{token}/arm", label="Arm")
    return HTMLResponse(body, headers={"Cache-Control": "no-store"})


@router.get("/tag/{token}", response_class=HTMLResponse)
async def tag(token: str, request: Request, view: bool = False):
    """Scanning the tag: arms the house if it isn't armed; if it is, offers Disarm.
    `?view=1` (from a phone alert) only shows the page."""
    s = _security(request)
    _check(s, token)
    if not s.armed and not view:
        await s.arm("with the front door tag")
        return _page(s, token, "Armed. ")
    return _page(s, token)


@router.post("/tag/{token}/{action}", response_class=HTMLResponse)
async def tag_action(token: str, action: str, request: Request):
    s = _security(request)
    _check(s, token)
    if action == "disarm":
        await s.disarm("with the front door tag")
    elif action == "arm":
        await s.arm("with the front door tag")
    else:
        raise HTTPException(404, "Not found")
    return _page(s, token)


# --- admin -------------------------------------------------------------------------------------


class ModeBody(BaseModel):
    armed: bool
    night: bool = False


@router.get("/api/security", dependencies=admin)
def details(request: Request):
    s = _security(request)
    return {
        **s.public(),
        "tag_url": s.tag_url(request),
        "phones": bool(s.settings.get("ntfy_topic")),
        "ntfy_topic": s.settings.get("ntfy_topic"),
        "alarm_on": s.settings.get("alarm_on") or [],
    }


@router.put("/api/security", dependencies=admin)
async def set_mode(body: ModeBody, request: Request):
    s = _security(request)
    where = "from the phone page" if request.headers.get("x-phone") else "on the admin page"
    if body.armed and s.armed and s.night != body.night:
        await s.disarm(where)  # from one mode to the other
    await (s.arm(where, night=body.night) if body.armed else s.disarm(where))
    return s.public()


@router.post("/api/security/test/{what}", dependencies=admin)
async def test(what: str, request: Request):
    s = _security(request)
    if what == "phones":
        ok = await s.notify("Test alert", "This is how the house alarm's alerts will look.", priority=4, tags=["bell"])
    elif what == "alarm":
        ok = await s.sound("This is a test of the house alarm.")
    elif what == "lights":
        if not s.settings.get("alarm_lights") or s.armed:
            raise HTTPException(409, "No alarm_lights in config.yaml" if not s.settings.get("alarm_lights") else "Not while the house is armed")
        await s.alarm_lights(True)

        async def back() -> None:
            await asyncio.sleep(10)
            await s.alarm_lights(False)

        s._lights_test = asyncio.get_running_loop().create_task(back())  # kept, so it isn't collected
        ok = True
    else:
        raise HTTPException(404, "phones, alarm or lights")
    if not ok:
        raise HTTPException(502, "It didn't go: check ntfy_topic / alarm_on in config.yaml and the log")
    return {"ok": True}


@router.post("/api/security/new-tag", dependencies=admin)
def new_tag(request: Request):
    """A new secret for the tag's address (the old tags stop working)."""
    s = _security(request)
    s.state["token"] = secrets.token_urlsafe(24)
    s.save()
    return {"tag_url": s.tag_url(request)}
