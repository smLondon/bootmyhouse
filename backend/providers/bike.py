"""The e-bike (a Fiido D3 Pro): its battery and odometer over Bluetooth, and when it goes out.

The Pi reads the bike directly, the way Fiido's phone app does; no cloud, no pairing. The
protocol is the one documented by github.com/dzikus/esphome-fiido-bms (PROTOCOL.md):
frames `46 64 <type> <len> <addr> <payload…> <xor of the bytes before>`, a poll is
`46 64 55 <len> <addr> <crc>` and the bike answers with `46 64 AA …` on the notify
characteristic. The D3 Pro answers with the bike switched off.

Every few minutes a short Bluetooth scan sees whether the bike is in range; at most every
`read_minutes` (and whenever it comes back) the Pi connects for a few seconds and reads the
battery and odometer, then lets go, so the Fiido app can still connect. Not seen in
`gone_scans` scans in a row: it's out. When it's back, if the odometer has moved, the logbook
gets "The bike went out" (when it was last seen) and "The bike's back · 12.4 km"; if it hasn't,
it was only out of reach (the Pi's signal to it is weak) and nothing is logged. Also a line when
the battery runs low, and when it's been charged.

    providers:
      bike: { name: Fiido_D3Pro, low: 20 }

Needs `bleak` (pip) and BlueZ, i.e. Linux with Bluetooth: the Pi.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from datetime import date, timedelta
from typing import Any

from ..core import logbook
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json
from .ble import RADIO

log = logging.getLogger(__name__)

STATE_PATH = DATA_DIR / "bike.json"
NOTIFY = "00010203-0405-0607-0809-0a0b0c0dffe1"
WRITE = "00010203-0405-0607-0809-0a0b0c0dffe2"
HANDSHAKE, STATS = (0x0D, 1), (0x05, 0x35)  # (address, answer length)
SCAN_SECONDS = 12
KEEP_DAYS = 40  # odometer at the start of each day, for the week's and month's distance


def poll(addr: int, length: int) -> bytes:
    frame = [0x46, 0x64, 0x55, length, addr]
    return bytes(frame + [functools.reduce(lambda a, b: a ^ b, frame)])


def parse_stats(frame: bytes) -> dict[str, Any]:
    """The STATS answer: battery % and distances (big-endian, tenths of a km)."""
    if len(frame) < 6 + 0x35 or frame[:3] != b"\x46\x64\xaa" or frame[4] != 0x05:
        raise ValueError(f"not a STATS answer: {frame[:8].hex(' ')}")
    if functools.reduce(lambda a, b: a ^ b, frame[:-1]) != frame[-1]:
        raise ValueError("bad checksum")
    p = frame[5:-1]
    return {
        "battery": p[31],
        "odometer_km": int.from_bytes(p[23:27], "big") / 10,
        "trip_km": int.from_bytes(p[27:29], "big") / 10,
        "powered": bool(p[34] & 0x80),  # the bike switched on
    }


async def read_bike(device: Any) -> dict[str, Any]:
    """Connect, ask for STATS, disconnect. A few seconds."""
    from bleak import BleakClient

    answers: asyncio.Queue[bytes] = asyncio.Queue()
    async with BleakClient(device, timeout=30) as client:
        await client.start_notify(NOTIFY, lambda _, data: answers.put_nowait(bytes(data)))
        await client.write_gatt_char(WRITE, poll(*HANDSHAKE), response=False)
        await asyncio.sleep(0.5)
        while not answers.empty():
            answers.get_nowait()
        await client.write_gatt_char(WRITE, poll(*STATS), response=False)
        deadline = time.monotonic() + 8
        buf = b""
        while time.monotonic() < deadline:
            try:
                buf += await asyncio.wait_for(answers.get(), deadline - time.monotonic())
            except TimeoutError:
                break
            if len(buf) >= 6 + 0x35:
                return parse_stats(buf[: 6 + 0x35])
        raise RuntimeError("the bike didn't answer")


@register
class Bike(Provider):
    id = "bike"
    refresh = timedelta(minutes=5)  # how often to look for it (a short scan)

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.state: dict[str, Any] = load_json(STATE_PATH) or {}

    async def fetch(self) -> dict[str, Any]:
        async with RADIO:  # the Pi's Bluetooth: not while it's listening for the family's phones (ble.py)
            return await self._look()

    async def _look(self) -> dict[str, Any]:
        from bleak import BleakScanner

        s, now = self.state, time.time()
        name = self.settings.get("name", "Fiido_D3Pro")
        device = await BleakScanner.find_device_by_name(name, timeout=SCAN_SECONDS)
        was_home = s.get("home", True)
        if device is None:
            s["missed"] = s.get("missed", 0) + 1
            if was_home and s["missed"] >= int(self.settings.get("gone_scans", 4)):
                s["home"] = False
                s["left_at"] = s.get("seen_at") or now
                s["left_odometer"] = (s.get("reading") or {}).get("odometer_km")
        else:
            s["missed"] = 0
            s["seen_at"] = now
            back = not was_home
            due = now - (s.get("reading") or {}).get("at", 0) >= int(self.settings.get("read_minutes", 30)) * 60
            if back or due:
                try:
                    reading = await read_bike(device)
                except Exception as e:
                    log.info("Bike: in range but couldn't read it (%s)", e)
                else:
                    self._new_reading(reading | {"at": now}, back)
            if back:
                s["home"] = True
        save_private_json(STATE_PATH, s)
        return self.public()

    def _new_reading(self, r: dict[str, Any], back: bool) -> None:
        s = self.state
        old = s.get("reading") or {}
        if back and s.get("left_odometer") is not None:
            ride = r["odometer_km"] - s["left_odometer"]
            if ride >= 0.1:  # it went somewhere; not just out of the Pi's reach
                logbook.record("people", "The bike went out", "bike-out", t=s.get("left_at") or r["at"])
                logbook.record("people", f"The bike's back · {ride:.1f} km", "bike", t=r["at"])
        low = int(self.settings.get("low", 20))
        if r["battery"] <= low < old.get("battery", 100):
            logbook.record("appliances", f"The bike's battery is down to {r['battery']}%: time to charge it", "bike")
        elif r["battery"] >= 95 and old.get("battery", 100) < 80:
            logbook.record("appliances", f"The bike's charged ({r['battery']}%)", "bike")
        s["reading"] = r
        days = s.setdefault("days", {})
        days.setdefault(date.today().isoformat(), r["odometer_km"])
        cut = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
        s["days"] = {d: v for d, v in sorted(days.items()) if d >= cut}

    def _since(self, days_ago: int) -> float | None:
        """Distance since the odometer reading nearest to (on or after) that many days ago."""
        r = self.state.get("reading")
        days = self.state.get("days") or {}
        cut = (date.today() - timedelta(days=days_ago)).isoformat()
        start = next((v for d, v in sorted(days.items()) if d >= cut), None)
        if not r or start is None:
            return None
        return round(r["odometer_km"] - start, 1)

    def public(self) -> dict[str, Any]:
        s = self.state
        r = s.get("reading") or {}
        return {
            "name": self.settings.get("label", "Bike"),
            "home": s.get("home", True),
            "seen_at": s.get("seen_at"),
            "left_at": None if s.get("home", True) else s.get("left_at"),
            "battery": r.get("battery"),
            "odometer_km": r.get("odometer_km"),
            "read_at": r.get("at"),
            "low": r.get("battery") is not None and r["battery"] <= int(self.settings.get("low", 20)),
            "week_km": self._since(7),
            "month_km": self._since(30),
        }
