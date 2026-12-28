"""Blink cameras: armed every night and in away and night mode, and an
announcement on the Echo when one records something while armed.

One-off sign-in (on the machine that runs the dashboard):
    .venv/bin/python -m backend.tools.blink_auth

Every minute it checks whether each Blink system (a sync module, or a Mini
on its own) is armed, and the clips recorded since the last look.

Arming, in "auto" mode (set on the admin page):
- It arms during the night hours (default 00:00-06:00) and disarms again
  when the night ends. Whose phone is home doesn't come into it: phones
  asleep on the Wi-Fi come and go all night. Away mode covers leaving.
- It only disarms what it armed itself. A system you armed in the Blink app
  stays armed.
- If someone disarms in the Blink app while it wants the cameras armed, it
  leaves them alone until the next change (the night over, or away mode).

Away mode (security.py) arms the cameras in either mode: "off" only stops
the automatic arming above.

Alerts: a new clip from an armed system is announced on the Echo speakers
listed under `announce_on` (Voice Monkey; setup in briefing.py), at most
once every `alert_minutes` per camera and `max_alerts_per_day` in all (the
free Voice Monkey plan allows 200 a month). Clips reach Blink's servers
after recording, so the announcement comes a minute or two after the
movement.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..core import voicemonkey
from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

AUTH_PATH = DATA_DIR / "blink_auth.json"  # Blink's tokens (no password)
STATE_PATH = DATA_DIR / "blink.json"  # what it armed, recent events
SETTINGS_PATH = DATA_DIR / "blink_settings.json"  # changes made on the admin page
EVENTS_LOG = DATA_DIR / "energy" / "blink.jsonl"
SETTLE = 120  # seconds after arming before a disarmed reading counts as someone disarming
GRACE = 180  # a clip this soon after a system was disarmed was recorded while armed
OLD_CLIP = 600  # seconds; older clips (found after a restart) are logged, not announced
SKIP_SOURCES = {"liveview", "snapshot"}  # clips someone asked for, not movement
DEFAULTS = {"mode": "auto", "alerts": True, "night": ["00:00", "06:00"], "alert_minutes": 3, "max_alerts_per_day": 20}
MODES = ("off", "auto")

router = APIRouter(prefix="/api/blink", tags=["blink"])


def in_window(now: datetime, window: list[str]) -> bool:
    """Whether `now` is in a ["HH:MM", "HH:MM"] window, which may cross midnight."""
    start, end = (int(t[:2]) * 60 + int(t[3:5]) for t in window)
    m = now.hour * 60 + now.minute
    return start <= m < end if start <= end else (m >= start or m < end)


def created(entry: dict[str, Any]) -> float:
    try:
        return datetime.fromisoformat(entry["created_at"].replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError, AttributeError):
        return 0.0


class NotSignedIn(RuntimeError):
    pass


@register
class Blink(Provider):
    id = "blink"
    refresh = timedelta(minutes=1)
    router = router

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.state: dict[str, Any] = load_json(STATE_PATH) or {}
        self.blink: Any = None
        self._session: aiohttp.ClientSession | None = None

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.config.location.get("timezone", "Europe/London"))

    def opts(self) -> dict[str, Any]:
        o = DEFAULTS | {k: v for k, v in self.settings.items() if k in DEFAULTS} | (load_json(SETTINGS_PATH) or {})
        if o["mode"] not in MODES:
            o["mode"] = "auto"
        return o

    # --- Blink's servers ----------------------------------------------------

    async def connect(self) -> None:
        """Sign in with the saved tokens (refreshing them) and find the systems."""
        from blinkpy.auth import Auth
        from blinkpy.blinkpy import Blink as BlinkApi

        saved = load_json(AUTH_PATH)
        if not saved or not saved.get("refresh_token"):
            raise NotSignedIn("Not signed in to Blink. Run: .venv/bin/python -m backend.tools.blink_auth")
        await self.close()
        # A time limit on every call: on 24 Nov, with the Wi-Fi changing over, one sign-in
        # never finished and Blink went unchecked for over an hour.
        self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60))
        blink = BlinkApi(session=self._session, refresh_rate=60)
        blink.auth = Auth(saved, no_prompt=True, session=self._session)
        try:
            ok = await blink.start()
        except Exception as e:  # blinkpy raises its own errors, or a 2FA request if the tokens are gone
            log.debug("blink: start failed", exc_info=True)
            ok, err = False, e
        else:
            err = None
        if not ok:
            await self.close()
            raise NotSignedIn(f"Blink sign-in has lapsed ({err or 'refresh refused'}). Run: .venv/bin/python -m backend.tools.blink_auth")
        self.blink = blink
        self.save_tokens()
        log.info("blink: connected; systems: %s", ", ".join(blink.sync) or "none")

    async def close(self) -> None:
        self.blink = None
        if self._session:
            await self._session.close()
            self._session = None

    def save_tokens(self) -> None:
        data = {k: v for k, v in self.blink.auth.login_attributes.items() if k != "password"}
        save_private_json(AUTH_PATH, data)

    async def fresh_token(self) -> None:
        """Refresh the access token before it runs out (Blink's tokens last
        a few hours), saving the new refresh token Blink hands back."""
        from blinkpy import api

        a = self.blink.auth
        if a.expiration_date and a.expiration_date - time.time() > 600:
            return
        data = await api.oauth_refresh_token(a, a.refresh_token, a.hardware_id)
        if not data or not data.get("access_token"):
            await self.close()
            raise NotSignedIn("Blink refused to refresh the sign-in. Run: .venv/bin/python -m backend.tools.blink_auth")
        await a._process_token_data(data)
        self.save_tokens()

    async def systems(self) -> list[dict[str, Any]]:
        """Each system: {id, name, armed}, from Blink's home screen summary."""
        await self.blink.get_homescreen()
        hs = self.blink.homescreen or {}
        nets = [n for n in hs.get("networks") or [] if "id" in n]
        if not nets or any("armed" not in n for n in nets):  # without it, it would arm again every minute
            raise RuntimeError(f"Blink's summary didn't say which systems are armed (keys: {', '.join(hs) or 'none'})")
        out = [{"id": str(n["id"]), "name": n.get("name") or str(n["id"]), "armed": bool(n["armed"])} for n in nets]
        names = self.settings.get("systems")
        if names:
            wanted = {str(x).lower() for x in names}
            out = [n for n in out if n["name"].lower() in wanted]
        return out

    async def set_armed(self, network_id: str, armed: bool) -> None:
        from blinkpy import api

        call = api.request_system_arm if armed else api.request_system_disarm
        r = await call(self.blink, network_id)
        if not r:
            raise RuntimeError(f"Blink didn't take the {'arm' if armed else 'disarm'} command")

    async def new_clips(self, now: float) -> list[dict[str, Any]]:
        """Clips Blink has had since the last look, oldest first."""
        from blinkpy import api

        s = self.state
        since = max(s.get("clips_since") or now, now - OLD_CLIP)
        r = await api.request_videos(self.blink, time=since - 120, page=1)
        media = (r or {}).get("media")
        if media is None:
            raise RuntimeError("Blink didn't send the clip list")
        seen = set(s.get("seen_clips", []))
        new = [m for m in media if m.get("id") not in seen and not m.get("deleted")]
        s["seen_clips"] = (s.get("seen_clips", []) + [m["id"] for m in new if "id" in m])[-300:]
        s["clips_since"] = now
        if "clips_started" not in s:  # first look: what's there already isn't news
            s["clips_started"] = now
            return []
        return sorted(new, key=created)

    # --- the decisions --------------------------------------------------------

    async def fetch(self) -> dict[str, Any]:
        now = time.time()
        o = self.opts()
        if self.blink is None:
            await self.connect()
        try:
            await self.fresh_token()
            systems = await self.systems()
            clips = await self.new_clips(now)
        except NotSignedIn:
            raise
        except Exception:
            await self.close()  # connect again next time
            raise

        self.track_disarms(now, systems)
        want, why = self.wanted(now, o)
        if o["mode"] != "auto" and why != "away mode":
            want, why = False, "automatic arming is off"
        await self.decide(now, systems, want, why)
        await self.alerts(now, o, systems, clips)
        save_private_json(STATE_PATH, self.state)
        return self.public(o, systems, want, why)

    def away(self) -> Any:
        """Away mode (security.py), if it's enabled."""
        return self.hub.providers.get("security") if self.hub else None

    def next_refresh(self, data: dict[str, Any]) -> timedelta:
        away = self.away()
        return timedelta(seconds=30) if away and away.armed else self.refresh  # quicker to see movement while armed

    def wanted(self, now: float, o: dict[str, Any]) -> tuple[bool, str]:
        """Whether the cameras should be armed now, and why."""
        away = self.away()
        if away and away.armed:
            if self.state.get("away_since") != away.state.get("armed_at"):
                # Newly armed: arm the cameras even if they'd been left alone after a disarm in the app.
                self.state["away_since"] = away.state.get("armed_at")
                self.state.pop("hands_off", None)
            return True, "night mode" if away.night else "away mode"
        if in_window(datetime.fromtimestamp(now, self.tz), o["night"]):
            return True, f"night ({o['night'][0]}-{o['night'][1]})"
        return False, "daytime"

    async def decide(self, now: float, systems: list[dict[str, Any]], want: bool, why: str) -> None:
        s = self.state
        ours = set(s.get("armed_by_us", []))
        if want:
            if s.get("hands_off"):
                return
            changed = [n for n in systems if n["id"] in ours and not n["armed"] and now - s.get("armed_at", 0) > SETTLE]
            if changed:
                s["hands_off"] = True
                s["armed_by_us"] = []
                until = "someone comes home" if why == "nobody's home" else "the morning"
                self.note(now, "note", f"Disarmed in the Blink app ({', '.join(n['name'] for n in changed)}), so left alone until {until}")
                return
            for n in systems:
                if not n["armed"]:
                    await self.set_armed(n["id"], True)
                    n["armed"] = True
                    ours.add(n["id"])
                    s["armed_at"] = now
                    self.note(now, "armed", f"Armed {n['name']}: {why}")
            s["armed_by_us"] = sorted(ours)
            s["why"] = why
        else:
            s.pop("hands_off", None)
            for n in systems:
                if n["id"] in ours and n["armed"]:
                    await self.set_armed(n["id"], False)
                    n["armed"] = False
                    self.note(now, "disarmed", f"Disarmed {n['name']}: {why}")
            s["armed_by_us"] = []

    def track_disarms(self, now: float, systems: list[dict[str, Any]]) -> None:
        """When each system was last seen armed, so clips recorded just
        before a disarm still count."""
        armed_seen = self.state.setdefault("armed_seen", {})
        for n in systems:
            if n["armed"]:
                armed_seen[n["id"]] = now

    async def alerts(self, now: float, o: dict[str, Any], systems: list[dict[str, Any]], clips: list[dict[str, Any]]) -> None:
        s = self.state
        by_id = {n["id"]: n for n in systems}
        armed_seen = s.get("armed_seen", {})
        ignore = {str(c).lower() for c in self.settings.get("ignore") or []}
        today = datetime.fromtimestamp(now, self.tz).date().isoformat()
        count = s["alerts_today"] if (s.get("alerts_today") or {}).get("day") == today else {"day": today, "n": 0}
        last = s.setdefault("last_alert", {})
        away = self.away()
        for clip in clips:
            camera = (clip.get("device_name") or "a").strip()
            net = str(clip.get("network_id", ""))
            when = created(clip) or now
            armed = net in by_id and (by_id[net]["armed"] or when - armed_seen.get(net, 0) < GRACE)
            if not armed or (clip.get("source") or "").lower() in SKIP_SOURCES:
                continue
            entry: dict[str, Any] = {"camera": camera, "announced": False}
            if away and now - when <= OLD_CLIP and await away.on_motion("blink", camera, when):
                entry["why_not"] = "away mode: phones alerted"  # the alarm, not the usual announcement
            elif not o["alerts"] or camera.lower() in ignore:
                pass
            elif now - when > OLD_CLIP:
                entry["why_not"] = "too long ago"
            elif now - last.get(camera, 0) < o["alert_minutes"] * 60:
                entry["why_not"] = "just announced"
            elif count["n"] >= o["max_alerts_per_day"]:
                entry["why_not"] = "today's limit reached"
            else:
                last[camera] = now
                count["n"] += 1
                entry["announced"] = await self.say(self.settings.get("message", "Movement on the {camera} camera.").format(camera=camera)) or False
            self.note(when, "motion", f"Movement on {camera}", **entry)
        s["alerts_today"] = count

    async def say(self, speech: str) -> bool:
        """Announce on every speaker in `announce_on`. True if any spoke."""
        token, devices = self.settings.get("token"), self.settings.get("announce_on") or []
        if not token or not devices:
            log.info("blink: no Voice Monkey token or announce_on speakers, so not announcing: %s", speech)
            return False
        spoke = False
        for device in devices:
            try:
                await voicemonkey.announce(self.http, token, str(device), speech, voice=self.settings.get("voice"), chime=self.settings.get("chime"))
                spoke = True
            except Exception as e:
                log.warning("blink: couldn't announce on %s: %s", device, e)
        return spoke

    def note(self, t: float, kind: str, text: str, **more: Any) -> None:
        entry = {"t": t, "kind": kind, "text": text, **more}
        log.info("blink: %s", text)
        self.state["events"] = ([entry] + self.state.get("events", []))[:50]
        EVENTS_LOG.parent.mkdir(parents=True, exist_ok=True)
        with EVENTS_LOG.open("a") as f:
            f.write(json.dumps(entry) + "\n")

    def public(self, o: dict[str, Any], systems: list[dict[str, Any]], want: bool, why: str) -> dict[str, Any]:
        s = self.state
        away = self.away()
        if away and away.armed:
            mode = "Night mode" if away.night else "Away mode"
            status = f"{mode}, but disarmed in the Blink app" if s.get("hands_off") else f"Armed: {mode.lower()}"
        elif o["mode"] == "off":
            status = "Automatic arming is off"
        elif s.get("hands_off"):
            status = "Disarmed in the Blink app; left alone for now"
        elif want:
            status = f"Armed: {why}"
        else:
            status = f"Disarmed: {why}" if not any(n["armed"] for n in systems) else f"Armed in the Blink app ({why})"
        return {
            "mode": o["mode"],
            "alerts": o["alerts"],
            "systems": [{"name": n["name"], "armed": n["armed"]} for n in systems],
            "armed": any(n["armed"] for n in systems),
            "status": status,
            "events": s.get("events", [])[:20],
            "cameras": self.cameras(),
        }

    def cameras(self) -> list[dict[str, Any]]:
        """Each camera, from the home screen summary just fetched: {name, online, battery_low,
        battery (Blink's 1-5 bars, if it says)}. A camera with flat batteries shows as offline."""
        hs = (self.blink.homescreen if self.blink else None) or {}
        out = []
        for c in [*(hs.get("cameras") or []), *(hs.get("owls") or []), *(hs.get("doorbells") or [])]:
            if not isinstance(c, dict) or not c.get("name"):
                continue
            status = str(c.get("status") or "").lower()
            signals = c.get("signals") if isinstance(c.get("signals"), dict) else {}
            out.append(
                {
                    "name": c["name"],
                    "online": status not in ("offline", "disconnected", "lost"),
                    "status": status or None,
                    "battery_low": str(c.get("battery") or c.get("battery_state") or "").lower() == "low",
                    "battery": signals.get("battery"),
                }
            )
        return out


class SettingsBody(BaseModel):
    mode: str | None = None
    alerts: bool | None = None


def _blink(request: Request) -> Blink:
    b = request.app.state.hub.providers.get("blink")
    if b is None:
        raise HTTPException(404, "Blink isn't enabled in config.yaml")
    return b


@router.put("/settings", dependencies=admin)
async def change_settings(body: SettingsBody, request: Request):
    """Automatic arming on or off, and announcements on or off."""
    _blink(request)
    saved = load_json(SETTINGS_PATH) or {}
    if body.mode is not None:
        if body.mode not in MODES:
            raise HTTPException(400, f"Mode must be one of {', '.join(MODES)}")
        saved["mode"] = body.mode
    if body.alerts is not None:
        saved["alerts"] = body.alerts
    save_private_json(SETTINGS_PATH, saved)
    await request.app.state.hub.refresh_now("blink")
    return {"ok": True}


@router.post("/test", dependencies=admin)
async def test_announcement(request: Request):
    b = _blink(request)
    if not (b.settings.get("token") and b.settings.get("announce_on")):
        raise HTTPException(409, "Set VOICEMONKEY_TOKEN in .env and the speakers under blink: announce_on in config.yaml")
    if not await b.say("This is a test of the camera alerts."):
        raise HTTPException(502, "Voice Monkey didn't take it (details in the log)")
    return {"ok": True}
