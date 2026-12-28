"""Admin access and remote control of the dashboard screen.

The admin page and anything that changes state need a password once the
dashboard is reachable from other devices:

  - ADMIN_PASSWORD set in .env: the browser asks for it (any username).
  - Not set: only allowed from the dashboard machine itself (localhost).

Remote control works by sending a `control` event to the dashboard browser
over the same event stream it already uses for data.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from . import system
from .google_auth import GMAIL_SCOPE, PHOTOS_SCOPE, has_scope

LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}
# The phone page signs in once and keeps this cookie, rather than the browser's
# password box (which phones forget whenever the browser is closed).
SESSION_COOKIE = "fd_session"


def session_value(password: str) -> str:
    """The cookie's value: derived from the password, so changing it signs every phone out."""
    return hmac.new(password.encode(), b"family-dashboard phone session", hashlib.sha256).hexdigest()


# Wrong passwords, here and on the phone page's sign-in: after 10 in 10 minutes, both refuse
# every password (the right one too) until it's been 10 minutes, so guessing it takes forever.
FAILURES_ALLOWED = 10
FAILURES_WINDOW = 600  # seconds
_failures: list[float] = []


def locked_out() -> bool:
    now = time.time()
    _failures[:] = [t for t in _failures if now - t < FAILURES_WINDOW]
    return len(_failures) >= FAILURES_ALLOWED


def wrong_password() -> None:
    _failures.append(time.time())


def require_admin(request: Request) -> None:
    password = os.environ.get("ADMIN_PASSWORD", "")
    if password:
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            if locked_out():
                raise HTTPException(429, "Too many wrong passwords: try again in 10 minutes")
            try:
                given = base64.b64decode(header[6:]).decode().partition(":")[2]
            except ValueError:
                given = ""
            if secrets.compare_digest(given.encode(), password.encode()):
                return
            wrong_password()
        cookie = request.cookies.get(SESSION_COOKIE, "")
        if cookie and secrets.compare_digest(cookie.encode(), session_value(password).encode()):
            return
        if request.headers.get("x-phone"):
            raise HTTPException(401, "Sign in again")  # the phone page shows its own sign-in, not the browser's box
        raise HTTPException(401, "Password required", headers={"WWW-Authenticate": 'Basic realm="Family dashboard"'})
    # Behind a local proxy (the dev server), X-Forwarded-For holds the real address.
    forwarded = [h.strip() for h in request.headers.get("x-forwarded-for", "").split(",") if h.strip()]
    hosts = [request.client.host if request.client else "", *forwarded]
    if any(h.removeprefix("::ffff:") not in LOCAL_HOSTS for h in hosts):
        raise HTTPException(403, "Set ADMIN_PASSWORD in .env to use the admin page from another device")


admin = [Depends(require_admin)]
router = APIRouter(tags=["admin"])

# What each display showing the dashboard last reported (which screen, night mode...), by its
# address: the Pixel, the Fire tablet, a browser on a laptop... The buttons go to them all.
_screens: dict[str, dict[str, Any]] = {}
SCREEN_GONE = 10 * 60  # seconds without a report: no longer listed (each reports as its screen changes)


class ScreenState(BaseModel):
    screen: str | None = None
    paused: bool = False
    mode: str = "day"


def display_name(user_agent: str) -> str:
    """What the display is, from its browser's description of itself."""
    ua = user_agent or ""
    if "Silk" in ua or "; KF" in ua:
        return "Fire tablet"
    m = re.search(r"Android [\d.]+; ([^;)]+?)(?: Build/[^;)]*)?[;)]", ua)
    if m and m.group(1).strip() not in ("K", "wv"):
        return m.group(1).strip()
    for key, name in (("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"), ("Web0S", "LG TV"), ("CrOS", "Chromebook"),
                      ("Windows", "Windows"), ("Macintosh", "Mac"), ("Linux", "Linux")):
        if key in ua:
            return name
    return "Browser"


@router.post("/api/dashboard/state")
def report_state(state: ScreenState, request: Request):
    """Called by each dashboard display whenever what it shows changes."""
    host = request.client.host if request.client else "?"
    _screens[host] = state.model_dump() | {"reported_at": time.time(), "host": host, "name": display_name(request.headers.get("user-agent", ""))}
    return {"ok": True}


def screens() -> list[dict[str, Any]]:
    now = time.time()
    for host in [h for h, s in _screens.items() if now - s["reported_at"] > SCREEN_GONE]:
        del _screens[host]
    return sorted(_screens.values(), key=lambda s: s["name"])


class Control(BaseModel):
    action: str  # next | prev | pause | resume | show | wake | sleep | auto | reload
    screen: int | None = None  # rotation index, for "show"
    minutes: int | None = None  # for "wake" / "sleep"


ACTIONS = {"next", "prev", "pause", "resume", "show", "wake", "sleep", "auto", "reload"}


@router.post("/api/admin/control", dependencies=admin)
def control(cmd: Control, request: Request):
    if cmd.action not in ACTIONS:
        raise HTTPException(400, f"Unknown action {cmd.action!r}")
    request.app.state.hub.events.publish("control", cmd.model_dump(exclude_none=True))
    return {"ok": True}


@router.get("/api/admin/status", dependencies=admin)
def status(request: Request):
    hub = request.app.state.hub
    providers = []
    for pid in hub.providers:
        e = hub.get(pid) or {}
        providers.append({"id": pid, "updated_at": e.get("updated_at"), "error": e.get("error"), "has_data": bool(e.get("data"))})
    return {
        "providers": providers,
        "screens": screens(),
        "system": system.stats(),
        "rotation": [r.get("title") or r["screen"] for r in hub.config.rotation],
        "night": hub.config.public().get("night"),
        "google": {"photos": has_scope(PHOTOS_SCOPE), "gmail": has_scope(GMAIL_SCOPE)},
        "password_set": bool(os.environ.get("ADMIN_PASSWORD")),
    }
