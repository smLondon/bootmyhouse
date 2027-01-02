"""Show the dashboard on an LG TV (webOS) or a Chromecast, from the admin page.

The TV's own web browser opens the dashboard, so all this sends is the
address; the TV does the drawing. LG TVs on the home network are found by
themselves (they answer an SSDP search); `hosts:` adds any that don't.

A TV is reached by its MAC address, so it doesn't matter if the router gives
it a new IP address: each time, the dashboard looks up where that MAC is now
(the presence provider's network sweeps keep the Pi's neighbour table up to
date). `macs:` finds a TV by its MAC even if it doesn't answer the
network-wide search.

The first time, the TV asks whether to let the dashboard control it: press
OK on the remote. The key it gives back is kept in data/tv.json.

Pop-ups: while an LG TV is on, a small message in its corner when someone rings the doorbell
and for some of the dashboard's alerts (the dishwasher or washing machine finished, the alarm,
the boiler). Showing messages is a permission of its own: the first time, "Test pop-up" on the
admin page (POST /api/tv/{id}/toast) asks the TV, and someone presses OK on the remote. Until
then nothing is sent, so the TV never asks out of the blue.

    tv: { toasts: true, toast_alerts: ["done:", alarm, boiler] }   # alert ids, or the start of them

The athaan on the LG TV (since 22 Dec 2026, the family's choices): `athaan_lead_s` (90) before
each prayer the athaan is for (the speaker's list: backend/providers/speaker.py), so the TV has
time to start and load the dashboard before the athaan card (frontend/src/screens/athaan/):
  - off: switched on (Wake-on-LAN) with the dashboard, except for `athaan_no_wake` ([fajr]: not
    at dawn); switched off again once the card's gone, unless someone's using it by then;
  - on, at its home screen: the dashboard opened, and closed again afterwards (back to the home
    screen), unless someone's using it by then;
  - on, in an app (Netflix, iPlayer, Prime, live TV, the PlayStation's input...): left alone,
    and a pop-up at the prayer's start ("Athaan: time for Maghrib");
  - showing the dashboard already: nothing to do (the card comes up by itself).
Not switched on with the alarm set (no one home, or night). The Office's TV (a Chromecast and an
IR blaster) is done the same moment by lights.py (athaan_tvs), its own way.
`athaan_tv: false` turns it off.

To switch the TV on from standby too, turn on "Turn on via Wi-Fi" (on older
models "Mobile TV On") in the TV's settings. The dashboard learns the TV's
network address (MAC) once it has seen it switched on, and wakes it with a
Wake-on-LAN packet.

What's on a Chromecast: while it's on, every 30 s, which app (YouTube, Netflix, iPlayer, the
dashboard...) and, where the app says, the title; shown in its room on the phone, and each
programme, video or song a line in the logbook when it ends ("Office TV: YouTube: <title>,
19:05-19:52"). It only listens: asking a Chromecast for its media status when the dashboard's on
it starts Google's media player in the dashboard's place (8 Dec 2026). It can't see what's on the
TV's other inputs (the PlayStation on HDMI 1).

A Chromecast's TV switched by an IR blaster (a room's `tv: {kind: chromecast, ir: ...}` in
lights.py) can be switched on (with the dashboard, or the PlayStation's input) and off from the
phone: show / playstation / off.

Chromecasts (found by themselves, over mDNS) run DashCast, a Cast app that
shows a web page, pointed at the dashboard. A Chromecast can't be switched
on or off from here; with HDMI-CEC on in the TV's settings, casting switches
the TV over to it. One powered from the TV's USB port is only there while the
TV is on.
"""

from __future__ import annotations

import asyncio
import ipaddress
import html
import json
import logging
import re
import socket
import ssl
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from websockets.asyncio.client import ClientConnection, connect

from ..core import logbook
from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json
from .presence import neighbours

log = logging.getLogger(__name__)

STATE_PATH = DATA_DIR / "tv.json"  # {"tvs": {id: {name, host, mac, key, seen_at}}}
SSDP = ("239.255.255.250", 1900)
SEARCH_TARGET = "urn:lge-com:service:webos-second-screen:1"
SEARCH_SECONDS = 3
BROWSER = "com.webos.app.browser"
PAIR_SECONDS = 60  # time to press OK on the remote
WAKE_SECONDS = 60  # from Wake-on-LAN to the TV answering (a TV in deep standby on Wi-Fi is slow)
ATHAAN_LEAD_S = 90  # the LG TV's got ready this long before the athaan: waking, then the dashboard loading
ATHAAN_NO_WAKE = ["fajr"]  # not switched on for these (dawn); a TV that's on still gets the card or a pop-up
# What the TV shows when no app's running: only then is the dashboard opened over it (the
# family's choice: live TV, the inputs and the apps get a pop-up instead).
HOME_APPS = {"", "com.webos.app.home", "com.webos.app.launcher", "com.webos.app.homeboard"}
REPLY_SECONDS = 10
TOAST_CHECK_SECONDS = 3  # how often to look for something to pop up (the doorbell can't wait)
TOAST_ALERTS = ["done:", "alarm", "boiler", "washing:"]  # alert ids (or their start) that pop up on the TV
TOAST_DOORBELL_SECONDS = 90  # a press older than this when first seen isn't news any more
WATCH_SECONDS = 30  # how often to ask an on Chromecast what it's showing
IDLE_APPS = {"Backdrop", "DashCast", "Default Media Receiver", None, ""}  # nothing to log (the dashboard, the screensaver)
CAST_SEARCH_SECONDS = 4
CAST_PORT = 8009
# The phone's remote for the LG TV: its buttons (sent as the TV's own remote's), the apps shown first
REMOTE_BUTTONS = {
    "UP", "DOWN", "LEFT", "RIGHT", "ENTER", "BACK", "HOME", "MENU", "INFO", "EXIT",
    "PLAY", "PAUSE", "STOP", "REWIND", "FASTFORWARD", "VOLUMEUP", "VOLUMEDOWN", "MUTE",
    "CHANNELUP", "CHANNELDOWN", "RED", "GREEN", "YELLOW", "BLUE", *"0123456789",
}  # fmt: skip
REMOTE_APPS = ["Netflix", "BBC iPlayer", "YouTube", "Prime Video"]  # by their names on the TV, in this order
REMOTE_IDLE_SECONDS = 60  # the connection's closed after this long without a press

# LG's own remote-app manifest, as used by Home Assistant and others: the
# signature covers `signed`, and the TV grants `permissions` when you press OK.
SIGNATURE = (
    "eyJhbGdvcml0aG0iOiJSU0EtU0hBMjU2Iiwia2V5SWQiOiJ0ZXN0LXNpZ25pbm"
    "ctY2VydCIsInNpZ25hdHVyZVZlcnNpb24iOjF9.hrVRgjCwXVvE2OOSpDZ58hR"
    "+59aFNwYDyjQgKk3auukd7pcegmE2CzPCa0bJ0ZsRAcKkCTJrWo5iDzNhMBWRy"
    "aMOv5zWSrthlf7G128qvIlpMT0YNY+n/FaOHE73uLrS/g7swl3/qH/BGFG2Hu4"
    "RlL48eb3lLKqTt2xKHdCs6Cd4RMfJPYnzgvI4BNrFUKsjkcu+WD4OO2A27Pq1n"
    "50cMchmcaXadJhGrOqH5YmHdOCj5NSHzJYrsW0HPlpuAx/ECMeIZYDh6RMqaFM"
    "2DXzdKX9NmmyqzJ3o/0lkk/N97gfVRLW5hA29yeAwaCViZNCP8iC9aO0q9fQoj"
    "oa7NQnAtw=="
)
MANIFEST = {
    "manifestVersion": 1,
    "appVersion": "1.1",
    "permissions": [
        "WRITE_NOTIFICATION_TOAST",  # the pop-ups (added 6 Dec 2026: the TV asks again, once)
        "LAUNCH",
        "LAUNCH_WEBAPP",
        "APP_TO_APP",
        "CLOSE",
        "CONTROL_POWER",
        "READ_POWER_STATE",
        "READ_RUNNING_APPS",
        "READ_INSTALLED_APPS",
        # the phone's remote (added 20 Dec 2026: the TV asks again, once, the first time it's opened)
        "CONTROL_AUDIO",
        "CONTROL_INPUT_JOYSTICK",
        "CONTROL_INPUT_MEDIA_PLAYBACK",
        "CONTROL_INPUT_TEXT",
        "CONTROL_MOUSE_AND_KEYBOARD",
        "CONTROL_INPUT_TV",
        "READ_CURRENT_CHANNEL",
        "READ_APP_STATUS",
    ],
    "signatures": [{"signature": SIGNATURE, "signatureVersion": 1}],
    "signed": {
        "appId": "com.lge.test",
        "created": "20140509",
        "localizedAppNames": {"": "LG Remote App", "ko-KR": "리모컨 앱", "zxx-XX": "ЛГ Rэмotэ AПП"},
        "localizedVendorNames": {"": "LG Electronics"},
        "permissions": [
            "TEST_SECURE",
            "CONTROL_INPUT_TEXT",
            "CONTROL_MOUSE_AND_KEYBOARD",
            "READ_INSTALLED_APPS",
            "READ_LGE_SDX",
            "READ_NOTIFICATIONS",
            "SEARCH",
            "WRITE_SETTINGS",
            "WRITE_NOTIFICATION_ALERT",
            "CONTROL_POWER",
            "READ_CURRENT_CHANNEL",
            "READ_RUNNING_APPS",
            "READ_UPDATE_INFO",
            "UPDATE_FROM_REMOTE_APP",
            "READ_LGE_TV_INPUT_EVENTS",
            "READ_TV_CURRENT_TIME",
        ],
        "serial": "2f930e2d2cfe083771f68e4fe7bb07",
        "vendorId": "com.lge",
    },
}

router = APIRouter(prefix="/api/tv", tags=["tv"])


class TvError(Exception):
    pass


def ssdp_search(hosts: list[str], seconds: float = SEARCH_SECONDS) -> dict[str, dict[str, str]]:
    """LG TVs that answer: {address: SSDP headers}. Blocking; run in a thread."""
    msg = (
        "M-SEARCH * HTTP/1.1\r\n"
        f"HOST: {SSDP[0]}:{SSDP[1]}\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 2\r\n"
        f"ST: {SEARCH_TARGET}\r\n\r\n"
    ).encode()
    found: dict[str, dict[str, str]] = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP) as s:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        s.settimeout(0.5)
        for _ in range(2):  # UDP: say it twice
            for to in [SSDP, *((h, SSDP[1]) for h in hosts)]:
                try:
                    s.sendto(msg, to)
                except OSError as e:
                    log.debug("tv: can't search %s: %s", to[0], e)
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                data, (ip, _) = s.recvfrom(4096)
            except socket.timeout:
                continue
            lines = data.decode(errors="replace").split("\r\n")
            headers = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:]) if v}
            if SEARCH_TARGET in headers.get("st", "") or SEARCH_TARGET in headers.get("usn", ""):
                found[ip] = headers
    return found


def arp_mac(ip: str) -> str | None:
    """The MAC address this machine last saw for `ip` (Linux)."""
    try:
        for line in Path("/proc/net/arp").read_text().splitlines()[1:]:
            parts = line.split()
            if len(parts) > 3 and parts[0] == ip and parts[3] != "00:00:00:00:00:00":
                return parts[3]
    except OSError:
        pass
    return None


def norm_mac(mac: str) -> str:
    return str(mac).strip().lower().replace("-", ":")


def wake_on_lan(mac: str, host: str | None = None) -> None:
    """The Wake-on-LAN packet, every way it might reach a TV on Wi-Fi: the all-networks broadcast,
    the home network's own broadcast (x.x.x.255 on a /24, which access points pass on more readily),
    and straight to its last address; each on ports 9 and 7. (29 Dec 2026: the LG TV on Wi-Fi
    had woken for 1 athaan in 8 with the first alone.)"""
    packet = b"\xff" * 6 + bytes.fromhex(re.sub(r"[^0-9a-fA-F]", "", mac)) * 16
    targets = ["255.255.255.255"]
    if host:
        try:
            targets.append(str(ipaddress.ip_network(f"{local_address(host)}/24", strict=False).broadcast_address))
        except (OSError, ValueError):
            pass
        targets.append(host)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for to in targets:
            for port in (9, 7):
                try:
                    s.sendto(packet, (to, port))
                except OSError:
                    pass  # e.g. no route to its old address: the broadcasts still go


def local_address(host: str) -> str:
    """This machine's address on the network the TV is on."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((host, 9))  # UDP: nothing is sent
        return s.getsockname()[0]


def cast_search(known_hosts: list[str], seconds: float = CAST_SEARCH_SECONDS) -> dict[str, dict[str, Any]]:
    """Chromecasts (with a screen) that answer: {uuid: {name, host, port, model}}. Blocking; run in a thread."""
    import zeroconf
    from pychromecast.discovery import CastBrowser, SimpleCastListener

    zconf = zeroconf.Zeroconf()
    browser = CastBrowser(SimpleCastListener(), zconf, known_hosts)
    try:
        browser.start_discovery()
        time.sleep(seconds)
        devices = dict(browser.devices)
    finally:
        browser.stop_discovery()
        zconf.close()
    return {
        str(uuid): {"name": i.friendly_name or "Chromecast", "host": i.host, "port": i.port, "model": i.model_name}
        for uuid, i in devices.items()
        if i.cast_type == "cast"  # not speakers or speaker groups
    }


def cast_playing(tv_id: str, rec: dict[str, Any]) -> dict[str, Any] | None:
    """What a Chromecast's showing: {app, title, subtitle, state}. Blocking; run in a thread.
    Only listens: never asks for media status (that launches Google's media player)."""
    from uuid import UUID

    import pychromecast

    cc = pychromecast.get_chromecast_from_host((rec["host"], rec.get("port") or CAST_PORT, UUID(tv_id), rec.get("model"), rec.get("name")), tries=1, timeout=8)
    try:
        cc.wait(timeout=8)
        st = cc.status
        if st is None:
            return None
        out = {"app": st.display_name, "title": None, "subtitle": None, "state": None}
        if st.display_name not in IDLE_APPS:
            time.sleep(2)  # a media app sends its status by itself once we're connected
            m = cc.media_controller.status
            if m and (m.title or m.player_state not in (None, "UNKNOWN")):
                out["title"] = m.title or None
                out["subtitle"] = m.series_title or m.artist or m.album_name or None
                if m.season and m.episode:
                    out["subtitle"] = f"{out['subtitle'] or ''} S{m.season}E{m.episode}".strip()
                out["state"] = m.player_state
            if not out["title"] and st.status_text and st.status_text != st.display_name:
                out["title"] = st.status_text  # e.g. "Casting: <title>"
        return out
    finally:
        cc.disconnect(timeout=3)


def cast_run(tv_id: str, rec: dict[str, Any], command: str, url: str) -> None:
    """show: DashCast with the dashboard; close: stop casting. Blocking; run in a thread."""
    from uuid import UUID

    import pychromecast
    from pychromecast.controllers.dashcast import DashCastController

    try:
        cc = pychromecast.get_chromecast_from_host((rec["host"], rec.get("port") or CAST_PORT, UUID(tv_id), rec.get("model"), rec.get("name")), tries=2, timeout=10)
        cc.wait(timeout=10)
    except Exception as e:
        raise TvError(f"The Chromecast didn't answer ({e}). Is the TV on?")
    try:
        if command == "show":
            dash = DashCastController()
            cc.register_handler(dash)
            # Already showing a page (force has put it in place of DashCast's own page, so nothing
            # there would hear a new address): stop it first, then start afresh.
            if cc.status and cc.status.app_id == dash.supporting_app_id:
                cc.quit_app()
                until = time.monotonic() + 10
                while time.monotonic() < until and cc.status and cc.status.app_id == dash.supporting_app_id:
                    time.sleep(0.5)
            # force: the page itself rather than in a frame, as the Chromecast's
            # DashCast page is https and the dashboard is http. DashCast doesn't
            # answer the page's address, so this waits for the app to start.
            dash.load_url(url, force=True, reload_seconds=0)
            until = time.monotonic() + 20
            while time.monotonic() < until and not (cc.status and cc.status.app_id == dash.supporting_app_id):
                time.sleep(0.5)
            if not (cc.status and cc.status.app_id == dash.supporting_app_id):
                raise TvError("The Chromecast didn't start DashCast")
            time.sleep(2)  # the address goes once the app's up
        else:
            cc.quit_app()
    finally:
        cc.disconnect(timeout=5)


async def cast_reachable(host: str) -> bool:
    """Whether a Chromecast answers (one powered from its TV's USB port: whether the TV's on)."""
    try:
        _, w = await asyncio.wait_for(asyncio.open_connection(host, CAST_PORT), 1.5)
        w.close()
        return True
    except (OSError, asyncio.TimeoutError):
        return False


async def reachable(host: str) -> bool:
    """Whether the TV's control service answers (it's switched on)."""
    for port in (3001, 3000):
        try:
            _, w = await asyncio.wait_for(asyncio.open_connection(host, port), 1.5)
            w.close()
            return True
        except (OSError, asyncio.TimeoutError):
            continue
    return False


class Tv:
    """A connection to an LG TV, for a command or two:

    async with Tv(host, key) as tv:
        await tv.request("system.launcher/open", {"target": url})
    """

    def __init__(self, host: str, key: str | None, prompt: bool = True):
        self.host = host
        self.key = key
        self.prompt = prompt  # False: give up rather than have the TV ask (pop-ups)
        self.ws: ClientConnection | None = None
        self._n = 0

    async def __aenter__(self) -> Tv:
        # Newer firmware only takes wss on 3001 (with a self-signed certificate); older TVs ws on 3000.
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            self.ws = await connect(f"wss://{self.host}:3001", ssl=ctx, open_timeout=5, max_size=None)
        except Exception as e:  # OSError, a timeout, or one of websockets' own
            log.debug("tv: wss to %s failed (%s), trying ws", self.host, e)
            try:
                self.ws = await connect(f"ws://{self.host}:3000", open_timeout=5, max_size=None)
            except Exception as e2:
                raise TvError(f"Couldn't connect to the TV at {self.host}: {e2}") from e2
        await self._register()
        return self

    async def __aexit__(self, *_: Any) -> None:
        if self.ws:
            await self.ws.close()

    async def _reply(self, rid: str, until: float) -> dict[str, Any]:
        assert self.ws
        while True:
            left = until - time.monotonic()
            if left <= 0:
                raise asyncio.TimeoutError
            m = json.loads(await asyncio.wait_for(self.ws.recv(), left))
            if m.get("id") == rid:
                return m

    async def _register(self) -> None:
        assert self.ws
        payload = {"forcePairing": False, "pairingType": "PROMPT", "manifest": MANIFEST}
        if self.key:
            payload["client-key"] = self.key
        await self.ws.send(json.dumps({"type": "register", "id": "register", "payload": payload}))
        until = time.monotonic() + PAIR_SECONDS
        try:
            while True:
                m = await self._reply("register", until)
                if m.get("type") == "registered":
                    self.key = m["payload"]["client-key"]
                    return
                if m.get("type") == "error":
                    raise TvError(f"The TV didn't allow it ({m.get('error', 'no reason given')})")
                # Otherwise {"pairingType": "PROMPT"}: the TV is asking; wait for OK.
                if not self.prompt:
                    raise TvError("The TV wants permission first (press OK on its remote, from the admin page's test)")
        except asyncio.TimeoutError:
            raise TvError("Nobody pressed OK on the TV in time. Try again and accept the prompt on the screen.")

    async def request(self, uri: str, payload: dict[str, Any] | None = None, wait: bool = True) -> dict[str, Any]:
        assert self.ws
        self._n += 1
        rid = f"req{self._n}"
        await self.ws.send(json.dumps({"id": rid, "type": "request", "uri": f"ssap://{uri}", "payload": payload or {}}))
        if not wait:
            return {}
        try:
            m = await self._reply(rid, time.monotonic() + REPLY_SECONDS)
        except asyncio.TimeoutError:
            raise TvError("The TV didn't answer")
        body = m.get("payload") or {}
        if m.get("type") == "error" or body.get("returnValue") is False:
            raise TvError(f"The TV said: {m.get('error') or body.get('errorText') or 'no'}")
        return body


class Remote:
    """The phone's remote for an LG TV: a connection kept open while it's being used (a button press
    shouldn't wait for a handshake), and the TV's pointer socket, which takes its remote's buttons.
    Closed after REMOTE_IDLE_SECONDS without a press.

    The first time, the key from before the remote's permissions were asked for still connects, then
    the pointer socket is refused ("401 insufficient permissions"): pairing afresh has the TV ask (OK
    on its remote) and gives a key that has them, as for the pop-ups."""

    def __init__(self, provider: TvCast, tv_id: str):
        self.p, self.tv_id = provider, tv_id
        self.tv: Tv | None = None
        self.pointer: ClientConnection | None = None
        self.lock = asyncio.Lock()
        self.closer: asyncio.Task[None] | None = None

    @property
    def rec(self) -> dict[str, Any]:
        return self.p.tvs[self.tv_id]

    async def _open(self) -> None:
        rec = self.rec
        tv = Tv(rec["host"], rec.get("key"))
        await tv.__aenter__()
        try:
            sock = await tv.request("com.webos.service.networkinput/getPointerInputSocket")
        except TvError as e:
            await tv.__aexit__()
            if "permission" not in str(e).lower():
                raise
            log.info("tv: %s needs asking again for the remote", rec.get("name"))
            tv = Tv(rec["host"], None, prompt=True)
            await tv.__aenter__()
            sock = await tv.request("com.webos.service.networkinput/getPointerInputSocket")
        if tv.key != rec.get("key") or not rec.get("remote_ok"):
            rec["key"], rec["remote_ok"] = tv.key, True
            self.p.save()
        path = sock.get("socketPath") or ""
        ctx = None
        if path.startswith("wss:"):
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        try:
            self.pointer = await connect(path, ssl=ctx, open_timeout=5) if ctx else await connect(path, open_timeout=5)
        except Exception as e:
            await tv.__aexit__()
            raise TvError(f"The TV's remote socket didn't open: {e}") from e
        self.tv = tv

    async def close(self) -> None:
        for c in (self.pointer, self.tv and self.tv.ws):
            if c:
                try:
                    await c.close()
                except Exception:
                    pass
        self.tv = self.pointer = None

    def _touch(self) -> None:
        if self.closer:
            self.closer.cancel()

        async def later() -> None:
            await asyncio.sleep(REMOTE_IDLE_SECONDS)
            async with self.lock:
                await self.close()

        self.closer = asyncio.create_task(later())

    async def do(self, fn: Any) -> Any:
        """Run fn(tv, pointer) on the open connection; open it (again) if need be."""
        async with self.lock:
            for attempt in (1, 2):
                if not self.tv:
                    await self._open()
                try:
                    out = await fn(self.tv, self.pointer)
                    self._touch()
                    return out
                except TvError:
                    raise
                except Exception as e:  # the connection dropped (the TV switched off, or slept): once more
                    log.info("tv: remote connection lost (%s)", e)
                    await self.close()
                    if attempt == 2:
                        raise TvError("Lost the connection to the TV") from e

    async def state(self) -> dict[str, Any]:
        async def get(tv: Tv, _: Any) -> dict[str, Any]:
            vol = await tv.request("audio/getVolume")
            st = vol.get("volumeStatus") or vol
            app = (await tv.request("com.webos.applicationManager/getForegroundAppInfo")).get("appId")
            if self.tv_id not in self.p.remote_apps:
                lps = (await tv.request("com.webos.applicationManager/listLaunchPoints")).get("launchPoints") or []
                self.p.remote_apps[self.tv_id] = [{"id": a["id"], "title": a.get("title") or a["id"]} for a in lps if a.get("id")]
            return {
                "volume": st.get("volume"),
                "muted": bool(st.get("muteStatus", st.get("muted"))),
                "app": app,
                "apps": self.p.sorted_apps(self.tv_id),
            }

        return await self.do(get)

    async def button(self, name: str) -> None:
        async def press(_: Tv, pointer: ClientConnection) -> None:
            await pointer.send(f"type:button\nname:{name}\n\n")

        await self.do(press)

    async def launch(self, app_id: str) -> None:
        await self.do(lambda tv, _: tv.request("system.launcher/launch", {"id": app_id}))

    async def text(self, text: str, enter: bool) -> None:
        async def typed(tv: Tv, _: Any) -> None:
            if text:
                await tv.request("com.webos.service.ime/insertText", {"text": text, "replace": 0})
            if enter:
                await tv.request("com.webos.service.ime/sendEnterKey")

        await self.do(typed)


@register
class TvCast(Provider):
    id = "tv"
    refresh = timedelta(minutes=2)
    router = router

    def __init__(self, *a: Any, **kw: Any):
        super().__init__(*a, **kw)
        self.tvs: dict[str, dict[str, Any]] = (load_json(STATE_PATH) or {}).get("tvs", {})
        self.toasted: dict[str, float] = {}  # alert id -> when it popped up (or was already there)
        self.playing: dict[str, dict[str, Any]] = {}  # Chromecast id -> {app, title, ..., since}
        self.remotes: dict[str, Remote] = {}  # LG TV id -> its open remote
        self.remote_apps: dict[str, list[dict[str, str]]] = {}  # LG TV id -> its apps [{id, title}]

    def remote(self, tv_id: str) -> Remote:
        if tv_id not in self.remotes:
            self.remotes[tv_id] = Remote(self, tv_id)
        return self.remotes[tv_id]

    def sorted_apps(self, tv_id: str) -> list[dict[str, Any]]:
        """The TV's apps: REMOTE_APPS first, in that order (favourite: true), then the rest by name."""
        apps = self.remote_apps.get(tv_id) or []
        rank = {n.lower(): i for i, n in enumerate(REMOTE_APPS)}
        fav = sorted((a for a in apps if a["title"].lower() in rank), key=lambda a: rank[a["title"].lower()])
        rest = sorted((a for a in apps if a["title"].lower() not in rank), key=lambda a: a["title"].lower())
        return [{**a, "favourite": True} for a in fav] + rest

    # --- the athaan ---------------------------------------------------------------------------

    async def watch_athaan(self) -> None:
        """Every 10 s: a prayer whose athaan is `athaan_lead_s` away gets the LG TV ready."""
        done: dict[str, str] = {}  # prayer id -> the date it was done
        while True:
            await asyncio.sleep(10)
            sp = self.hub.providers.get("speaker") if self.hub else None
            if not sp or self.settings.get("athaan_tv") is False:
                continue
            try:
                now = datetime.now(sp.tz)
                lead = float(self.settings.get("athaan_lead_s", ATHAAN_LEAD_S))
                for pid, name, at in sp.athaan_prayers(now):
                    early = (at - now).total_seconds()
                    if done.get(pid) != now.date().isoformat() and -60 <= early <= lead:
                        done[pid] = now.date().isoformat()
                        asyncio.get_running_loop().create_task(self.athaan_tv(pid, name, at.timestamp()))
                        lights = self.hub.providers.get("lights")
                        if lights:  # the Office's TV, by its IR blaster and Chromecast (lights.py)
                            lights.athaan_tvs(pid, name, at.timestamp())
            except Exception as e:
                log.info("tv: athaan check failed: %s", e)

    async def athaan_tv(self, pid: str, name: str, at: float) -> None:
        """The LG TV ready for the athaan at `at` (see the top of this file)."""
        from .speaker import ATHAAN_SCREEN_S

        found = self.lg(self.settings.get("athaan_tv_name"))
        if not found:
            return
        tv_id, rec = found
        try:
            if not await self.is_on(rec):
                if pid in (self.settings.get("athaan_no_wake") or ATHAAN_NO_WAKE):
                    log.info("tv: athaan for %s: the TV's off, and it isn't woken for %s", name, name)
                    return
                sec = self.hub.providers.get("security") if self.hub else None
                if sec and sec.armed:
                    log.info("tv: athaan for %s: the TV's off, and the alarm's set: left off", name)
                    return
                await self.command(tv_id, "show", athaan=True)  # Wake-on-LAN, then the dashboard
                log.info("tv: switched on for the athaan (%s), with the dashboard", name)
                logbook.record("lights", f"LG TV switched on for the athaan ({name})", "tv")
                undo = "off"
            else:
                app = await self.foreground_app(rec)
                if app == BROWSER:
                    if rec.get("view") in ("dos", "teletext", "ssn"):
                        # The DOS or Teletext dashboard: the normal one for the card, then back to it.
                        await asyncio.sleep(max(0.0, at - 15 - time.time()))
                        await self.command(tv_id, "show", athaan=True)
                        log.info("tv: athaan for %s: from the %s dashboard to the normal one, and back after", name, rec["view"])
                    else:
                        log.info("tv: athaan for %s: the dashboard (or the browser) is already on", name)
                    return
                if app in HOME_APPS:
                    await self.command(tv_id, "show", athaan=True)
                    log.info("tv: athaan for %s: the dashboard opened over the home screen", name)
                    undo = "close"
                else:
                    await asyncio.sleep(max(0.0, at - time.time()))
                    await self.toast(f"Athaan: time for {name}", rec.get("name"))
                    log.info("tv: athaan for %s: a pop-up over %s", name, app)
                    return
            # Afterwards: back as it was, unless someone's started using it meanwhile.
            await asyncio.sleep(max(0.0, at + ATHAAN_SCREEN_S + 20 - time.time()))
            if not await self.is_on(rec):
                return
            app = await self.foreground_app(rec)
            if app != BROWSER:
                log.info("tv: after the athaan the TV's on %s: left as it is", app)
                return
            await self.command(tv_id, undo)
            log.info("tv: after the athaan: %s", "switched off again" if undo == "off" else "back to the home screen")
            if undo == "off":
                logbook.record("lights", "LG TV switched off after the athaan", "tv")
        except Exception as e:
            log.warning("tv: athaan for %s: %s", name, e)

    async def foreground_app(self, rec: dict[str, Any]) -> str:
        async with Tv(rec["host"], rec.get("key"), prompt=False) as tv:
            return str((await tv.request("com.webos.applicationManager/getForegroundAppInfo")).get("appId") or "")

    # --- pop-ups --------------------------------------------------------------------------------
    async def start(self) -> None:
        """Look every few seconds for a doorbell press or a new alert to pop up on the TV."""
        asyncio.get_running_loop().create_task(self.watch_casts())
        asyncio.get_running_loop().create_task(self.watch_athaan())
        if self.settings.get("toasts") is False:
            return
        first = True
        while True:
            try:
                await self.toast_news(quiet=first)  # what's already there at start isn't news
                first = False
            except Exception as e:
                log.info("tv: pop-up check failed: %s", e)
            await asyncio.sleep(TOAST_CHECK_SECONDS)

    # --- what's on the Chromecasts ---------------------------------------------------------------
    async def watch_casts(self) -> None:
        while True:
            for tv_id, rec in list(self.tvs.items()):
                if rec.get("kind") != "chromecast":
                    continue
                try:
                    now = await asyncio.to_thread(cast_playing, tv_id, rec) if await cast_reachable(rec["host"]) else None
                except Exception as e:
                    log.debug("tv: couldn't ask %s what's on: %s", rec.get("name"), e)
                    continue
                self.cast_changed(tv_id, rec, now)
            await asyncio.sleep(WATCH_SECONDS)

    def room_of(self, rec: dict[str, Any]) -> str | None:
        """The room whose `tv:` (lights.py) is this Chromecast."""
        lights = self.hub.providers.get("lights") if self.hub else None
        for room in (lights.rooms() if lights else []):
            t = room.get("tv")
            if isinstance(t, dict) and t.get("kind") == "chromecast" and str(t.get("name") or "").lower() in str(rec.get("name", "")).lower():
                return room["name"]
        return None

    def cast_changed(self, tv_id: str, rec: dict[str, Any], now: dict[str, Any] | None) -> None:
        was = self.playing.get(tv_id)
        def key(p: dict[str, Any] | None) -> tuple[Any, Any] | None:
            return (p.get("app"), p.get("title")) if p else None

        if key(was) == key(now):
            if was and now:
                was.update(state=now.get("state"))
            return
        if was and was.get("app") not in IDLE_APPS:
            room = self.room_of(rec)
            what = ": ".join(x for x in (was["app"], was.get("title"), was.get("subtitle")) if x)
            span = f"{time.strftime('%H:%M', time.localtime(was['since']))}-{time.strftime('%H:%M')}"
            logbook.record("lights", f"{room or rec.get('name')} TV: {what}, {span}", "tv", room=room)
        if now:
            self.playing[tv_id] = now | {"since": time.time()}
        else:
            self.playing.pop(tv_id, None)

    def news(self) -> list[tuple[str, str]]:
        """(id, message) for each thing that could pop up now."""
        now = time.time()
        out = []
        ring = self.hub.providers.get("ring") if self.hub else None
        rang = getattr(ring, "last_ding", 0)
        if now - rang < TOAST_DOORBELL_SECONDS:
            out.append((f"ring:{int(rang)}", "Someone's at the door"))
        prefixes = self.settings.get("toast_alerts") or TOAST_ALERTS
        for a in ((self.hub.get("alerts") or {}).get("data") or {}).get("alerts") or [] if self.hub else []:
            if any(a["id"].startswith(p) for p in prefixes):
                detail = a.get("detail") or ""
                out.append((a["id"], f"{a['title']}: {detail[0].lower() + detail[1:]}" if detail else a["title"]))
        return out

    async def toast_news(self, quiet: bool = False) -> None:
        now = time.time()
        current = self.news()
        ids = {i for i, _ in current}
        # Gone ones are forgotten, so they pop up again if they come back (the next dishwasher load).
        self.toasted = {i: t for i, t in self.toasted.items() if i in ids}
        for alert_id, message in current:
            if alert_id in self.toasted:
                continue
            self.toasted[alert_id] = now
            if not quiet:
                await self.toast(message)

    async def toast(self, message: str, tv_name: str | None = None, ask: bool = False) -> bool:
        """A pop-up on the LG TV, if it's on. `ask`: have the TV ask for permission if it needs to
        (someone's there to press OK); otherwise only once it's been given."""
        found = self.lg(tv_name)
        if not found:
            return False
        tv_id, rec = found
        if not rec.get("key") or (not ask and not rec.get("toasts_ok")):
            return False
        if not await self.is_on(rec):
            return False
        payload = {"message": message[:120]}
        try:
            async with Tv(rec["host"], rec.get("key"), prompt=ask) as tv:
                await tv.request("system.notifications/createToast", payload)
                key = tv.key
        except TvError as e:
            # The key from before pop-ups were asked for: the TV takes it without asking again,
            # then refuses the pop-up ("401 insufficient permissions"). Pairing afresh, without
            # it, has the TV ask (OK on the remote) and gives a key that includes them.
            if not ask or "permission" not in str(e).lower():
                raise
            log.info("tv: %s needs asking again for pop-ups", rec.get("name"))
            async with Tv(rec["host"], None, prompt=True) as tv:
                await tv.request("system.notifications/createToast", payload)
                key = tv.key
        if key != rec.get("key") or not rec.get("toasts_ok"):
            rec["key"], rec["toasts_ok"] = key, True
            self.save()
        log.info("tv: pop-up on %s: %s", rec.get("name"), message)
        return True

    def save(self) -> None:
        save_private_json(STATE_PATH, {"tvs": self.tvs})

    async def friendly_name(self, location: str | None) -> str | None:
        """The TV's name (as set on the TV), from its UPnP description."""
        if not location:
            return None
        try:
            r = await self.http.get(location, timeout=5)
            m = re.search(r"<friendlyName>(.*?)</friendlyName>", r.text, re.S)
            return html.unescape(m.group(1)).strip() if m else None
        except Exception:
            return None

    def configured_macs(self) -> list[str]:
        return [norm_mac(m) for m in self.settings.get("macs") or []]

    async def locate(self) -> dict[str, str]:
        """Where each TV's MAC address is now (MAC -> IP), updating the saved
        addresses of TVs that have moved."""
        where = {mac: n["ip"] for mac, n in (await neighbours()).items()}
        moved = False
        for rec in self.tvs.values():
            ip = where.get(rec.get("mac") or "")
            if ip and ip != rec["host"]:
                log.info("tv: %s moved from %s to %s", rec.get("name"), rec["host"], ip)
                rec["host"], moved = ip, True
        if moved:
            self.save()
        return where

    async def fetch(self) -> dict[str, Any]:
        where = await self.locate()
        hosts = [str(h) for h in self.settings.get("hosts") or []]
        hosts += [where[m] for m in self.configured_macs() if m in where and where[m] not in hosts]
        found = await asyncio.to_thread(ssdp_search, hosts)
        casts = await self.cast_search()
        for ip, headers in found.items():
            # USN: "uuid:<id>::urn:lge-com:service:webos-second-screen:1"
            tv_id = headers.get("usn", ip).removeprefix("uuid:").split("::")[0] or ip
            rec = self.tvs.setdefault(tv_id, {})
            rec.update(host=ip, seen_at=time.time())
            rec["name"] = await self.friendly_name(headers.get("location")) or rec.get("name") or "LG TV"
            if mac := arp_mac(ip):
                rec["mac"] = norm_mac(mac)
        if found:
            self.save()

        out = []
        for tv_id, rec in self.tvs.items():
            if rec.get("kind") == "chromecast":
                ir = self.ir_room(rec) is not None
                p = self.playing.get(tv_id)
                out.append(
                    {
                        "id": tv_id,
                        "kind": "chromecast",
                        "name": rec["name"],
                        "host": rec["host"],
                        "on": tv_id in casts or bool(p),
                        "paired": True,
                        "can_wake": ir,
                        "can_power": ir,  # its TV switched by an IR blaster
                        "playing": {k: p.get(k) for k in ("app", "title", "subtitle", "state", "since")} if p and p.get("app") not in IDLE_APPS else None,
                        "dashboard": bool(p and p.get("app") == "DashCast"),
                        "view": rec.get("view") or "normal",
                    }
                )
                continue
            on = rec["host"] in found or await reachable(rec["host"])
            out.append(
                {
                    "id": tv_id,
                    "kind": "lg",
                    "name": rec.get("name", "LG TV"),
                    "host": rec["host"],
                    "on": on,
                    "paired": bool(rec.get("key")),
                    "can_wake": bool(rec.get("mac")),
                    "view": rec.get("view") or "normal",
                }
            )
        return {"tvs": sorted(out, key=lambda t: t["name"].lower())}

    async def cast_search(self) -> dict[str, dict[str, Any]]:
        """Chromecasts on the network now, keeping their records (and new addresses) up to date."""
        if self.settings.get("chromecast") is False:
            return {}
        try:
            known = [r["host"] for r in self.tvs.values() if r.get("kind") == "chromecast"]
            casts = await asyncio.to_thread(cast_search, known)
        except ImportError:
            return {}  # pychromecast isn't installed
        except Exception as e:
            log.warning("tv: Chromecast search failed: %s", e)
            return {}
        for uuid, info in casts.items():
            rec = self.tvs.setdefault(uuid, {})
            if rec.get("host") and rec["host"] != info["host"]:
                log.info("tv: %s moved from %s to %s", info["name"], rec["host"], info["host"])
            rec.update(kind="chromecast", seen_at=time.time(), **info)
        if casts:
            self.save()
        return casts

    def dashboard_url(self, host: str, port: int | None = None, view: str | None = None, athaan: bool = False, name: str | None = None) -> str:
        """The dashboard's address for a TV: the normal one, the DOS one (/dos), or the Teletext
        one (/teletext) if it's been switched to that ("view" in its record, kept until switched).
        For the athaan, always the normal one, which has the athaan card: a TV on DOS or Teletext
        gets `?after_athaan=dos`, and goes back to it once the card's gone (frontend/src/App.svelte).
        A TV with its own address in `urls` (by part of its name) gets that one: YouTube won't play
        its videos on a page opened by a bare IP address (the sports news view), so a Chromecast
        that asks Google's DNS itself can be given a public name pointing at the Pi (31 Dec 2026)."""
        own = next((str(u) for k, u in (self.settings.get("urls") or {}).items() if name and str(k).lower() in name.lower()), None)
        base = own or (str(self.settings["url"]) if self.settings.get("url") else f"http://{local_address(host)}{f':{port}' if port and port != 80 else ''}/")
        base = base if base.endswith("/") else base + "/"
        if athaan:
            return base.rstrip("/") + f"/?after_athaan={view}" if view in ("dos", "teletext", "ssn") else base
        if view == "dos":
            return base.rstrip("/") + "/dos"
        if view == "teletext":
            return base.rstrip("/") + "/teletext"
        if view == "ssn":
            return base.rstrip("/") + "/ssn"
        return base

    async def wake(self, rec: dict[str, Any]) -> None:
        """Switch the TV on from standby, if it can be, and wait for it."""
        await self.locate()
        if await reachable(rec["host"]):
            return
        if not rec.get("mac"):
            raise TvError("The TV is off. Switch it on with the remote and try again.")
        until = time.monotonic() + WAKE_SECONDS
        while time.monotonic() < until:
            wake_on_lan(rec["mac"], rec.get("host"))
            for _ in range(5):
                await self.locate()  # waking up, it may come back on a new address
                if await reachable(rec["host"]):
                    await asyncio.sleep(3)  # its control service starts a moment after the port opens
                    return
                await asyncio.sleep(1)
        raise TvError(
            "The TV didn't switch on. Turn on \"Turn on via Wi-Fi\" (or \"Mobile TV On\") in its settings, "
            "or switch it on with the remote."
        )

    def lg(self, name: str | None = None) -> tuple[str, dict[str, Any]] | None:
        """An LG TV's (id, record): the one whose name contains `name`, or the only/first one."""
        tvs = [(i, r) for i, r in self.tvs.items() if r.get("kind", "lg") == "lg"]
        if name:
            tvs = [(i, r) for i, r in tvs if name.lower() in str(r.get("name", "")).lower()]
        return tvs[0] if tvs else None

    async def is_on(self, rec: dict[str, Any]) -> bool:
        await self.locate()
        if rec.get("kind") == "chromecast":
            return await cast_reachable(rec["host"])
        return await reachable(rec["host"])

    def cast(self, name: str | None = None) -> tuple[str, dict[str, Any]] | None:
        """A Chromecast's (id, record): the one whose name contains `name`, or the only/first one."""
        casts = [(i, r) for i, r in self.tvs.items() if r.get("kind") == "chromecast"]
        if name:
            casts = [(i, r) for i, r in casts if name.lower() in str(r.get("name", "")).lower()]
        return casts[0] if casts else None

    async def command(self, tv_id: str, command: str, port: int | None = None, athaan: bool = False) -> None:
        """show (switching it on if need be), close the browser, or off. Raises TvError.
        athaan: show the normal dashboard, for its athaan card, whichever view the TV is on."""
        rec = self.tvs[tv_id]
        try:
            if rec.get("kind") == "chromecast":
                if command == "toast":
                    raise TvError("Pop-ups are for LG TVs only")
                room = self.ir_room(rec)
                if room and command in ("show", "playstation", "off"):
                    await self.ir_command(room, rec, command)
                    if command != "show":
                        return
                elif command in ("playstation", "off"):
                    raise TvError("This TV has no IR blaster to switch it with")
                await asyncio.to_thread(cast_run, tv_id, rec, "show" if command == "show" else "close", self.dashboard_url(rec["host"], port, rec.get("view"), athaan, rec.get("name")))
                return
            if command == "toast":
                if not await self.toast("A test from the family dashboard", rec.get("name"), ask=True):
                    raise TvError("The TV is off: switch it on and try again")
                return
            if command == "show":
                await self.wake(rec)
            elif not await self.is_on(rec):
                return  # already off, so nothing to close
            async with Tv(rec["host"], rec.get("key")) as tv:
                if tv.key != rec.get("key"):
                    rec["key"] = tv.key
                    self.save()
                if command == "show":
                    await tv.request("system.launcher/open", {"target": self.dashboard_url(rec["host"], port, rec.get("view"), athaan)})
                elif command == "close":
                    await tv.request("system.launcher/close", {"id": BROWSER})
                elif command == "off":
                    await tv.request("system/turnOff", wait=False)  # it may switch off before answering
        finally:
            self.request_refresh()

    async def set_view(self, tv_id: str, view: str, port: int | None = None) -> None:
        """Which dashboard a TV shows: "normal" (the default), "dos" (/dos), or "teletext"
        (/teletext). Kept until switched back, through the TV going off and on. A TV that's
        showing the dashboard now switches straight away; one that's off just remembers it."""
        rec = self.tvs[tv_id]
        if view in ("dos", "teletext", "ssn"):
            rec["view"] = view
        else:
            rec.pop("view", None)
        self.save()
        log.info("tv: %s now shows the %s dashboard", rec.get("name"), view)
        try:
            if rec.get("kind") == "chromecast":
                p = self.playing.get(tv_id)
                if await cast_reachable(rec["host"]) and (not p or p.get("app") in IDLE_APPS):
                    await asyncio.to_thread(cast_run, tv_id, rec, "show", self.dashboard_url(rec["host"], port, rec.get("view"), name=rec.get("name")))
            elif await self.is_on(rec):
                async with Tv(rec["host"], rec.get("key")) as tv:
                    await tv.request("system.launcher/open", {"target": self.dashboard_url(rec["host"], port, rec.get("view"))})
        except TvError as e:
            raise HTTPException(502, str(e))
        finally:
            self.request_refresh()

    def ir_room(self, rec: dict[str, Any]) -> tuple[Any, dict[str, Any]] | None:
        """(the lights provider, the room's tv settings) for a Chromecast whose TV has an IR blaster."""
        lights = self.hub.providers.get("lights") if self.hub else None
        name = self.room_of(rec)
        if not lights or not name:
            return None
        room = next(r for r in lights.rooms() if r["name"] == name)
        t = lights.tv_settings(room)
        return (lights, t) if t and t.get("ir") else None

    async def ir_command(self, room: tuple[Any, dict[str, Any]], rec: dict[str, Any], command: str) -> None:
        """show / playstation: switch the TV on if it's off, then its input (the Chromecast's or the
        PlayStation's); off: switch it off if it's on. The power button toggles, so the Chromecast
        (on the TV's USB port) says first which way it is."""
        lights, t = room
        on = await cast_reachable(rec["host"])
        try:
            if command == "off":
                if on:
                    await lights.tv_power(t)
                return
            if not on:
                await lights.tv_power(t)
                if not await lights.wait_on(self, rec, True, 90):
                    raise TvError("The TV didn't come on: can the IR blaster see it?")
                await asyncio.sleep(float(t.get("input_wait") or 10))
            await lights.tv_input(t if command == "show" else t | {"input": t.get("playstation") or ["av", "4"]})
        except RuntimeError as e:
            raise TvError(str(e))

    async def run(self, tv_id: str, command: str, request: Request) -> None:
        if tv_id not in self.tvs:
            raise HTTPException(404, "No such TV. Search for TVs again.")
        if command in ("dos", "teletext", "ssn", "normal"):
            await self.set_view(tv_id, command, request.url.port)
            return
        try:
            await self.command(tv_id, command, request.url.port)
        except TvError as e:
            raise HTTPException(502, str(e))


def _lg_remote(request: Request, tv_id: str) -> tuple[TvCast, dict[str, Any]]:
    p: TvCast | None = request.app.state.hub.providers.get("tv")
    if p is None:
        raise HTTPException(404, "The TV isn't enabled in config.yaml")
    rec = p.tvs.get(tv_id)
    if not rec or rec.get("kind", "lg") != "lg":
        raise HTTPException(404, "No such LG TV")
    return p, rec


@router.get("/{tv_id}/remote", dependencies=admin)
async def remote_state(tv_id: str, request: Request):
    """For the phone's remote: is it on, its volume, the app that's open, and its apps (REMOTE_APPS
    first). Opening it the first time has the TV ask for permission (OK on its remote, within a minute)."""
    p, rec = _lg_remote(request, tv_id)
    if not await p.is_on(rec):
        await p.remote(tv_id).close()
        return {"on": False, "can_wake": bool(rec.get("mac")), "apps": p.sorted_apps(tv_id)}
    try:
        return {"on": True, **await p.remote(tv_id).state()}
    except TvError as e:
        raise HTTPException(502, str(e))


class RemotePress(BaseModel):
    button: str | None = None  # one of REMOTE_BUTTONS
    app: str | None = None  # an app's id, from GET .../remote
    text: str | None = None  # typed into the box on the TV's screen
    enter: bool = False  # ...then Enter
    power: str | None = None  # "on" (Wake-on-LAN) or "off"


@router.post("/{tv_id}/remote", dependencies=admin)
async def remote_press(tv_id: str, body: RemotePress, request: Request):
    """A press on the phone's remote. Volume buttons answer with the volume after."""
    p, rec = _lg_remote(request, tv_id)
    r = p.remote(tv_id)
    try:
        if body.power == "on":
            await p.wake(rec)
            p.request_refresh()
            return {"ok": True}
        if body.power == "off":
            await p.command(tv_id, "off")
            await r.close()
            return {"ok": True}
        if body.button:
            name = body.button.upper()
            if name not in REMOTE_BUTTONS:
                raise HTTPException(400, f"Unknown button {body.button!r}")
            await r.button(name)
            if name in ("VOLUMEUP", "VOLUMEDOWN", "MUTE"):
                await asyncio.sleep(0.25)  # the TV takes a moment to change it
                st = await r.state()
                return {"ok": True, "volume": st["volume"], "muted": st["muted"]}
            return {"ok": True}
        if body.app:
            if body.app not in {a["id"] for a in p.remote_apps.get(tv_id) or []}:
                raise HTTPException(400, "Unknown app")
            await r.launch(body.app)
            return {"ok": True}
        if body.text is not None or body.enter:
            await r.text((body.text or "")[:200], body.enter)
            return {"ok": True}
    except TvError as e:
        raise HTTPException(502, str(e))
    raise HTTPException(400, "Nothing to do")


@router.post("/{tv_id}/{command}", dependencies=admin)
async def tv_command(tv_id: str, command: str, request: Request):
    """show (switching it on if need be), close the browser, or off (a Chromecast: stops casting)."""
    p: TvCast | None = request.app.state.hub.providers.get("tv")
    if p is None:
        raise HTTPException(404, "The TV isn't enabled in config.yaml")
    if command not in ("show", "close", "off", "toast", "playstation", "dos", "teletext", "ssn", "normal"):
        raise HTTPException(400, f"Unknown command {command!r}")
    await p.run(tv_id, command, request)
    return {"ok": True}
