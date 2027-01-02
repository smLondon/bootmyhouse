"""Things that need someone's attention, as banners on the Today and House screens. Nothing
shows while all's well.

Worked out every 30 seconds from the other providers' latest data:
  - the alarm sounding, or about to
  - everyone out and the house not armed (after a quarter of an hour), or lamps left on
  - a lamp not answering, a motion or temperature sensor gone quiet, the thermostat offline
  - low batteries: the doorbell, the sensors
  - a damp room (70%+), or one with its own limits over them (the bathroom: 75%, until it's under 65%)
  - the heating on for an hour but no room warming: the boiler's lost pressure, probably
  - the dishwasher finished (to empty), or its tablets, salt or rinse aid running low
  - a service failing for a while (Hive, Ring, Blink, Zigbee, ...)
  - the Pi off the home Wi-Fi (so who's home isn't known)
  - the Pi itself struggling: short of memory for 5 minutes (on 21 Nov 2026 it froze for minutes
    at a time), under-voltage, its disk nearly full, or Mosquitto, Zigbee2MQTT or Tailscale stopped
    for a few minutes. These go to the phones too (ntfy, as the alarm's do), at most every 6 hours each.

Each is {id, level: critical | warning | info, icon, title, detail}, most urgent first.

Each also goes in the logbook (category "warnings"), so the phone page, the car and the bedside
display show it as it happens: a line when it starts ("WARNING: Bathroom humidity 82%: open the
window") and one when it's gone ("Bathroom humidity back down"). One that comes back within the
hour isn't logged again (nor is its going), so a room hovering round its limit doesn't fill the
log. Those that write their own lines aren't logged twice: the alarm, the boiler, the doorbell's
presses, a finished wash, the washing on the line.
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import Any

from ..core import boiler, boilercam, logbook, system
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

LOW_BATTERY = 20  # %
DAMP = 70  # % humidity: a banner (the House screen marks 65%+ in the room)
FAILING_FOR = 30 * 60  # a service failing this long shows
WATCHED = {
    "hive": "Hive (the heating)",
    "ring": "Ring (the doorbell)",
    "blink": "Blink (the cameras)",
    "zigbee": "The Zigbee sensors",
    "lights": "The lamps",
    "presence": "Who's home",
    "security": "Away mode",
    "spotify": "Spotify",
    "weather": "The weather",
    "calendar": "The calendars",
}
ORDER = {"critical": 0, "warning": 1, "info": 2}

# The Pi itself
LOW_MEMORY = 100  # MB free...
LOW_MEMORY_FOR = 5 * 60  # ...for this long
DISK_FULL = 90  # % of its disk used
SERVICES = {"mosquitto": "Mosquitto (the sensors' messages)", "zigbee2mqtt": "Zigbee2MQTT (the sensors)", "tailscaled": "Tailscale (the phones away from home)"}
SERVICE_DOWN_FOR = 3 * 60  # seconds stopped (a restart takes seconds)
PUSH_AGAIN = 6 * 3600  # seconds before the phones hear about the same problem again

# The boiler losing pressure: the thermostat calls for heat, the boiler doesn't fire, and the rooms
# stay as they were (on 16 Nov 2026 the dining room even cooled 0.4° in 1½ hours "heating").
# Normally the thermostat's up 0.4° or more within the hour and the rooms with radiators 1-2°.
COLD_CALL_AFTER = 60 * 60  # seconds the heating's been calling for heat
COLD_CALL_RISE = 0.4  # °C: no thermometer up this much since it started -> the warning
COLD_CALL_GAP = 0.5  # °C still to go to the set temperature (a call that's nearly done doesn't count)
BOILER_PATH = DATA_DIR / "boiler_watch.json"  # the current call, over a restart

# The logbook's lines
LOGGED_PATH = DATA_DIR / "alerts_logged.json"  # which are on, and when each was last logged, over a restart
LOG_AGAIN = 60 * 60  # seconds: one that starts again sooner isn't logged again
LOG_GRACE = 5 * 60  # seconds after the dashboard starts: nothing's "gone" yet (the other providers are still loading)
LOGGED_ELSEWHERE = ("alarm", "boiler", "doorbell-push", "done:", "washing:")  # these write their own lines
LOG_PREFIX = {"critical": "ALERT: ", "warning": "WARNING: ", "info": "Note: "}


@register
class Alerts(Provider):
    id = "alerts"
    refresh = timedelta(seconds=30)
    steamy: set[str] = set()  # rooms with their own humidity limits now over them (until they're below `dry`)

    def started_at(self) -> float:
        if not hasattr(self, "_started"):
            self._started = time.time()
        return self._started

    def d(self, pid: str) -> dict[str, Any]:
        return ((self.hub.get(pid) or {}).get("data")) or {}

    async def fetch(self) -> dict[str, Any]:
        now = time.time()
        started = self.started_at()
        out: list[dict[str, Any]] = []

        def add(id: str, level: str, icon: str, title: str, detail: str = "") -> None:
            out.append({"id": id, "level": level, "icon": icon, "title": title, "detail": detail})

        # The alarm
        sec = self.d("security")
        if sec.get("pending"):
            p = sec["pending"]
            sounding = now >= (p.get("alarm_at") or now)
            add("alarm", "critical", "siren", "The alarm is sounding" if sounding else "Movement while the house is armed", f"{p.get('source', 'Movement')}: disarm on the phone or with the tag")
        presence = self.d("presence")
        if presence and not presence.get("ok", True):
            add("presence-off", "warning", "wifi-off", "The Pi is off the home Wi-Fi", "Who's home isn't known until it's back")

        # Devices
        for r in self.d("lights").get("rooms") or []:
            for l in r.get("lamps") or []:
                if l.get("error"):
                    add(f"lamp:{l['name']}", "warning", "lamp-off", f"{l['name']} isn't answering", "Is it plugged in, and the Wi-Fi up?")
            if r.get("sensor_quiet_since"):
                add(f"motion:{r['name']}", "warning", "sensor", f"The {r['name']} motion sensor has gone quiet", "Its battery, probably")
            b = r.get("sensor_battery")
            if b is not None and b < LOW_BATTERY:
                add(f"motionbat:{r['name']}", "warning", "battery", f"{r['name']} motion sensor battery {round(b)}%", "Replace it soon")
        z = self.d("zigbee")
        for r in z.get("rooms") or []:
            if r.get("stale"):
                add(f"temp:{r['name']}", "warning", "sensor", f"The {r['name']} sensor has gone quiet", "Its battery, probably")
            elif "damp" in r and r.get("humidity") is not None:
                # A room with its own limits (the bathroom): on at `damp`, off once it's below `dry`
                # (so it doesn't come and go as a steamy room hovers around the limit).
                h, key = r["humidity"], f"steamy:{r['name']}"
                if h >= r["damp"] or (key in self.steamy and h >= r.get("dry", r["damp"])):
                    self.steamy.add(key)
                    add(key, "warning", "droplets", f"{r['name']} humidity {round(h)}%: open the window", f"Until it's under {r.get('dry', r['damp'])}%, or mould grows")
                else:
                    self.steamy.discard(key)
            elif r.get("humidity") is not None and r["humidity"] >= DAMP:
                add(f"damp:{r['name']}", "info", "droplets", f"{r['name']} is damp ({round(r['humidity'])}%)", "Open a window for a while")
            b = r.get("battery")
            if b is not None and b < LOW_BATTERY:
                add(f"tempbat:{r['name']}", "warning", "battery", f"{r['name']} sensor battery {round(b)}%", "Replace it soon")
        for a in z.get("appliances") or []:
            icon = "dishwasher" if "dish" in a["name"].lower() else "washer"
            if a.get("state") == "finished":
                add(f"done:{a['name']}", "info", icon, f"{a['name']} finished", "Ready to empty")
            if a.get("battery") is not None and a["battery"] < LOW_BATTERY:
                add(f"appbat:{a['name']}", "warning", "battery", f"{a['name']} sensor battery {round(a['battery'])}%", "Replace it soon")
            s = a.get("supplies") or {}
            if s.get("low"):
                add(f"tablets:{a['name']}", "info", "dishwasher", f"{a['name']} tablets running low", f"{s.get('tablets')} left" if s.get("tablets") is not None else "")
            for due in s.get("due") or []:
                add(f"{due}:{a['name']}", "info", "dishwasher", f"{a['name']}: {'salt' if due == 'salt' else 'rinse aid'} due", "Top it up, then tap it on the phone page")
        for zone in self.d("hive").get("zones") or []:
            if zone.get("online") is False:
                add(f"thermostat:{zone['name']}", "warning", "wifi-off", "The thermostat is offline", "Check the Hive hub")
        for a in self.d("rain").get("alerts") or []:  # bring the washing in; after a wash, hang it out or not
            add(a["id"], a["level"], a["icon"], a["title"], a["detail"])
        cold = self.boiler_check(now)
        if cold:
            add("boiler", "critical", "flame-off", "The heating's on but the house isn't warming", cold)
        try:  # the boiler camera in the loft (core/boilercam.py): the pressure itself, and the camera's battery
            for a in boilercam.alerts(self.hub):
                add(*a)
        except Exception as e:
            log.warning("alerts: boiler camera: %s", e)
        for b in self.d("ring").get("doorbells") or []:
            if b.get("battery") is not None and b["battery"] < LOW_BATTERY:
                add("doorbell-battery", "warning", "battery", f"Doorbell battery {b['battery']}%", "Charge it")
        reset = self.d("ring").get("push_reset")
        if reset:
            add("doorbell-push", "warning", "shield", "Doorbell alerts are coming through late",
                f"Ring's live alerts aren't arriving, so they're picked up from its history every 15 minutes; reconnected at {time.strftime('%H:%M', time.localtime(reset['at']))}")

        for a in self.pi_checks(now):
            add(*a)

        # Services failing for a while
        for pid, label in WATCHED.items():
            e = self.hub.get(pid)
            if not e or not e.get("error"):
                continue
            since = e.get("updated_at") or started
            if now - since > FAILING_FOR:
                add(f"failing:{pid}", "warning", "cloud-off", f"{label} not working", e["error"][:90])

        out.sort(key=lambda a: ORDER[a["level"]])
        self.log_changes(out, now, started)
        await self.push_pi_alerts(out, now)
        return {"alerts": out}

    def log_changes(self, alerts: list[dict[str, Any]], now: float, started: float) -> None:
        """A logbook line for each alert that's started, and each that's gone (see the top)."""
        if not hasattr(self, "_logged"):
            self._logged: dict[str, dict[str, Any]] = load_json(LOGGED_PATH) or {}
        st, changed = self._logged, False
        current = {a["id"]: a for a in alerts if not a["id"].startswith(LOGGED_ELSEWHERE)}
        for id, a in current.items():
            s = st.setdefault(id, {})
            if s.get("on"):
                continue
            s.update(on=True, said=False)
            if now - s.get("at", 0) >= LOG_AGAIN:
                logbook.record("warnings", LOG_PREFIX.get(a["level"], "") + a["title"], "siren" if a["level"] == "critical" else "warn")
                s.update(said=True, at=now, title=a["title"])
            changed = True
        if now - started >= LOG_GRACE:
            for id, s in st.items():
                if s.get("on") and id not in current:
                    if s.get("said"):
                        logbook.record("warnings", gone_words(id, s.get("title", "")), "ok")
                    s.update(on=False, said=False)
                    changed = True
        for id in [k for k, s in st.items() if not s.get("on") and now - s.get("at", 0) >= LOG_AGAIN]:
            del st[id]  # gone, and long enough ago that it would be logged afresh
            changed = True
        if changed:
            try:
                save_private_json(LOGGED_PATH, st)
            except OSError:
                pass

    def pi_checks(self, now: float) -> list[tuple[str, str, str, str, str]]:
        """The machine running the dashboard: (id, level, icon, title, detail) for each problem."""
        found = []
        y = system.stats()
        mem = y["memory"]
        if mem.get("available") is not None and system.low_memory_for(LOW_MEMORY) >= LOW_MEMORY_FOR:
            found.append(("pi:memory", "warning", "cpu", f"The Pi is short of memory ({mem['available']} MB free)",
                          "It may freeze for minutes at a time: see The Pi on the admin page"))
        if "Under-voltage" in ((y.get("throttled") or {}).get("now") or []):
            found.append(("pi:power", "warning", "cpu", "The Pi isn't getting enough power", "Under-voltage: check its charger and cable"))
        d = y["disk"]
        if d["total"] and d["used"] / d["total"] * 100 >= DISK_FULL:
            found.append(("pi:disk", "warning", "cpu", f"The Pi's disk is {round(d['used'] / d['total'] * 100)}% full", "See The Pi on the admin page"))
        down = getattr(self, "_down", {})
        self._down = {}
        for name, running in system.services(list(SERVICES)).items():
            if running:
                continue
            self._down[name] = down.get(name, now)
            if now - self._down[name] >= SERVICE_DOWN_FOR:
                found.append((f"pi:{name}", "warning", "cpu", f"{SERVICES[name]} has stopped", "It usually restarts by itself: if not, restart the Pi"))
        return found

    async def push_pi_alerts(self, alerts: list[dict[str, Any]], now: float) -> None:
        """The Pi's problems to the phones too: when one starts, and again if it's still there 6 hours on."""
        pushed = getattr(self, "_pushed", {})
        current = {a["id"]: a for a in alerts if a["id"].startswith("pi:")}
        self._pushed = {k: v for k, v in pushed.items() if k in current}  # a problem gone: the next one is news
        security = self.hub.providers.get("security")
        if security is None:
            return
        for id, a in current.items():
            if now - self._pushed.get(id, 0) < PUSH_AGAIN:
                continue
            self._pushed[id] = now
            await security.notify(a["title"], a["detail"], priority=4, tags=["warning"], click=False)

    def thermometers(self) -> dict[str, float]:
        """Every temperature indoors now: the thermostat(s) and the Zigbee room sensors."""
        out: dict[str, float] = {}
        for z in self.d("hive").get("zones") or []:
            if z.get("online") is not False and z.get("current") is not None:
                out[f"zone:{z['name']}"] = float(z["current"])
        for r in self.d("zigbee").get("rooms") or []:
            if not r.get("stale") and r.get("temperature") is not None and r.get("heating", True):
                out[f"room:{r['name']}"] = float(r["temperature"])
        return out

    def boiler_check(self, now: float) -> str | None:
        """The detail line while the heating's been calling for heat an hour and nothing's warmer, else None."""
        if not hasattr(self, "call"):
            self.call: dict[str, Any] | None = load_json(BOILER_PATH) or None
        zones = [z for z in self.d("hive").get("zones") or [] if z.get("online") is not False]
        calling = [z for z in zones if z.get("heating") and z.get("target") is not None and z.get("current") is not None]
        if not zones:
            return self.call.get("detail") if self.call and self.call.get("warned") else None  # Hive not answering: keep as it was
        temps = self.thermometers()
        call = self.call
        if not calling or (call and now - call.get("seen", now) > 20 * 60):  # stopped (or a long gap in the readings)
            if call and call.get("warned"):
                logbook.record("heating", "The heating's stopped calling for heat (the not-warming warning's gone)", "flame-off")
            self._set_call(None)
            if not calling:
                return None
            call = None
        if call is None:
            call = {"start": now, "low": temps, "warned": False}
        call["seen"] = now
        for k, v in temps.items():  # the lowest each thermometer's been since the heating came on
            call["low"][k] = min(v, call["low"].get(k, v))
        rise = max((v - call["low"][k] for k, v in temps.items() if k in call["low"]), default=0.0)
        z = calling[0]
        gap = z["target"] - z["current"]
        minutes = int((now - call["start"]) / 60)
        if call.get("warned") and rise >= COLD_CALL_RISE:
            logbook.record("heating", f"The house is warming again (up {rise:.1f}°)", "flame")
            call["warned"] = False
            call["cleared"] = True
        elif not call.get("warned") and not call.get("cleared") and now - call["start"] >= COLD_CALL_AFTER and rise < COLD_CALL_RISE and gap >= COLD_CALL_GAP:
            call["warned"] = True
            since = boiler.words()
            logbook.record("heating", f"Heating on for {minutes} min but no room warmer (up {max(rise, 0):.1f}°): the boiler's pressure?" + (f" {since[0].upper()}{since[1:]}." if since else ""), "flame-off")
        if call.get("warned"):
            took = f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"
            since = boiler.words()  # how long the last top-up's lasted, to compare (core/boiler.py)
            call["detail"] = f"On {took}, set to {z['target']:g}°, rooms up {max(rise, 0):.1f}°. Check the boiler's pressure gauge (top up to 1-1.5 bar)" + (f". {since[0].upper()}{since[1:]}" if since else "")
        self._set_call(call)
        return call.get("detail") if call.get("warned") else None

    def _set_call(self, call: dict[str, Any] | None) -> None:
        self.call = call
        try:
            if call is None:
                BOILER_PATH.unlink(missing_ok=True)
            elif now_due(call):
                save_private_json(BOILER_PATH, call)
        except OSError:
            pass


def now_due(call: dict[str, Any]) -> bool:
    """Save the call at most every 5 minutes (and whenever it warns or clears)."""
    t = time.time()
    if t - call.get("_saved", 0) >= 300 or call.get("warned") != call.get("_saved_warned"):
        call["_saved"] = t
        call["_saved_warned"] = call.get("warned")
        return True
    return False


def gone_words(id: str, title: str) -> str:
    """The logbook's line when an alert's gone, e.g. "The Kitchen sensor is back"."""
    kind, _, name = id.partition(":")
    if kind in ("steamy", "damp"):
        return f"{name} humidity back down"
    if kind == "lamp":
        return f"{name} is answering again"
    if kind == "motion":
        return f"The {name} motion sensor is back"
    if kind == "temp":
        return f"The {name} sensor is back"
    if kind == "thermostat":
        return "The thermostat is back online"
    if kind == "presence-off":
        return "The Pi is back on the home Wi-Fi"
    if kind == "failing":
        return f"{WATCHED.get(name, name)} working again"
    if kind in ("motionbat", "tempbat", "appbat", "doorbell-battery"):
        return f"Battery OK again: {title.rsplit(' ', 1)[0]}"  # "Kitchen motion sensor battery"
    return f"Cleared: {title}"
