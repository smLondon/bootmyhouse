"""Lamps that come on with movement: a Zigbee motion sensor in each room
(SONOFF SNZB-03P, through Zigbee2MQTT and zigbee.py) and the room's lamps
on smart plugs.

- Movement while the sensor says the room is dim turns the room's lamps on.
  (The SNZB-03P only reports its light level, "dim" or "bright", along with
  movement, which is when it's needed.)
- After `off_minutes` (default 10) without movement, it turns off the lamps
  it turned on itself. A lamp someone switched on (by voice, the plug's app
  or the phone page) is left on.
- Someone switching a lamp off while the room's in use wins: it doesn't come
  back on until the room has been empty for `off_minutes`.
- A presence sensor (mmWave, like the HOBEIAN ZG-204ZP at the Office desk)
  works the same way: someone there is movement, nobody there is no movement.
  One that reports its light level in lux has the room's `dim_below`
  (default 30 lux) say what counts as dim; one with no light sensor (the
  ZG-204ZK...) counts it as dim from `dusk_minutes` (default 30) before
  sunset until sunrise, from the weather forecast. It sees someone sitting
  still, so `off_minutes` can be short.
- A bed sensor (a pressure belt under the mattress, like the master bed's)
  is a presence sensor too: lying on the bed when it's dark (from
  `dusk_minutes` before sunset; `dark_from: sun`, as the strap's box
  reports a light level that means little) turns the bedside lamps on. With
  `on_minutes` (30 for the bed) the lamps it turned on go off after that
  long even with someone still there; and with `again_minutes` (an hour
  for the bed) they only come on if nobody's been there for `stay_minutes`
  (default 5) or more in that long, so turning over or getting back into bed in the night doesn't
  light them. After `on_minutes`, or switched off by hand, they stay off
  until the room's been empty for `again_minutes` (default `off_minutes`).
- A room's `quiet_hours` (the master bedroom's: `["23:00", "07:00"]`): between those
  times, movement (or lying on the bed) doesn't switch its lamps on. Its buttons and the
  phone still do, and lamps already on still go off as usual.
- A lamp marked `motion: false` is in the room for the phone page but left
  alone by movement: `lamps: [{tapo: Desk Strip Light, motion: false}, {tuya: Desk Lamp}]`.
- `auto` can be switched off per room on the phone page (a film night).
- A room's `buttons:` (Zigbee buttons, by their name on the admin page, each with its lamp):
  a press switches that lamp on or off, a double press all the room's lamps (any on: all
  off, else all on), as switching by hand on the phone page does:
  `buttons: { Bedside button left: Bedside Lamp Left, Bedside button right: Bedside Lamp Right }`.
  With the room's `long_press: goodnight`, holding one is Goodnight: every lamp in the house off,
  the TV off, and the house in night mode (with its exit delay), confirmed on the phones.
- A room's `tv:` (the Dining Room's): movement in the morning switches the LG
  TV on, if it's off, and shows the dashboard on it; it goes off after
  `off_minutes` without movement. Only a TV it switched on itself, and not
  while the house is armed. Switched off by remote while the room's in use, it
  stays off until the room's been empty for `off_minutes`. Uses tv.py.
  A TV with a Chromecast instead (the Office's): `tv: { kind: chromecast, name: <part of the
  Chromecast's name>, ir: <IR blaster's name> }`. The IR blaster (zigbee.py) sends the TV's power
  button, which turns it on or off, so it's only sent when the Chromecast says which: it's powered
  from the TV's USB port, so it's there only while the TV's on. Then the dashboard's cast to it.

The Echos turn the lamps on and off through the plugs' own Alexa skills
(Kasa, Tapo, Smart Life, eWeLink); this notices those changes when it next asks the plugs.
Movement while the house is armed sets off the alarm whatever this does
(security.py, from zigbee.py).

While the house is armed (away mode, not night mode), from sunset to sunrise, lamps come on and go
off at random so it looks lived in (the family's choices, 22 Dec 2026; away_tick()): in the
evening one or two downstairs lamps at a time, 20-90 minutes each, room to room; from about 23:00
the downstairs lamps off and a bedside lamp for a while; in the small hours now and then a lamp
for a few minutes; from 06:00 the kitchen until sunrise. Off at sunrise; at disarming they're left
on and handed to the rooms' movement (off once a room's been empty). `away_lamps: false` stops it.

When the alarm sounds in away mode, every lamp comes on (security.py, alarm()) and both TVs are
switched on with the flashing warning (alarm_tvs()), and off again after.

Plugs:
- `kasa: <name in the Kasa app, or address>`: TP-Link Kasa plugs that speak
  Kasa's local protocol (HS100, HS103, HS110, KP105...), found on the home
  network by name, so a new address doesn't matter.
- `tapo: <name in the Tapo app, or address>`: Tapo plugs and lights (the
  L900 strip...), through python-kasa with the Tapo account's login
  (TAPO_USERNAME and TAPO_PASSWORD in .env). Newer Tapo firmware needs
  "Third-Party Compatibility" switched on in the Tapo app (Me > Tapo Lab).
- `tuya: <name in the Smart Life app>`: Smart Life / Tuya plugs, switched over
  the home network with each plug's local key. The keys come from a Tuya
  developer project linked to the Smart Life app (TUYA_ACCESS_ID and
  TUYA_ACCESS_SECRET in .env) and are kept in data/tuya.json; the plug is
  found by its MAC address.
- `sonoff: <name in the eWeLink app>`: SONOFF WiFi plugs (S60TPG...) with
  "LAN control" on in the eWeLink app, switched over the home network. The
  device keys come from the eWeLink account through an app in eWeLink's
  developer centre (EWELINK_APP_ID and EWELINK_APP_SECRET in .env): press
  "Connect eWeLink" on the admin page and sign in once; they're kept in
  data/ewelink.json.
- `zigbee: <name>`: a Zigbee plug paired on the admin page.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import random
import secrets
import socket
import struct
import time
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel

from ..core import health, logbook
from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

AWAY_TICK = 60  # s: how often the lamps-while-away look
STATE_PATH = DATA_DIR / "lights.json"  # which lamps it turned on, and the rooms' auto switches
TUYA_PATH = DATA_DIR / "tuya.json"  # the Smart Life plugs' ids and local keys, from Tuya's cloud
TUYA_REGION = "eu"  # the Tuya project's data centre (Central Europe)
EWELINK_PATH = DATA_DIR / "ewelink.json"  # the SONOFF plugs' ids and device keys, and the eWeLink sign-in
EWELINK_SERVICE = "_ewelink._tcp.local."
EWELINK_LOGIN_PAGE = "https://c2ccdn.coolkit.cc/oauth/index.html"
KASA_PORT = 9999
FIND_EVERY = 600  # seconds between looking for the Kasa plugs on the network
FLASH = 0.8  # seconds on and off while the alarm flashes a light
FLASH_FOR = 30 * 60  # then it stays on, red, until someone disarms
SWITCH_TRY_FOR = 15  # seconds to keep trying a plug that doesn't answer (Wi-Fi plugs drop out for a few seconds)
NOT_ANSWERING_AFTER = 60  # seconds of failed looks before a plug shows as not answering
SENSOR_QUIET = 3 * 3600  # a motion sensor not heard from this long (they report hourly) is offline
TV_AWAKE_EMPTY = 2 * 3600  # seconds with no one seen in the room before a TV's left to switch itself off
TV_RETRY = 5 * 60  # seconds between tries at switching the TV on, if one failed
SETTLE = 20  # seconds after switching before a plug's reading counts as someone else's doing

router = APIRouter(prefix="/api/lights", tags=["lights"])


# --- Kasa's local protocol: JSON, XOR-"encrypted" with a rolling key -------------------------


def kasa_encode(text: str) -> bytes:
    key, out = 171, bytearray()
    for c in text.encode():
        key ^= c
        out.append(key)
    return bytes(out)


def kasa_decode(data: bytes) -> str:
    key, out = 171, bytearray()
    for c in data:
        out.append(key ^ c)
        key = c
    return out.decode(errors="replace")


async def kasa_call(host: str, body: dict[str, Any]) -> dict[str, Any]:
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, KASA_PORT), 5)
    try:
        data = kasa_encode(json.dumps(body))
        writer.write(struct.pack(">I", len(data)) + data)
        await writer.drain()
        size = struct.unpack(">I", await asyncio.wait_for(reader.readexactly(4), 5))[0]
        return json.loads(kasa_decode(await asyncio.wait_for(reader.readexactly(size), 5)))
    finally:
        writer.close()


async def kasa_find(seconds: float = 3) -> dict[str, dict[str, Any]]:
    """Every Kasa plug on the network that answers a broadcast: name -> {host, on}."""
    found: dict[str, dict[str, Any]] = {}

    class Listener(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
            try:
                info = json.loads(kasa_decode(data))["system"]["get_sysinfo"]
            except (ValueError, KeyError, TypeError):
                return
            found[str(info.get("alias") or addr[0])] = {"host": addr[0], "on": bool(info.get("relay_state")), "model": info.get("model")}

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind(("", 0))
    transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(Listener, sock=sock)
    try:
        transport.sendto(kasa_encode(json.dumps({"system": {"get_sysinfo": {}}})), ("255.255.255.255", KASA_PORT))
        await asyncio.sleep(seconds)
    finally:
        transport.close()
    return found


# --- Tapo, through python-kasa (Python 3.11+, so imported only when a Tapo lamp is set up) ------


def tapo_login() -> Any:
    from kasa import Credentials

    user, password = os.environ.get("TAPO_USERNAME", ""), os.environ.get("TAPO_PASSWORD", "")
    if not (user and password):
        raise RuntimeError("Set TAPO_USERNAME and TAPO_PASSWORD (the Tapo app's login) in .env")
    return Credentials(user, password)


async def tapo_find(seconds: int = 4) -> dict[str, str]:
    """Every Tapo device on the network that answers and accepts the login: name -> address.

    python-kasa's broadcast gets no answers under uvloop (which the dashboard
    runs on), so the search runs on a plain asyncio loop in a thread."""
    from kasa import Discover

    creds = tapo_login()

    async def search() -> dict[str, str]:
        found: dict[str, str] = {}
        for dev in (await Discover.discover(credentials=creds, discovery_timeout=seconds)).values():
            try:
                if not type(dev).__module__.startswith("kasa.iot"):  # Kasa's own plugs have the code above
                    await dev.update()
                    found[dev.alias or dev.host] = dev.host
            except Exception as e:
                log.info("lights: a Tapo device at %s didn't accept the login: %s", dev.host, e)
            finally:
                await dev.disconnect()
        return found

    return await asyncio.to_thread(asyncio.run, search())


async def tapo_connect(host: str) -> Any:
    from kasa import Discover

    dev = await Discover.discover_single(host, credentials=tapo_login())
    if dev is None:
        raise RuntimeError(f"No Tapo device answered at {host}")
    return dev


def tapo_colour(dev: Any) -> dict[str, Any] | None:
    """A Tapo colour light's colour as the phone pages show it; None for a plug or a plain bulb."""
    try:
        from kasa import Module

        light, effect = dev.modules.get(Module.Light), dev.modules.get(Module.LightEffect)
        if light is None or not light.has_feature("hsv"):
            return None
        h, s, _ = light.hsv
        out: dict[str, Any] = {"hue": h, "saturation": s, "brightness": light.brightness, "temp": light.color_temp if light.has_feature("color_temp") else 0}
        if effect is not None:
            out.update(effect=effect.effect, effects=[e for e in effect.effect_list if e != effect.LIGHT_EFFECTS_OFF])
        return out
    except Exception:
        return None


# --- Smart Life / Tuya, through tinytuya (blocking, so run in a thread) --------------------------


def tuya_cloud_devices() -> dict[str, dict[str, Any]]:
    """The Smart Life app's devices from Tuya's cloud: name -> {id, key, mac}."""
    import tinytuya

    key, secret = os.environ.get("TUYA_ACCESS_ID", ""), os.environ.get("TUYA_ACCESS_SECRET", "")
    if not (key and secret):
        raise RuntimeError("Set TUYA_ACCESS_ID and TUYA_ACCESS_SECRET (the Tuya developer project's) in .env")
    cloud = tinytuya.Cloud(apiRegion=TUYA_REGION, apiKey=key, apiSecret=secret)
    devices = cloud.getdevices(verbose=False)
    if cloud.error or not isinstance(devices, list):
        raise RuntimeError(f"Tuya's cloud said: {cloud.error or devices}")
    # Two with one name (a plug added twice leaves the old one behind, offline: 28 Nov's
    # Standing Lamp): the one that's online.
    raw = cloud.getdevices(verbose=True)
    online = {d.get("id"): bool(d.get("online")) for d in (raw.get("result") or [])} if isinstance(raw, dict) else {}
    out: dict[str, dict[str, Any]] = {}
    for d in sorted((d for d in devices if d.get("key")), key=lambda d: online.get(d["id"], False)):
        out[d["name"]] = {"id": d["id"], "key": d["key"], "mac": (d.get("mac") or "").lower()}  # online ones last, so they win
    return out


def arp_address(mac: str) -> str | None:
    """The address the Pi last saw a MAC at (the presence scan keeps this fresh)."""
    try:
        for line in open("/proc/net/arp").read().splitlines()[1:]:
            parts = line.split()
            if len(parts) > 3 and parts[3].lower() == mac and parts[2] != "0x0":
                return parts[0]
    except OSError:
        pass
    return None


def tuya_call(dev: dict[str, Any], on: bool | None = None) -> bool:
    """Read the plug's switch, or set it; returns whether it's on. dev: {id, key, host, version}."""
    import tinytuya

    plug = tinytuya.OutletDevice(dev["id"], dev["host"], dev["key"], version=dev["version"], connection_timeout=3, connection_retry_limit=1, connection_retry_delay=1)
    try:
        reply = plug.status() if on is None else plug.set_status(on, 1)
    finally:
        plug.close()
    if not isinstance(reply, dict) or "Error" in reply or "1" not in (reply.get("dps") or {}):
        raise RuntimeError(f"The plug said: {(reply or {}).get('Error') if isinstance(reply, dict) else reply}")
    return bool(reply["dps"]["1"])


# --- SONOFF / eWeLink: the plugs' "LAN control" -----------------------------------------------
# Each plug announces itself on the network (mDNS, _ewelink._tcp) with its state in the
# announcement, AES-encrypted with its device key; switching is an HTTP POST to the plug,
# encrypted the same way. The keys come from the eWeLink account, once, through eWeLink's own
# sign-in page (OAuth: developer-centre apps aren't allowed to sign in with a password).


def ewelink_sign(secret: str, message: bytes) -> str:
    return base64.b64encode(hmac.new(secret.encode(), message, hashlib.sha256).digest()).decode()


def ewelink_body(body: dict[str, Any]) -> bytes:
    """The JSON exactly as signed (as JavaScript's JSON.stringify writes it)."""
    return json.dumps(body, separators=(",", ":")).encode()


def _aes(devicekey: str, iv: bytes) -> Any:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    return Cipher(algorithms.AES(hashlib.md5(devicekey.encode()).digest()), modes.CBC(iv))


def ewelink_decrypt(devicekey: str, iv: str, data: str) -> dict[str, Any]:
    from cryptography.hazmat.primitives import padding

    d = _aes(devicekey, base64.b64decode(iv)).decryptor()
    padded = d.update(base64.b64decode(data)) + d.finalize()
    u = padding.PKCS7(128).unpadder()
    return json.loads(u.update(padded) + u.finalize())


def ewelink_encrypt(devicekey: str, payload: dict[str, Any]) -> tuple[str, str]:
    """(iv, data), both base64."""
    from cryptography.hazmat.primitives import padding

    iv = secrets.token_bytes(16)
    p = padding.PKCS7(128).padder()
    padded = p.update(json.dumps(payload, separators=(",", ":")).encode()) + p.finalize()  # no spaces, as the app sends it
    e = _aes(devicekey, iv).encryptor()
    return base64.b64encode(iv).decode(), base64.b64encode(e.update(padded) + e.finalize()).decode()


class SonoffLan:
    """Listens for the plugs' announcements (zeroconf runs in its own thread), so a look is instant."""

    def __init__(self) -> None:
        from zeroconf import ServiceBrowser, Zeroconf

        self.zc = Zeroconf()
        self.browser = ServiceBrowser(self.zc, EWELINK_SERVICE, handlers=[lambda **kw: None])

    def info(self, device_id: str) -> dict[str, Any] | None:
        """{host, port, txt} for the plug, from the latest announcement (asking if there's none). Blocking."""
        i = self.zc.get_service_info(EWELINK_SERVICE, f"eWeLink_{device_id}.{EWELINK_SERVICE}", 3000)
        if i is None or not i.parsed_addresses():
            return None
        txt = {k.decode(): (v.decode() if v is not None else "") for k, v in i.properties.items()}
        return {"host": i.parsed_addresses()[0], "port": i.port or 8081, "txt": txt}

    def close(self) -> None:
        self.zc.close()


# --- the rooms ---------------------------------------------------------------------------------


class RoomBody(BaseModel):
    on: bool | None = None  # switch the room's lamps
    lamp: str | None = None  # just this one of them (its name under lamps:)
    auto: bool | None = None  # movement turns them on and off
    # A colour light's colour (with `lamp`; it comes on too): a hue (0-360) and saturation (0-100),
    # or white at a colour temperature (kelvin); brightness (1-100); or one of its effects by name.
    hue: int | None = None
    saturation: int | None = None
    temp: int | None = None
    brightness: int | None = None
    effect: str | None = None

    def colour_change(self) -> bool:
        return any(v is not None for v in (self.hue, self.saturation, self.temp, self.brightness, self.effect))


@register
class Lights(Provider):
    id = "lights"
    refresh = timedelta(seconds=30)  # how often it asks the plugs whether they're on, and checks the off timers
    router = router

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.state: dict[str, Any] = load_json(STATE_PATH) or {}
        self.state.setdefault("rooms", {})
        self.kasa: dict[str, dict[str, Any]] = {}  # name -> {host, on}
        self.kasa_at = 0.0
        self.tapo: dict[str, Any] = {}  # name -> python-kasa Device, connected
        self.tapo_hosts: dict[str, str] = {}  # name -> address, from the last search
        self.tapo_at = 0.0
        self.tuya: dict[str, Any] = load_json(TUYA_PATH) or {}  # name -> {id, key, mac, host, version}
        self.tuya_cloud_at = 0.0
        self.ewelink: dict[str, Any] = load_json(EWELINK_PATH) or {}  # {region, rt, devices: name -> {id, key, model}}
        self.ewelink_at = 0.0
        self.ewelink_logins: dict[str, tuple[str, float]] = {}  # sign-ins under way: state -> (redirect URL, when)
        self.sonoff_lan: SonoffLan | None = None
        self.sonoff_set: dict[str, tuple[bool, float, str]] = {}  # name -> (on, when, the announcement's seq then)
        self.lamp_on: dict[str, bool | None] = {}  # lamp key -> on, as last read or set
        self.lamp_error: dict[str, str] = {}
        self.lamp_failing: dict[str, float] = {}  # lamp key -> when it stopped answering
        self.lock = asyncio.Lock()
        self.button_seen: dict[str, tuple[str, int]] = {}  # button -> (its last press, the second)
        self.flashing: dict[str, asyncio.Task] = {}  # lamp key -> its flashing, during the alarm
        self.tv_task: asyncio.Task | None = None  # switching the TV on or off, or looking whether it's on
        self.lamp_colour: dict[str, dict[str, Any] | None] = {}  # lamp key -> a colour light's colour, at the last look

    # --- config --------------------------------------------------------------------

    def rooms(self) -> list[dict[str, Any]]:
        return [{"off_minutes": 10} | r for r in self.settings.get("rooms") or [] if r.get("name")]

    def room_state(self, name: str) -> dict[str, Any]:
        return self.state["rooms"].setdefault(name, {"auto": True})

    @staticmethod
    def lamps(room: dict[str, Any]) -> list[tuple[str, str]]:
        """(kind, name) for each of the room's plugs."""
        out = []
        for lamp in room.get("lamps") or []:
            for kind in ("kasa", "tapo", "tuya", "sonoff", "zigbee"):
                if isinstance(lamp, dict) and lamp.get(kind):
                    out.append((kind, str(lamp[kind])))
        return out

    @classmethod
    def motion_lamps(cls, room: dict[str, Any]) -> list[tuple[str, str]]:
        """The room's lamps that come on and go off with movement (not those marked `motion: false`)."""
        quiet = {(k, str(l[k])) for l in room.get("lamps") or [] if isinstance(l, dict) and l.get("motion") is False for k in ("kasa", "tapo", "tuya", "sonoff", "zigbee") if l.get(k)}
        return [lamp for lamp in cls.lamps(room) if lamp not in quiet]

    def save(self) -> None:
        save_private_json(STATE_PATH, self.state)

    def _zigbee(self) -> Any:
        return self.hub.providers.get("zigbee") if self.hub else None

    # --- plugs -----------------------------------------------------------------------

    async def kasa_host(self, name: str) -> str:
        if name.replace(".", "").isdigit():
            return name  # an address
        if name not in self.kasa or time.time() - self.kasa_at > FIND_EVERY:
            self.kasa, self.kasa_at = await kasa_find(), time.time()
            if self.kasa:
                log.info("lights: Kasa plugs: %s", ", ".join(f"{k} ({v['host']})" for k, v in self.kasa.items()))
        if name not in self.kasa:
            raise RuntimeError(f"No Kasa plug called {name!r} answered on the network (is it plugged in?)")
        return self.kasa[name]["host"]

    async def tapo_device(self, name: str) -> Any:
        """The python-kasa Device for a Tapo lamp, kept connected between looks."""
        if name not in self.tapo:
            host = name
            if not name.replace(".", "").isdigit():  # a name, not an address
                if time.time() - self.tapo_at > 60:  # don't search the network on every look for a lamp that's switched off
                    self.tapo_hosts, self.tapo_at = await tapo_find(), time.time()
                    if self.tapo_hosts:
                        log.info("lights: Tapo devices: %s", ", ".join(f"{k} ({v})" for k, v in self.tapo_hosts.items()))
                        self.state["tapo_hosts"] = self.state.get("tapo_hosts", {}) | self.tapo_hosts
                        self.save()
                # A search sometimes misses a device that's there: try where it was last time.
                host = self.tapo_hosts.get(name) or self.state.get("tapo_hosts", {}).get(name)
                if host is None:
                    raise RuntimeError(f"No Tapo device called {name!r} answered on the network (is it switched on, with Third-Party Compatibility on in the Tapo app?)")
            self.tapo[name] = await tapo_connect(host)
        return self.tapo[name]

    async def tapo_forget(self, name: str) -> None:
        """After a failure: connect afresh next time (it may have a new address)."""
        dev = self.tapo.pop(name, None)
        self.tapo_hosts.pop(name, None)
        if dev is not None:
            try:
                await dev.disconnect()
            except Exception:
                pass

    async def tuya_device(self, name: str) -> dict[str, Any]:
        """The plug's id, local key and address: the key from Tuya's cloud (once), the address by its MAC."""
        dev = self.tuya.get(name)
        if dev is None:
            if time.time() - self.tuya_cloud_at < 3600:
                raise RuntimeError(f"No Smart Life device called {name!r} in the Tuya project (is the Smart Life app linked?)")
            self.tuya_cloud_at = time.time()
            self.tuya = {k: self.tuya.get(k, {}) | v for k, v in (await asyncio.to_thread(tuya_cloud_devices)).items()}
            save_private_json(TUYA_PATH, self.tuya)
            log.info("lights: Smart Life devices: %s", ", ".join(self.tuya))
            if name not in self.tuya:
                raise RuntimeError(f"No Smart Life device called {name!r} in the Tuya project (is the Smart Life app linked?)")
            dev = self.tuya[name]
        host = arp_address(dev["mac"]) if dev.get("mac") else None
        if host is None and not dev.get("host"):
            raise RuntimeError(f"{name} isn't on the home network (is it switched on at the wall?)")
        if host and host != dev.get("host"):
            dev["host"] = host
            save_private_json(TUYA_PATH, self.tuya)
        dev.setdefault("version", 3.3)
        return dev

    async def tuya_switch(self, name: str, on: bool | None) -> bool:
        dev = await self.tuya_device(name)
        try:
            return await asyncio.to_thread(tuya_call, dev, on)
        except Exception:
            # Newer plugs speak a later version of the protocol: try those before giving up.
            for version in (3.4, 3.5):
                try:
                    result = await asyncio.to_thread(tuya_call, dev | {"version": version}, on)
                except Exception:
                    continue
                dev["version"] = version
                save_private_json(TUYA_PATH, self.tuya)
                return result
            raise

    # --- SONOFF / eWeLink ---

    @staticmethod
    def ewelink_app() -> tuple[str, str]:
        app_id, secret = os.environ.get("EWELINK_APP_ID", ""), os.environ.get("EWELINK_APP_SECRET", "")
        if not (app_id and secret):
            raise RuntimeError("Set EWELINK_APP_ID and EWELINK_APP_SECRET in .env (an app in eWeLink's developer centre, dev.ewelink.cc)")
        return app_id, secret

    async def ewelink_api(self, method: str, path: str, body: dict[str, Any] | None = None, token: str | None = None, region: str | None = None) -> dict[str, Any]:
        """eWeLink's cloud API: signed with the app secret, or with the account's access token."""
        app_id, secret = self.ewelink_app()
        url = f"https://{region or self.ewelink.get('region') or 'eu'}-apia.coolkit.cc{path}"
        headers = {"X-CK-Appid": app_id, "Content-Type": "application/json"}
        content = ewelink_body(body) if body is not None else None
        headers["Authorization"] = f"Bearer {token}" if token else f"Sign {ewelink_sign(secret, content or b'')}"
        r = await self.http.request(method, url, content=content, headers=headers, timeout=15)
        r.raise_for_status()
        reply = r.json()
        if reply.get("error"):
            raise RuntimeError(f"eWeLink said: {reply.get('msg') or reply.get('error')}")
        return reply.get("data") or {}

    async def ewelink_devices(self, token: str) -> None:
        """The account's devices and their keys, into data/ewelink.json."""
        data = await self.ewelink_api("GET", "/v2/device/thing?num=0", token=token)
        devices = {}
        for thing in data.get("thingList") or []:
            d = thing.get("itemData") or {}
            if d.get("deviceid") and d.get("devicekey"):
                extra = d.get("extra") or {}
                rssi = (d.get("params") or {}).get("rssi")
                devices[d.get("name") or d["deviceid"]] = {
                    "id": d["deviceid"],
                    "key": d["devicekey"],
                    "model": extra.get("model") or d.get("productModel"),
                    "uiid": extra.get("uiid"),
                    "rssi": rssi if isinstance(rssi, int) else None,  # its Wi-Fi signal, dBm
                    "online": d.get("online"),
                }
        self.ewelink["devices"] = devices
        self.ewelink["devices_at"] = time.time()
        save_private_json(EWELINK_PATH, self.ewelink)
        log.info("lights: eWeLink devices: %s", ", ".join(f"{k} ({v['id']})" for k, v in devices.items()) or "none")

    async def ewelink_signed_in(self, code: str, region: str, redirect: str) -> None:
        """After eWeLink's sign-in page: swap its code for tokens, then fetch the device keys."""
        data = await self.ewelink_api("POST", "/v2/user/oauth/token", {"code": code, "redirectUrl": redirect, "grantType": "authorization_code"}, region=region)
        self.ewelink.update(region=region, rt=data.get("refreshToken"), rt_until=(data.get("rtExpiredTime") or 0) / 1000 or None)
        await self.ewelink_devices(data["accessToken"])

    async def ewelink_refresh(self) -> None:
        """The account's devices again (new plugs, keys, Wi-Fi signals), signing in with the refresh token."""
        if not self.ewelink.get("rt"):
            raise RuntimeError("eWeLink isn't connected: press Connect eWeLink")
        self.ewelink_at = time.time()
        data = await self.ewelink_api("POST", "/v2/user/refresh", {"rt": self.ewelink["rt"]})
        self.ewelink["rt"] = data.get("rt") or self.ewelink["rt"]
        await self.ewelink_devices(data["at"])

    async def sonoff_device(self, name: str) -> dict[str, Any]:
        devices = self.ewelink.get("devices") or {}
        dev = devices.get(name) or next((d for d in devices.values() if d["id"] == name), None)
        if dev is None and self.ewelink.get("rt") and time.time() - self.ewelink_at > 3600:
            # A plug added since: sign in again with the refresh token and look.
            await self.ewelink_refresh()
            dev = (self.ewelink.get("devices") or {}).get(name)
        if dev is None:
            raise RuntimeError(f"No eWeLink device called {name!r} (press Connect eWeLink on the admin page)")
        return dev

    async def sonoff_state(self, name: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        """(device, where it is, its state) from its latest announcement on the network."""
        dev = await self.sonoff_device(name)
        if self.sonoff_lan is None:
            self.sonoff_lan = await asyncio.to_thread(SonoffLan)
        at = await asyncio.to_thread(self.sonoff_lan.info, dev["id"])
        if at is None:
            raise RuntimeError(f"{name} isn't answering on the network (is it plugged in, with LAN control on in the eWeLink app?)")
        txt = at["txt"]
        data = "".join(txt.get(f"data{i}", "") for i in range(1, 5))
        params = ewelink_decrypt(dev["key"], txt["iv"], data) if txt.get("encrypt") == "true" else json.loads(data or "{}")
        return dev, at, params

    @staticmethod
    def sonoff_is_on(params: dict[str, Any]) -> bool:
        if "switch" in params:
            return params["switch"] == "on"
        switches = params.get("switches") or []
        if switches:
            return switches[0].get("switch") == "on"
        raise RuntimeError(f"Unexpected SONOFF state: {sorted(params)}")

    async def sonoff_read(self, name: str) -> bool:
        dev, at, params = await self.sonoff_state(name)
        on = self.sonoff_is_on(params)
        # The plug announces its new state a moment after switching: until then, trust what was set.
        was = self.sonoff_set.get(name)
        if was and at["txt"].get("seq") == was[2] and time.time() - was[1] < SETTLE:
            return was[0]
        return on

    async def sonoff_switch(self, name: str, on: bool) -> None:
        dev, at, params = await self.sonoff_state(name)
        state = "on" if on else "off"
        if "switches" in params and "switch" not in params:
            # Newer plugs (S60TPG, POWR3: uiid 190) refuse this without "operSide" (error 400); older ones may refuse it with.
            path = "/zeroconf/switches"
            plain = {"switches": [{"outlet": 0, "switch": state}]}
            tries = [plain | {"operSide": 1}, plain] if dev.get("uiid") in (190, None) else [plain, plain | {"operSide": 1}]
        else:
            path, tries = "/zeroconf/switch", [{"switch": state}]
        for payload in tries:
            iv, data = ewelink_encrypt(dev["key"], payload)
            body = {"sequence": str(int(time.time() * 1000)), "deviceid": dev["id"], "selfApikey": "123", "iv": iv, "encrypt": True, "data": data}
            r = await self.http.post(f"http://{at['host']}:{at['port']}{path}", json=body, headers={"Connection": "close"}, timeout=5)
            r.raise_for_status()
            error = r.json().get("error")
            if not error:
                break
        else:
            raise RuntimeError(f"The plug said: error {error}")
        self.sonoff_set[name] = (on, time.time(), at["txt"].get("seq", ""))

    async def read(self, kind: str, name: str) -> bool | None:
        if kind == "sonoff":
            return await self.sonoff_read(name)
        if kind == "tuya":
            return await self.tuya_switch(name, None)
        if kind == "tapo":
            if f"tapo:{name}" in self.flashing:
                return True  # the alarm's flashing it: asking it at the same time can upset the connection
            dev = await self.tapo_device(name)
            await dev.update()
            self.lamp_colour[f"tapo:{name}"] = tapo_colour(dev)
            return bool(dev.is_on)
        if kind == "kasa":
            info = (await kasa_call(await self.kasa_host(name), {"system": {"get_sysinfo": {}}}))["system"]["get_sysinfo"]
            return bool(info.get("relay_state"))
        z = self._zigbee()
        reading = z.readings.get(name, {}) if z else {}
        return {"ON": True, "OFF": False}.get(str(reading.get("state")).upper())

    async def switch(self, kind: str, name: str, on: bool) -> None:
        """Switch a plug, trying again for SWITCH_TRY_FOR seconds if it doesn't answer."""
        key = f"{kind}:{name}"
        until = time.monotonic() + SWITCH_TRY_FOR
        while True:
            try:
                await self._switch(kind, name, on)
                self.lamp_on[key] = on
                self.lamp_error.pop(key, None)
                self.lamp_failing.pop(key, None)
                return
            except Exception as e:
                # Look for the plug again next time: it may have a new address.
                if kind == "kasa":
                    self.kasa_at = 0
                elif kind == "tapo":
                    await self.tapo_forget(name)
                if time.monotonic() + 2 < until:
                    log.info("lights: %s didn't answer (%s); trying again", key, e)
                    await asyncio.sleep(2)
                    continue
                self.lamp_error[key] = str(e)
                self.lamp_failing.setdefault(key, time.time())
                log.warning("lights: couldn't switch %s %s: %s", key, "on" if on else "off", e)
                return

    async def _switch(self, kind: str, name: str, on: bool) -> None:
        if kind == "sonoff":
            await self.sonoff_switch(name, on)
        elif kind == "tuya":
            await self.tuya_switch(name, on)
        elif kind == "tapo":
            dev = await self.tapo_device(name)
            await (dev.turn_on() if on else dev.turn_off())
        elif kind == "kasa":
            await kasa_call(await self.kasa_host(name), {"system": {"set_relay_state": {"state": int(on)}}})
        else:
            z = self._zigbee()
            if z is None:
                raise RuntimeError("Zigbee isn't enabled")
            await z.publish(f"{name}/set", {"state": "ON" if on else "OFF"})

    async def set_room(self, room: dict[str, Any], on: bool, by_us: bool, only: list[tuple[str, str]] | None = None) -> None:
        """The room's lamps (or `only` some of them) on or off."""
        now = time.time()
        await asyncio.gather(*(self.switch(kind, name, on) for kind, name in only or self.lamps(room)))
        rs = self.room_state(room["name"])
        rs["switched_at"] = now
        if only is None or on:
            # Someone switching a lamp on keeps the room's lamps on; one lamp off by hand
            # leaves the others to movement as they were.
            rs["ours"] = on and by_us
        self.save()

    async def by_hand(self, room: dict[str, Any], on: bool, only: list[tuple[str, str]] | None, where: str) -> None:
        """Lamps switched by someone (the phone page, a button); hold the lock."""
        rs = self.room_state(room["name"])
        await self.set_room(room, on, by_us=False, only=only)
        what = only[0][1] if only and len(only) == 1 else f"{room['name']} lamps"
        logbook.record("lights", f"{what} switched {'on' if on else 'off'} from {where}", "lamp" if on else "lamp-off", room=room["name"])
        if not on and rs.get("occupied") and not any(self.lamp_on.get(f"{k}:{n}") for k, n in self.motion_lamps(room)):
            rs["held_off"] = True  # switched off while they're there: movement leaves them off until it's empty

    async def switch_room(self, room_name: str, where: str, on: bool | None = None, lamp: str | None = None, auto: bool | None = None) -> list[str]:
        """A room's lamps (or one of them) on or off, or following movement again, as from the phone
        page (the office speaker). The lamps that didn't answer; LookupError for no such room or lamp."""
        room = next((r for r in self.rooms() if r["name"].lower() == room_name.lower()), None)
        if room is None:
            raise LookupError(f"no room called {room_name}")
        only = None
        if lamp is not None:
            only = [(k, n) for k, n in self.lamps(room) if n.lower() == lamp.lower()]
            if not only:
                raise LookupError(f"no lamp called {lamp} in the {room['name']}")
        async with self.lock:
            rs = self.room_state(room["name"])
            if auto is not None:
                if rs.get("auto", True) != auto:
                    logbook.record("lights", f"{room['name']}: lamps {'follow movement again' if auto else 'no longer follow movement'} (from {where})", "lamp", room=room["name"])
                rs["auto"] = auto
            if on is not None:
                await self.by_hand(room, on, only, where)
            self.save()
            errors = [self.lamp_error[f"{k}:{n}"] for k, n in only or self.lamps(room) if f"{k}:{n}" in self.lamp_error] if on is not None else []
        self.request_refresh()
        return errors

    # --- Zigbee buttons (from zigbee.py) ------------------------------------------------------

    def room_for_button(self, button: str) -> tuple[dict[str, Any], str] | None:
        for room in self.rooms():
            buttons = room.get("buttons") or {}
            if button in buttons:
                return room, str(buttons[button])
        return None

    async def on_button(self, button: str, action: str) -> None:
        """A button pressed: `single` its lamp on or off, `double` all the room's lamps.
        (Buttons name their presses differently: SONOFF single/double/long, Tuya single/double/hold.)"""
        found = self.room_for_button(button)
        if found is None:
            return
        room, lamp = found
        action = action.lower()
        now = time.time()
        if self.button_seen.get(button) == (action, int(now)):
            return  # the same press reported twice
        self.button_seen[button] = (action, int(now))
        if action in ("single", "click", "press", "on", "off", "toggle"):
            only = [(k, n) for k, n in self.lamps(room) if n.lower() == lamp.lower()]
            if not only:
                log.warning("lights: button %s is for %r, which isn't a lamp in the %s", button, lamp, room["name"])
                return
        elif action in ("double", "double_click", "double_press"):
            only = self.lamps(room)
        elif action in ("long", "hold", "long_press") and room.get("long_press") == "goodnight":
            await self.goodnight(button)
            return
        else:
            return  # released...
        async with self.lock:
            states = await asyncio.gather(*(self.read(k, n) for k, n in only), return_exceptions=True)
            known = [self.lamp_on.get(f"{k}:{n}") if isinstance(st, BaseException) or st is None else st for (k, n), st in zip(only, states)]
            on = not any(known)
            log.info("lights: %s pressed (%s): %s %s", button, action, "on" if on else "off", ", ".join(n for _, n in only))
            await self.by_hand(room, on, None if len(only) == len(self.lamps(room)) else only, f"the {button}")
            self.save()
        self.request_refresh()

    async def goodnight(self, button: str, night: bool = True) -> None:
        """Bedtime: every lamp off, the TV off, night mode on (not with `night` False: the iPad's
        button in the daytime). Never disarms anything."""
        by = f"from the {button}"
        log.info("lights: goodnight %s", by)
        problems: list[str] = []
        async with self.lock:
            for room in self.rooms():
                lamps = self.lamps(room)
                if not lamps:
                    continue
                await self.set_room(room, False, by_us=False)
                problems += [self.lamp_error[f"{k}:{n}"] for k, n in lamps if f"{k}:{n}" in self.lamp_error]
                rs = self.room_state(room["name"])
                if rs.get("occupied"):
                    rs["held_off"] = True  # off by hand: the bed sensor doesn't put them back on
            self.save()
        tv_off = False
        tvp = self.hub.providers.get("tv") if self.hub else None
        if tvp:
            for tv_id, rec in list(getattr(tvp, "tvs", {}).items()):
                if rec.get("kind", "lg") != "lg":
                    continue
                try:
                    if await tvp.is_on(rec):
                        await tvp.command(tv_id, "off")
                        tv_off = True
                except Exception as e:
                    problems.append(f"the TV: {e}")
        logbook.record("lights", f"Goodnight {by}: lamps off" + (", TV off" if tv_off else ""), "lamp-off")
        sec = self.hub.providers.get("security") if self.hub else None
        if sec is None:
            return
        if not night:
            if problems:
                await sec.notify("Lamps off: not everything went off", "; ".join(problems), priority=3, tags=["warning"], click=False)
            self.request_refresh()
            return
        if sec.armed:
            msg = "Lamps off" + (" and the TV off" if tv_off else "") + f"; it was already {'in night mode' if sec.night else 'armed'}."
            await sec.notify("Goodnight", msg + (" Not answering: " + "; ".join(problems) if problems else ""), priority=2, tags=["crescent_moon"], click=False)
            return
        await sec.arm(by, night=True)  # its own "Night mode on" to the phones
        if problems:
            await sec.notify("Goodnight: not everything went off", "; ".join(problems), priority=3, tags=["warning"], click=False)
        self.request_refresh()

    # --- colour lights (the Tapo strip) ------------------------------------------------------

    async def set_colour(self, name: str, body: RoomBody) -> str:
        """A Tapo colour light on, at a colour, a white, a brightness or an effect. Says what it did."""
        from kasa import Module

        if f"tapo:{name}" in self.flashing:
            raise HTTPException(409, "The alarm's flashing it")
        dev = await self.tapo_device(name)
        await dev.update()
        light, effect = dev.modules.get(Module.Light), dev.modules.get(Module.LightEffect)
        if light is None or not light.has_feature("hsv"):
            raise HTTPException(400, f"{name} isn't a colour light")
        bri = max(1, min(100, body.brightness)) if body.brightness is not None else None
        if not dev.is_on:
            await dev.turn_on()
        if body.effect is not None:
            if effect is None or body.effect not in effect.effect_list:
                raise HTTPException(400, f"{name} has no effect called {body.effect!r}")
            await effect.set_effect(body.effect)
            said = f"{body.effect}" if body.effect != effect.LIGHT_EFFECTS_OFF else "effect off"
        elif body.temp is not None or body.hue is not None or body.saturation is not None:
            if effect is not None and effect.effect != effect.LIGHT_EFFECTS_OFF:
                await effect.set_effect(effect.LIGHT_EFFECTS_OFF)
            if body.temp is not None:
                feat = light.get_feature("color_temp")
                lo, hi = (feat.minimum_value, feat.maximum_value) if feat else (2500, 6500)
                k = max(lo, min(hi, body.temp))
                await light.set_color_temp(k, brightness=bri)
                said = f"white, {k}K"
            else:
                h, s, v = light.hsv
                hue = body.hue % 360 if body.hue is not None else h
                sat = max(0, min(100, body.saturation)) if body.saturation is not None else s
                await light.set_hsv(hue, sat, bri or light.brightness or 100)
                said = f"colour {hue}°"
        else:
            await light.set_brightness(bri)
            said = f"brightness {bri}%"
        if bri is not None and "brightness" not in said:
            said += f" at {bri}%"
        await dev.update()
        self.lamp_colour[f"tapo:{name}"] = tapo_colour(dev)
        self.lamp_on[f"tapo:{name}"] = True
        return said

    # --- the house alarm (from security.py) ------------------------------------------------

    def all_lamps(self) -> list[dict[str, Any]]:
        """Every room's lamps, as under `lamps:` (for the alarm in away mode)."""
        return [l for r in self.rooms() for l in r.get("lamps") or [] if isinstance(l, dict)]

    async def alarm_tvs(self, on: bool) -> None:
        """The alarm in away mode: both TVs on, showing the dashboard (and so its flashing warning);
        on=False: those it switched on, off again."""
        tvp = self.hub.providers.get("tv") if self.hub else None
        if not tvp:
            return
        ours = self.state.setdefault("alarm_tvs", [])
        jobs = []
        lg = tvp.lg(tvp.settings.get("athaan_tv_name"))
        rooms = [(r["name"], t) for r in self.rooms() if (t := self.tv_settings(r)) and t["kind"] == "chromecast" and t.get("ir")]

        async def lg_tv(tv_id: str, rec: dict[str, Any]) -> None:
            if on:
                was = await tvp.is_on(rec)
                await tvp.command(tv_id, "show")
                if not was:
                    ours.append(f"lg:{tv_id}")
            elif f"lg:{tv_id}" in ours:
                await tvp.command(tv_id, "off")

        async def cast_tv(room_name: str, t: dict[str, Any]) -> None:
            found = self.tv_found(t)
            if not found:
                return
            _, tv_id, rec = found
            if on:
                was = await tvp.is_on(rec)
                await tvp.command(tv_id, "show")  # the power button if it's off, its input, the dashboard
                if not was:
                    ours.append(f"room:{room_name}")
            elif f"room:{room_name}" in ours and await tvp.is_on(rec):
                await self.tv_power(t)

        if lg:
            jobs.append(lg_tv(*lg))
        jobs += [cast_tv(n, t) for n, t in rooms]
        for r in await asyncio.gather(*jobs, return_exceptions=True):
            if isinstance(r, Exception):
                log.warning("lights: alarm: a TV: %s", r)
        if not on:
            ours.clear()
        self.save()

    # --- lamps while the house is armed (away) ----------------------------------------------

    async def start(self) -> None:
        while True:
            await asyncio.sleep(AWAY_TICK)
            try:
                async with self.lock:
                    await self.away_tick()
            except Exception:
                log.exception("lights: lamps while away")

    def away(self) -> bool:
        sec = self.hub.providers.get("security") if self.hub else None
        return bool(sec and sec.armed and not sec.night)

    async def away_tick(self) -> None:
        """One look (every AWAY_TICK): which lamps should be on now (see the top of this file)."""
        sim: dict[str, Any] = self.state.setdefault("away", {})  # lamp key -> {until, room}
        now = time.time()
        dark = self.dark_outside({"dusk_minutes": 0})
        if not self.away() or self.settings.get("away_lamps") is False:
            if sim:
                await self.away_end(handed=True)
            return
        if self.state.get("alarm_saved"):
            return  # the alarm has every lamp on
        if not dark:
            if sim:
                await self.away_end(handed=False)
            return
        hm = datetime.now(ZoneInfo(self.config.location.get("timezone", "Europe/London"))).strftime("%H:%M")
        bedroom = lambda room: "bedroom" in room["name"].lower()
        lamps = [(r, k, n) for r in self.rooms() for k, n in self.lamps(r)]
        down = [x for x in lamps if not bedroom(x[0])]
        beds = [x for x in lamps if bedroom(x[0])]
        kitchen = [x for x in down if "kitchen" in x[0]["name"].lower()]

        # Off: those whose time's up, and downstairs ones once it's bedtime.
        for key, v in list(sim.items()):
            if now >= v["until"] or (v.get("down") and hm >= "23:00"):
                await self.away_switch(key, v["room"], False)
                sim.pop(key)
                self.state["away_prev"] = key  # not straight back on

        def pick(choices: list[tuple[dict[str, Any], str, str]], minutes: tuple[int, int], down: bool) -> None:
            busy = {v["room"] for v in sim.values()}
            free = [x for x in choices if f"{x[1]}:{x[2]}" not in sim and f"{x[1]}:{x[2]}" != self.state.get("away_prev") and not self.lamp_on.get(f"{x[1]}:{x[2]}") and x[0]["name"] not in busy]
            if free:
                r, k, n = random.choice(free)
                sim[f"{k}:{n}"] = {"until": now + random.randint(*minutes) * 60, "room": r["name"], "down": down}
                self.state["away_switch"] = f"{k}:{n}"

        if "06:00" <= hm:
            if hm < "23:00":  # the evening (and from 06:00, the morning until sunrise)
                self.state.pop("away_bed_done", None)
                morning = hm < "12:00"
                want = 1 if morning else (2 if random.random() < 0.4 else 1)
                if len(sim) < want and now >= self.state.get("away_next", 0):
                    pick((kitchen + [x for x in down if "dining" in x[0]["name"].lower()]) if morning else down, (60, 120) if morning else (20, 90), True)
                    self.state["away_next"] = now + random.randint(1, 8) * 60  # not all at once
            elif not any(not v.get("down") for v in sim.values()) and not self.state.get("away_bed_done"):
                pick(beds or down, (10, 35), False)  # bedtime: a bedside lamp a while
                self.state["away_bed_done"] = True
        else:  # the small hours: now and then a lamp for a few minutes
            if not sim and random.random() < 0.25 / 60:  # about one in four hours
                pick(beds + (kitchen or down), (3, 12), False)
        new = self.state.pop("away_switch", None)
        if new:
            await self.away_switch(new, sim[new]["room"], True)
        self.save()

    async def away_switch(self, key: str, room_name: str, on: bool) -> None:
        kind, name = key.split(":", 1)
        rs = self.room_state(room_name)
        rs["switched_at"] = time.time()  # not mistaken for someone's hand
        await self.switch(kind, name, on)
        log.info("lights: away: %s %s", name, "on" if on else "off")
        if not self.state.get("away_logged"):
            self.state["away_logged"] = True
            logbook.record("lights", "Lamps on and off at random while the house is armed", "lamp")

    async def away_end(self, handed: bool) -> None:
        """Sunrise: the lamps it turned on, off. Disarmed (handed): left on, for the rooms' movement
        to switch off once they're empty."""
        sim = self.state.get("away", {})
        for key, v in list(sim.items()):
            if handed:
                self.room_state(v["room"])["ours"] = True
            else:
                await self.away_switch(key, v["room"], False)
        sim.clear()
        for k in ("away_next", "away_bed_done", "away_logged", "away_prev"):
            self.state.pop(k, None)
        self.save()

    async def alarm(self, lamps: list[Any], on: bool) -> None:
        """While the alarm sounds: these lamps on, and flashing red if they're colour lights (Tapo).
        Off again (on=False, at disarming): each goes back to how it was."""
        if not on:
            await self.stop_flashing()
        async with self.lock:
            saved = self.state.setdefault("alarm_saved", {})
            for kind, name in self.lamps({"lamps": lamps}):
                key = f"{kind}:{name}"
                try:
                    if on and key not in saved:
                        saved[key] = await self._alarm_on(kind, name) | {"since": time.time()}
                        log.info("lights: alarm: %s on%s", name, ", flashing red" if saved[key].get("colour") else "")
                    elif not on and key in saved:
                        await self._alarm_off(kind, name, saved[key])
                        saved.pop(key)
                        log.info("lights: alarm over: %s back as it was", name)
                except Exception as e:
                    log.warning("lights: alarm: couldn't change %s: %s", name, e)
                    if not on:
                        saved.pop(key, None)  # don't keep trying at every disarm
            self.save()
        if on:
            self.start_flashing()
        self.request_refresh()

    def start_flashing(self) -> None:
        """Flash the colour lights the alarm turned red (also after a restart mid-alarm)."""
        for key, snap in self.state.get("alarm_saved", {}).items():
            task = self.flashing.get(key)
            if snap.get("colour") and (task is None or task.done()) and time.time() - snap.get("since", 0) < FLASH_FOR:
                self.flashing[key] = asyncio.get_running_loop().create_task(self._flash(key.split(":", 1)[1], snap.get("since", time.time())))

    async def stop_flashing(self) -> None:
        tasks = list(self.flashing.values())
        self.flashing.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _flash(self, name: str, since: float) -> None:
        from kasa import Module

        on, failures = False, 0
        try:
            while time.time() - since < FLASH_FOR:
                try:
                    dev = await self.tapo_device(name)
                    # Full red and nearly dark, rather than on and off: quicker, and the strip never looks switched off.
                    await dev.modules[Module.Light].set_brightness(1 if on else 100)
                    on, failures = not on, 0
                except Exception as e:
                    failures += 1
                    if failures == 1:
                        log.warning("lights: alarm: couldn't flash %s: %s", name, e)
                    await asyncio.sleep(5)
                await asyncio.sleep(FLASH)
        finally:
            if on is False:  # leave it bright red rather than dim
                try:
                    await (await self.tapo_device(name)).modules[Module.Light].set_brightness(100)
                except Exception:
                    pass

    async def _alarm_on(self, kind: str, name: str) -> dict[str, Any]:
        if kind != "tapo":
            was = await self.read(kind, name)
            await self.switch(kind, name, True)
            return {"on": was}
        from kasa import Module

        dev = await self.tapo_device(name)
        await dev.update()
        light, effect = dev.modules.get(Module.Light), dev.modules.get(Module.LightEffect)
        snap: dict[str, Any] = {"on": dev.is_on}
        if light is not None and light.has_feature("hsv"):
            snap.update(colour=True, hsv=list(light.hsv), color_temp=light.color_temp if light.has_feature("color_temp") else 0, brightness=light.brightness)
            if effect is not None:
                snap["effect"] = effect.effect
                if effect.effect != effect.LIGHT_EFFECTS_OFF:
                    await effect.set_effect(effect.LIGHT_EFFECTS_OFF)
            await dev.turn_on()
            await light.set_hsv(0, 100, 100)
        else:
            await dev.turn_on()
        return snap

    async def _alarm_off(self, kind: str, name: str, snap: dict[str, Any]) -> None:
        if kind != "tapo":
            if snap.get("on") is False:
                await self.switch(kind, name, False)
            return
        from kasa import Module

        dev = await self.tapo_device(name)
        await dev.update()
        light, effect = dev.modules.get(Module.Light), dev.modules.get(Module.LightEffect)
        if snap.get("colour") and light is not None:
            if effect is not None and snap.get("effect") not in (None, effect.LIGHT_EFFECTS_OFF):
                await effect.set_effect(snap["effect"])
            elif snap.get("color_temp"):
                await light.set_color_temp(snap["color_temp"], brightness=snap["brightness"])
            else:
                await light.set_hsv(*snap["hsv"])
        if not snap.get("on"):
            await dev.turn_off()

    # --- movement (from zigbee.py) ---------------------------------------------------------

    def sensor_reading(self, room: dict[str, Any]) -> dict[str, Any] | None:
        """The room's motion sensor's latest report (from zigbee.py)."""
        z, name = self._zigbee(), str(room.get("sensor") or "").lower()
        if not z or not name:
            return None
        # The newest: an old reading can linger under the sensor's earlier name ("Dining room motion")
        found = [r for k, r in getattr(z, "readings", {}).items() if k.lower() == name]
        return max(found, key=lambda r: r.get("_at") or 0, default=None)

    def sensor_heard(self, room: dict[str, Any]) -> float | None:
        """When the room's motion sensor last reported anything."""
        r = self.sensor_reading(room)
        return (r.get("_at") or 0) if r is not None else None

    def room_for_sensor(self, sensor: str) -> dict[str, Any] | None:
        return next((r for r in self.rooms() if str(r.get("sensor", "")).lower() == sensor.lower()), None)

    def dark_outside(self, room: dict[str, Any]) -> bool | None:
        """From `dusk_minutes` before sunset until sunrise (today's, from the weather forecast); None if not known."""
        today = ((self.hub.get("weather") if self.hub else None) or {}).get("data", {}) or {}
        sun = today.get("today") or {}
        try:
            rise = datetime.fromisoformat(sun["sunrise"])
            dusk = datetime.fromisoformat(sun["sunset"]) - timedelta(minutes=room.get("dusk_minutes", 30))
        except (KeyError, TypeError, ValueError):
            return None
        now = datetime.now(ZoneInfo(self.config.location.get("timezone", "Europe/London"))).replace(tzinfo=None)
        if rise.date() != now.date():  # yesterday's forecast, just after midnight
            return now.hour < 12 or now.time() >= dusk.time()
        return now < rise or now >= dusk

    def in_quiet_hours(self, room: dict[str, Any], now: float) -> bool:
        """Within the room's `quiet_hours` ["23:00", "07:00"], when movement leaves its lamps off."""
        q = room.get("quiet_hours")
        if not q or len(q) != 2:
            return False
        start, end = ((int(h) * 60 + int(m)) for h, m in (str(x).split(":") for x in q))
        d = datetime.fromtimestamp(now, ZoneInfo(self.config.location.get("timezone", "Europe/London")))
        m = d.hour * 60 + d.minute
        return (start <= m or m < end) if start > end else (start <= m < end)

    async def on_motion(self, sensor: str, reading: dict[str, Any]) -> None:
        """A motion sensor's report: occupancy true or false, and the light level with movement."""
        room = self.room_for_sensor(sensor)
        if room is None:
            return
        now = time.time()
        async with self.lock:
            rs = self.room_state(room["name"])
            if reading.get("occupancy") is False:
                if rs.get("occupied") and now - rs.get("stay_from", now) >= room.get("stay_minutes", 5) * 60:
                    rs["stayed_until"] = now  # a real stay (in bed), not sitting on it a moment
                rs.update(occupied=False, clear_at=now)
                self.save()
                return
            if reading.get("occupancy") is not True:
                return
            if not rs.get("occupied"):
                logbook.record("lights", f"Movement in the {room['name']}", "motion", room=room["name"])
                rs["stay_from"] = now
                again = room.get("again_minutes")
                if again and rs.get("stayed_until") and now - rs["stayed_until"] < again * 60 and not any(self.lamp_on.get(f"{k}:{n}") for k, n in self.motion_lamps(room)):
                    rs["held_off"] = True  # back within again_minutes (back to bed in the night): leave the lamps off
            rs.update(occupied=True, motion_at=now)
            if reading.get("illumination"):
                rs["light"] = reading["illumination"]
            elif isinstance(reading.get("illuminance"), (int, float)) and room.get("dark_from") != "sun":  # lux, from a presence sensor
                rs["light"] = "dim" if reading["illuminance"] < room.get("dim_below", 30) else "bright"
                rs["lux"] = reading["illuminance"]
            elif (dark := self.dark_outside(room)) is not None:  # a sensor with no light sensor
                rs["light"] = "dim" if dark else "bright"
            self.tv_motion(room, rs)
            mine = self.motion_lamps(room)
            if not mine:
                self.save()
                return
            lamps_on = [self.lamp_on.get(f"{k}:{n}") for k, n in mine]
            if not rs.get("auto", True) or rs.get("held_off") or any(lamps_on) or rs.get("light") != "dim":
                self.save()
                return
            if self.in_quiet_hours(room, now):
                log.info("lights: movement in the %s, but it's its quiet hours: lamps left off", room["name"])
                self.save()
                return
            rs["on_at"] = now
            log.info("lights: movement in the %s, and it's dim: lamps on", room["name"])
            logbook.record("lights", f"{room['name']}: lamps on (movement, and it's dim)", "lamp", room=room["name"])
            await self.set_room(room, True, by_us=True, only=mine)
        self.request_refresh()

    # --- the TV that comes on with movement in the morning ---------------------------------

    @staticmethod
    def tv_settings(room: dict[str, Any]) -> dict[str, Any] | None:
        tv = room.get("tv")
        if not tv:
            return None
        return {"kind": "lg", "name": None, "from": "06:00", "until": "10:00", "off_minutes": 10, "ir": None, "button": "power", "input": [], "input_wait": 10, "input_gap": 2.5, "input_times": 1, "awake": [], "awake_minutes": 60} | (tv if isinstance(tv, dict) else {})

    def tv_found(self, t: dict[str, Any]) -> tuple[Any, str, dict[str, Any]] | None:
        """(the tv provider, the TV's id, its record) for a room's `tv:`."""
        tvp = self.hub.providers.get("tv") if self.hub else None
        if not tvp:
            return None
        found = tvp.cast(t.get("name")) if t["kind"] == "chromecast" else tvp.lg(t.get("name"))
        return (tvp, *found) if found else None

    async def tv_power(self, t: dict[str, Any]) -> None:
        """The TV's power button, by the IR blaster (a Chromecast's TV)."""
        z = self.hub.providers.get("zigbee") if self.hub else None
        if not z or not t.get("ir"):
            raise RuntimeError("no IR blaster (tv: ir:) to switch the TV on and off with")
        await z.send_ir(t["ir"], t["button"])

    async def tv_input(self, t: dict[str, Any]) -> None:
        """The Chromecast's input, by the IR blaster: `input:` its buttons in turn (the Office's TV:
        AV, then 5 for HDMI 2), a moment apart as a hand would. Once: for a TV that's still starting
        up and misses them, wait longer (`input_wait`) or send the sequence again (`input_times`)."""
        z = self.hub.providers.get("zigbee") if self.hub else None
        buttons = [str(b) for b in t.get("input") or []]
        gap = float(t.get("input_gap") or 2.5)
        for n in range(max(1, int(t.get("input_times") or 1))):
            if n:
                await asyncio.sleep(gap * 3)
            for i, button in enumerate(buttons):
                if i:
                    await asyncio.sleep(gap)
                await z.send_ir(t["ir"], button)

    def tv_awake(self, room: dict[str, Any], rs: dict[str, Any], empty_for: float, now: float) -> None:
        """The regular look (under the lock): a TV asks whether to stay on after hours without a
        button pressed, so `awake:` its buttons (volume up, then down) go every `awake_minutes` while
        it's on. Not once the room's been empty for hours: a forgotten TV can switch itself off."""
        t = self.tv_settings(room)
        z = self.hub.providers.get("zigbee") if self.hub else None
        if not t or not t.get("ir") or not t.get("awake") or not z or self.tv_busy():
            return
        if now - rs.get("tv_looked_at", 0) < 55 or empty_for >= TV_AWAKE_EMPTY:
            return
        if not all(str(b) in (z.ir_codes.get(t["ir"]) or {}) for b in t["awake"]):
            return  # not learned yet
        rs["tv_looked_at"] = now
        self.tv_task = asyncio.get_running_loop().create_task(self._tv_awake(room["name"], t, z))

    async def _tv_awake(self, room_name: str, t: dict[str, Any], z: Any) -> None:
        found = self.tv_found(t)
        if not found:
            return
        try:
            on = await found[0].is_on(found[2])
        except Exception:
            return
        async with self.lock:
            rs = self.room_state(room_name)
            if not on:
                rs.pop("tv_pressed_at", None)
                return
            if time.time() - rs.setdefault("tv_pressed_at", time.time()) < float(t["awake_minutes"]) * 60:
                return
            rs["tv_pressed_at"] = time.time()
            self.save()
        try:
            for i, button in enumerate(t["awake"]):
                if i:
                    await asyncio.sleep(1.5)
                await z.send_ir(t["ir"], str(button))
            log.info("lights: the TV in the %s kept awake (%s)", room_name, ", ".join(map(str, t["awake"])))
        except Exception as e:
            log.warning("lights: couldn't keep the TV in the %s awake: %s", room_name, e)

    # --- the athaan on a Chromecast's TV (the Office) --------------------------------------------

    def athaan_tvs(self, pid: str, name: str, at: float) -> None:
        """Called by the tv provider (watch_athaan) `athaan_lead_s` before a prayer's athaan: each
        room's Chromecast TV with an IR blaster made ready for the athaan card, unless `tv:` says
        `athaan: false`. The family's choices, 22 Dec 2026 (see _athaan_tv)."""
        for room in self.rooms():
            t = self.tv_settings(room)
            if t and t["kind"] == "chromecast" and t.get("ir") and t.get("athaan") is not False:
                asyncio.get_running_loop().create_task(self._athaan_tv(room["name"], t, pid, name, at))

    async def _athaan_tv(self, room_name: str, t: dict[str, Any], pid: str, name: str, at: float) -> None:
        """- off: switched on (the power button), its input, and the dashboard cast; not for Fajr
             (the tv provider's `athaan_no_wake`), outside the room's TV hours (`from`/`until`), or
             with the alarm set. Afterwards it's the presence logic's, like a TV switched on for
             someone at the desk: off once the room's been empty `off_minutes`.
           - on: switched to the dashboard (the input, then cast) only if the Chromecast isn't showing
             anything else (YouTube, Netflix...) and the PlayStation isn't on; otherwise left alone
             (a Chromecast can't show a pop-up). Left on the dashboard afterwards."""
        from .speaker import ATHAAN_SCREEN_S
        from .tv import ATHAAN_NO_WAKE, IDLE_APPS, cast_playing

        found = self.tv_found(t)
        if not found:
            return
        tvp, tv_id, rec = found
        for _ in range(60):  # the presence logic's in the middle of something: let it finish
            if not self.tv_busy():
                break
            await asyncio.sleep(1)
        self.tv_task = asyncio.current_task()  # and keeps out while this is going on
        try:
            if await tvp.is_on(rec):
                ps = (((self.hub.get("playstation") or {}).get("data")) or {}).get("consoles") or []
                if any(c.get("state") == "on" for c in ps):
                    log.info("lights: athaan for %s: the %s TV's on with the PlayStation on: left alone", name, room_name)
                    return
                playing = await asyncio.to_thread(cast_playing, tv_id, rec)  # listens only
                app = (playing or {}).get("app")
                if app not in IDLE_APPS:
                    log.info("lights: athaan for %s: the %s Chromecast's showing %s: left alone", name, room_name, app)
                    return
                await tvp.command(tv_id, "show", athaan=True)  # the input (AV, 5), then the dashboard (the normal one)
                log.info("lights: athaan for %s: the %s TV switched to the dashboard", name, room_name)
                return
            no_wake = (tvp.settings.get("athaan_no_wake") or ATHAAN_NO_WAKE)
            if pid in no_wake or not self.tv_window(t) or self.armed():
                log.info("lights: athaan for %s: the %s TV's off, and isn't switched on (%s)", name, room_name,
                         "not for this prayer" if pid in no_wake else "outside its hours" if not self.tv_window(t) else "the alarm's set")
                return
            await self.tv_power(t)
            came_on = await self.wait_on(tvp, rec, True, 90)
            health.record("ir", room=room_name, action="on", ok=came_on)
            if not came_on:
                raise RuntimeError("its Chromecast didn't appear after the power button")
            await asyncio.sleep(float(t.get("input_wait") or 10))
            await tvp.command(tv_id, "show", athaan=True)
            log.info("lights: athaan for %s: the %s TV switched on, with the dashboard", name, room_name)
            logbook.record("lights", f"{room_name}: the TV on for the athaan ({name})", "tv", room=room_name)
            # Afterwards: the presence logic's to switch off, once the card's gone (not before:
            # an office that's been empty a while would have it off again straight away).
            await asyncio.sleep(max(0.0, at + ATHAAN_SCREEN_S + 20 - time.time()))
            async with self.lock:
                self.room_state(room_name).update(tv_ours=True, tv_on_at=time.time())
                self.save()
        except Exception as e:
            log.warning("lights: athaan for %s: the %s TV: %s", name, room_name, e)
        finally:
            if self.tv_task is asyncio.current_task():
                self.tv_task = None

    async def wait_on(self, tvp: Any, rec: dict[str, Any], on: bool, seconds: float) -> bool:
        """Wait for the TV to be on (or off); whether it got there."""
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            if await tvp.is_on(rec) == on:
                return True
            await asyncio.sleep(3)
        return False

    @staticmethod
    def hhmm(v: Any) -> str:
        # YAML reads an unquoted 06:00 as a number of minutes (360)
        return f"{v // 60:02d}:{v % 60:02d}" if isinstance(v, int) else str(v).zfill(5)

    def tv_window(self, t: dict[str, Any]) -> bool:
        now = datetime.now(ZoneInfo(self.config.location.get("timezone", "Europe/London"))).strftime("%H:%M")
        a, b = self.hhmm(t["from"]), self.hhmm(t["until"])
        return a <= now < b if a <= b else (now >= a or now < b)

    def armed(self) -> bool:
        sec = self.hub.providers.get("security") if self.hub else None
        return bool(sec and sec.armed)

    def tv_busy(self) -> bool:
        return self.tv_task is not None and not self.tv_task.done()

    def tv_motion(self, room: dict[str, Any], rs: dict[str, Any]) -> None:
        """Movement in the room (under the lock): the TV on, if it's the morning and nothing says otherwise."""
        t = self.tv_settings(room)
        if not t or rs.get("tv_ours") or rs.get("tv_held") or self.tv_busy() or not self.tv_window(t) or self.armed():
            return
        if time.time() - rs.get("tv_tried_at", 0) < TV_RETRY:
            return
        rs["tv_tried_at"] = time.time()
        self.tv_task = asyncio.get_running_loop().create_task(self._tv_on(room["name"], t))

    async def _tv_on(self, room_name: str, t: dict[str, Any]) -> None:
        found = self.tv_found(t)
        if not found:
            log.warning("lights: no TV to switch on for the %s (is tv: enabled, and has it been found?)", room_name)
            return
        tvp, tv_id, rec = found
        cast, sent = t["kind"] == "chromecast", False
        try:
            if await tvp.is_on(rec):
                return  # someone's using it
            why = "someone in the room" if cast else "movement this morning"
            log.info("lights: %s in the %s: the TV on, with the dashboard", why, room_name)
            logbook.record("lights", f"{room_name}: the TV on, with the dashboard ({why})", "tv", room=room_name)
            if cast:
                await self.tv_power(t)
                sent = True
                # The TV starts, then the Chromecast on its USB port (half a minute or so)
                came_on = await self.wait_on(tvp, rec, True, 90)
                health.record("ir", room=room_name, action="on", ok=came_on)
                if not came_on:
                    raise RuntimeError("its Chromecast didn't appear after the power button")
                await asyncio.sleep(float(t.get("input_wait") or 10))
            # "show" sends the input (AV, 5) itself, the TV being on, then opens the dashboard.
            # Not here as well: AV, 5, AV, 5 straight after one another, the second AV can be lost
            # while the TV's changing to HDMI 2, and the last 5 then switches it to channel 5.
            await tvp.command(tv_id, "show")
        except Exception as e:
            log.warning("lights: couldn't show the dashboard on the TV: %s", e)
        try:
            on = await tvp.is_on(rec)
        except Exception:
            on = False
        # On, even if the dashboard didn't open: it's ours to switch off. Or the power button sent
        # and no sign of it yet: no sending it again (it would switch the TV back off) until the
        # room's been empty a while (_tv_check marks it held).
        if on or sent:
            async with self.lock:
                self.room_state(room_name).update(tv_ours=True, tv_on_at=time.time())
                self.save()

    def tv_tick(self, room: dict[str, Any], rs: dict[str, Any], empty_for: float) -> None:
        """The regular look (under the lock): the TV off after a quiet spell."""
        t = self.tv_settings(room)
        if not t:
            return
        quiet = not rs.get("occupied") and empty_for >= t["off_minutes"] * 60
        if quiet:
            rs.pop("tv_held", None)
        if rs.get("tv_ours") and not self.tv_busy():
            self.tv_task = asyncio.get_running_loop().create_task(self._tv_check(room["name"], t, quiet))

    async def _tv_check(self, room_name: str, t: dict[str, Any], quiet: bool) -> None:
        found = self.tv_found(t)
        if not found:
            return
        tvp, tv_id, rec = found
        try:
            on = await tvp.is_on(rec)
            if on and quiet:
                log.info("lights: no one in the %s for %d min: the TV off", room_name, t["off_minutes"])
                logbook.record("lights", f"{room_name}: the TV off (no one there for {t['off_minutes']} min)", "tv", room=room_name)
                if t["kind"] == "chromecast":
                    await self.tv_power(t)  # sent once: tv_ours is cleared below, so it's never sent again (and back on)
                    # For the health log only: did the TV follow the button?
                    health.record("ir", room=room_name, action="off", ok=await self.wait_on(tvp, rec, False, 90))
                else:
                    await tvp.command(tv_id, "off")
        except Exception as e:
            log.warning("lights: couldn't switch the TV off: %s", e)
            return
        async with self.lock:
            rs = self.room_state(room_name)
            if not on and not quiet and time.time() - rs.get("tv_on_at", 0) > 60:
                log.info("lights: the TV in the %s was switched off by someone; not switching it back on while the room's in use", room_name)
                logbook.record("lights", f"{room_name}: the TV switched off by someone", "tv", room=room_name)
                rs["tv_held"] = True
            if not on or quiet:
                rs["tv_ours"] = False
            self.save()

    # --- the regular look ---------------------------------------------------------------

    async def fetch(self) -> dict[str, Any]:
        if self.state.get("alarm_saved"):
            self.start_flashing()
        now = time.time()
        async with self.lock:
            out = []
            for room in self.rooms():
                rs = self.room_state(room["name"])
                mine = {f"{k}:{n}" for k, n in self.motion_lamps(room)}
                lamps = []
                for kind, name in self.lamps(room):
                    key = f"{kind}:{name}"
                    try:
                        on = await self.read(kind, name)
                        self.lamp_error.pop(key, None)
                        self.lamp_failing.pop(key, None)
                    except Exception as e:
                        if kind == "kasa":
                            self.kasa_at = 0
                        elif kind == "tapo":
                            await self.tapo_forget(name)
                        on = self.lamp_on.get(key)
                        self.lamp_error[key] = str(e)
                        self.lamp_failing.setdefault(key, now)
                    was = self.lamp_on.get(key)
                    self.lamp_on[key] = on
                    recent = now - rs.get("switched_at", 0) < SETTLE
                    if was is not None and on is not None and was != on and not recent and f"{kind}:{name}" not in self.flashing:
                        logbook.record("lights", f"{name} switched {'on' if on else 'off'} (by hand, or in its app)", "lamp" if on else "lamp-off", room=room["name"])
                    if was and on is False and not recent and rs.get("ours") and key in mine:
                        # Someone turned off a lamp it had turned on: leave the room dark until it's been empty a while.
                        log.info("lights: %s switched off by someone in the %s; not turning it back on while the room's in use", name, room["name"])
                        rs.update(ours=False, held_off=True)
                    elif on and was is False and not recent and not rs.get("ours"):
                        rs["ours"] = False  # someone else turned it on: it stays on
                    # A missed look or two is a Wi-Fi plug's hiccup: only say so once it's lasted a while.
                    failing = now - self.lamp_failing.get(key, now) >= NOT_ANSWERING_AFTER
                    lamps.append({"name": name, "kind": kind, "on": on, "error": self.lamp_error.get(key) if failing else None, "colour": self.lamp_colour.get(key)})

                heard = self.sensor_heard(room)
                quiet = heard is not None and now - heard > SENSOR_QUIET
                if quiet and rs.get("occupied"):
                    # Its last word was "someone's here", then nothing: don't believe it for ever.
                    log.warning("lights: the %s sensor hasn't reported since %s; taking the room as empty", room["name"], time.strftime("%a %H:%M", time.localtime(heard)))
                    rs.update(occupied=False, clear_at=heard)
                empty_for = now - rs.get("clear_at", now) if not rs.get("occupied") else 0
                self.tv_tick(room, rs, empty_for)
                self.tv_awake(room, rs, empty_for, now)
                moving = [l for l in lamps if f"{l['kind']}:{l['name']}" in mine]
                if not rs.get("occupied") and empty_for >= room.get("again_minutes", room["off_minutes"]) * 60:
                    rs.pop("held_off", None)
                limit = room.get("on_minutes")
                if limit and rs.get("ours") and rs.get("auto", True) and now - rs.get("on_at", now) >= limit * 60 and any(l["on"] for l in moving):
                    # On long enough (reading in bed): off, and not back on until the room's been empty a while.
                    log.info("lights: the %s lamps have been on %d min: off", room["name"], limit)
                    logbook.record("lights", f"{room['name']}: lamps off (on for {limit} min)", "lamp-off", room=room["name"])
                    await self.set_room(room, False, by_us=True, only=[(l["kind"], l["name"]) for l in moving])
                    for l in lamps:
                        l["on"] = self.lamp_on.get(f"{l['kind']}:{l['name']}")
                    rs.update(ours=False, held_off=bool(rs.get("occupied")))
                if not rs.get("occupied") and empty_for >= room["off_minutes"] * 60:
                    if rs.get("ours") and rs.get("auto", True) and any(l["on"] for l in moving):
                        log.info("lights: no movement in the %s for %d min: lamps off", room["name"], room["off_minutes"])
                        logbook.record("lights", f"{room['name']}: lamps off (no movement for {room['off_minutes']} min)", "lamp-off", room=room["name"])
                        await self.set_room(room, False, by_us=True, only=[(l["kind"], l["name"]) for l in moving])
                        for l in lamps:
                            l["on"] = self.lamp_on.get(f"{l['kind']}:{l['name']}")
                    rs["ours"] = False if not any(l["on"] for l in moving) else rs.get("ours", False)
                out.append(
                    {
                        "name": room["name"],
                        "sensor": bool(room.get("sensor")),
                        "auto": rs.get("auto", True),
                        "occupied": bool(rs.get("occupied")),
                        "motion_at": rs.get("motion_at"),
                        "light": rs.get("light"),
                        "lux": rs.get("lux"),
                        "by_motion": bool(rs.get("ours")),
                        "held_off": bool(rs.get("held_off")),
                        "sensor_quiet_since": heard if quiet else None,
                        "sensor_battery": (self.sensor_reading(room) or {}).get("battery"),
                        "off_minutes": room["off_minutes"],
                        "lamps": lamps,
                    }
                )
            self.save()
        return {"rooms": out}


def _lights(request: Request) -> Lights:
    p = request.app.state.hub.providers.get("lights")
    if p is None:
        raise HTTPException(404, "Lights aren't enabled in config.yaml")
    return p


@router.put("/{room_name}", dependencies=admin)
async def change_room(room_name: str, body: RoomBody, request: Request):
    """From the phone page: the room's lamps on or off, or movement switching them."""
    p = _lights(request)
    room = next((r for r in p.rooms() if r["name"].lower() == room_name.lower()), None)
    if room is None:
        raise HTTPException(404, "No such room under lights: in config.yaml")
    where = getattr(request.state, "where", "the phone")
    async with p.lock:
        rs = p.room_state(room["name"])
        if body.auto is not None:
            if rs.get("auto", True) != body.auto:
                logbook.record("lights", f"{room['name']}: lamps {'follow movement again' if body.auto else 'no longer follow movement'} (from {where})", "lamp", room=room["name"])
            rs["auto"] = body.auto
        only = None
        if body.lamp is not None:
            only = [(kind, name) for kind, name in p.lamps(room) if name.lower() == body.lamp.lower()]
            if not only:
                raise HTTPException(404, f"No lamp called {body.lamp!r} in the {room['name']}")
        if body.colour_change():
            if not only or only[0][0] != "tapo":
                raise HTTPException(400, "Only a colour light (a Tapo strip or bulb) changes colour")
            name = only[0][1]
            try:
                said = await p.set_colour(name, body)
            except HTTPException:
                raise
            except Exception as e:
                await p.tapo_forget(name)
                raise HTTPException(502, f"{name} didn't answer: {e}")
            p.room_state(room["name"])["switched_at"] = time.time()  # not "switched by hand, or in its app" at the next look
            logbook.record("lights", f"{name}: {said} (from {where})", "lamp", room=room["name"])
        elif body.on is not None:
            await p.by_hand(room, body.on, only, where)
        p.save()
        # The switching's own errors (a look straight after would clear them if the plug still answers).
        errors = [p.lamp_error[f"{kind}:{name}"] for kind, name in only or p.lamps(room) if f"{kind}:{name}" in p.lamp_error] if body.on is not None else []
    entry = await request.app.state.hub.refresh_now("lights")
    if errors:
        raise HTTPException(502, errors[0])
    return entry.get("data") or {}


@router.post("/goodnight", dependencies=admin)
async def goodnight(request: Request):
    """The iPad's Goodnight button: what holding a bedside button did (every lamp off, the TV off,
    night mode on; never disarms). In the daytime (outside security's night_time) lamps and TV only."""
    p = _lights(request)
    sec = p.hub.providers.get("security") if p.hub else None
    night = sec.night_time() if sec else False
    await p.goodnight("iPad", night=night)
    return {"ok": True, "night": night}


# --- eWeLink sign-in (for the SONOFF plugs' keys) ------------------------------------------------


def _ewelink_redirect(request: Request) -> str:
    """Where eWeLink's sign-in page sends the browser back: the address the admin page is open at.
    It must match the Redirect URL set for the app in eWeLink's developer centre."""
    return str(request.base_url).rstrip("/") + "/api/lights/ewelink/callback"


@router.get("/ewelink", dependencies=admin)
def ewelink_status(request: Request):
    p = _lights(request)
    try:
        p.ewelink_app()
        configured = True
    except RuntimeError:
        configured = False
    devices = p.ewelink.get("devices") or {}
    return {
        "configured": configured,
        "connected": bool(devices),
        "devices": [{"name": k, "id": v["id"], "model": v.get("model"), "rssi": v.get("rssi"), "online": v.get("online")} for k, v in devices.items()],
        "devices_at": p.ewelink.get("devices_at"),
        "redirect_url": _ewelink_redirect(request),
    }


@router.post("/ewelink/refresh", dependencies=admin)
async def ewelink_refresh(request: Request):
    """The plugs again from eWeLink, with their Wi-Fi signal now."""
    p = _lights(request)
    try:
        await p.ewelink_refresh()
    except Exception as e:
        raise HTTPException(502, f"eWeLink: {e}")
    return ewelink_status(request)


@router.get("/ewelink/login", dependencies=admin)
def ewelink_login(request: Request):
    """Off to eWeLink's own sign-in page; it comes back to /ewelink/callback."""
    p = _lights(request)
    try:
        app_id, secret = p.ewelink_app()
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    now = time.time()
    p.ewelink_logins = {k: v for k, v in p.ewelink_logins.items() if now - v[1] < 600}
    state = secrets.token_urlsafe(16)
    redirect = _ewelink_redirect(request)
    p.ewelink_logins[state] = (redirect, now)
    seq = str(int(now * 1000))
    query = {
        "clientId": app_id,
        "redirectUrl": redirect,
        "grantType": "authorization_code",
        "state": state,
        "nonce": secrets.token_hex(4),
        "seq": seq,
        "authorization": ewelink_sign(secret, f"{app_id}_{seq}".encode()),
    }
    return RedirectResponse(f"{EWELINK_LOGIN_PAGE}?{urlencode(query)}")


def _page(title: str, text: str) -> HTMLResponse:
    from html import escape

    return HTMLResponse(
        f"<!doctype html><meta name=viewport content='width=device-width'><title>{escape(title)}</title>"
        f"<body style='font:16px system-ui;margin:2em;background:#0b0f17;color:#e6e9ef'><h2>{escape(title)}</h2><p>{escape(text)}</p>"
        "<p><a href='/admin' style='color:#8ab4f8'>Back to the admin page</a></p>"
    )


@router.get("/ewelink/callback")
async def ewelink_callback(request: Request, code: str = "", region: str = "eu", state: str = ""):
    """eWeLink's sign-in page sends the browser here. Not behind the admin password (the browser
    arrives from eWeLink's site); the one-off state from /ewelink/login vouches for it."""
    p = _lights(request)
    login = p.ewelink_logins.pop(state, None)
    if login is None or time.time() - login[1] > 600:
        return _page("eWeLink sign-in expired", "Press Connect eWeLink on the admin page again.")
    if not code or not region.isalpha():
        return _page("eWeLink sign-in didn't finish", "Press Connect eWeLink on the admin page again.")
    try:
        await p.ewelink_signed_in(code, region, login[0])
    except Exception as e:
        log.warning("lights: eWeLink sign-in failed: %s", e)
        return _page("eWeLink sign-in failed", str(e))
    names = ", ".join(p.ewelink.get("devices") or {}) or "no devices"
    p.request_refresh()
    return _page("eWeLink connected", f"Found: {names}.")
