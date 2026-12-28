"""Checks for the two kinds of display with strict limits, before deploying:

1. The old browsers: the LG TVs (webOS: Chromium 68 and 79) and the Fire tablet. The JavaScript
   is compiled down for them, and the build makes up for `gap` in flex layouts and Svelte's
   :where(), but not for newer CSS or for ResizeObserver. A screen that throws on start stops
   the rotation; a rule a browser doesn't know is dropped (on 21 Nov 2026 eight `inset: 0`s meant
   the TVs' night-time black cover had no size).
2. The bedside display (CYD): GET /api/bedside must stay plain ASCII (its fonts have nothing
   else) and small (it has little memory). Checked with made-up data full of accents, dashes and
   emoji, at the most of everything it can hold; and, with --live, on the Pi's real answer.

    .venv/bin/python -m backend.tools.check_compat            # the code, and the made-up data
    .venv/bin/python -m backend.tools.check_compat --live     # and the Pi's real /api/bedside

Exits 1 if anything's wrong, listing what and where.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend" / "src"
BEDSIDE_LIMIT = 8192  # bytes: the most its answer should ever be (it's ~2 KB; ArduinoJson takes 2-3 times that, of ~100 KB free)

# What the old browsers lack, that nothing makes up for: (pattern, why).
CSS_RULES = [
    (r"(?:^|[;{\s])inset(?:-[a-z-]+)?\s*:", "inset (Chromium 87+): use top, right, bottom and left"),
    (r"(?<!-)aspect-ratio\s*:", "aspect-ratio (Chromium 88+): give it a height"),
    (r":has\(", ":has() (Chromium 105+)"),
    (r":is\(", ":is() (Chromium 88+)"),
]
CODE_RULES = [
    (r"bind:(?:client|offset)(?:Width|Height)\b|bind:(?:contentRect|contentBoxSize|borderBoxSize|devicePixelContentBoxSize)\b",
     "Svelte's size bindings need ResizeObserver (Chromium 64+, missing on some TVs): measure it yourself"),
]
RO_GUARD = re.compile(r"typeof ResizeObserver|\.ResizeObserver\b")


def strip_comments(text: str) -> str:
    """Comments out, line numbers kept (a note on why something isn't used mustn't count)."""
    text = re.sub(r"/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group()), text, flags=re.S)
    text = re.sub(r"<!--.*?-->", lambda m: re.sub(r"[^\n]", " ", m.group()), text, flags=re.S)
    return re.sub(r"(?<![:\"'])//[^\n]*", "", text)


def check_frontend() -> list[str]:
    problems = []
    for path in sorted(FRONTEND.rglob("*")):
        if path.suffix not in (".svelte", ".css", ".ts", ".js"):
            continue
        text = strip_comments(path.read_text())
        rel = path.relative_to(ROOT)
        rules = CODE_RULES + (CSS_RULES if path.suffix in (".svelte", ".css") else [])
        for n, line in enumerate(text.splitlines(), 1):
            for pattern, why in rules:
                if re.search(pattern, line):
                    problems.append(f"{rel}:{n}: {why}")
        if "ResizeObserver" in text and not RO_GUARD.search(text):
            problems.append(f"{rel}: uses ResizeObserver without checking it exists (typeof ResizeObserver)")
    return problems


# --- the bedside display ---------------------------------------------------------------------

NASTY = "Café – “Layla’s” Ünïcödé 🎉 — ½ ✓"  # accents, dashes, curly quotes, emoji


class FakeHub:
    """The most the display can be sent, every text full of what its fonts lack."""

    def __init__(self) -> None:
        now = time.time()
        day = time.strftime("%Y-%m-%d")
        tomorrow = time.strftime("%Y-%m-%d", time.localtime(now + 86400))
        prayers = [{"id": i, "name": f"{n} {NASTY}"[:24], "start": t, "jamaat": t}
                   for i, n, t in [("fajr", "Fajr", "00:01"), ("sunrise", "Sunrise", "00:02"), ("dhuhr", "Ẓuhr", "23:56"),
                                   ("asr", "ʿAṣr", "23:57"), ("maghrib", "Maghrib", "23:58"), ("isha", "ʿIshāʾ", "23:59")]]
        self.data = {
            "hive": {"zones": [{"id": "z", "name": NASTY, "current": 19.5, "target": 21.0, "mode": "SCHEDULE", "heating": True, "boost_minutes": 60}]},
            "zigbee": {"rooms": [{"name": f"{NASTY} {i}", "temperature": 21.5, "humidity": 55} for i in range(8)]},
            "prayer": {"days": [{"date": day, "prayers": prayers}, {"date": tomorrow, "prayers": prayers}]},
            "calendar": {"events": [{"title": NASTY * 4, "calendar": NASTY, "start": time.strftime("%Y-%m-%dT23:59:00+00:00"),
                                     "end": time.strftime("%Y-%m-%dT23:59:30+00:00", time.gmtime(now + 7 * 86400))} for _ in range(20)]},
            "lights": {"rooms": [{"name": f"{NASTY} {i}", "lamps": [{"name": f"{NASTY} lamp {j}", "on": True} for j in range(2)]} for i in range(8)]},  # MAX_ROOMS on the display
            "alerts": {"alerts": [{"id": f"a{i}", "level": "warning", "icon": "cpu", "title": NASTY * 3, "detail": NASTY * 5} for i in range(20)]},
            "ring": {"doorbells": [{"events": [{"kind": "ding", "at": now - 10}]}]},
        }
        self.providers: dict[str, Any] = {}
        self.config = type("C", (), {"location": {"timezone": "Europe/London"}})()

    def get(self, pid: str) -> dict[str, Any] | None:
        return {"data": self.data[pid]} if pid in self.data else None


def check_bedside_answer(body: bytes, where: str) -> list[str]:
    problems = []
    if len(body) > BEDSIDE_LIMIT:
        problems.append(f"{where}: {len(body)} bytes, more than the {BEDSIDE_LIMIT} the display should get")
    if not body.isascii():
        text = body.decode(errors="replace")
        bad = sorted({c for c in text if ord(c) > 127})
        problems.append(f"{where}: not plain ASCII ({''.join(bad)[:20]}): pass the text through plain()")
    return problems


def check_bedside() -> list[str]:
    from zoneinfo import ZoneInfo
    from datetime import datetime

    from ..core import bedside

    hub = FakeHub()
    tz = ZoneInfo("Europe/London")
    now = datetime.now(tz)
    snap = {
        "t": time.time(), "tz": "GMT0BST,M3.5.0/1,M10.5.0",
        "heating": bedside.heating(hub), "rooms": bedside.rooms(hub), "security": None,
        "prayers": bedside.prayers(hub, now), "events": bedside.events(hub, now, tz),
        "lights": bedside.lights(hub), "alerts": bedside.alerts(hub, time.time()),
        "pi": bedside.system.brief(),
    }
    # The screen-saver's logbook: the most lines, each as long as they come, full of what its fonts lack.
    from ..core import car, logbook

    real = logbook.events
    logbook.events = lambda _hub, _since: [{"t": time.time() - i, "cat": "security", "icon": "door", "text": f"#{i} {NASTY * 6}"} for i in range(40)]
    car._lines_cache.clear()
    try:
        snap["log"] = bedside.log(hub)
    finally:
        logbook.events = real
        car._lines_cache.clear()
    if any("#" in e["x"] for e in snap["log"]):
        return ["/api/bedside: a '#' in the log (the display takes it as a colour)"]
    # As FastAPI sends it: UTF-8, nothing escaped.
    return check_bedside_answer(json.dumps(snap, ensure_ascii=False, separators=(",", ":")).encode(), "/api/bedside (made-up data)")


def check_bedside_live() -> list[str]:
    import httpx

    url = os.environ.get("DASHBOARD_URL", "http://localhost")
    token = os.environ.get("BEDSIDE_TOKEN", "")
    if not token and (ROOT / ".env").exists():
        token = next((l.split("=", 1)[1].strip() for l in (ROOT / ".env").read_text().splitlines() if l.startswith("BEDSIDE_TOKEN=")), "")
    if not token:
        return ["--live: no BEDSIDE_TOKEN (in the environment or .env) to ask the Pi with"]
    r = httpx.get(f"{url}/api/bedside", headers={"Authorization": f"Bearer {token}"}, timeout=15)
    if r.status_code != 200:
        return [f"--live: {url}/api/bedside said {r.status_code}"]
    return check_bedside_answer(r.content, f"{url}/api/bedside")


def main() -> int:
    problems = check_frontend() + check_bedside()
    if "--live" in sys.argv:
        problems += check_bedside_live()
    for p in problems:
        print(p)
    print(f"{len(problems)} problem{'s' if len(problems) != 1 else ''}" if problems else "All fine")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
