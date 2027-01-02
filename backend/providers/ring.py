"""Ring doorbell: the latest picture from the door, recent rings, and a
full-screen alert the moment someone presses the bell.

Ring has no official public API; this uses the ring_doorbell library (the
one Home Assistant uses). Presses arrive as push notifications, the same way
they reach the Ring app, so the alert appears within a second or two.

One-off setup (asks for your Ring email, password and 2-step code):

    .venv/bin/python -m backend.tools.ring_auth

Tokens are kept in data/ring_token.json (mode 600); no password is stored.
Each ring and motion event is logged to data/energy/ring.jsonl (for the phone's Stats
tab); the first time, the past 31 days are fetched from Ring's history.

Pictures are saved in data/ring/: one is taken when someone rings or the
doorbell sees motion, and any newer picture Ring has is fetched on refresh.

Each ring and motion is also published as a "ring_event" ({id, kind, device_id, device, at}),
for the faces watcher (backend/providers/faces.py), which asks for the event's video with
recording() (Ring Protect only; otherwise it uses the pictures here).

With `drive:` set, Gemini looks at each new picture once and says which of the
family's cars is on the drive. The answers are kept in data/ring_drive.json; a
picture it can't tell from (someone in the way, too dark) keeps the last answer.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from ..core import logbook
from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.gemini import DEFAULT_MODEL, generate_json
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

USER_AGENT = "family-dashboard/1.0"
TOKEN_PATH = DATA_DIR / "ring_token.json"
PUSH_PATH = DATA_DIR / "ring_push.json"  # push-notification registration
IMAGES = DATA_DIR / "ring"
KEEP_IMAGES = 30
SNAPSHOT_ENDPOINT = "/clients_api/snapshots/image/{0}"
SNAPSHOT_TIMESTAMPS = "/clients_api/snapshots/timestamps"
MOTION_GAP = 60  # seconds: at most one picture per burst of motion
# Older events are ignored. After a reconnect, Ring can deliver a backlog of
# notifications it queued; those mustn't alert or be mistaken for new ones.
STALE_SECONDS = 90
CHECK_SECONDS = 60  # how often to check the push connection is alive
# The safety net (22 Dec 2026: from 23:26 the night before, Ring sent nothing down a connection that
# looked healthy, and a day's rings and motion were missed). Each refresh compares Ring's history with
# what came by push: an event MISSED_AFTER old that never came is caught up (faces), and two of them,
# or a ring, mean registering afresh (at most every RESET_GAP) and a banner for RESET_SHOWN.
# (31 Dec 2026: from at least 28 Dec no push arrived at all, though Google's push service and Ring
# both accepted each registration; registering afresh every hour, 11 times, changed nothing and only
# repeated the alert. So at most once a day now: the safety net still catches every event late.)
# (1 Jan 2027: still no push at all, on the newest ring-doorbell and firebase-messaging. So between
# refreshes a light look at the history every HISTORY_EVERY catches each event a minute or two
# late rather than up to 15: a missed one starts a refresh at once, for Ring's picture of it.
# Never a live snapshot for it: that wakes the battery doorbell.)
MISSED_AFTER = 60
HISTORY_EVERY = 60
HISTORY_BACKOFF = 5 * 60  # after a failed look (Ring busy, or asking us to slow down)
RESET_GAP = 24 * 3600
RESET_SHOWN = 3 * 3600
# Until then, the push library's debug lines are logged (the Ring listener and the push connection): a
# notification Ring sends in a shape the library doesn't know is otherwise dropped without a word.
DEBUG_PUSH_UNTIL = datetime(2027, 1, 3).timestamp()
DRIVE_PATH = DATA_DIR / "ring_drive.json"  # Gemini's answer for each picture, by its file name
DRIVE_SYSTEM = """You look at a picture from a Ring video doorbell by the front door of a house, and say \
which of the family's cars is parked on the drive. Only one car fits on it.

The picture is a fisheye view out from the front door, past the porch. The drive is the paving right in front of \
the house, on the RIGHT half of the picture (you may be shown only that part): a car on it is very close, so it looks big, fills the bottom right of \
the picture and is cut off by the right-hand edge or the door frame. If the bottom right shows bare paving (paving \
slabs, bins, leaves) all the way to the street, the drive is empty.
These NEVER count, however big or dark they look:
- the neighbour's car on the LEFT, behind the low wooden trellis fence (often a dark car with a white number plate),
- cars parked along the street or on drives across the road, in the middle and background of the picture.

The family's cars:
{cars}

At night the picture is black and white (infrared): {night}bare paving dark grey. Tell them by shape and size as \
well as shade.

Answer "unclear" only if you really can't see the drive (someone standing right in front of the camera, a blank or \
black picture). If part of the drive is hidden but a car is clearly there, say which."""


def drive_cars(conf: dict[str, Any]) -> list[dict[str, Any]]:
    """The family's cars from config.yaml (ring: drive: cars:), each {id, name, looks, night, big, colour}."""
    return [c for c in (conf.get("cars") or []) if isinstance(c, dict) and c.get("id") and c.get("name")]


def drive_prompt(cars: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    """Gemini's instructions and answer schema for these cars."""
    listed = "\n".join(f'- "{c["id"]}": {c.get("looks") or c["name"]}.' for c in cars)
    night = "".join(f'the {c["name"]} looks {c["night"]}, ' for c in cars if c.get("night"))
    schema = {
        "type": "object",
        "properties": {
            "drive": {"type": "string", "enum": ["empty", *(c["id"] for c in cars), "unclear"]},
            "why": {"type": "string", "description": "A few words on what you see on the drive"},
        },
        "required": ["why", "drive"],
        "propertyOrdering": ["why", "drive"],
    }
    return DRIVE_SYSTEM.format(cars=listed, night=night), schema


DRIVE_PER_DAY = 60  # at most this many pictures looked at a day (usually 3 to 10), whatever happens


def drive_crop(jpeg: bytes) -> bytes:
    """The right-hand part of the picture, where the drive is: what Gemini needs, and nothing that
    could be mistaken for it (the neighbour's car on the left). The whole picture without Pillow."""
    try:
        import io

        from PIL import Image
    except ImportError:
        return jpeg
    im = Image.open(io.BytesIO(jpeg))
    w, h = im.size
    out = io.BytesIO()
    im.crop((int(w * 0.45), int(h * 0.3), w, h)).save(out, "JPEG", quality=85)
    return out.getvalue()


EVENTS_LOG = DATA_DIR / "energy" / "ring.jsonl"  # {"t", "id", "kind", "device"} per ring or motion
BACKFILL_DAYS = 31
HISTORY = 30  # events fetched each refresh: more than a busy street makes in 15 minutes
IMAGE_NAME = re.compile(r"(\d+)-(\d+)-(\w+)\.jpg")  # <device id>-<unix time>-<kind>.jpg

router = APIRouter(prefix="/api/ring", tags=["ring"])


def make_auth(saved: dict[str, Any]):
    from ring_doorbell import Auth

    def updated(token: dict[str, Any]) -> None:
        saved["token"] = token
        save_private_json(TOKEN_PATH, saved)

    # A fixed hardware id keeps this a single "authorised device" in the Ring
    # app, even if the dashboard moves to another machine.
    return Auth(USER_AGENT, saved.get("token"), updated, hardware_id=saved["hardware_id"])


def _patch_push_client() -> None:
    """Work around firebase_messaging (0.4.5) shutting its push client down
    on one unreadable message. It decodes the message's key and salt without
    restoring base64 padding, and any error stops the client. The message is
    never acknowledged, so it comes back on every reconnect and the doorbell
    goes deaf. Pad the values, and skip (and so acknowledge) any message that
    still can't be read."""
    from firebase_messaging.fcmpushclient import FcmPushClient

    if getattr(FcmPushClient, "_dashboard_patched", False):
        return
    decrypt = FcmPushClient._decrypt_raw_data
    handle = FcmPushClient._handle_data_message

    def b64(value: str) -> str:
        value = value.split(";")[0].strip()  # "dh=...;p256ecdsa=..." has more after the key
        return value + "=" * (-len(value) % 4)

    def padded_decrypt(credentials, crypto_key_str, salt_str, raw_data):
        return decrypt(credentials, b64(crypto_key_str), b64(salt_str), raw_data)

    def safe_handle(self, msg):
        try:
            return handle(self, msg)
        except Exception as e:
            log.warning("Ring: skipped a push message that couldn't be read (%s)", e)

    FcmPushClient._decrypt_raw_data = staticmethod(padded_decrypt)
    FcmPushClient._handle_data_message = safe_handle
    FcmPushClient._dashboard_patched = True


def latest_image(device_id: int) -> dict[str, Any] | None:
    best = None
    for f in IMAGES.glob(f"{device_id}-*.jpg"):
        m = IMAGE_NAME.fullmatch(f.name)
        if m and (best is None or int(m[2]) > best[0]):
            best = (int(m[2]), f.name, m[3])
    if not best:
        return None
    return {"url": f"/api/ring/image/{best[1]}", "at": best[0], "kind": best[2]}


@register
class Doorbell(Provider):
    id = "ring"
    refresh = timedelta(minutes=15)
    router = router

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._ring: Any = None
        self._lock = asyncio.Lock()
        self._listener: Any = None
        self.last_ding = 0.0  # the last press, as it arrived (the bedside display shows it straight away)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._drive_asked: list[float] = []  # when Gemini was asked, for the daily cap
        self._logged: set[int] = set()  # event ids already in EVENTS_LOG
        self._log_loaded = False
        self._pushed: set[int] = set()  # event ids that came by push
        self._listen_since = 0.0  # when the push connection last started
        self.push_reset: dict[str, Any] | None = None  # {at, missed}: the last time it registered afresh

    async def _client(self):
        async with self._lock:
            if self._ring is None:
                saved = load_json(TOKEN_PATH)
                if not saved:
                    raise RuntimeError("Ring not connected: run  python -m backend.tools.ring_auth")
                from ring_doorbell import Ring

                ring = Ring(make_auth(saved))
                await ring.async_update_data()
                self._ring = ring
            return self._ring

    def _doorbells(self, ring: Any) -> list[Any]:
        bells = list(ring.devices().doorbells)
        wanted = self.settings.get("device")  # optional: show and alert on this doorbell only
        if wanted:
            bells = [d for d in bells if d.name.lower() == str(wanted).lower()]
        return bells

    async def fetch(self) -> dict[str, Any]:
        from ring_doorbell import AuthenticationError

        try:
            ring = await self._client()
            await ring.async_update_devices()
        except AuthenticationError as e:
            self._ring = None
            raise RuntimeError("Ring sign-in expired: run  python -m backend.tools.ring_auth") from e

        bells = self._doorbells(ring)
        if not bells:
            raise RuntimeError("No Ring doorbell found on this account")
        out = []
        for d in bells:
            history = await d.async_history(limit=HISTORY)
            try:
                await self._check_missed(d, history)
            except Exception:
                log.exception("Ring: checking for missed events failed")
            try:
                await self._log_events(d, history)
            except Exception:
                log.exception("Ring: logging events failed")
            # A newer picture than ours (e.g. taken while the push connection was down).
            await self._fetch_newer_snapshot(ring, d, history)
            image = latest_image(d.id)
            drive = await self._drive(d.id) if self.settings.get("drive") else None
            out.append(
                {
                    "id": d.id,
                    "name": d.name,
                    "battery": d.battery_life,
                    "image": image,
                    "drive": drive,
                    "events": [
                        {"kind": h["kind"], "at": h["created_at"].timestamp(), "answered": bool(h.get("answered"))}
                        for h in history
                        if h.get("kind") in ("ding", "motion")
                    ][:8],
                }
            )
        reset = self.push_reset if self.push_reset and time.time() - self.push_reset["at"] < RESET_SHOWN else None
        return {"doorbells": out, "push_reset": reset}

    async def _check_missed(self, device: Any, history: list[dict[str, Any]]) -> int:
        """The safety net (see MISSED_AFTER): Ring's history against what came by push."""
        now = time.time()
        if not self._listen_since:
            return 0
        missed = [
            h for h in history
            if h.get("kind") in ("ding", "motion") and int(h["id"]) not in self._pushed
            and self._listen_since + 60 < h["created_at"].timestamp() < now - MISSED_AFTER
        ]
        if not missed:
            return 0
        for h in sorted(missed, key=lambda h: h["created_at"]):
            self._pushed.add(int(h["id"]))  # caught up once
            self.events.publish("ring_event", {"id": int(h["id"]), "kind": h["kind"], "device_id": device.id, "device": device.name, "at": h["created_at"].timestamp()})
        words = ", ".join(f"{'a ring' if h['kind'] == 'ding' else 'motion'} at {h['created_at'].astimezone().strftime('%H:%M')}" for h in missed)
        log.warning("Ring: missed by push: %s (caught up for the faces)", words)
        if len(missed) < 2 and not any(h["kind"] == "ding" for h in missed):
            return len(missed)
        if now - self._last_reset() < RESET_GAP:
            return len(missed)
        log.warning("Ring: push notifications aren't coming through: registering afresh")
        logbook.record("security", f"Ring: doorbell events weren't coming through ({words}); registered afresh", "bell")
        if PUSH_PATH.exists():
            PUSH_PATH.replace(PUSH_PATH.with_name(f"ring_push.json.bak-{time.strftime('%Y%m%d-%H%M')}"))
        self.push_reset = {"at": now, "missed": len(missed)}
        self._listen_since = 0.0
        await self._stop_listener()  # start()'s loop sees it gone and connects again, registering afresh
        return len(missed)

    async def _watch_history(self) -> None:
        """The safety net between refreshes: each doorbell's newest events every HISTORY_EVERY,
        against what came by push (_check_missed); any missed: a refresh now, for its picture."""
        while True:
            await asyncio.sleep(HISTORY_EVERY)
            try:
                ring = await self._client()
                caught = 0
                for d in self._doorbells(ring):
                    caught += await self._check_missed(d, await d.async_history(limit=10))
                if caught:
                    self.request_refresh()
            except Exception as e:
                log.info("Ring: couldn't look at the history just now (%s); again in %d minutes", e, HISTORY_BACKOFF // 60)
                await asyncio.sleep(HISTORY_BACKOFF)

    def _last_reset(self) -> float:
        """When it last registered afresh: this run's, or the newest set-aside registration's (so a
        restart doesn't start the count again)."""
        at = self.push_reset["at"] if self.push_reset else 0.0
        for p in PUSH_PATH.parent.glob("ring_push.json.bak-2*"):
            at = max(at, p.stat().st_mtime)
        return at

    # --- The event log, for the Stats tab ------------------------------------------

    async def _log_events(self, device: Any, history: list[dict[str, Any]]) -> None:
        """Append rings and motion not logged yet; the first time, the past BACKFILL_DAYS too."""
        if not self._log_loaded:
            self._log_loaded = True
            if EVENTS_LOG.exists():
                for line in EVENTS_LOG.read_text().splitlines():
                    try:
                        self._logged.add(int(json.loads(line)["id"]))
                    except (ValueError, KeyError, TypeError):
                        continue
            else:
                history = history + await self._backfill(device, history)
        new = [
            {"t": round(h["created_at"].timestamp()), "id": h["id"], "kind": h["kind"], "device": device.id}
            for h in history
            if h.get("kind") in ("ding", "motion") and h.get("id") and h["id"] not in self._logged
        ]
        if not new:
            return
        new.sort(key=lambda e: e["t"])
        EVENTS_LOG.parent.mkdir(parents=True, exist_ok=True)
        with EVENTS_LOG.open("a") as f:
            for e in new:
                f.write(json.dumps(e) + "\n")
                self._logged.add(e["id"])

    async def _backfill(self, device: Any, history: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Older history, page by page, back BACKFILL_DAYS (at most 20 pages of 100)."""
        out: list[dict[str, Any]] = []
        oldest = history[-1] if history else None
        cut = time.time() - BACKFILL_DAYS * 86400
        for _ in range(20):
            if not oldest or oldest["created_at"].timestamp() < cut:
                break
            page = await device.async_history(limit=100, older_than=oldest["id"])
            if not page:
                break
            out += [h for h in page if h["created_at"].timestamp() >= cut]
            oldest = page[-1]
            await asyncio.sleep(1)  # gently
        log.info("Ring: logged %d past events (back to %s)", len(out), oldest["created_at"] if oldest else "-")
        return out

    # --- The cars on the drive ---------------------------------------------------

    async def _drive(self, device_id: int) -> dict[str, Any] | None:
        """Which cars are on the drive, from the newest picture Gemini could
        tell from: {"cars": [...], "at": picture time, "checked": newest picture's time}."""
        conf = self.settings["drive"]
        key = conf.get("api_key") if isinstance(conf, dict) else None
        cars = drive_cars(conf) if isinstance(conf, dict) else []
        if not key or not cars:
            return None
        system, schema = drive_prompt(cars)
        names = {c["id"]: [c["name"]] for c in cars} | {"empty": []}
        seen: dict[str, Any] = load_json(DRIVE_PATH) or {}
        pictures = sorted(
            (int(m[2]), f.name) for f in IMAGES.glob(f"{device_id}-*.jpg") if (m := IMAGE_NAME.fullmatch(f.name))
        )
        # Ask about the newest few pictures not asked about yet (a backlog after a restart stays small).
        for at, name in pictures[-3:]:
            if name in seen:
                continue
            self._drive_asked = [t for t in self._drive_asked if t > time.time() - 86400]
            if len(self._drive_asked) >= int(conf.get("per_day", DRIVE_PER_DAY)):
                log.warning("Ring: not checking the drive: %d pictures in the last day already", len(self._drive_asked))
                break
            self._drive_asked.append(time.time())
            try:
                reply, _ = await generate_json(
                    self.http, key, conf.get("model", DEFAULT_MODEL), system,
                    "Which of the family's cars is on the drive?", schema,
                    thinking_budget=512, max_output_tokens=1500, images=[drive_crop((IMAGES / name).read_bytes())],
                    media_resolution="MEDIA_RESOLUTION_LOW",  # half the tokens, as accurate on the cropped picture
                )
            except Exception as e:
                log.warning("Ring: couldn't check the drive in %s (%s)", name, e)
                break
            seen[name] = {"drive": reply.get("drive", "unclear"), "why": str(reply.get("why", ""))[:200], "at": at}
            log.info("Ring: drive in %s: %s (%s)", name, seen[name]["drive"], seen[name]["why"])
            self._log_drive(seen, seen[name], names)
        keep = {name for _, name in pictures}
        seen = {k: v for k, v in seen.items() if k in keep}
        save_private_json(DRIVE_PATH, seen)
        known = sorted((v for v in seen.values() if v["drive"] in names), key=lambda v: v["at"])
        if not known:
            return None
        last = known[-1]
        # how /home draws it: an SUV or a small hatchback, in the car's colour
        looks = [{"big": bool(c.get("big")), "colour": c.get("colour")} for c in cars if c["id"] == last["drive"]]
        return {"cars": names[last["drive"]], "looks": looks, "at": last["at"], "checked": max(v["at"] for v in seen.values())}

    @staticmethod
    def _log_drive(seen: dict[str, Any], new: dict[str, Any], names: dict[str, list[str]]) -> None:
        """A line in the logbook when the car on the drive changes, at the picture's time: the
        small car arriving, the big one leaving. Compared with the last clear picture before it."""
        if new["drive"] not in names:
            return
        before = [v for v in seen.values() if v["drive"] in names and v["at"] < new["at"]]
        if not before:
            return  # nothing to compare with (the first picture looked at)
        was = max(before, key=lambda v: v["at"])["drive"]
        if was == new["drive"]:
            return
        if was != "empty":
            logbook.record("people", f"The {names[was][0]} left the drive", "car-off", t=new["at"] - 1)
        if new["drive"] != "empty":
            logbook.record("people", f"The {names[new['drive']][0]} arrived on the drive", "car", t=new["at"])

    # --- Live presses -----------------------------------------------------------

    async def start(self) -> None:
        """Keep a push connection open for doorbell presses, reconnecting
        whenever it drops (the library sometimes gives up on its own, e.g.
        after a network blip, and would otherwise stay silent)."""
        if not TOKEN_PATH.exists():
            return
        self._loop = asyncio.get_running_loop()
        if time.time() < DEBUG_PUSH_UNTIL:
            # (not firebase_messaging.fcmregister: its debug lines hold the push credentials)
            for name in ("ring_doorbell.listen", "firebase_messaging.fcmpushclient"):
                logging.getLogger(name).setLevel(logging.DEBUG)
            log.info("Ring: logging the push library's debug lines until %s", time.strftime("%d %b %Y", time.localtime(DEBUG_PUSH_UNTIL)))
        self._history_task = asyncio.create_task(self._watch_history(), name="ring-history")
        delay = CHECK_SECONDS
        while True:
            try:
                await self._connect_listener()
                delay = CHECK_SECONDS
                while self._listening():
                    await asyncio.sleep(CHECK_SECONDS)
                log.warning("Ring: push connection dropped; reconnecting")
            except Exception:
                log.exception("Ring: listener failed")
            await self._stop_listener()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 3600)

    async def _connect_listener(self) -> None:
        from ring_doorbell import RingEventListener

        _patch_push_client()
        ring = await self._client()
        listener = RingEventListener(ring, load_json(PUSH_PATH), lambda creds: save_private_json(PUSH_PATH, creds))
        self._listener = listener
        if not await listener.start():
            raise RuntimeError("couldn't register for push notifications")
        listener.add_notification_callback(self._on_event)
        self._listen_since = time.time()
        log.info("Ring: listening for doorbell presses")

    def _listening(self) -> bool:
        """False once the push client has shut itself down. (While it's still
        connecting or briefly resetting it counts as alive.)"""
        receiver = getattr(self._listener, "_receiver", None)
        if receiver is None:
            return False
        return receiver.run_state.name not in ("STOPPING", "STOPPED") and receiver.do_listen

    async def _stop_listener(self) -> None:
        if self._listener is not None:
            try:
                await self._listener.stop()
            except Exception:
                log.debug("Ring: error stopping listener", exc_info=True)
            self._listener = None

    def _on_event(self, event: Any) -> None:
        # Every push that arrives, before any filter: so it's plain whether Ring's sending at all.
        log.info("Ring: push received: %s from %s (update: %s, %.0f s old)", event.kind, event.device_name, event.is_update, time.time() - (event.now or 0))
        if event.is_update or event.kind not in ("ding", "motion"):
            return
        self._pushed.add(int(event.id))
        wanted = self.settings.get("device")
        if wanted and event.device_name.lower() != str(wanted).lower():
            return  # another doorbell on the account
        if time.time() - (event.now or 0) > STALE_SECONDS:
            log.debug("Ring: ignoring an old %s from %s", event.kind, time.ctime(event.now))
            return
        assert self._loop is not None
        self._loop.call_soon_threadsafe(lambda: self._loop.create_task(self._handle(event)))  # type: ignore[union-attr]

    async def _handle(self, event: Any) -> None:
        """Alert (for the kinds in `alert_on`) and take a picture: for every
        ring, and for motion at most once a minute."""
        log.info("Ring: %s at %s", event.kind, event.device_name)
        self.events.publish(
            "ring_event", {"id": event.id, "kind": event.kind, "device_id": event.doorbot_id, "device": event.device_name, "at": time.time()}
        )
        if event.kind in self.settings.get("alert_on", ["ding"]):
            self.alert(event.kind, event.device_name)
        if event.kind == "motion":
            last = latest_image(event.doorbot_id)
            if last and time.time() - last["at"] < MOTION_GAP:
                return
        ring = await self._client()
        device = next((d for d in ring.devices().doorbells if d.id == event.doorbot_id), None)
        if device is None:
            return
        picture = None
        try:
            # Ask for a fresh picture; the doorbell is awake now anyway.
            picture = await device.async_get_snapshot(retries=8, delay=2)
        except Exception:
            log.warning("Ring: snapshot request failed", exc_info=True)
        if picture:
            self._store(device.id, picture, event.kind)
        else:
            await self._save_last_snapshot(ring, device, event.kind)
        self.request_refresh()

    async def recording(self, device_id: int, event_id: int) -> bytes | None:
        """The event's video (MP4), if Ring kept one (Ring Protect) and it's ready; else None."""
        try:
            ring = await self._client()
            device = next((d for d in ring.devices().doorbells if d.id == device_id), None)
            url = await device.async_recording_url(event_id) if device else None
            if not url:
                return None
            r = await self.http.get(url, timeout=60, follow_redirects=True)
            r.raise_for_status()
            return r.content or None
        except Exception as e:
            log.info("Ring: no video for event %s (%s)", event_id, e)
            return None

    def alert(self, kind: str, device_name: str) -> None:
        if kind == "ding":
            self.last_ding = time.time()
        self.events.publish(
            "interrupt",
            {
                "screen": "doorbell",
                "seconds": int(self.settings.get("alert_seconds", 45)),
                "options": {"kind": kind, "device": device_name, "at": time.time()},
            },
        )

    async def _fetch_newer_snapshot(self, ring: Any, device: Any, history: list[dict[str, Any]]) -> None:
        """Download Ring's latest picture if it's newer than ours, labelled
        with the ring or motion it most likely belongs to. Only asked when
        there's been a ring or motion since our picture, so a battery doorbell
        isn't disturbed for nothing."""
        mine = latest_image(device.id)
        events = [h["created_at"].timestamp() for h in history if h.get("kind") in ("ding", "motion")]
        if mine and (not events or max(events) <= mine["at"] + MOTION_GAP):
            return
        try:
            r = await ring.async_query(SNAPSHOT_TIMESTAMPS, method="POST", json={"doorbot_ids": [device.id]})
            stamps = r.json().get("timestamps") or []
            taken = (stamps[0].get("timestamp") or 0) / 1000 if stamps else 0
        except Exception as e:
            log.info("Ring: couldn't check for a newer picture (%s)", e)
            return
        if not taken or (mine and taken <= mine["at"] + 5):
            return
        kind = "snapshot"
        for h in history:  # newest first
            at = h["created_at"].timestamp()
            if h.get("kind") in ("ding", "motion") and at - 60 <= taken <= at + 300:
                kind = h["kind"]
                break
        await self._save_last_snapshot(ring, device, kind, at=taken)

    async def _save_last_snapshot(self, ring: Any, device: Any, kind: str, at: float | None = None) -> None:
        try:
            r = await ring.async_query(SNAPSHOT_ENDPOINT.format(device.id))
            if r.content:
                self._store(device.id, r.content, kind, at)
        except Exception as e:
            # 404 is normal when Snapshot Capture is off and there's been no ring yet.
            log.info("Ring: no snapshot available for %s (%s)", device.name, e)

    def _store(self, device_id: int, jpeg: bytes, kind: str, at: float | None = None) -> None:
        IMAGES.mkdir(parents=True, exist_ok=True)
        (IMAGES / f"{device_id}-{int(at or time.time())}-{kind}.jpg").write_bytes(jpeg)
        for old in sorted(IMAGES.glob("*.jpg"), key=lambda f: f.stat().st_mtime)[:-KEEP_IMAGES]:
            old.unlink()


def _provider(request: Request) -> Doorbell:
    p = request.app.state.hub.providers.get("ring")
    if p is None:
        raise HTTPException(404, "ring provider is not enabled in config.yaml")
    return p


@router.get("/image/{name}")
def image(name: str):
    path = IMAGES / name
    if not IMAGE_NAME.fullmatch(name) or not path.exists():
        raise HTTPException(404, "No such image")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@router.post("/test", dependencies=admin)
def test(request: Request):
    """Show the doorbell alert without anyone ringing:  curl -X POST localhost:8000/api/ring/test"""
    _provider(request).alert("ding", "Test")
    return {"ok": True}
