"""Zigbee devices through Zigbee2MQTT: room temperature and humidity
sensors for the Home screen, and smart plugs that tell when an appliance
(dishwasher, washing machine) is running and when it's finished.

Zigbee2MQTT runs on the Pi as its own service, with the USB dongle, and
reports every device's readings through the Mosquitto MQTT broker; setup is
deploy/zigbee/setup.sh. This listens to those reports. Devices are paired
and named on the admin page (Zigbee devices): a sensor's name is the room
it's in, and `rooms:` lists them in order for the Home screen.

An appliance is tracked from the power its plug measures:
- running once it draws `start_watts` or more for `start_minutes`,
- finished once it's drawn under `end_watts` for `end_minutes` (long enough
  for the quiet spells in a cycle: a dishwasher's drying, a washer soaking),
- and shown as finished for `finished_hours`, unless a new cycle starts.
Each cycle (start, end, kWh, cost) is logged to data/energy/appliances.jsonl.

An appliance with a vibration sensor stuck on it instead (`vibration:` the sensor's name; a
washing machine or tumble dryer) is tracked from the sensor's reports of shaking:
- running once it's shaken on and off for `start_minutes` (a burst of reports, no gap of more
  than `burst_gap_minutes` between them: a door shut or a bump is only a moment), and dated from
  the earliest shake in the `lead_minutes` before that burst (a wash's gentle first part may give
  only a shake or two the sensor feels),
- finished once it's been still for `end_minutes` (a washer pauses while it soaks or drains),
- and finished for `finished_hours`, as with a plug. There's no power, so no kWh or cost.
Sensors differ in what they send: `vibration: true` (Tuya, Third Reality), `action: vibration`
or `tilt` (Aqara), or `moving: true`; any of them counts.

With `supplies: true` (a dishwasher), it also counts what each cycle uses:
one tablet per cycle, from the count set on the admin page, and cycles since
the salt and rinse aid were topped up (pressed on the admin page). It warns
on the Home screen when tablets run low (`low_tablets`) or the salt or rinse
aid is due (`salt_every`, `rinse_aid_every` cycles: rough guides, as it
depends on the water and the machine; its own warning lights know best).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..core import health, voicemonkey
from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

STATE_PATH = DATA_DIR / "zigbee.json"  # appliance cycles in progress and the last readings, across restarts
CYCLES_LOG = DATA_DIR / "energy" / "appliances.jsonl"
STALE = 3 * 3600  # a sensor not heard from for this long is shown as out of date
LOW_BATTERY = 20  # %
APPLIANCE_DEFAULTS = {
    "start_watts": 8,  # a dishwasher filling draws ~10 W; standby ~3.5 W
    "start_minutes": 2,
    "end_watts": 5,
    "end_minutes": 15,
    "finished_hours": 3,
    "low_tablets": 5,
    "salt_every": 25,  # cycles; London's water is hard
    "rinse_aid_every": 40,
}
VIBRATION_DEFAULTS = {
    "start_minutes": 3,  # shaking on and off this long: a cycle, not a bump
    "burst_gap_minutes": 5,  # a gap longer than this between reports starts a new burst
    "end_minutes": 15,  # still this long: finished
    "lead_minutes": 0,  # a cycle is dated from the earliest shake this long before its burst
}
SHAKING_ACTIONS = {"vibration", "tilt", "drop"}
SUPPLIES = ("salt", "rinse_aid")
LOST = 6 * 3600  # a running appliance whose plug has said nothing for this long is given up on
PAIR_SECONDS = 240
IR_LEARN_SECONDS = 30  # to point the TV's own remote at the IR blaster and press the button
POLL_SECONDS = 30  # plugs are asked for their power this often: some (Sonoff S60) only report when asked

router = APIRouter(prefix="/api/zigbee", tags=["zigbee"])


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


@register
class Zigbee(Provider):
    id = "zigbee"
    refresh = timedelta(minutes=1)  # also when a reading changes what's shown
    router = router

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.state: dict[str, Any] = load_json(STATE_PATH) or {}
        self.state.setdefault("appliances", {})
        # Friendly name -> latest payload, with "_at". Kept across restarts: sensors only
        # report when a reading changes, which can be an hour apart.
        self.readings: dict[str, dict[str, Any]] = self.state.setdefault("readings", {})
        self.devices: list[dict[str, Any]] = []  # Zigbee2MQTT's device list
        self.bridge: dict[str, Any] = {"state": None, "permit_join_until": None}
        self.availability: dict[str, str] = {}  # device -> online/offline, as Zigbee2MQTT last said
        self.client: Any = None
        self.connected = False
        self._shown: Any = None
        # IR blasters (a Tuya ZS06 / ZG-IR01): {device: {button: code}}, learned on the admin page
        self.ir_codes: dict[str, dict[str, str]] = self.state.setdefault("ir_codes", {})
        self.ir_learning: dict[str, Any] | None = None  # {device, button, until}

    @property
    def base(self) -> str:
        return str(self.settings.get("base_topic", "zigbee2mqtt"))

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.config.location.get("timezone", "Europe/London"))

    def appliances(self) -> list[dict[str, Any]]:
        out = []
        for a in self.settings.get("appliances") or []:
            if a.get("plug"):
                out.append(APPLIANCE_DEFAULTS | a)
            elif a.get("vibration"):
                out.append(APPLIANCE_DEFAULTS | VIBRATION_DEFAULTS | a)
        return out

    # --- MQTT -------------------------------------------------------------------

    async def start(self) -> None:
        """Stay subscribed to Zigbee2MQTT's reports, reconnecting if the
        broker restarts or isn't up yet."""
        try:
            import aiomqtt
        except ImportError:
            log.warning("zigbee: the aiomqtt library isn't installed; run deploy/zigbee/setup.sh")
            return

        host, _, port = str(self.settings.get("mqtt", "localhost:1883")).partition(":")
        delay = 5
        while True:
            try:
                async with aiomqtt.Client(host, int(port or 1883), identifier="family-dashboard") as client:
                    self.client, self.connected, delay = client, True, 5
                    await client.subscribe(f"{self.base}/#")
                    log.info("zigbee: listening to %s on %s", self.base, host)
                    poll = asyncio.create_task(self.poll_plugs())
                    try:
                        async for message in client.messages:
                            self.on_message(message.topic.value, message.payload, bool(message.retain))
                    finally:
                        poll.cancel()
            except aiomqtt.MqttError as e:
                log.warning("zigbee: MQTT connection to %s: %s; trying again in %d s", host, e, delay)
            except Exception:
                log.exception("zigbee: listener failed")
            self.client, self.connected = None, False
            await asyncio.sleep(delay)
            delay = min(delay * 2, 300)

    def is_presence_sensor(self, name: str) -> bool:
        """Zigbee2MQTT's model for the device says presence (a bed strap, radar): not an alarm trigger."""
        for d in self.devices:
            if d.get("friendly_name") == name:
                model = str((d.get("definition") or {}).get("model") or "").lower()
                return "presence" in model or "bed" in model
        return False

    def on_message(self, topic: str, payload: bytes | bytearray | Any, retained: bool = False) -> None:
        """A message from Zigbee2MQTT. `retained`: the broker's copy of a device's last
        message, sent again on (re)connecting, so old news: it keeps the time it was
        first heard and isn't movement now."""
        sub = topic.removeprefix(self.base + "/")
        try:
            body = json.loads(payload) if payload else None
        except (ValueError, TypeError):
            body = payload.decode(errors="replace") if isinstance(payload, (bytes, bytearray)) else None
        if sub == "bridge/devices" and isinstance(body, list):
            self.devices = body
        elif sub == "bridge/state":
            self.bridge["state"] = body.get("state") if isinstance(body, dict) else body
        elif sub == "bridge/info" and isinstance(body, dict):
            self.bridge["permit_join_until"] = body.get("permit_join_end") / 1000 if body.get("permit_join_end") else None
            self.bridge["version"] = body.get("version")
            self.bridge["coordinator"] = (body.get("coordinator") or {}).get("type")
        elif sub == "bridge/event" and isinstance(body, dict):
            # A device dropping off and rejoining, for the health log (the daily triage).
            name = (body.get("data") or {}).get("friendly_name")
            if not retained and name and body.get("type") in ("device_announce", "device_leave", "device_joined"):
                health.record("zigbee", event=body["type"], device=name)
        elif sub.endswith("/availability") and not sub.startswith("bridge/"):
            # Only sent if availability is turned on in Zigbee2MQTT.
            dev, state = sub.removesuffix("/availability"), body.get("state") if isinstance(body, dict) else body
            if state in ("online", "offline"):
                if not retained and self.availability.get(dev, state) != state:
                    health.record("zigbee", event=state, device=dev)
                self.availability[dev] = state
        elif sub.startswith("bridge/") or "/" in sub or not isinstance(body, dict):
            return  # requests, responses, logs, or a device's /set and /availability topics
        else:
            prev = self.readings.get(sub, {})
            # A presence sensor (mmWave, the ZG-204ZP...) says `presence`; the lamps treat it as occupancy.
            # A bed strap (Tuya TS0601_bed_presence_sensor) says `occupancy`, but it's presence too.
            presence_only = ("occupancy" not in body and isinstance(body.get("presence"), bool)) or self.is_presence_sensor(sub)
            if presence_only and "occupancy" not in body and isinstance(body.get("presence"), bool):
                body["occupancy"] = body["presence"]
            body["_at"] = prev.get("_at", time.time()) if retained else time.time()
            self.ir_learned(sub, body, retained)
            was = prev.get("occupancy")
            self.readings[sub] = body
            if retained:
                return
            # A motion sensor sees someone (a presence sensor isn't an alarm trigger: radar sees fans and curtains)
            if body.get("occupancy") is True and was is not True and not presence_only:
                away = self.hub.providers.get("security") if self.hub else None
                if away:
                    asyncio.get_running_loop().create_task(away.on_motion("zigbee", sub, body["_at"]))
            # Lamps that come on with movement; a presence sensor stays "someone here" for hours,
            # so each report while they're there goes too (it may have got dark since they sat down).
            still_there = presence_only and body.get("occupancy") is True
            if "occupancy" in body and (body["occupancy"] != was or still_there):
                lights = self.hub.providers.get("lights") if self.hub else None
                if lights:
                    asyncio.get_running_loop().create_task(lights.on_motion(sub, body))
            # A button: `action` says how it was pressed (empty in the report after)
            if isinstance(body.get("action"), str) and body["action"]:
                lights = self.hub.providers.get("lights") if self.hub else None
                if lights:
                    asyncio.get_running_loop().create_task(lights.on_button(sub, body["action"]))
            for a in self.appliances():
                if a.get("plug") == sub:
                    self.track(a, body)
                elif a.get("vibration") == sub:
                    self.track_shaking(a, body)
        if self.shown() != self._shown:
            self.request_refresh()  # only when the screen would change, not for every report

    async def poll_plugs(self) -> None:
        """Ask each appliance's plug for its power, regularly; the answer
        arrives as an ordinary report."""
        while True:
            for a in self.appliances():
                if not a.get("plug"):
                    continue
                try:
                    await self.publish(f"{a['plug']}/get", {"power": ""})
                except Exception as e:
                    log.debug("zigbee: couldn't ask %s for its power: %s", a["plug"], e)
            await asyncio.sleep(POLL_SECONDS)

    async def publish(self, sub: str, body: dict[str, Any]) -> None:
        if self.client is None:
            raise RuntimeError("Not connected to Zigbee2MQTT's MQTT broker")
        await self.client.publish(f"{self.base}/{sub}", json.dumps(body))

    # --- IR blasters --------------------------------------------------------------
    # One learns a button from the TV's own remote (point the remote at it and press, after
    # "learn" (POST /api/zigbee/ir/.../learn/power)), then sends it. The TVs it switches only know "power", which
    # turns them on or off, so whoever sends it checks first whether the TV's on (lights.py:
    # by its Chromecast, powered from the TV's USB port).

    async def learn_ir(self, device: str, button: str) -> None:
        # Zigbee2MQTT keeps the last learned code in the device's state and repeats it with every
        # report (a temperature, say), so only a different one is news.
        old = (self.readings.get(device) or {}).get("learned_ir_code")
        self.ir_learning = {"device": device, "button": button, "until": time.time() + IR_LEARN_SECONDS, "old": old}
        await self.publish(f"{device}/set", {"learn_ir_code": "ON"})

    def ir_learned(self, device: str, body: dict[str, Any], retained: bool) -> None:
        l = self.ir_learning
        code = body.get("learned_ir_code")
        if retained or not l or l["device"] != device or not code or code == l.get("old") or time.time() > l["until"]:
            return
        self.ir_codes.setdefault(device, {})[l["button"]] = code
        self.ir_learning = None
        log.info("zigbee: learned %s's %r button", device, l["button"])
        save_private_json(STATE_PATH, self.state)

    async def send_ir(self, device: str, button: str) -> None:
        code = (self.ir_codes.get(device) or {}).get(button)
        if not code:
            raise RuntimeError(f"{device} hasn't learned the {button!r} button yet (POST /api/zigbee/ir/{device}/learn/{button})")
        await self.publish(f"{device}/set", {"ir_code_to_send": code})

    # --- appliances ---------------------------------------------------------------

    def track(self, a: dict[str, Any], reading: dict[str, Any]) -> None:
        """Move an appliance between idle, running and finished, from its
        plug's power reading (and the time, for the quiet stretches)."""
        now = reading.get("_at") or time.time()
        s = self.state["appliances"].setdefault(a["name"], {"state": "idle"})
        power, energy = _num(reading.get("power")), _num(reading.get("energy"))
        if power is not None:
            # Energy used this cycle, from the plug's own meter, or adding up power × time without one.
            if s["state"] == "running" and energy is None and s.get("power_at"):
                s["kwh"] = s.get("kwh", 0.0) + s["power"] * (now - s["power_at"]) / 3.6e6
            s["power"], s["power_at"] = power, now
            if power >= a["start_watts"]:
                s.setdefault("above_since", now)
                s.pop("below_since", None)
            else:
                s.setdefault("below_since", now)
                s.pop("above_since", None)
        if energy is not None:
            s["energy"] = energy
        self.step(a, s, now)

    def track_shaking(self, a: dict[str, Any], reading: dict[str, Any]) -> None:
        """A report from an appliance's vibration sensor: shaking, or not (a battery report, or
        the sensor going back to still)."""
        now = reading.get("_at") or time.time()
        s = self.state["appliances"].setdefault(a["name"], {"state": "idle"})
        s["sensor_at"] = now
        if reading.get("battery") is not None:
            s["battery"] = _num(reading.get("battery"))
        shaking = reading.get("vibration") is True or reading.get("moving") is True or str(reading.get("action") or "").lower() in SHAKING_ACTIONS
        if shaking:
            last = s.get("shake_at")
            if not last or now - last > a["burst_gap_minutes"] * 60:
                s["burst_since"] = now  # a new burst of shaking
            s["shake_at"] = now
            keep = now - (a["lead_minutes"] + a["burst_gap_minutes"]) * 60 - 3600
            s["shakes"] = [t for t in s.get("shakes") or [] if t >= keep][-200:] + [now]
        self.step(a, s, now)

    def step(self, a: dict[str, Any], s: dict[str, Any], now: float) -> None:
        if a.get("vibration"):
            self.step_shaking(a, s, now)
            return
        if s["state"] in ("idle", "finished"):
            if s.get("above_since") and now - s["above_since"] >= a["start_minutes"] * 60:
                s.update(state="running", since=s["above_since"], energy_start=s.get("energy"), kwh=0.0)
                log.info("zigbee: %s started", a["name"])
                if a.get("supplies"):
                    self.use_supplies(s)
            elif s["state"] == "finished" and now - s["since"] > a["finished_hours"] * 3600:
                s.update(state="idle", since=now)
        elif s["state"] == "running":
            # A plug reports when the power changes, so a quiet spell is timed from when it dropped.
            if s.get("below_since") and now - s["below_since"] >= a["end_minutes"] * 60:
                self.finish(a, s, s["below_since"])
            elif now - s.get("power_at", now) > LOST:
                s.update(state="idle", since=now)  # no word from the plug for hours: unplugged or out of range
                log.warning("zigbee: lost track of %s (its plug has gone quiet)", a["name"])

    def step_shaking(self, a: dict[str, Any], s: dict[str, Any], now: float) -> None:
        last, burst = s.get("shake_at"), s.get("burst_since")
        if s["state"] in ("idle", "finished"):
            if last and burst and last - burst >= a["start_minutes"] * 60 and now - last <= a["burst_gap_minutes"] * 60:
                began = min([t for t in s.get("shakes") or [] if burst - a["lead_minutes"] * 60 <= t <= burst], default=burst)
                s.update(state="running", since=began, kwh=None, energy_start=None)
                log.info("zigbee: %s started (shaking since %s, first felt %s)", a["name"], datetime.fromtimestamp(burst).strftime("%H:%M"), datetime.fromtimestamp(began).strftime("%H:%M"))
            elif s["state"] == "finished" and now - s["since"] > a["finished_hours"] * 3600:
                s.update(state="idle", since=now)
        elif s["state"] == "running" and last and now - last >= a["end_minutes"] * 60:
            self.finish(a, s, last)

    def use_supplies(self, s: dict[str, Any]) -> None:
        """A cycle has started: one tablet gone, and one more cycle on the salt and rinse aid."""
        sup = s.setdefault("supplies", {})
        if sup.get("tablets") is not None:
            sup["tablets"] = max(0, sup["tablets"] - 1)
        for k in SUPPLIES:
            if k in sup:
                sup[k]["cycles"] += 1

    def supplies(self, a: dict[str, Any], s: dict[str, Any]) -> dict[str, Any] | None:
        """What's left and what's due, for the screen."""
        if not a.get("supplies"):
            return None
        sup = s.get("supplies", {})
        tablets = sup.get("tablets")
        due = [k for k in SUPPLIES if k in sup and sup[k]["cycles"] >= a[f"{k}_every"]]
        return {
            "tablets": tablets,
            "low": tablets is not None and tablets <= a["low_tablets"],
            "due": due,  # "salt", "rinse_aid"
            "cycles": {k: sup[k]["cycles"] for k in SUPPLIES if k in sup},
        }

    def finish(self, a: dict[str, Any], s: dict[str, Any], at: float) -> None:
        kwh = s["energy"] - s["energy_start"] if s.get("energy") is not None and s.get("energy_start") is not None else s.get("kwh")
        rate = self.unit_rate()
        cycle = {
            "appliance": a["name"],
            "start": s["since"],
            "end": at,
            "minutes": round((at - s["since"]) / 60),
            "kwh": round(kwh, 3) if kwh is not None and kwh >= 0 else None,
            "pence": round(kwh * rate, 1) if kwh is not None and kwh >= 0 and rate else None,
            "tablets_left": s.get("supplies", {}).get("tablets") if a.get("supplies") else None,
        }
        s.update(state="finished", since=at, last=cycle)
        CYCLES_LOG.parent.mkdir(parents=True, exist_ok=True)
        with CYCLES_LOG.open("a") as f:
            f.write(json.dumps(cycle) + "\n")
        log.info("zigbee: %s finished after %d min (%s kWh)", a["name"], cycle["minutes"], cycle["kwh"])
        if a.get("announce", True):
            speech = f"The {a['name'].lower()} has finished."
            sup = self.supplies(a, s)
            if sup and sup["low"]:
                n = sup["tablets"]
                speech += " No tablets left." if n == 0 else f" Only {n} tablet{'' if n == 1 else 's'} left."
            if sup and sup["due"]:
                speech += f" Time to top up the {' and '.join(k.replace('_', ' ') for k in sup['due'])}."
            asyncio.get_running_loop().create_task(self.say(speech))

    def unit_rate(self) -> float | None:
        """Electricity's price now (pence per kWh), from Octopus."""
        entry = (self.hub.get("octopus") if self.hub else None) or {}
        fuel = next((f for f in (entry.get("data") or {}).get("fuels", []) if f.get("fuel") == "electricity"), None)
        return fuel.get("unit_rate") if fuel else None

    async def say(self, speech: str) -> None:
        token, devices = self.settings.get("token"), self.settings.get("announce_on") or []
        quiet = self.settings.get("quiet", ["22:00", "07:00"])
        now = datetime.now(self.tz)
        start, end = (int(t[:2]) * 60 + int(t[3:5]) for t in quiet)
        m = now.hour * 60 + now.minute
        if not token or not devices or (start <= m or m < end if start > end else start <= m < end):
            return
        for device in devices:
            try:
                await voicemonkey.announce(self.http, token, str(device), speech)
            except Exception as e:
                log.warning("zigbee: couldn't announce on %s: %s", device, e)

    # --- what's shown ---------------------------------------------------------------

    def rooms(self, now: float) -> list[dict[str, Any]]:
        """`rooms:` entries are a sensor's name (the room's name too), or
        {sensor, name, damp, dry, heating}: a sensor named otherwise, its own humidity warning
        (on at `damp` %, off again below `dry` %), and `heating: false` for a room whose warmth
        says nothing about the radiators (a bathroom: a shower warms it), so the boiler check
        leaves it out."""
        entries = self.settings.get("rooms") or sorted(n for n, r in self.readings.items() if "temperature" in r)
        out = []
        for e in entries:
            e = e if isinstance(e, dict) else {"sensor": e}
            r = self.readings.get(e["sensor"])
            if r is None:
                continue  # not heard from yet (or not paired)
            extra = {k: e[k] for k in ("damp", "dry", "heating") if k in e}
            out.append(
                extra
                | {
                    "name": e.get("name") or e["sensor"],
                    "temperature": _num(r.get("temperature")),
                    "humidity": _num(r.get("humidity")),
                    "battery": _num(r.get("battery")),
                    "at": r["_at"],
                    "stale": now - r["_at"] > STALE,
                }
            )
        return out

    def appliance_rows(self) -> list[dict[str, Any]]:
        out = []
        for a in self.appliances():
            s = self.state["appliances"].get(a["name"], {"state": "idle"})
            kwh = s["energy"] - s["energy_start"] if s["state"] == "running" and s.get("energy") is not None and s.get("energy_start") is not None else s.get("kwh")
            out.append(
                {
                    "name": a["name"],
                    "state": s["state"],
                    "since": s.get("since"),
                    "power": s.get("power"),
                    "kwh": round(kwh, 2) if s["state"] == "running" and kwh is not None else None,
                    "last": s.get("last"),
                    "seen": (a.get("plug") or a.get("vibration")) in self.readings,
                    "kind": "plug" if a.get("plug") else "vibration",
                    "battery": s.get("battery") if a.get("vibration") else None,
                    "shake_at": s.get("shake_at") if a.get("vibration") else None,
                    "supplies": self.supplies(a, s),
                }
            )
        return out

    def shown(self) -> Any:
        """What the Home screen shows, coarsely, to tell when it changes."""
        rooms = [(r["name"], r["temperature"], round(r["humidity"]) if r["humidity"] is not None else None, r["stale"]) for r in self.rooms(time.time())]
        return rooms, [(a["name"], a["state"], json.dumps(a["supplies"])) for a in self.appliance_rows()], self.connected

    async def fetch(self) -> dict[str, Any]:
        now = time.time()
        for a in self.appliances():  # time moves on even when the plug says nothing
            if a["name"] in self.state["appliances"]:
                self.step(a, self.state["appliances"][a["name"]], now)
        save_private_json(STATE_PATH, self.state)
        self._shown = self.shown()
        return {
            "connected": self.connected,
            "bridge": self.bridge.get("state"),
            "rooms": self.rooms(now),
            "appliances": self.appliance_rows(),
        }


# --- admin: pairing and naming ---------------------------------------------------


def _zigbee(request: Request) -> Zigbee:
    z = request.app.state.hub.providers.get("zigbee")
    if z is None:
        raise HTTPException(404, "Zigbee isn't enabled in config.yaml")
    return z


@router.get("/devices", dependencies=admin)
def devices(request: Request):
    z = _zigbee(request)
    out = []
    for d in z.devices:
        if d.get("type") == "Coordinator":
            continue
        defn = d.get("definition") or {}
        r = z.readings.get(d.get("friendly_name"), {})
        out.append(
            {
                "ieee": d.get("ieee_address"),
                "name": d.get("friendly_name"),
                "model": defn.get("model") or d.get("model_id"),
                "description": defn.get("description"),
                "supported": d.get("supported"),
                "interviewing": d.get("interviewing"),
                "battery": _num(r.get("battery")),
                "at": r.get("_at"),
                "reading": {k: v for k, v in r.items() if k in ("temperature", "humidity", "power", "energy", "state", "linkquality")},
            }
        )
    until = z.bridge.get("permit_join_until")
    return {
        "connected": z.connected,
        "bridge": z.bridge.get("state"),
        "version": z.bridge.get("version"),
        "pairing_until": until if until and until > time.time() else None,
        "devices": out,
    }


@router.post("/pair", dependencies=admin)
async def pair(request: Request):
    """Let new devices join for a few minutes."""
    z = _zigbee(request)
    try:
        await z.publish("bridge/request/permit_join", {"time": PAIR_SECONDS})
    except RuntimeError as e:
        raise HTTPException(503, str(e))
    return {"ok": True, "seconds": PAIR_SECONDS}


@router.post("/ir/{device}/learn/{button}", dependencies=admin)
async def ir_learn(device: str, button: str, request: Request):
    """Learn a button: within 30 s, point the TV's remote at the IR blaster and press it."""
    z = _zigbee(request)
    try:
        await z.learn_ir(device, button)
    except RuntimeError as e:
        raise HTTPException(503, str(e))
    for _ in range(IR_LEARN_SECONDS * 2):
        await asyncio.sleep(0.5)
        if button in (z.ir_codes.get(device) or {}) and z.ir_learning is None:
            return {"ok": True, "learned": True}
    z.ir_learning = None
    raise HTTPException(504, "Nothing learned: point the remote at it from close by and press the button again")


@router.post("/ir/{device}/send/{button}", dependencies=admin)
async def ir_send(device: str, button: str, request: Request):
    try:
        await _zigbee(request).send_ir(device, button)
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


@router.get("/ir", dependencies=admin)
def ir_list(request: Request):
    """The IR blasters' learned buttons (names only)."""
    return {d: sorted(b) for d, b in _zigbee(request).ir_codes.items()}


class Supplies(BaseModel):
    tablets: int | None = None  # how many are left now
    topped_up: str | None = None  # "salt" or "rinse_aid", just topped up


@router.put("/appliances/{name}/supplies", dependencies=admin)
async def set_supplies(name: str, body: Supplies, request: Request):
    z = _zigbee(request)
    a = next((a for a in z.appliances() if a["name"].lower() == name.lower()), None)
    if a is None or not a.get("supplies"):
        raise HTTPException(404, "No appliance with supplies by that name (see `zigbee: appliances:` in config.yaml)")
    sup = z.state["appliances"].setdefault(a["name"], {"state": "idle"}).setdefault("supplies", {})
    if body.tablets is not None:
        if not 0 <= body.tablets <= 1000:
            raise HTTPException(400, "Tablets: 0 to 1000")
        sup["tablets"] = body.tablets
    if body.topped_up is not None:
        if body.topped_up not in SUPPLIES:
            raise HTTPException(400, f"topped_up: one of {', '.join(SUPPLIES)}")
        sup[body.topped_up] = {"at": time.time(), "cycles": 0}
    save_private_json(STATE_PATH, z.state)
    z.request_refresh()
    return {"ok": True, "supplies": z.supplies(a, z.state["appliances"][a["name"]])}


class Rename(BaseModel):
    name: str


@router.put("/devices/{ieee}", dependencies=admin)
async def rename(ieee: str, body: Rename, request: Request):
    z = _zigbee(request)
    name = body.name.strip()
    if not name or "/" in name or len(name) > 60:
        raise HTTPException(400, "Give it a name (no slashes), e.g. the room it's in")
    if not any(d.get("ieee_address") == ieee for d in z.devices):
        raise HTTPException(404, "No such device")
    try:
        await z.publish("bridge/request/device/rename", {"from": ieee, "to": name, "homeassistant_rename": False})
    except RuntimeError as e:
        raise HTTPException(503, str(e))
    return {"ok": True}
