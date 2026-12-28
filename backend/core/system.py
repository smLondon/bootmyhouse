"""How the machine running the dashboard is doing, for the admin page: memory, swap, load,
temperature, power, disk and Wi-Fi. On 21 Nov 2026 the Pi (1 GB) ran short of memory and froze
for minutes at a time; these show it coming.

A sample every minute is kept for 24 hours, so the page can show the worst of the day (the
lowest free memory, the highest load), not just this moment. Linux only: elsewhere the figures
it can't read are left out.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import time
from collections import deque
from typing import Any

SAMPLE_EVERY = 60  # seconds
KEEP = 24 * 60  # samples: a day
# A Pi's warning flags (vcgencmd get_throttled): bit -> what it means. Bits 0-3 are now; 16-19 since start-up.
THROTTLED = {0: "Under-voltage", 1: "CPU speed capped", 2: "Slowed down", 3: "Too hot (soft limit)"}

_samples: deque[tuple[float, int | None, float | None]] = deque(maxlen=KEEP)  # (when, available MB, load)


def _meminfo() -> dict[str, int]:
    out = {}
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                key, value = line.split(":", 1)
                out[key] = int(value.split()[0]) // 1024  # kB -> MB
    except OSError:
        pass
    return out


def _load() -> list[float] | None:
    try:
        return [round(x, 2) for x in os.getloadavg()]
    except OSError:
        return None


def _temperature() -> float | None:
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return round(int(f.read()) / 1000, 1)
    except (OSError, ValueError):
        return None


def _uptime() -> int | None:
    try:
        with open("/proc/uptime") as f:
            return int(float(f.read().split()[0]))
    except (OSError, ValueError):
        return None


def _throttled() -> dict[str, list[str]] | None:
    """A Pi's power and heat warnings: those happening now, and those seen since it started."""
    if not shutil.which("vcgencmd"):
        return None
    try:
        out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=5).stdout
        bits = int(out.strip().split("=")[1], 16)
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None
    return {
        "now": [name for bit, name in THROTTLED.items() if bits & (1 << bit)],
        "since_start": [name for bit, name in THROTTLED.items() if bits & (1 << (bit + 16))],
    }


def _wifi() -> int | None:
    """The Wi-Fi signal in dBm, if it's on Wi-Fi."""
    try:
        with open("/proc/net/wireless") as f:
            for line in f.readlines()[2:]:
                parts = line.split()
                return int(float(parts[3]))
    except (OSError, ValueError, IndexError):
        pass
    return None


def _available(mem: dict[str, int]) -> int | None:
    return mem.get("MemAvailable")


def services(names: list[str]) -> dict[str, bool]:
    """Whether each systemd service is running, for those installed here (none on a laptop)."""
    if not shutil.which("systemctl"):
        return {}
    try:
        out = subprocess.run(
            ["systemctl", "show", "-p", "Id,LoadState,ActiveState", *[f"{n}.service" for n in names]],
            capture_output=True, text=True, timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    states = {}
    for block in out.strip().split("\n\n"):
        f = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if f.get("LoadState") == "loaded":
            states[f["Id"].removesuffix(".service")] = f.get("ActiveState") in ("active", "reloading", "activating")
    return states


_services_cache: tuple[float, dict[str, bool]] = (0.0, {})


def brief() -> dict[str, Any]:
    """The few figures the bedside display shows (it asks every 5 s, so the services are looked
    at every 30 s at most)."""
    global _services_cache
    if time.time() - _services_cache[0] > 30:
        _services_cache = (time.time(), services(["zigbee2mqtt", "mosquitto"]))
    mem = _meminfo()
    load = _load()
    return {
        "mem": _available(mem),
        "mem_total": mem.get("MemTotal"),
        "load": load[0] if load else None,
        "cpus": os.cpu_count(),
        "temp": _temperature(),
        "up": _uptime(),
        "services": _services_cache[1],
    }


def low_memory_for(limit_mb: int) -> float:
    """How long (seconds) every sample has had less than limit_mb free, up to now; 0 if the last one didn't."""
    since = None
    for when, mb, _ in reversed(_samples):
        if mb is None or mb >= limit_mb:
            break
        since = when
    return time.time() - since if since else 0.0


async def sampler() -> None:
    """Runs for as long as the backend does: a sample a minute."""
    while True:
        load = _load()
        _samples.append((time.time(), _available(_meminfo()), load[0] if load else None))
        await asyncio.sleep(SAMPLE_EVERY)


def stats() -> dict[str, Any]:
    mem = _meminfo()
    disk = shutil.disk_usage("/")
    day = [s for s in _samples if time.time() - s[0] < 24 * 3600]
    lows = [s for s in day if s[1] is not None]
    highs = [s for s in day if s[2] is not None]
    low = min(lows, key=lambda s: s[1]) if lows else None
    high = max(highs, key=lambda s: s[2]) if highs else None
    return {
        "uptime": _uptime(),
        "cpus": os.cpu_count(),
        "load": _load(),
        "memory": {"total": mem.get("MemTotal"), "available": _available(mem)},
        "swap": {"total": mem.get("SwapTotal"), "used": (mem["SwapTotal"] - mem["SwapFree"]) if "SwapTotal" in mem else None},
        "temperature": _temperature(),
        "throttled": _throttled(),
        "disk": {"total": disk.total // 2**20, "used": disk.used // 2**20},
        "wifi": _wifi(),
        # The worst of the last 24 hours (or since the backend started, if that's sooner).
        "day": {
            "since": day[0][0] if day else None,
            "lowest_available": {"mb": low[1], "at": low[0]} if low else None,
            "highest_load": {"load": high[2], "at": high[0]} if high else None,
        },
    }
