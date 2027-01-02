"""The boiler camera: an ESP32-WROVER camera board in the loft, pointed at the boiler's display.

It runs from a power bank, so it sleeps nearly all day. A few times a day (`times:` below) it
wakes, joins the Wi-Fi, takes a burst of photos a second apart and sends them here; the answer
says how long to sleep until the next time, so the times can change without flashing it again
(devices/boilercam).

The boiler (a Worcester Greenstar combi) shows nothing much on its own: its display is dark, or
shows the heating water's temperature while it runs. Both are fine. When the pressure's low, it
flashes "Lo" in turn with the pressure in bar: that's what the camera's for, and why it takes a
burst (one photo could catch only the dark half of a flash). Gemini looks at each burst (in the
background: the board goes back to sleep at once) and says which it is: dark, temperature, low,
pressure (a number in bar without "Lo", after someone's pressed a button) or unclear. "Lo", or a
pressure under `warn_below`, is an alert until the next top-up is recorded (core/boiler.py); a
camera gone quiet for a day (its power bank flat) is one too.

Each burst is kept with the hours of heating since the last top-up, so whenever a pressure is
caught it's plain how fast it falls.

    POST /api/boilercam   (Authorization: Bearer BOILERCAM_TOKEN from the Pi's .env; the body is
                          the JPEGs one after another, X-Sizes their sizes "9800,9750,..."; or one
                          JPEG without X-Sizes. X-Rssi, X-Wakes, X-Fails optional)
                          ->  {"sleep": seconds, "exposure": -2..2}
    GET /api/boilercam/photo/<name>   a photo it took (as the doorbell's are, home network only)

config.yaml (all optional):

    boiler_camera:
      times: ["08:00", "14:00", "20:00"]
      warn_below: 1.0      # bar
      model: gemini-3.5-flash-lite
      hint: ""             # anything more that helps read the display
      keep_days: 30        # photos kept this long
      exposure: 0          # -2 (darker: a bright display washes out) to 2 (lighter), from its next wake

data/boilercam/: the photos (YYYYmmdd-HHMMSS-N.jpg) and readings.jsonl, one line per burst:
{"at", "files", "best" (the photo showing most), "state", "bar" (null if none shown), "shown",
"heating_h", "rssi", "wakes" (since it last had power: 1 = a power bank just plugged in), "fails"}.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from . import logbook
from .config import DATA_DIR
from .gemini import generate_json

log = logging.getLogger(__name__)

DIR = DATA_DIR / "boilercam"
READINGS = DIR / "readings.jsonl"
PHOTO_NAME = re.compile(r"\d{8}-\d{6}(-\d)?\.jpg")
MAX_BYTES = 400_000  # a photo; a 640x480 one is 5-30 KB
MAX_PHOTOS = 8
TIMES = ["08:00", "14:00", "20:00"]
EARLY = 45 * 60  # s: waking this much before a time counts as that time (its sleep timer drifts a little)
QUIET_AFTER = 26 * 3600  # s without a photo: its power bank's flat, probably
READS_PER_DAY = 12  # Gemini calls at most (a board stuck waking every few minutes mustn't run up a bill)
MODEL = "gemini-3.5-flash-lite"  # the doorbell's drive check: right on 30 of 30 photos
STATES = ["dark", "temperature", "low", "pressure", "unclear"]
FINE = ("dark", "temperature")

router = APIRouter(prefix="/api/boilercam", tags=["boilercam"])
_reads: list[float] = []
_tasks: set[asyncio.Task[None]] = set()

SYSTEM = """You look at photos of a Worcester Greenstar combi boiler's small display, taken a second
apart by a fixed camera in a dark loft. The display is one of these:
- dark: nothing readable lit in any photo (its backlight times out). All is well.
- temperature: it shows the heating water's temperature, a number with a degrees C sign, while the
  boiler runs for heating or hot water. All is well.
- low: any photo shows "Lo" (the letters L and o). The pressure is low: the display flashes, showing
  "Lo" in turn with the pressure in bar.
- pressure: it shows the pressure in bar (a number with a decimal point, usually 0.3 to 2.5, with no
  degrees sign) and no photo shows "Lo".
- unclear: it shows something else (a fault code, or the photos are too blurred to tell).
bar: the pressure if any photo shows it, else null. A number with a degrees C sign is a temperature,
never the pressure. Never guess: if you can't read it, null.
best: the number (0 for the first) of the photo that shows the most.
shown: what the display shows, in a few words (e.g. "Lo, then 0.6", "45 degrees C", "nothing lit")."""

SCHEMA = {
    "type": "object",
    "properties": {
        "state": {"type": "string", "enum": STATES},
        "bar": {"type": "number", "nullable": True},
        "best": {"type": "integer"},
        "shown": {"type": "string"},
    },
    "required": ["state", "bar", "best", "shown"],
}


def settings(hub: Any) -> dict[str, Any]:
    return (hub.config.raw.get("boiler_camera") or {}) if hub else {}


def warn_below(cfg: dict[str, Any]) -> float:
    return float(cfg.get("warn_below", 1.0))


def next_sleep(now: float, times: list[str]) -> int:
    """Seconds until the next photo time. A time less than EARLY away counts as now (the board
    woke a little early for it, and this photo is that time's), so the one after is next."""
    base = datetime.fromtimestamp(now)
    slots = []
    for day in (0, 1, 2):
        for t in times:
            try:
                h, m = (int(x) for x in str(t).split(":"))
            except ValueError:
                continue
            slots.append((base + timedelta(days=day)).replace(hour=h, minute=m, second=0, microsecond=0).timestamp())
    upcoming = [s for s in sorted(slots) if s > now + EARLY]
    return int(upcoming[0] - now) if upcoming else 8 * 3600


def readings(since: float = 0) -> list[dict[str, Any]]:
    out = []
    try:
        with READINGS.open() as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("at", 0) >= since:
                    out.append(r)
    except FileNotFoundError:
        pass
    return out


def _append(r: dict[str, Any]) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    with READINGS.open("a") as f:
        f.write(json.dumps(r) + "\n")


def _tidy(keep_days: float) -> None:
    """Photos older than keep_days go; the readings stay (they're small)."""
    cut = (datetime.now() - timedelta(days=keep_days)).strftime("%Y%m%d-%H%M%S")
    for p in DIR.glob("*.jpg"):
        if PHOTO_NAME.fullmatch(p.name) and p.name < cut:
            p.unlink(missing_ok=True)


def split(body: bytes, sizes: str | None) -> list[bytes]:
    """The photos in a POST's body: X-Sizes says where each ends (none: the body is one photo).
    Anything that doesn't add up, or isn't a JPEG, is left out."""
    if not sizes:
        parts = [body]
    else:
        try:
            lens = [int(x) for x in sizes.split(",")][:MAX_PHOTOS]
        except ValueError:
            return []
        if sum(lens) != len(body) or any(n <= 0 for n in lens):
            return []
        parts, at = [], 0
        for n in lens:
            parts.append(body[at : at + n])
            at += n
    return [p for p in parts if p.startswith(b"\xff\xd8") and len(p) <= MAX_BYTES]


def _require_board(request: Request) -> None:
    token = os.environ.get("BOILERCAM_TOKEN", "")
    header = request.headers.get("authorization", "")
    if not token or not header.lower().startswith("bearer ") or not secrets.compare_digest(header[7:].strip().encode(), token.encode()):
        raise HTTPException(404, "Not Found")


@router.post("")
async def photo(request: Request):
    _require_board(request)
    hub = request.app.state.hub
    cfg = settings(hub)
    now = time.time()
    sleep = next_sleep(now, cfg.get("times") or TIMES)
    answer = {"sleep": sleep, "exposure": max(-2, min(2, int(cfg.get("exposure", 0))))}
    body = await request.body()
    photos = split(body, request.headers.get("x-sizes"))
    if not photos:
        log.warning("boiler camera: no photo in what it sent (%d bytes, sizes %s)", len(body), request.headers.get("x-sizes"))
        return answer  # sleep anyway: trying again at once would only flatten the battery
    stamp = datetime.fromtimestamp(now).strftime("%Y%m%d-%H%M%S")
    DIR.mkdir(parents=True, exist_ok=True)
    files = []
    for i, jpeg in enumerate(photos, 1):
        name = f"{stamp}-{i}.jpg"
        (DIR / name).write_bytes(jpeg)
        files.append(name)
    _tidy(float(cfg.get("keep_days", 30)))
    meta = {k: _int(request.headers.get(f"x-{k}")) for k in ("rssi", "wakes", "fails")}
    log.info("boiler camera: %d photos at %s (%d KB, Wi-Fi %s dBm, wake %s); next in %.1f h", len(files), stamp, len(body) // 1024, meta["rssi"],
             meta["wakes"], sleep / 3600)
    task = asyncio.create_task(_read(hub, cfg, files, photos, now, meta))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return answer


def _int(v: str | None) -> int | None:
    try:
        return int(v) if v is not None else None
    except ValueError:
        return None


async def _read(hub: Any, cfg: dict[str, Any], files: list[str], photos: list[bytes], at: float, meta: dict[str, Any]) -> None:
    from . import boiler

    # wakes: the camera's count since it last had power (back to 1 when a power bank's plugged in),
    # so the readings show how long each power bank lasts; fails: photos before this that didn't arrive
    entry: dict[str, Any] = {"at": at, "files": files, "best": files[0], "state": "unclear", "bar": None, "shown": "", "rssi": meta.get("rssi"),
                             "wakes": meta.get("wakes"), "fails": meta.get("fails")}
    try:
        s = boiler.summary()
        entry["heating_h"] = s["since_h"] if s else None
    except Exception:
        entry["heating_h"] = None
    before = next((r for r in reversed(readings(at - 7 * 86400)) if r.get("state") in STATES and r["state"] != "unclear"), None)
    key = os.environ.get("GEMINI_API_KEY", "")
    _reads[:] = [t for t in _reads if t > at - 86400]
    if not key:
        entry["shown"] = "(no GEMINI_API_KEY)"
    elif len(_reads) >= READS_PER_DAY:
        entry["shown"] = "(not looked at: too many photos today)"
    else:
        _reads.append(at)
        hint = str(cfg.get("hint") or "").strip()
        try:
            reply, _ = await generate_json(
                hub._http, key, cfg.get("model", MODEL), SYSTEM + (f"\nAlso: {hint}" if hint else ""),
                f"What does the boiler's display show in these {len(photos)} photos?", SCHEMA,
                thinking_budget=512, max_output_tokens=1500, images=photos,
            )
            if reply.get("state") in STATES:
                entry["state"] = reply["state"]
            bar = reply.get("bar")
            if isinstance(bar, (int, float)) and 0 <= bar <= 4 and entry["state"] in ("low", "pressure"):
                entry["bar"] = round(float(bar), 1)
            best = reply.get("best")
            if isinstance(best, int) and 0 <= best < len(files):
                entry["best"] = files[best]
            entry["shown"] = str(reply.get("shown", ""))[:80]
        except Exception as e:
            log.warning("boiler camera: couldn't look at %s (%s)", files[0], e)
            entry["shown"] = "(couldn't be looked at)"
    _append(entry)
    if is_low(entry, cfg):
        logbook.record("heating", "The boiler's pressure is low" + (f" ({entry['bar']:.1f} bar)" if entry["bar"] is not None else " (Lo on its display)") + ": top it up", "flame-off")
    elif entry["state"] in FINE + ("pressure",) and before and is_low(before, cfg):
        logbook.record("heating", "The boiler's display no longer says Lo", "flame")
    log.info("boiler camera: %s: %s, %s bar (%s)", files[0], entry["state"], entry["bar"], entry["shown"])
    try:
        await hub.refresh_now("alerts")
    except Exception:
        pass


def is_low(r: dict[str, Any], cfg: dict[str, Any]) -> bool:
    return r.get("state") == "low" or (r.get("bar") is not None and r["bar"] < warn_below(cfg))


def trend(rows: list[dict[str, Any]], last_topup: float | None, floor: float) -> dict[str, Any] | None:
    """How fast the pressure falls with heating, from the readings since the last top-up:
    {"per_100h": bar lost per 100 hours of heating, "left_h": hours of heating until floor}.
    None until there are enough readings to tell (3, over a 0.1 bar fall)."""
    pts = [(r["heating_h"], r["bar"]) for r in rows if r.get("bar") is not None and r.get("heating_h") is not None and (last_topup is None or r["at"] > last_topup)]
    if len(pts) < 3 or pts[0][1] - pts[-1][1] < 0.1:
        return None
    n = len(pts)
    mx, my = sum(x for x, _ in pts) / n, sum(y for _, y in pts) / n
    sxx = sum((x - mx) ** 2 for x, _ in pts)
    if sxx < 1:
        return None
    slope = sum((x - mx) * (y - my) for x, y in pts) / sxx  # bar per hour of heating (negative)
    if slope >= 0:
        return None
    return {"per_100h": round(-slope * 100, 2), "left_h": max(0, round((pts[-1][1] - floor) / -slope))}


def summary(hub: Any) -> dict[str, Any] | None:
    """For the phone and the alerts: the latest burst (what it showed, its best photo), the
    latest pressure caught, whether it's low (and not topped up since), and the trend."""
    from . import boiler

    rows = [r for r in readings(time.time() - 60 * 86400) if r.get("state")]  # (the first day's single photos had none)
    if not rows:
        return None
    cfg = settings(hub)
    last = rows[-1]
    read = next((r for r in reversed(rows) if r.get("bar") is not None), None)
    tops = boiler.topups()
    topped = tops[-1]["at"] if tops else None
    best = last.get("best")
    out: dict[str, Any] = {
        "photo": best if best and (DIR / best).exists() else None,
        "photo_at": last["at"],
        "state": last["state"],
        "shown": last.get("shown"),
        "bar": read["bar"] if read else None,
        "at": read["at"] if read else None,
        "warn_below": warn_below(cfg),
        "low": is_low(last, cfg) and not (topped and topped > last["at"]),
        "quiet": time.time() - last["at"] > QUIET_AFTER,
    }
    t = trend(rows, topped, warn_below(cfg))
    if t:
        out.update(t)
    return out


def alerts(hub: Any) -> list[tuple[str, str, str, str, str]]:
    """(id, level, icon, title, detail) for alerts.py: the pressure low, or the camera quiet."""
    s = summary(hub)
    if not s:
        return []
    found = []
    if s["low"]:
        fresh = s["at"] is not None and s["at"] >= s["photo_at"]
        found.append(("boiler-pressure", "critical", "flame-off",
                      f"The boiler's pressure is low ({s['bar']:.1f} bar)" if fresh else "The boiler's pressure is low",
                      "Its display says Lo. Top it up to 1-1.5 bar, then tap Topped up on the phone"))
    if s["quiet"]:
        found.append(("loftcam-quiet", "warning", "battery", "The boiler camera has gone quiet",
                      f"No photo since {time.strftime('%a %H:%M', time.localtime(s['photo_at']))}: its power bank, probably"))
    return found


@router.get("/photo/{name}")
def photo_file(name: str):
    path = DIR / name
    if not PHOTO_NAME.fullmatch(name) or not path.exists():
        raise HTTPException(404, "No such photo")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})
