"""What's playing on Spotify, and where: on an Echo (through Alexa or Spotify Connect), a
phone, a speaker. The House screen shows it in the room the device is in.

Setting it up, once:
1. At developer.spotify.com (Dashboard > Create app; the account needs Premium) make an
   app with "Web API" ticked and this Redirect URI, exactly:
       https://127.0.0.1:8888/callback
2. On the admin page, under Spotify, paste the app's Client ID and press Save.
3. Press "Connect a Spotify account" and sign in as that family member. Spotify then sends
   the browser to 127.0.0.1, which won't load: copy that page's whole address from the
   address bar, paste it into the box on the admin page and press Finish. (Spotify only
   comes back to secure addresses, and the Pi has none, hence the copying; its dashboard
   calls http://127.0.0.1 "not secure", so https it is.)
   Repeat for each account to follow; a development app allows 5.

Only permission to read what's playing is asked for (user-read-playback-state). The
sign-in uses PKCE, so there's no client secret; the tokens are kept in data/spotify.json.

Which device is in which room, by the device's name in Spotify (the admin page lists the
devices each account has seen), in config.yaml:
    spotify:
      rooms: { "Kitchen Echo": Kitchen, "Adam's Echo Dot": Master Bedroom }
Rooms by the names on the House screen (or the Alexa names). Anything playing on a device
not listed shows along the bottom of the House screen instead.

The Music screen: the month's top 5 tracks (Spotify's own "top tracks" for the account, over
about 4 weeks: every device), the top 5 podcasts and each person's most played track. Spotify
doesn't say which device something was played on afterwards, so the Pi logs each play itself
as it happens (data/energy/spotify_plays.jsonl: a song or episode played for 30 s or more, with
its device); those figures fill in from when logging started. Whose each device is:
    spotify:
      listeners: { Adam: [Pixel 9], Rayan: [Pixel 6] }
      people: [Adam, Zara, Rayan]   # the screen's cards
The house's Echos (under rooms:) are nobody's in particular. Top tracks need the
user-top-read permission: an account connected before it was asked for must be connected again.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import time
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..core import logbook
from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

STATE_PATH = DATA_DIR / "spotify.json"
REDIRECT = "https://127.0.0.1:8888/callback"
SCOPES = "user-read-playback-state user-read-currently-playing user-top-read"
AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
LOGIN_FOR = 900  # seconds a started sign-in stays valid
PLAYING_EVERY = timedelta(seconds=20)  # while something's playing
IDLE_EVERY = timedelta(seconds=30)
PLAYS_PATH = DATA_DIR / "energy" / "spotify_plays.jsonl"  # every play (30 s or more), with its device
COUNTS_AFTER = 30  # seconds listened before it counts as a play (Spotify's own rule)
MONTH = 30 * 86400
TOP_EVERY = 6 * 3600  # Spotify's own top tracks, asked this often
STATS_EVERY = 300

router = APIRouter(prefix="/api/spotify", tags=["spotify"])


class SpotifyError(RuntimeError):
    pass


@register
class Spotify(Provider):
    id = "spotify"
    refresh = IDLE_EVERY
    router = router

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        # {client_id, accounts: {spotify user id: {name, rt}}, seen: {device name: {type, at, account}}}
        self.state: dict[str, Any] = load_json(STATE_PATH) or {}
        self.tokens: dict[str, tuple[str, float]] = {}  # user id -> (access token, good until)
        self.logins: dict[str, tuple[str, float]] = {}  # sign-ins under way: state -> (PKCE verifier, when)
        self.errors: dict[str, str] = {}
        self.backoff_until = 0.0
        self.last_playing: dict[str, tuple[str, str] | None] = {}  # user id -> (device, title) playing at the last look
        self.current: dict[str, dict[str, Any]] = {}  # user id -> the play under way: its item, device and progress seen
        self.stats: dict[str, Any] | None = None
        self.stats_at = 0.0

    def save(self) -> None:
        save_private_json(STATE_PATH, self.state)

    @property
    def client_id(self) -> str:
        return self.state.get("client_id") or ""

    def accounts(self) -> dict[str, dict[str, Any]]:
        return self.state.setdefault("accounts", {})

    # --- tokens -------------------------------------------------------------------------------

    async def token_request(self, form: dict[str, str]) -> dict[str, Any]:
        r = await self.http.post(TOKEN_URL, data=form | {"client_id": self.client_id})
        if r.status_code != 200:
            try:
                why = r.json().get("error_description") or r.json().get("error")
            except ValueError:
                why = r.text[:200]
            raise SpotifyError(f"Spotify sign-in: {why or r.status_code}")
        return r.json()

    async def access_token(self, uid: str) -> str:
        token, until = self.tokens.get(uid, ("", 0.0))
        if token and time.time() < until - 60:
            return token
        acc = self.accounts()[uid]
        data = await self.token_request({"grant_type": "refresh_token", "refresh_token": acc["rt"]})
        if data.get("refresh_token") and data["refresh_token"] != acc["rt"]:
            acc["rt"] = data["refresh_token"]  # PKCE refresh tokens are swapped for new ones
            self.save()
        self.tokens[uid] = (data["access_token"], time.time() + int(data.get("expires_in", 3600)))
        return data["access_token"]

    async def get(self, token: str, path: str) -> dict[str, Any] | None:
        r = await self.http.get(f"{API}{path}", headers={"Authorization": f"Bearer {token}"})
        if r.status_code == 204:
            return None  # nothing playing (or no device active)
        if r.status_code == 429:
            wait = int(r.headers.get("Retry-After", "60") or 60)
            self.backoff_until = time.time() + min(wait, 3600)
            raise SpotifyError(f"Spotify asked us to slow down ({wait} s)")
        if r.status_code == 401:
            raise SpotifyError("Spotify refused the sign-in (connect the account again)")
        if r.status_code == 403:
            raise SpotifyError("Spotify said no (is this account added under User Management in the app, and does its owner have Premium?)")
        r.raise_for_status()
        return r.json() if r.content else None

    # --- signing in ---------------------------------------------------------------------------

    def login_url(self) -> str:
        if not self.client_id:
            raise SpotifyError("Save the Spotify app's Client ID first")
        now = time.time()
        self.logins = {k: v for k, v in self.logins.items() if now - v[1] < LOGIN_FOR}
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(16)
        self.logins[state] = (verifier, now)
        query = {
            "client_id": self.client_id,
            "response_type": "code",
            "redirect_uri": REDIRECT,
            "scope": SCOPES,
            "state": state,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
            "show_dialog": "true",  # so a second family member can sign in on the same browser
        }
        return f"{AUTH_URL}?{urlencode(query)}"

    async def finish_login(self, pasted: str) -> str:
        """From the address Spotify sent the browser to: swap its code for tokens."""
        q = parse_qs(urlparse(pasted.strip()).query)
        if q.get("error"):
            raise SpotifyError(f"Spotify said: {q['error'][0]}")
        code, state = (q.get("code") or [""])[0], (q.get("state") or [""])[0]
        if not code or not state:
            raise SpotifyError("That address has no code in it: paste the whole address from the page Spotify sent you to")
        login = self.logins.pop(state, None)
        if login is None or time.time() - login[1] > LOGIN_FOR:
            raise SpotifyError("That sign-in has expired (or was already used): press Connect again")
        data = await self.token_request({"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "code_verifier": login[0]})
        me = await self.get(data["access_token"], "/me") or {}
        uid = me.get("id") or "unknown"
        name = me.get("display_name") or uid
        self.accounts()[uid] = {"name": name, "rt": data["refresh_token"], "added": time.time()}
        (self.state.get("top") or {}).pop(uid, None)  # ask for its top tracks again, with the permissions just given
        self.tokens[uid] = (data["access_token"], time.time() + int(data.get("expires_in", 3600)))
        self.errors.pop(uid, None)
        self.save()
        log.info("spotify: connected %s", name)
        self.request_refresh()
        return name

    # --- what's playing -----------------------------------------------------------------------

    def room_of(self, device: str) -> str | None:
        rooms = self.settings.get("rooms") or {}
        for name, room in rooms.items():
            if str(name).strip().lower() == device.strip().lower():
                return str(room)
        return None

    def note_device(self, uid: str, device: dict[str, Any]) -> None:
        name = device.get("name")
        if not name:
            return
        seen = self.state.setdefault("seen", {})
        was = seen.get(name)
        seen[name] = {"type": device.get("type"), "at": time.time(), "account": self.accounts()[uid]["name"]}
        if was is None or time.time() - was.get("at", 0) > 3600:
            self.save()  # not on every look

    async def playing(self, uid: str) -> dict[str, Any] | None:
        token = await self.access_token(uid)
        p = await self.get(token, "/me/player?additional_types=episode")
        if not p or not p.get("device"):
            return None
        device = p["device"]
        self.note_device(uid, device)
        item = p.get("item") or {}
        if item.get("type") == "episode":
            title, by = item.get("name"), (item.get("show") or {}).get("name")
        else:
            title, by = item.get("name"), ", ".join(a.get("name", "") for a in item.get("artists") or [])
        # The cover: Spotify gives 640, 300 and 64 px; the 300 one (an episode has its own, or its show's).
        images = (item.get("album") or {}).get("images") or item.get("images") or (item.get("show") or {}).get("images") or []
        art = min(images, key=lambda i: abs((i.get("width") or 300) - 300)).get("url") if images else None
        kind = "episode" if item.get("type") == "episode" else "track"
        if p.get("currently_playing_type") == "ad":
            title, by, art, kind = "An advert", None, None, "ad"
        return {
            "id": item.get("id"),
            "kind": kind,
            "device_id": device.get("id"),
            "playing": bool(p.get("is_playing")),
            "device": device.get("name"),
            "device_type": device.get("type"),
            "room": self.room_of(device.get("name") or ""),
            "title": title,
            "by": by or None,
            "progress_ms": p.get("progress_ms"),
            "duration_ms": item.get("duration_ms"),
            "art": art,
            "at": time.time(),
        }

    def note_playing(self, uid: str, name: str, now: dict[str, Any] | None) -> None:
        """Into the logbook: music starting on a device, or a new song after a while."""
        first = uid not in self.last_playing  # just started up: not news
        was = self.last_playing.get(uid)
        key = (now["device"], now["title"]) if now and now.get("playing") else None
        self.last_playing[uid] = key
        if first or key is None or key == was or (was and was[0] == key[0]):
            return  # stopped, the same, or the next song on the same device: not news
        where = f" in the {now['room']}" if now.get("room") else ""
        by = f" – {now['by']}" if now.get("by") else ""
        who = self.listener_of(now["device"], now.get("device_id")) or name.split()[0]
        logbook.record("music", f"{who}: playing {now['title']}{by} on {now['device']}{where}", "music")

    # --- the plays log (for the Music screen) ---------------------------------------------------
    # Spotify can say what an account has played but not on which device, so the Pi notes each play
    # itself as it happens: the item, the device, and how long it was listened to.

    def track_play(self, uid: str, now: dict[str, Any] | None) -> None:
        cur = self.current.get(uid)
        t = time.time()
        playing = bool(now and now.get("playing") and now.get("id") and now.get("kind") in ("track", "episode"))
        if cur and playing and now["id"] == cur["id"] and now["device"] == cur["device"]:
            p = now.get("progress_ms")
            if p is not None:
                cur["max_p"] = max(cur["max_p"], p)
                cur["min_p"] = min(cur["min_p"], p)
            cur["last"] = t
            return
        if cur:
            self.finish_play(uid, cur)
            self.current.pop(uid, None)
        if playing:
            p = now.get("progress_ms") or 0
            self.current[uid] = {k: now.get(k) for k in ("id", "kind", "title", "by", "art", "device", "device_id", "duration_ms")} | {"start": t, "last": t, "min_p": p, "max_p": p}

    def finish_play(self, uid: str, cur: dict[str, Any]) -> None:
        """A play's over (another item, another device, or stopped): into the log if it counts."""
        if cur["kind"] == "track":
            # A song: as far as it got (the start was heard too, even if before the first look).
            secs = cur["max_p"] / 1000
            if cur.get("duration_ms"):
                secs = min(secs, cur["duration_ms"] / 1000)
        else:
            # An episode is often resumed half-way: only what was played while watched, plus a look's worth.
            secs = (cur["max_p"] - cur["min_p"]) / 1000 + PLAYING_EVERY.total_seconds()
        if secs < COUNTS_AFTER:
            return
        entry = {
            "t": cur["start"],
            "end": cur["last"],
            "account": self.accounts().get(uid, {}).get("name"),
            "seconds": round(secs),
            **{k: cur.get(k) for k in ("kind", "id", "title", "by", "art", "device", "device_id")},
        }
        try:
            PLAYS_PATH.parent.mkdir(parents=True, exist_ok=True)
            with PLAYS_PATH.open("a") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError as e:
            log.warning("spotify: couldn't log a play: %s", e)
        self.stats_at = 0  # work the figures out again

    def listener_of(self, device: str | None, device_id: str | None = None) -> str | None:
        """Whose a device is (spotify: listeners: in config.yaml), or None (the house's Echos, or not known).

        A listener's entry is a device's name ("Pixel 9") or, for two phones with the same name
        (two "iPhone"s), Spotify's ID for the device (its first 6 characters or more are enough):
        the ID is matched first.
        """
        d = (device or "").strip().lower()
        i = (device_id or "").strip().lower()
        listeners = (self.settings.get("listeners") or {}).items()
        if i:
            for who, devices in listeners:
                if any(len(x := str(e).strip().lower()) >= 6 and i.startswith(x) for e in devices or []):
                    return str(who)
        for who, devices in listeners:
            if any(str(e).strip().lower() == d for e in devices or []):
                return str(who)
        return None

    async def top_tracks(self, uid: str) -> None:
        """Spotify's own top tracks for the account over about the last 4 weeks (every device)."""
        top = self.state.setdefault("top", {})
        last = top.get(uid) or {}
        if time.time() - last.get("at", 0) < (600 if last.get("error") else TOP_EVERY):  # after a failure, again in 10 min
            return
        try:
            d = await self.get(await self.access_token(uid), "/me/top/tracks?time_range=short_term&limit=10") or {}
        except SpotifyError as e:
            why = "Connect this account again: the Music screen needs one more permission (top tracks)" if "said no" in str(e) or "refused" in str(e) else str(e)
            top[uid] = {"at": time.time(), "items": (top.get(uid) or {}).get("items") or [], "error": why}
            self.save()
            return
        items = []
        for it in d.get("items") or []:
            images = (it.get("album") or {}).get("images") or []
            art = min(images, key=lambda i: abs((i.get("width") or 300) - 300)).get("url") if images else None
            items.append({"id": it.get("id"), "title": it.get("name"), "by": ", ".join(a.get("name", "") for a in it.get("artists") or []), "art": art})
        top[uid] = {"at": time.time(), "items": items}
        self.save()
        self.stats_at = 0

    def read_plays(self, since: float) -> list[dict[str, Any]]:
        if not PLAYS_PATH.exists():
            return []
        out = []
        with PLAYS_PATH.open() as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("t", 0) >= since:
                    out.append(e)
        return out

    def work_out_stats(self) -> dict[str, Any]:
        """The Music screen's figures: the month's top tracks and podcasts, and each person's top track."""
        now = time.time()
        plays = self.read_plays(now - MONTH)
        first = min((p["t"] for p in self.read_plays(0)[:1]), default=None)

        def ranked(rows: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
            groups: dict[str, dict[str, Any]] = {}
            for p in rows:
                k = p.get(key) or p.get("title") or "?"
                g = groups.setdefault(k, {"plays": 0, "seconds": 0, "last": 0})
                g["plays"] += 1
                g["seconds"] += p.get("seconds") or 0
                if p["t"] >= g["last"]:
                    g.update(last=p["t"], title=p.get("title"), by=p.get("by"), art=p.get("art") or g.get("art"))
            return sorted(groups.values(), key=lambda g: (-g["plays"], -g["seconds"]))

        tracks = [p for p in plays if p.get("kind") == "track"]
        episodes = [p for p in plays if p.get("kind") == "episode"]

        # Top tracks: Spotify's own list (it counts every play, on every device); the Pi's log if there isn't one.
        spotify_top = [it for t in (self.state.get("top") or {}).values() for it in t.get("items") or []]
        log_top = ranked(tracks, "id")
        counts = {g["title"]: g["plays"] for g in log_top}
        if spotify_top:
            top_tracks = [it | {"plays": counts.get(it["title"])} for it in spotify_top[:5]]
            source = "spotify"
        else:
            top_tracks = [{k: g.get(k) for k in ("title", "by", "art", "plays")} for g in log_top[:5]]
            source = "log"

        # Podcasts: by show (the episode's "by"), by time listened.
        shows: dict[str, dict[str, Any]] = {}
        for p in episodes:
            g = shows.setdefault(p.get("by") or p.get("title") or "?", {"show": p.get("by"), "episodes": set(), "seconds": 0, "last": 0})
            g["episodes"].add(p.get("id"))
            g["seconds"] += p.get("seconds") or 0
            if p["t"] >= g["last"]:
                g.update(last=p["t"], episode=p.get("title"), art=p.get("art") or g.get("art"))
        podcasts = [
            {"show": g["show"], "episode": g["episode"], "art": g.get("art"), "episodes": len(g["episodes"]), "minutes": round(g["seconds"] / 60)}
            for g in sorted(shows.values(), key=lambda g: -g["seconds"])[:5]
        ]

        # Each person's most played track, by their devices.
        people = []
        for who in self.settings.get("people") or []:
            mine = [p for p in tracks if self.listener_of(p.get("device"), p.get("device_id")) == who]
            best = ranked(mine, "id")[:1]
            people.append(
                {
                    "name": who,
                    "devices": list((self.settings.get("listeners") or {}).get(who) or []),
                    "top": {k: best[0].get(k) for k in ("title", "by", "art", "plays")} if best else None,
                    "plays": len(mine),
                    "minutes": round(sum(p.get("seconds") or 0 for p in [q for q in plays if self.listener_of(q.get("device"), q.get("device_id")) == who]) / 60),
                }
            )
        # Devices playing that aren't anyone's and aren't the house's Echos: worth saying whose they are.
        rooms = {str(k).strip().lower() for k in (self.settings.get("rooms") or {})}
        unknown: dict[str, int] = {}
        for p in plays:
            d = p.get("device") or ""
            if not self.listener_of(d, p.get("device_id")) and d.strip().lower() not in rooms:
                key = f"{d} ({p['device_id'][:6]})" if p.get("device_id") else d
                unknown[key] = unknown.get(key, 0) + 1
        return {
            "top_tracks": top_tracks,
            "top_source": source,
            "podcasts": podcasts,
            "people": people,
            "unknown_devices": [{"device": d, "plays": n} for d, n in sorted(unknown.items(), key=lambda kv: -kv[1])],
            "plays": len(plays),
            "since": max(first, now - MONTH) if first else None,
            "at": now,
        }

    async def fetch(self) -> dict[str, Any]:
        out = []
        for uid, acc in list(self.accounts().items()):
            entry: dict[str, Any] = {"name": acc["name"], "now": None, "error": None}
            if time.time() < self.backoff_until:
                entry["error"] = self.errors.get(uid)
            else:
                try:
                    entry["now"] = await self.playing(uid)
                    self.note_playing(uid, acc["name"], entry["now"])
                    self.track_play(uid, entry["now"])
                    await self.top_tracks(uid)
                    self.errors.pop(uid, None)
                except Exception as e:
                    self.errors[uid] = entry["error"] = str(e)
                    log.warning("spotify: %s: %s", acc["name"], e)
            out.append(entry)
        if self.stats is None or time.time() - self.stats_at > STATS_EVERY:
            self.stats = self.work_out_stats()
            self.stats_at = time.time()
        return {"configured": bool(self.client_id), "accounts": out, "stats": self.stats}

    def next_refresh(self, data: dict[str, Any]) -> timedelta:
        if any((a.get("now") or {}).get("playing") for a in data.get("accounts") or []):
            return PLAYING_EVERY
        return IDLE_EVERY


# --- admin page ------------------------------------------------------------------------------


def _spotify(request: Request) -> Spotify:
    p = request.app.state.hub.providers.get("spotify")
    if p is None:
        raise HTTPException(404, "Spotify isn't enabled in config.yaml (add spotify: under providers:)")
    return p


def _status(p: Spotify) -> dict[str, Any]:
    seen = p.state.get("seen") or {}
    return {
        "client_id": p.client_id,
        "redirect_uri": REDIRECT,
        "accounts": [
            {"id": uid, "name": a["name"], "error": p.errors.get(uid) or ((p.state.get("top") or {}).get(uid) or {}).get("error")} for uid, a in p.accounts().items()
        ],
        "devices": sorted(
            ({"name": n, "type": d.get("type"), "at": d.get("at"), "account": d.get("account"), "room": p.room_of(n)} for n, d in seen.items()),
            key=lambda d: -(d["at"] or 0),
        ),
    }


@router.get("", dependencies=admin)
def status(request: Request):
    return _status(_spotify(request))


class AppBody(BaseModel):
    client_id: str


@router.put("/app", dependencies=admin)
def set_app(body: AppBody, request: Request):
    p = _spotify(request)
    cid = body.client_id.strip()
    if not (len(cid) == 32 and all(c in "0123456789abcdef" for c in cid.lower())):
        raise HTTPException(400, "That doesn't look like a Client ID (32 letters and numbers, from the app's Settings)")
    if cid != p.client_id:
        p.state["client_id"] = cid
        p.state["accounts"] = {}  # tokens belong to the old app
        p.tokens.clear()
        p.save()
    return _status(p)


@router.post("/login", dependencies=admin)
def login(request: Request):
    try:
        return {"url": _spotify(request).login_url()}
    except SpotifyError as e:
        raise HTTPException(400, str(e))


class FinishBody(BaseModel):
    url: str


@router.post("/finish", dependencies=admin)
async def finish(body: FinishBody, request: Request):
    p = _spotify(request)
    try:
        name = await p.finish_login(body.url)
    except SpotifyError as e:
        log.warning("spotify: sign-in not finished: %s", e)
        raise HTTPException(400, str(e))
    except Exception as e:
        log.warning("spotify: sign-in failed: %s", e)
        raise HTTPException(502, f"Spotify: {e}")
    return _status(p) | {"connected": name}


@router.post("/devices", dependencies=admin)
async def devices(request: Request):
    """Each account's devices now (an Echo shows once it's been used with Spotify)."""
    p = _spotify(request)
    for uid in list(p.accounts()):
        try:
            d = await p.get(await p.access_token(uid), "/me/player/devices") or {}
            for dev in d.get("devices") or []:
                p.note_device(uid, dev)
        except Exception as e:
            p.errors[uid] = str(e)
    p.save()
    return _status(p)


@router.delete("/accounts/{uid}", dependencies=admin)
def remove(uid: str, request: Request):
    p = _spotify(request)
    if p.accounts().pop(uid, None) is not None:
        p.tokens.pop(uid, None)
        p.errors.pop(uid, None)
        p.save()
        p.request_refresh()
    return _status(p)
