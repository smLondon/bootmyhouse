"""Keep a room warm: hold the Dining Room or the Girl's Room (any room with a Zigbee
temperature sensor) at a temperature, from either phone page.

The house has one thermostat, the Hive in the Hall, and the boiler runs only while
the Hall is below its target. So the room's own sensor decides, and the Hive is the
switch:
- the room is below the temperature wanted (by `band_below`): its target goes above
  the Hall's own temperature (Hall + `margin`, at least the temperature wanted), so the
  boiler runs;
- the room has reached it (by `band_above`): its target goes below the Hall's
  temperature (Hall − `margin`, at most the temperature wanted), so the boiler stops;
- in between, nothing changes (so it doesn't flick on and off).
It looks every minute and only ever sets the Hive between `min_target` and `max_target`
(12°C and 25°C). The sensors report when the temperature changes and at least hourly (a
steady room can be quiet for 58 minutes). If the room's sensor goes quiet for 75 minutes,
it sets the Hive to the temperature wanted itself, as if the room were the Hall, until the
sensor's back.

A hold lasts for the hours chosen (24 at most), then puts the thermostat back how it was
before (its mode and target). Changing the thermostat yourself (on the wall, in the
Hive app, or on the phone page) ends the hold there and leaves your change alone.
While it holds, the heating assistant (heating.py) stands aside.

    POST   /api/heating/hold  {"room": "Dining Room", "target": 21, "hours": 4}
    DELETE /api/heating/hold
"""

from __future__ import annotations

import logging
import math
import time
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..core import logbook
from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

STATE_PATH = DATA_DIR / "room_hold.json"
SENSOR_QUIET = 75 * 60  # a reading older than this isn't steered by (they report on a change, and at least hourly)
TARGETS = (15.0, 24.0)  # the temperatures a room can be held at
MAX_HOURS = 24
DEFAULTS = {"margin": 1.0, "band_below": 0.3, "band_above": 0.2, "min_target": 12.0, "max_target": 25.0}

router = APIRouter(prefix="/api/heating", tags=["heating"])


def up_half(v: float) -> float:
    return math.ceil(v * 2) / 2


def down_half(v: float) -> float:
    return math.floor(v * 2) / 2


@register
class RoomHold(Provider):
    id = "room_hold"
    refresh = timedelta(minutes=1)
    router = router

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.hold: dict[str, Any] | None = (load_json(STATE_PATH) or {}).get("hold")

    def opts(self) -> dict[str, float]:
        o = dict(DEFAULTS)
        for k in DEFAULTS:
            try:
                o[k] = float(self.settings.get(k, DEFAULTS[k]))
            except (TypeError, ValueError):
                pass
        return o

    def save(self) -> None:
        save_private_json(STATE_PATH, {"hold": self.hold})

    # --- what it steers by ------------------------------------------------------------

    def _hive(self) -> tuple[Any, dict[str, Any] | None, float]:
        """The Hive provider, the thermostat it steers (the heating assistant's), and when Hive was last read."""
        hub = self.hub
        hive = hub.providers.get("hive") if hub else None
        entry = (hub.get("hive") if hub else None) or {}
        zones = [z for z in (entry.get("data") or {}).get("zones", []) if z.get("online")]
        heating = hub.providers.get("heating") if hub else None
        name = heating.settings.get("zone") if heating else None
        if name:
            zones = [z for z in zones if z["name"].lower() == str(name).lower()]
        return hive, (zones[0] if zones else None), entry.get("updated_at") or 0

    def sensor_rooms(self) -> list[dict[str, Any]]:
        zig = self.hub.providers.get("zigbee") if self.hub else None
        return zig.rooms(time.time()) if zig else []

    def reading(self, room: str) -> dict[str, Any] | None:
        return next((r for r in self.sensor_rooms() if r["name"] == room), None)

    # --- the loop -------------------------------------------------------------------------

    async def fetch(self) -> dict[str, Any]:
        if self.hold:
            try:
                await self.steer(time.time())
            finally:
                self.save()
        return self.public()

    async def steer(self, now: float) -> None:
        h = self.hold
        assert h is not None
        hive, zone, hive_at = self._hive()
        if hive is None or zone is None:
            h["note"] = "The thermostat isn't answering"
            return
        if now >= h["until"]:
            await self.stop("time's up", zone=zone)
            return
        # Someone changed the thermostat themselves: theirs wins.
        last = h.get("last_set")
        # (Hive's own figures can lag a change by a minute, so only once they're well after ours.)
        if hive_at > h.get("set_at", 0) + 90 and (zone.get("mode") != "MANUAL" or (last is not None and abs((zone.get("target") or 0) - last) > 0.25)):
            what = f"to {zone['target']:g}°" if zone.get("mode") == "MANUAL" else f"to {str(zone.get('mode')).lower()}"
            await self.stop(f"someone changed the thermostat {what}", zone=zone, restore=False)
            return

        o = self.opts()
        r = self.reading(h["room"])
        target = h["target"]
        hall = zone.get("current")
        if r is None or r.get("temperature") is None or now - r["at"] > SENSOR_QUIET or hall is None:
            h.update(phase="blind", room_temp=None, note=f"No word from the {h['room']} sensor: holding the Hall at {target:g}° instead")
            want = target
        else:
            temp = r["temperature"]
            h["room_temp"] = temp
            h.pop("note", None)
            phase = h.get("phase")
            if temp < target - o["band_below"]:
                phase = "heat"
            elif temp >= target + o["band_above"]:
                phase = "idle"
            elif phase not in ("heat", "idle"):
                phase = "idle" if temp >= target else "heat"
            h["phase"] = phase
            if phase == "heat":
                want = up_half(max(target, hall + o["margin"]))
            else:
                want = down_half(min(target, hall - o["margin"]))
        want = min(o["max_target"], max(o["min_target"], want))
        cur = zone.get("target") or 0
        # Heating: only ever raise it (the Hall warms up and would stop the boiler); not: only lower it.
        needs = (
            abs(cur - want) >= 0.25 if h["phase"] == "blind" else (want - cur >= 0.5 if h["phase"] == "heat" else cur - want >= 0.5)
        ) or h.get("last_phase") != h["phase"]
        if needs and abs(cur - want) >= 0.25:
            if h["phase"] == "blind":
                why = f"no word from the {h['room']} sensor"
            else:
                why = f"the {h['room']} is {h['room_temp']:g}°, " + (f"under {target:g}°" if h["phase"] == "heat" else "warm enough")
            await self._set(hive, zone, want, why)
        h["last_phase"] = h["phase"]

    async def _set(self, hive: Any, zone: dict[str, Any], target: float, why: str) -> None:
        await hive.set_target(zone["id"], target)
        assert self.hold is not None
        self.hold.update(last_set=target, set_at=time.time())
        log.info("room hold: thermostat to %g° (%s)", target, why)
        await self.hub.refresh_now("hive")

    # --- starting and stopping ------------------------------------------------------------

    async def begin(self, room: str, target: float, hours: float, by: str) -> None:
        hive, zone, _ = self._hive()
        if hive is None or zone is None:
            raise HTTPException(503, "The thermostat isn't answering")
        r = self.reading(room)
        if r is None:
            raise HTTPException(404, f"No temperature sensor called {room!r}")
        if r["stale"] or time.time() - r["at"] > SENSOR_QUIET:
            raise HTTPException(409, f"The {room} sensor hasn't reported lately")
        if self.hold:  # a new hold replaces the old one, but puts back what was there before either
            restore = self.hold["restore"]
        elif zone.get("mode") == "BOOST":
            prev = zone.get("previous") or {}
            restore = {"mode": prev.get("mode") or "MANUAL", "target": prev.get("target")}
        else:
            restore = {"mode": zone.get("mode"), "target": zone.get("target")}
        # If the heating assistant has it turned down, put back the family's own temperature afterwards.
        heating = self.hub.providers.get("heating")
        if heating and heating.state.get("applied") and heating.state.get("restore") and not self.hold:
            restore = {"mode": "MANUAL", "target": heating.state["restore"]}
        until = time.time() + hours * 3600
        self.hold = {"room": room, "target": target, "until": until, "started": time.time(), "by": by, "restore": restore, "phase": None}
        if zone.get("mode") != "MANUAL":
            await hive.set_mode(zone["id"], "MANUAL", target)
            self.hold.update(last_set=target, set_at=time.time())
            await self.hub.refresh_now("hive")
        self.save()
        logbook.record("heating", f"Keeping the {room} at {target:g}° until {datetime.fromtimestamp(until).strftime('%H:%M')} ({by})", "flame")
        await self.hub.refresh_now(self.id)

    async def stop(self, why: str, zone: dict[str, Any] | None = None, restore: bool = True) -> None:
        h = self.hold
        if not h:
            return
        hive, z, _ = self._hive()
        zone = zone or z
        put_back = ""
        if restore and hive and zone:
            back = h.get("restore") or {}
            mode, target = back.get("mode"), back.get("target")
            try:
                if mode in ("OFF", "SCHEDULE"):
                    await hive.set_mode(zone["id"], mode)
                    put_back = f"; thermostat back to {mode.lower()}"
                elif target:
                    await hive.set_target(zone["id"], float(target))
                    put_back = f"; thermostat back to {float(target):g}°"
            except Exception as e:
                log.warning("room hold: couldn't put the thermostat back: %s", e)
                put_back = "; couldn't put the thermostat back"
        self.hold = None
        self.save()
        logbook.record("heating", f"Stopped keeping the {h['room']} at {h['target']:g}°: {why}{put_back}", "flame-off")
        log.info("room hold: stopped (%s)%s", why, put_back)
        if self.hub:
            try:
                await self.hub.refresh_now("hive")
            except Exception:
                pass

    async def cancel_for_change(self, where: str) -> None:
        """Someone's changing the thermostat on a phone page: the hold ends, their change stands."""
        if self.hold:
            await self.stop(f"the thermostat was changed {where}", restore=False)

    def public(self) -> dict[str, Any]:
        h = self.hold
        rooms = [r["name"] for r in self.sensor_rooms() if not r["stale"]]
        if not h:
            return {"hold": None, "rooms": rooms}
        return {
            "hold": {k: h.get(k) for k in ("room", "target", "until", "started", "by", "phase", "room_temp", "note", "last_set")},
            "rooms": rooms,
        }


class HoldBody(BaseModel):
    room: str
    target: float
    hours: float = 4


def _hold(request: Request) -> RoomHold:
    p = request.app.state.hub.providers.get("room_hold")
    if p is None:
        raise HTTPException(404, "room_hold isn't enabled in config.yaml")
    return p


@router.post("/hold", dependencies=admin)
async def start_hold(body: HoldBody, request: Request):
    p = _hold(request)
    if not TARGETS[0] <= body.target <= TARGETS[1]:
        raise HTTPException(400, f"A room can be kept between {TARGETS[0]:g} and {TARGETS[1]:g}°")
    if not 0.5 <= body.hours <= MAX_HOURS:
        raise HTTPException(400, f"Half an hour to {MAX_HOURS} hours")
    where = getattr(request.state, "where", "the phone")
    await p.begin(body.room, round(body.target * 2) / 2, body.hours, f"from {where}")
    return p.public()


@router.delete("/hold", dependencies=admin)
async def stop_hold(request: Request):
    p = _hold(request)
    where = getattr(request.state, "where", "the phone")
    await p.stop(f"stopped from {where}")
    return p.public()
