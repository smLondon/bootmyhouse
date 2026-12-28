"""Which room everyone's in, from Bluetooth.

Every ESP32 in the house listens for Bluetooth (devices/common/ble_listen.h): the bedside
display, the girls' room display, the office panel, and plain listeners in the rooms without a
display (devices/listener). Every five seconds each tells the Pi how strongly it heard what's
nearby: POST /api/ble/report. The Pi listens too, with its own Bluetooth, if `receivers:` has
`pi:` (taking turns with the bike's reads, bike.py).

A phone's Bluetooth address keeps changing (every 15 minutes or so), so it's recognised one of
two ways:

- **Paired once** (the usual way, iPhones and Android alike): a listener is put in pairing mode
  (POST /api/ble/enroll), the phone pairs with "Family presence" in its Bluetooth settings, and
  hands over its identity key (IRK) as phones do when pairing. The listener sends the key to the
  Pi and lets go; the phone can forget it again. The key turns the phone's changing addresses
  back into the phone: every listener checks each address it hears against the keys (they come
  back with each report), and the Pi checks what it hears itself. Keys live in data/ble.json.
- **A beacon app** (Beacon Simulator on Android): an iBeacon with the family's UUID and the
  person's minor number (`people:`).

Watches and earbuds can be followed by the name they broadcast or their address (`things:`), when
they broadcast at all: most go quiet while connected to a phone.

Where a device is: the room whose listener hears it loudest, smoothed, and only once it's stayed
loudest for CONFIRM seconds (signals through walls jump about). If the listeners' positions are
given (`at:` in metres on a floor plan, and `floor:`), it's worked out from all of them on that
floor instead: each signal gives a rough distance, and the estimate is their weighted middle;
`rooms:` boxes then name spots without a listener (the hall, the landing).

Better, once every room's been recorded ("the walk", on the phone at /phone/rooms): stand in each
room for a minute with a phone while the Pi notes how strongly every listener hears it. From then
on a device is in the room whose recording sounds most like it does now, which tells the rooms
without a listener (`spots:`) apart too. Only the listeners that are working now and were there
for the recording are compared, so a new listener doesn't spoil the old recordings; but the
recordings aren't used until every room with a listener has one. Recordings: data/ble_rooms.json.

A person is where
their device that last moved room is (the phone in their pocket, not the one left on the desk):
still there when it goes quiet, as phones do, until another of theirs moves or it's been quiet
for HOLD seconds. Being heard again in the same room isn't a move. They're in no room while the
Wi-Fi presence says they're out.

Display only, like the phones' presence: nothing switches on or off because of it. It's on the
phone page (the residents' cards) and the office panel; the girls' room display never shows it.
Each device's room changes go to data/energy/rooms.jsonl, and each person's to person_rooms.jsonl
(the Stats tab's time in each room).

config.yaml, under providers: (all optional):

    ble:
      uuid: 0f3b8f6e-...          # the family's beacon UUID (for beacon apps)
      people: {adam: 1, sara: 2}   # person -> the minor number their phone's app sends
      things:                     # followed by name (part of it) or address, if they broadcast
        Coros watch: {name: COROS, person: adam}
      receivers:                  # where each listener is; the displays' rooms are known already
        pi: {room: Office}
        listener-a1b2c3: {room: Kitchen}
        office-panel: {floor: 1, at: [2.5, 3.0]}
        # offset: 4               # dB added to everything it hears (a weak antenna, a cupboard)
      # rooms: {Landing: {floor: 1, box: [3, 0, 5, 6]}}   # x1, y1, x2, y2 in metres
      spots: [Hall, Landing, Bathroom]   # rooms without a listener, to record on the walk
      # confirm: 10               # seconds a new room must lead before it counts

Listeners sign in with any of the displays' keys (BEDSIDE_TOKEN, KIDSROOM_TOKEN, OFFICE_TOKEN;
each display can only report as itself) or LISTENER_TOKEN, shared by the plain listeners.

    POST   /api/ble/report        {receiver, kv, seen: [{id, rssi, best, n, name}], ...} -> {keys?, kv, enroll}
    POST   /api/ble/enrolled      {irk, addr}: a phone just paired with a listener in pairing mode
    GET    /api/ble               where everyone is, and how each listener's doing (admin)
    GET    /api/ble/heard         everything each listener heard last, strongest first (admin)
    POST   /api/ble/enroll        {receiver, owner, name}: pairing mode for 3 minutes (admin)
    GET    /api/ble/walk          the rooms to record, which are done, and how well they tell apart (admin)
    POST   /api/ble/walk          {room, device}: record that room for a minute (admin)
    DELETE /api/ble/walk          stop the recording (admin); ?room= forgets that room's
    GET    /api/ble/keys          the paired devices (admin; not the keys themselves)
    PUT    /api/ble/keys/{id}     {owner, name} (admin)
    DELETE /api/ble/keys/{id}     forget one (admin)
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import secrets
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..core import logbook
from ..core.admin import admin, require_admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

STATE_PATH = DATA_DIR / "ble.json"
ROOM_LOG = DATA_DIR / "energy" / "rooms.jsonl"
PRINTS_PATH = DATA_DIR / "ble_rooms.json"
PEOPLE_LOG = DATA_DIR / "energy" / "person_rooms.jsonl"
STALE = 15  # a listener's reading older than this (s) doesn't count
LOST = 120  # a device not heard by anyone this long: in no room
HOLD = 30 * 60  # its person, though, is taken to be where it last was for this long
CONFIRM = 10  # a new room must lead this long (s)...
MARGIN = 3  # ...by this many dB, while the old room still hears them
SMOOTH = 0.4  # how much each new reading moves the smoothed one
REF_RSSI = -59  # what a phone sounds like at a metre
PATH_LOSS = 2.5  # how fast the signal fades indoors (2 open space, 3-4 through walls)
ENROLL_MINUTES = 3
# The walk, and matching against it.
SETTLE = 12  # seconds to stand still before the recording starts (the readings are smoothed)
RECORD = 60  # seconds recorded...
EVERY = 5  # ...a sample each this many
ENOUGH = 6  # samples a recording needs
QUIET = -97  # what "didn't hear it" counts as
MAX_DIFF = 20  # one listener can't disagree by more than this
NEAREST = 3  # compared with the few samples most like it, as a body or a turn changes a lot
TOO_FAR = 10  # dB off every recording, on average: nowhere we know, so the loudest listener decides
CLEARER = 1  # dB closer than the room they're in, before a new room counts
OTHER_PHONE = 8  # another device may be this much louder or quieter than the one recorded with
MAX_KEYS = 8  # what a listener keeps
HERE = "pi"  # the Pi listens too, if `receivers:` has it (its own Bluetooth, between the bike's looks)
LISTEN_SECONDS = 4  # of every five
RADIO = asyncio.Lock()  # the Pi's Bluetooth: one user at a time (the bike's reads, this)
DISPLAYS = {"BEDSIDE_TOKEN": "bedside", "KIDSROOM_TOKEN": "kidsroom", "OFFICE_TOKEN": "office-panel"}
HEX32 = re.compile(r"^[0-9a-f]{32}$")

router = APIRouter(prefix="/api/ble", tags=["ble"])


def append_log(entry: dict[str, Any], path: Path | None = None) -> None:
    path = path or ROOM_LOG
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(entry) + "\n")


def distance(rssi: float) -> float:
    """A rough distance in metres from a signal strength."""
    return 10 ** ((REF_RSSI - rssi) / (10 * PATH_LOSS))


def resolves(irk: str, addr: str) -> bool:
    """Whether a changing ("resolvable private") address belongs to the device with this identity
    key. irk: 32 hex digits, least significant byte first, as the pairing hands it over. addr:
    "aa:bb:cc:dd:ee:05" (most significant first). The Bluetooth spec's ah(): the top half of the
    address, encrypted with the key, gives the bottom half."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    a = bytes.fromhex(addr.replace(":", ""))
    if len(a) != 6 or a[0] >> 6 != 0b01:
        return False
    enc = Cipher(algorithms.AES(bytes.fromhex(irk)[::-1]), modes.ECB()).encryptor()
    out = enc.update(bytes(13) + a[:3]) + enc.finalize()
    return out[13:] == a[3:]


def unlike(sample: dict[str, float], heard: dict[str, float], ears: set[str], other: bool) -> float:
    """How different two sets of signal strengths are, in dB, over these listeners."""
    both = [e for e in ears if e in sample and e in heard]
    shift = 0.0
    if other and len(both) >= 2:  # a different phone is louder or quieter everywhere
        shift = sum(heard[e] - sample[e] for e in both) / len(both)
        shift = max(-OTHER_PHONE, min(OTHER_PHONE, shift))
    total = 0.0
    for e in ears:
        if e not in sample and e not in heard:
            continue  # neither heard it: agreed
        a = sample[e] + shift if e in sample else QUIET
        total += min(abs(a - heard.get(e, QUIET)), MAX_DIFF) ** 2
    return math.sqrt(total / len(ears))


def scores(prints: dict[str, dict[str, Any]], heard: dict[str, float], live: set[str], device: str | None) -> dict[str, float]:
    """Each recorded room -> how unlike its recording this is (dB; the least is the room)."""
    out = {}
    for room, p in prints.items():
        ears = live & set(p["ears"])
        if len(ears) < 3:
            continue
        d = sorted(unlike(s, heard, ears, device != p["device"]) for s in p["samples"])[:NEAREST]
        if d:
            out[room] = sum(d) / len(d)
    return out


@register
class Ble(Provider):
    id = "ble"
    refresh = timedelta(minutes=1)  # the listeners' health; a room change refreshes at once
    router = router

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.state: dict[str, Any] = load_json(STATE_PATH) or {}
        self.state.setdefault("keys", {})  # id -> {irk, owner, name, addr, added}
        self.state.setdefault("kv", 1)  # bumped whenever the keys change, so listeners fetch them
        self.state.setdefault("moved", {})  # device -> {room, t}: its last real move (kept over restarts)
        self.readings: dict[str, dict[str, dict[str, float]]] = {}  # device -> receiver -> {rssi, t}
        self.receivers: dict[str, dict[str, Any]] = {}  # receiver -> its last report (not what it heard)
        self.heard: dict[str, list[dict[str, Any]]] = {}  # receiver -> everything it heard last
        self.where: dict[str, dict[str, Any]] = {}  # device -> {room, since, pending, pending_since, ...}
        self.macs: dict[str, str] = {}  # address -> device, once known (a thing's name, a key's match)
        self.enrolling: dict[str, Any] | None = None  # {receiver, owner, name, until}
        self.enrolled: dict[str, Any] | None = None  # the last one: {id, name, at} or {error, at}
        self.prints: dict[str, dict[str, Any]] = load_json(PRINTS_PATH) or {}  # room -> {at, device, ears, samples}
        self.walking: dict[str, Any] | None = None  # the recording under way: {room, device, from, until, n}
        self.walked: dict[str, Any] | None = None  # how the last one went: {room, at, samples} or {room, at, error}
        self._walk: asyncio.Task | None = None

    def save(self) -> None:
        save_private_json(STATE_PATH, self.state)

    def log_moves(self, people: list[dict[str, Any]]) -> None:
        """A line in the logbook when someone's in a different room from the one last logged.
        Not heard for a while (no room) isn't logged: a locked phone goes quiet and comes back in
        the same room, which isn't a move."""
        logged = self.state.setdefault("logged_rooms", {})
        changed = False
        for p in people:
            room = p.get("room")
            if room and logged.get(p["id"]) != room:
                if p["id"] in logged:  # not the first time we've placed them
                    the = "" if room.lower().startswith("the ") else "the "
                    logbook.record("people", f"{p['name']} moved to {the}{room}", "room", t=p.get("since") or time.time(), by=p.get("by"))
                logged[p["id"]] = room
                changed = True
        if changed:
            self.save()

    def log_people(self, people: list[dict[str, Any]], out: set[str], now: float) -> None:
        """Each person's room as it changes, for the Stats tab. room: null when it isn't known, with
        out: true when that's because they're out."""
        last = self.state.setdefault("person_rooms", {})
        changed = False
        for p in people:
            is_now = [p.get("room"), p["id"] in out]
            if last.get(p["id"]) != is_now:
                append_log({"t": round(now), "person": p["id"], "room": is_now[0], **({"out": True} if is_now[1] else {})}, PEOPLE_LOG)
                last[p["id"]] = is_now
                changed = True
        if changed:
            self.save()

    async def start(self) -> None:
        if HERE in (self.settings.get("receivers") or {}):
            asyncio.create_task(self._listen_here())

    async def _listen_here(self) -> None:
        """The Pi as a listener: four seconds in five, the same report the ESP32s send."""
        from bleak import BleakScanner

        while True:
            heard: dict[str, dict[str, Any]] = {}

            def seen(device: Any, adv: Any) -> None:
                m = (adv.manufacturer_data or {}).get(0x004C)
                if m and len(m) == 23 and m[0] == 0x02 and m[1] == 0x15:
                    u = m[2:18].hex()
                    hid = f"ib:{u[:8]}-{u[8:12]}-{u[12:16]}-{u[16:20]}-{u[20:]}:{int.from_bytes(m[18:20], 'big')}:{int.from_bytes(m[20:22], 'big')}"
                else:
                    hid = f"mac:{device.address.lower()}"
                h = heard.setdefault(hid, {"id": hid, "sum": 0, "n": 0, "best": -127})
                h["sum"] += adv.rssi
                h["n"] += 1
                h["best"] = max(h["best"], adv.rssi)
                if adv.local_name:
                    h["name"] = adv.local_name[:23]

            try:
                async with RADIO:
                    async with BleakScanner(detection_callback=seen):
                        await asyncio.sleep(LISTEN_SECONDS)
                items = [{"id": h["id"], "rssi": round(h["sum"] / h["n"]), "best": h["best"], "n": h["n"], **({"name": h["name"]} if h.get("name") else {})} for h in heard.values()]
                self.report(HERE, {"seen": items})
            except Exception as e:  # Bluetooth off, or busy: try again in a minute
                log.info("ble: the Pi couldn't listen (%s)", e)
                await asyncio.sleep(55)
            await asyncio.sleep(5 - LISTEN_SECONDS)

    # --- settings ---------------------------------------------------------------------------
    def uuid(self) -> str:
        return str(self.settings.get("uuid") or "").lower()

    def beacons(self) -> dict[int, str]:
        return {int(minor): pid for pid, minor in (self.settings.get("people") or {}).items()}

    def things(self) -> dict[str, dict[str, Any]]:
        return {name: dict(t or {}) for name, t in (self.settings.get("things") or {}).items()}

    def receiver(self, rid: str) -> dict[str, Any]:
        r = dict((self.settings.get("receivers") or {}).get(rid) or {})
        if not r.get("room"):
            raw = self.config.raw
            r["room"] = {
                "bedside": "Master Bedroom",
                "kidsroom": (raw.get("kidsroom") or {}).get("room") or "Girl's Room",
                "office-panel": (raw.get("office_panel") or {}).get("room") or "Office",
            }.get(rid)
        return r

    def names(self) -> dict[str, str]:
        family = self.hub.providers.get("family") if self.hub else None
        return {m["id"]: m["name"] for m in (family.members() if family else [])}

    def devices(self) -> dict[str, dict[str, Any]]:
        """Everything followed: device id -> {name, owner}."""
        names = self.names()
        out: dict[str, dict[str, Any]] = {}
        for kid, k in self.state["keys"].items():
            out[f"key:{kid}"] = {"name": k.get("name") or kid, "owner": k.get("owner"), "how": "paired"}
        for minor, pid in self.beacons().items():
            out[f"beacon:{minor}"] = {"name": f"{names.get(pid, pid)}'s beacon", "owner": pid, "how": "beacon"}
        for tname, t in self.things().items():
            out[f"thing:{tname}"] = {"name": tname, "owner": t.get("person"), "how": "name"}
        return out

    # --- what the listeners heard -------------------------------------------------------------
    def device_of(self, item: dict[str, Any]) -> str | None:
        """Which followed device a heard id is, or None."""
        hid, name = str(item.get("id") or ""), str(item.get("name") or "")
        if hid.startswith("key:"):  # a listener matched it to a key already
            return hid if hid[4:] in self.state["keys"] else None
        if hid.startswith("ib:"):
            parts = hid[3:].split(":")
            if len(parts) == 3 and self.uuid() and parts[0] == self.uuid() and parts[2].isdigit() and int(parts[2]) in self.beacons():
                return f"beacon:{int(parts[2])}"
            return None
        mac = hid[4:] if hid.startswith("mac:") else ""
        if not mac:
            return None
        if mac in self.macs:
            return self.macs[mac]
        for tname, t in self.things().items():
            if (t.get("mac") and t["mac"].lower() == mac) or (t.get("name") and name and str(t["name"]).lower() in name.lower()):
                self.macs[mac] = f"thing:{tname}"  # its nameless broadcasts from this address count too
                return self.macs[mac]
        for kid, k in self.state["keys"].items():  # what the Pi heard, or a listener without the key yet
            if mac == k.get("addr") or resolves(k["irk"], mac):
                self.macs[mac] = f"key:{kid}"
                return self.macs[mac]
        if len(self.macs) > 2000:
            self.macs.clear()
        return None

    def report(self, rid: str, body: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        self.receivers[rid] = {k: body.get(k) for k in ("mac", "ip", "rssi", "up", "heap", "dropped", "kv")} | {"t": now}
        seen = [s for s in body.get("seen") or [] if isinstance(s, dict)]
        self.heard[rid] = sorted(seen, key=lambda s: -(s.get("best") or -999))
        offset = float(self.receiver(rid).get("offset") or 0)
        for s in seen:
            dev = self.device_of(s)
            if not dev or not isinstance(s.get("rssi"), (int, float)):
                continue
            rssi = float(s["rssi"]) + offset
            r = self.readings.setdefault(dev, {}).get(rid)
            if r and now - r["t"] < STALE:
                r["rssi"] += SMOOTH * (rssi - r["rssi"])
                r["t"] = now
            else:
                self.readings[dev][rid] = {"rssi": rssi, "t": now}
        if self.locate(now):
            self.request_refresh()
        # Back: the keys, if the listener's are out of date, and whether to start pairing.
        out: dict[str, Any] = {"ok": True, "kv": self.state["kv"]}
        if body.get("kv") != self.state["kv"]:
            out["keys"] = {kid: k["irk"] for kid, k in list(self.state["keys"].items())[:MAX_KEYS]}
        e = self.enrolling
        out["enroll"] = bool(e and e["receiver"] == rid and now < e["until"])
        if e and now >= e["until"]:
            self.enrolling = None
            self.enrolled = {"error": "Nothing paired in time", "at": now}
        return out

    def enrolled_key(self, rid: str, irk: str, addr: str) -> str:
        e = self.enrolling
        if not e or e["receiver"] != rid:
            raise HTTPException(409, "Not expecting a pairing from this listener")
        irk = irk.lower()
        for kid, k in self.state["keys"].items():  # the same phone again: keep the one entry
            if k["irk"] == irk:
                k.update(owner=e["owner"] or k.get("owner"), name=e["name"] or k.get("name"), addr=addr or k.get("addr"))
                break
        else:
            kid = next(f"k{i}" for i in range(1, 100) if f"k{i}" not in self.state["keys"])
            self.state["keys"][kid] = {"irk": irk, "owner": e["owner"], "name": e["name"] or kid, "addr": addr, "added": time.time()}
        self.state["kv"] += 1
        self.save()
        self.enrolling = None
        self.enrolled = {"id": kid, "name": self.state["keys"][kid]["name"], "at": time.time()}
        self.macs.clear()
        log.info("ble: %s paired with %s", self.state["keys"][kid]["name"], rid)
        return kid

    # --- the walk: what each room sounds like --------------------------------------------------
    def live(self, now: float) -> set[str]:
        """The listeners reporting now whose room is known."""
        return {rid for rid, r in self.receivers.items() if now - r["t"] < 30 and self.receiver(rid).get("room")}

    def rooms_to_walk(self) -> list[str]:
        heard_in = [self.receiver(rid).get("room") for rid in [*self.receivers, *(self.settings.get("receivers") or {})]]
        return list(dict.fromkeys([r for r in heard_in if r] + [str(r) for r in self.settings.get("spots") or []]))

    def walk_ready(self, now: float) -> bool:
        """Whether the recordings can decide: every room with a working listener has one."""
        return len(self.prints) >= 2 and all(self.receiver(rid)["room"] in self.prints for rid in self.live(now))

    async def record(self, room: str, device: str) -> None:
        start = time.time() + SETTLE
        self.walking = {"room": room, "device": device, "from": start, "until": start + RECORD, "n": 0}
        self.walked = None
        samples: list[dict[str, float]] = []
        ears: set[str] = set()
        try:
            await asyncio.sleep(SETTLE)
            for _ in range(RECORD // EVERY):
                await asyncio.sleep(EVERY)
                now = time.time()
                ears |= self.live(now)
                got = {rid: round(r["rssi"], 1) for rid, r in self.readings.get(device, {}).items() if now - r["t"] < STALE and rid in ears}
                if got:
                    samples.append(got)
                    self.walking["n"] = len(samples)
            if len(samples) < ENOUGH:
                self.walked = {"room": room, "at": time.time(), "error": "The phone wasn't heard often enough: wake its screen and try again"}
                return
            self.prints[room] = {"at": round(time.time()), "device": device, "ears": sorted(ears), "samples": samples}
            save_private_json(PRINTS_PATH, self.prints)
            self.walked = {"room": room, "at": time.time(), "samples": len(samples)}
            log.info("ble: recorded %s: %d samples, %d listeners", room, len(samples), len(ears))
        finally:
            self.walking = None

    def tells_apart(self) -> dict[str, dict[str, int]]:
        """How well the recordings tell the rooms apart: each half of each, matched against the
        other half and every other room. Room -> {the room it was taken for: how many samples}."""
        out: dict[str, dict[str, int]] = {}
        for room, p in self.prints.items():
            n = len(p["samples"])
            for test, rest in ((range(n // 2), range(n // 2, n)), (range(n // 2, n), range(n // 2))):
                prints = self.prints | {room: p | {"samples": [p["samples"][i] for i in rest]}}
                for i in test:
                    sc = scores(prints, p["samples"][i], set(p["ears"]), p["device"])
                    if sc:
                        guess = min(sc, key=sc.get)
                        row = out.setdefault(room, {})
                        row[guess] = row.get(guess, 0) + 1
        return out

    # --- where they are -----------------------------------------------------------------------
    def estimate(self, heard: dict[str, float]) -> dict[str, Any]:
        """The room, and where on the plan if the listeners' positions are known."""
        best = max(heard, key=heard.get)
        rooms = {rid: self.receiver(rid).get("room") for rid in heard}
        floor = self.receiver(best).get("floor")
        placed = {
            rid: self.receiver(rid)["at"]
            for rid in heard
            if isinstance(self.receiver(rid).get("at"), (list, tuple)) and self.receiver(rid).get("floor") == floor
        }
        out: dict[str, Any] = {"room": rooms[best], "floor": floor}
        if len(placed) >= 2:
            w = {rid: 1 / max(distance(heard[rid]), 0.5) ** 2 for rid in placed}
            total = sum(w.values())
            x = sum(w[r] * placed[r][0] for r in placed) / total
            y = sum(w[r] * placed[r][1] for r in placed) / total
            out.update(x=round(x, 1), y=round(y, 1))
            for name, box in (self.settings.get("rooms") or {}).items():
                b = (box or {}).get("box") or []
                if (box or {}).get("floor") == floor and len(b) == 4 and min(b[0], b[2]) <= x <= max(b[0], b[2]) and min(b[1], b[3]) <= y <= max(b[1], b[3]):
                    out["room"] = name
                    break
            else:  # the room of the nearest listener to that spot
                near = min(placed, key=lambda r: math.dist(placed[r], (x, y)))
                out["room"] = rooms[near]
        return out

    def locate(self, now: float) -> bool:
        """Update every device's room; True if any changed."""
        changed = False
        confirm = float(self.settings.get("confirm") or CONFIRM)
        for dev, by in self.readings.items():
            # The strongest listener in each room speaks for it (the office has two).
            heard = {rid: r["rssi"] for rid, r in by.items() if now - r["t"] < STALE and self.receiver(rid).get("room")}
            w = self.where.setdefault(dev, {"room": None, "since": now})
            if heard:
                w["heard_at"] = now
                levels: dict[str, int] = {}
                for rid, v in sorted(heard.items(), key=lambda kv: -kv[1]):
                    levels.setdefault(self.receiver(rid)["room"], round(v))
                w["levels"] = levels
                sc = scores(self.prints, heard, self.live(now), dev) if self.walk_ready(now) else {}
                near = min(sc, key=sc.get) if sc else None
                if near and len(heard) == 1 and w["room"] in sc and max(heard.values()) < REF_RSSI:
                    continue  # a faint burst only one listener caught: not enough to move them
                if near and (len(heard) == 1 or sc[near] > TOO_FAR):
                    sc, near = {}, None
                e = {"room": near} if near else self.estimate(heard)
                w.update({k: e.get(k) for k in ("floor", "x", "y")})
                w["how"] = "recording" if near else "loudest"
                cand = e["room"]
                if cand == w["room"]:
                    w.pop("pending", None)
                    continue
                if near:  # by the recordings: closer to the new room's by enough
                    here = sc.get(w["room"])
                    unsure = here is not None and here - sc[near] < CLEARER
                else:
                    here = levels.get(w["room"]) if w["room"] else None
                    unsure = here is not None and max(heard.values()) - here < MARGIN and "x" not in e
                if unsure:
                    w.pop("pending", None)
                    continue
                if w.get("pending") != cand:
                    w["pending"], w["pending_since"] = cand, now
                # Straight away the first time; sooner when the old room can't hear them at all.
                if w["room"] is not None and now - w["pending_since"] < (confirm if here is not None else confirm / 2):
                    continue
                room = cand
            elif w["room"] is not None and now - (w.get("heard_at") or 0) > LOST:
                room = None
            else:
                continue
            w.update(room=room, since=now)
            w.pop("pending", None)
            if room and (self.state["moved"].get(dev) or {}).get("room") != room:  # not just heard again
                self.state["moved"][dev] = {"room": room, "t": now}
                self.save()
            append_log({"t": round(now), "who": dev, "room": room})
            log.info("ble: %s -> %s", dev, room or "not heard")
            changed = True
        return changed

    async def fetch(self) -> dict[str, Any]:
        now = time.time()
        self.locate(now)  # someone not heard for a while
        names = self.names()
        presence = ((self.hub.get("presence") or {}).get("data") or {}) if self.hub else {}
        out_now = {p["id"] for p in presence.get("people") or [] if not p.get("home")}
        followed = self.devices()

        devices = []
        for dev, d in followed.items():
            w = self.where.get(dev) or {}
            devices.append(
                {
                    "id": dev,
                    **d,
                    "room": w.get("room"),
                    "since": w.get("since"),
                    "heard_at": w.get("heard_at"),
                    "levels": w.get("levels") or {},
                    "by": w.get("how"),
                    **{k: w[k] for k in ("floor", "x", "y") if w.get(k) is not None},
                }
            )
        people = []
        owners = {d["owner"] for d in followed.values() if d.get("owner")}
        for pid in sorted(owners, key=lambda p: list(names).index(p) if p in names else 99):
            mine = [d for d in devices if d.get("owner") == pid and d["id"] in self.state["moved"] and now - (d.get("heard_at") or 0) < HOLD]
            # The device that last moved room: the one they're carrying.
            d = max(mine, key=lambda d: self.state["moved"][d["id"]]["t"]) if mine and pid not in out_now else None
            m = self.state["moved"][d["id"]] if d else {}
            people.append({"id": pid, "name": names.get(pid, pid), "room": m.get("room"), "since": m.get("t"), "by": d["name"] if d else None})
        self.log_moves(people)
        self.log_people(people, out_now, now)
        receivers = [
            {"id": rid, "room": self.receiver(rid).get("room"), "ok": now - r["t"] < 30, "last": r["t"], **{k: r.get(k) for k in ("ip", "rssi", "heap", "up")}, "keys": r.get("kv") == self.state["kv"] or rid == HERE}
            for rid, r in sorted(self.receivers.items())
        ]
        e = self.enrolling
        return {
            "people": people,
            "devices": devices,
            "receivers": receivers,
            "enrolling": {"receiver": e["receiver"], "name": e["name"], "until": e["until"]} if e and now < e["until"] else None,
            "enrolled": self.enrolled,
        }


def provider(request: Request) -> Ble:
    p = request.app.state.hub.providers.get("ble")
    if p is None:
        raise HTTPException(404, "Bluetooth rooms aren't enabled (ble: under providers: in config.yaml)")
    return p


def who_reports(request: Request, claimed: str) -> str:
    """Which listener this is, from its key: a display can only be itself."""
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if token:
        for env, rid in DISPLAYS.items():
            key = os.environ.get(env, "")
            if key and secrets.compare_digest(token.encode(), key.encode()):
                return rid
        key = os.environ.get("LISTENER_TOKEN", "")
        if key and secrets.compare_digest(token.encode(), key.encode()) and claimed.startswith("listener-"):
            return claimed[:32]
    require_admin(request)  # the admin password works too (for trying it)
    if not claimed:
        raise HTTPException(400, "Which receiver?")
    return claimed[:32]


@router.post("/report")
async def report(request: Request):
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Expected an object")
    p = provider(request)
    return p.report(who_reports(request, str(body.get("receiver") or "")), body)


@router.post("/enrolled")
async def enrolled(request: Request):
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Expected an object")
    p = provider(request)
    rid = who_reports(request, str(body.get("receiver") or ""))
    irk, addr = str(body.get("irk") or "").lower(), str(body.get("addr") or "").lower()
    if not HEX32.match(irk) or irk == "0" * 32:
        p.enrolling, p.enrolled = None, {"error": "The phone paired but didn't hand over its key", "at": time.time()}
        p.request_refresh()
        raise HTTPException(400, "No key")
    kid = p.enrolled_key(rid, irk, addr)
    p.request_refresh()
    return {"ok": True, "id": kid}


@router.get("", dependencies=admin)
def where(request: Request):
    return (request.app.state.hub.get("ble") or {}).get("data") or {}


@router.get("/heard", dependencies=admin)
def heard(request: Request):
    p = provider(request)
    now = time.time()
    out = {}
    for rid, items in sorted(p.heard.items()):
        out[rid] = {
            "room": p.receiver(rid).get("room"),
            "ago": round(now - p.receivers.get(rid, {}).get("t", 0)),
            "heard": [i | ({"device": d} if (d := p.device_of(i)) else {}) for i in items],
        }
    return out


class Enroll(BaseModel):
    receiver: str
    owner: str | None = None
    name: str | None = None


@router.post("/enroll", dependencies=admin)
def enroll(body: Enroll, request: Request):
    """Pairing mode on one listener for a few minutes: the next phone to pair with it is followed."""
    p = provider(request)
    if body.receiver == HERE:
        raise HTTPException(400, "The Pi can't take pairings: use an ESP32 listener or the office panel")
    if body.owner and body.owner not in p.names():
        raise HTTPException(400, "Unknown person")
    if len(p.state["keys"]) >= MAX_KEYS:
        raise HTTPException(400, f"{MAX_KEYS} paired already: forget one first")
    p.enrolling = {"receiver": body.receiver, "owner": body.owner, "name": (body.name or "").strip()[:30] or None, "until": time.time() + ENROLL_MINUTES * 60}
    p.enrolled = None
    p.request_refresh()
    return {"ok": True, "minutes": ENROLL_MINUTES}


class Walk(BaseModel):
    room: str
    device: str


# These are async so they run on the event loop, with the reports, not beside them in a thread.
@router.get("/walk", dependencies=admin)
async def walk(request: Request):
    p = provider(request)
    now = time.time()
    return {
        "now": now,
        "rooms": [{"room": r, "at": (p.prints.get(r) or {}).get("at"), "samples": len((p.prints.get(r) or {}).get("samples") or [])} for r in p.rooms_to_walk()],
        "devices": [
            {"id": dev, "name": d["name"], "hears": sorted({p.receiver(rid).get("room") or rid for rid, r in p.readings.get(dev, {}).items() if now - r["t"] < STALE}),
             "room": (p.where.get(dev) or {}).get("room")}
            for dev, d in p.devices().items() if d["how"] == "paired"
        ],
        "listeners": len(p.live(now)),
        "walking": p.walking,
        "walked": p.walked,
        "ready": p.walk_ready(now),
        "check": p.tells_apart(),
    }


@router.post("/walk", dependencies=admin)
async def start_walk(body: Walk, request: Request):
    p = provider(request)
    if body.room not in p.rooms_to_walk():
        raise HTTPException(400, "Unknown room")
    if body.device not in p.devices():
        raise HTTPException(400, "Unknown device")
    if p.walking:
        raise HTTPException(409, f"Still recording the {p.walking['room']}")
    p._walk = asyncio.create_task(p.record(body.room, body.device))
    return {"ok": True, "settle": SETTLE, "seconds": RECORD}


@router.delete("/walk", dependencies=admin)
async def stop_walk(request: Request, room: str | None = None):
    p = provider(request)
    if room:
        if p.prints.pop(room, None) is None:
            raise HTTPException(404, "Not recorded")
        save_private_json(PRINTS_PATH, p.prints)
    elif p._walk and not p._walk.done():
        p._walk.cancel()
        p.walking = None  # cancelled before it began, its own clearing up never runs
    return {"ok": True}


@router.get("/keys", dependencies=admin)
def keys(request: Request):
    p = provider(request)
    return {"keys": [{"id": kid, **{k: v for k, v in key.items() if k != "irk"}} for kid, key in p.state["keys"].items()]}


class KeyEdit(BaseModel):
    owner: str | None = None
    name: str | None = None


@router.put("/keys/{kid}", dependencies=admin)
def edit_key(kid: str, body: KeyEdit, request: Request):
    p = provider(request)
    k = p.state["keys"].get(kid)
    if k is None:
        raise HTTPException(404, "No such device")
    if body.owner and body.owner not in p.names():
        raise HTTPException(400, "Unknown person")
    k.update(owner=body.owner, **({"name": body.name.strip()[:30]} if body.name else {}))
    p.save()
    p.request_refresh()
    return {"ok": True}


@router.delete("/keys/{kid}", dependencies=admin)
def forget_key(kid: str, request: Request):
    p = provider(request)
    if p.state["keys"].pop(kid, None) is None:
        raise HTTPException(404, "No such device")
    p.state["kv"] += 1
    p.save()
    p.macs.clear()
    p.where.pop(f"key:{kid}", None)
    if p.state["moved"].pop(f"key:{kid}", None):
        p.save()
    p.readings.pop(f"key:{kid}", None)
    p.request_refresh()
    return {"ok": True}
