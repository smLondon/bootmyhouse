"""Whether the PlayStation is on, in rest mode or off, for the House screen and the logbook.

A PS4 or PS5 on the home network answers Sony's device discovery search (a UDP
broadcast to port 9302, the one the Remote Play app uses): "200 Ok" when it's on,
"620 Server Standby" in rest mode. No answer means it's off, or in rest mode without
"Stay connected to the internet". Nothing to sign in to; nothing is changed on the console.

    playstation: {}   # in config.yaml; consoles are found by themselves

The House screen puts a console in its room by its name (layout.ts, devices.consoles).
"""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from datetime import timedelta
from typing import Any

from ..core import logbook
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

STATE_PATH = DATA_DIR / "playstation.json"  # {id: {name, type, host, state, since}}
PORT = 9302  # PS5 (PS4: 987)
SEARCH = b"SRCH * HTTP/1.1\ndevice-discovery-protocol-version:00030010\n"
WAIT_SECONDS = 2.0
MISSES_FOR_OFF = 3  # searches in a row with no answer before it counts as off (UDP gets lost)


def search(hosts: list[str], seconds: float = WAIT_SECONDS) -> dict[str, dict[str, str]]:
    """Broadcast (and ask each known host directly); each answer by host-id."""
    found: dict[str, dict[str, str]] = {}
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(0.3)
        for dest in ["255.255.255.255", *hosts]:
            for port in (PORT, 987):
                try:
                    s.sendto(SEARCH, (dest, port))
                except OSError:
                    pass
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                raw, (ip, _) = s.recvfrom(2048)
            except socket.timeout:
                continue
            lines = raw.decode(errors="replace").splitlines()
            if not lines or not lines[0].startswith("HTTP/1.1"):
                continue
            info = dict(l.split(":", 1) for l in lines[1:] if ":" in l)
            if "host-id" not in info:
                continue
            code = lines[0].split()[1] if len(lines[0].split()) > 1 else ""
            info["state"] = "on" if code == "200" else "rest" if code == "620" else "unknown"
            info["ip"] = ip
            found[info["host-id"]] = info
    finally:
        s.close()
    return found


@register
class PlayStation(Provider):
    id = "playstation"
    refresh = timedelta(seconds=30)

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.state: dict[str, dict[str, Any]] = load_json(STATE_PATH) or {}
        self.misses: dict[str, int] = {}

    async def fetch(self) -> dict[str, Any]:
        hosts = [r["host"] for r in self.state.values() if r.get("host")]
        found = await asyncio.get_running_loop().run_in_executor(None, search, hosts)
        now = time.time()
        changed = False
        for cid, info in found.items():
            rec = self.state.setdefault(cid, {"since": now})
            self.misses[cid] = 0
            new = {"name": info.get("host-name") or info.get("host-type") or "PlayStation", "type": info.get("host-type", "PS"), "host": info["ip"]}
            if info.get("running-app-name"):
                new["app"] = info["running-app-name"]
            else:
                rec.pop("app", None)
            changed |= any(rec.get(k) != v for k, v in new.items())
            rec.update(new)
            changed |= self._set(cid, rec, info["state"], now)
        for cid, rec in self.state.items():
            if cid in found:
                continue
            self.misses[cid] = self.misses.get(cid, 0) + 1
            if self.misses[cid] >= MISSES_FOR_OFF:
                rec.pop("app", None)
                changed |= self._set(cid, rec, "off", now)
        if changed:
            save_private_json(STATE_PATH, self.state)
        return {
            "consoles": [
                {"id": cid, "name": r["name"], "type": r.get("type"), "state": r.get("state", "off"), "since": r.get("since"), "app": r.get("app")}
                for cid, r in self.state.items()
            ]
        }

    def _set(self, cid: str, rec: dict[str, Any], state: str, now: float) -> bool:
        before = rec.get("state")
        if before == state:
            return False
        rec["state"] = state
        rec["since"] = now
        if before is not None:  # not the first sighting
            what = {"on": "switched on", "rest": "went into rest mode", "off": "switched off"}.get(state, state)
            logbook.record("lights", f"{rec.get('name', 'PlayStation')} {what}", "game" if state == "on" else "game-off")
        return True
