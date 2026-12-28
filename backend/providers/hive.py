"""Hive heating: room temperature, target, and whether the boiler is firing.

Hive has no official public API; this uses the same endpoints as the Hive
app, with the pyhiveapi library doing the Amazon Cognito sign-in. One-off
setup (asks for your Hive email, password and the SMS code):

    .venv/bin/python -m backend.tools.hive_auth

That registers this machine as a trusted device, so later sign-ins need no
SMS code. Credentials and tokens are kept in data/hive_auth.json (mode 600).

The phone page (/phone) turns the heating on and off, changes the target and
boosts it, through the endpoint at the bottom.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

API = "https://beekeeper.hivehome.com/1.0"
AUTH_PATH = DATA_DIR / "hive_auth.json"
LAST_PATH = DATA_DIR / "hive_last.json"  # each zone's last target while on, to turn back on at
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class HiveAuthError(RuntimeError):
    pass


def _login_info(api) -> dict[str, str]:
    """The Cognito pool and client ids, from the script at the top of Hive's
    sign-in page (window.HiveSSOPoolId = '...'). Replaces pyhiveapi's own
    reader (0.5.16), which expected the page's older one-line layout and has
    failed since Hive changed it in October 2026."""
    import requests

    page = requests.get(api.urls["properties"], timeout=api.timeout).text
    found = dict(re.findall(r"window\.(\w+)\s*=\s*['\"]([^'\"]*)['\"]", page))
    if not found.get("HiveSSOPoolId") or not found.get("HiveSSOPublicCognitoClientId"):
        raise HiveAuthError("Hive's sign-in page has changed: couldn't find its Cognito ids")
    return {"UPID": found["HiveSSOPoolId"], "CLIID": found["HiveSSOPublicCognitoClientId"], "REGION": found["HiveSSOPoolId"]}


def auth_client(saved: dict[str, Any]):
    # Imported lazily: it pulls in boto3, which is slow to load.
    from apyhiveapi.api.hive_api import HiveApi
    from apyhiveapi.api.hive_auth_async import HiveAuthAsync

    HiveApi.getLoginInfo = _login_info
    return HiveAuthAsync(
        saved["username"],
        saved["password"],
        saved.get("device_group_key"),
        saved.get("device_key"),
        saved.get("device_password"),
    )


def store_tokens(saved: dict[str, Any], result: dict[str, Any]) -> None:
    r = result["AuthenticationResult"]
    saved["id_token"] = r["IdToken"]
    if r.get("RefreshToken"):
        saved["refresh_token"] = r["RefreshToken"]
    saved["expires_at"] = time.time() + r.get("ExpiresIn", 3600)
    save_private_json(AUTH_PATH, saved)


async def id_token(force: bool = False) -> str:
    saved = load_json(AUTH_PATH)
    if not saved:
        raise HiveAuthError("Hive not connected: run  python -m backend.tools.hive_auth")
    if not force and saved.get("id_token") and saved.get("expires_at", 0) > time.time() + 120:
        return saved["id_token"]

    auth = auth_client(saved)
    result = None
    try:
        result = await auth.refresh_token(saved["refresh_token"])
    except Exception:
        log.info("Hive token refresh failed; signing in again as the trusted device")
    if not result or "AuthenticationResult" not in result:
        # The library swallows some errors and returns None, so check both ways.
        try:
            result = await auth.device_login()
        except Exception as e:
            raise HiveAuthError("Hive sign-in expired: run  python -m backend.tools.hive_auth") from e
        if not result or "AuthenticationResult" not in result:
            raise HiveAuthError("Hive sign-in expired: run  python -m backend.tools.hive_auth")
    store_tokens(saved, result)
    return saved["id_token"]


def _schedule_now(schedule: dict[str, list[dict[str, Any]]], now: datetime) -> dict[str, Any]:
    """The value of the schedule slot in force right now."""
    minutes = now.hour * 60 + now.minute
    for back in range(8):
        slots = sorted(schedule.get(DAYS[(now.weekday() - back) % 7], []), key=lambda s: s["start"])
        if back == 0:
            slots = [s for s in slots if s["start"] <= minutes]
        if slots:
            return slots[-1].get("value", {})
    return {}


def _temp(v: Any) -> float | None:
    return round(float(v), 1) if isinstance(v, (int, float)) else None


def parse(products: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    zones, hot_water = [], None
    for p in products:
        st, pr = p.get("state", {}), p.get("props", {})
        boost = st.get("boost") or None  # minutes left, when boosting
        if p.get("type") in ("heating", "trvcontrol"):
            zones.append(
                {
                    "id": p["id"],
                    "name": st.get("name") or "Heating",
                    "current": _temp(pr.get("temperature")),
                    "target": _temp(st.get("target")),
                    "mode": "BOOST" if boost else st.get("mode"),  # SCHEDULE | MANUAL | OFF | BOOST
                    "boost_minutes": boost,
                    "heating": bool(pr.get("working")),
                    "online": pr.get("online", True),
                    # What a boost goes back to when it ends or is cancelled.
                    "previous": {"mode": (pr.get("previous") or {}).get("mode"), "target": _temp((pr.get("previous") or {}).get("target"))},
                }
            )
        elif p.get("type") == "hotwater":
            mode = st.get("mode")
            if boost:
                on = True
            elif mode == "SCHEDULE":
                on = _schedule_now(st.get("schedule", {}), now).get("status") == "ON"
            else:
                on = mode == "MANUAL" and st.get("status", "ON") == "ON"
            hot_water = {"mode": "BOOST" if boost else mode, "on": on, "boost_minutes": boost}
    return {"zones": zones, "hot_water": hot_water}


router = APIRouter(prefix="/api/hive", tags=["hive"])


@register
class Hive(Provider):
    id = "hive"
    refresh = timedelta(minutes=5)
    router = router

    async def _request(self, method: str, path: str, **kwargs: Any):
        r = None
        for force in (False, True):  # retry once with a fresh token if it was rejected
            r = await self.http.request(
                method, f"{API}{path}", headers={"authorization": await id_token(force), "Accept": "application/json"}, **kwargs
            )
            if r.status_code != 401:
                break
        assert r is not None
        r.raise_for_status()
        return r

    async def set_target(self, zone_id: str, target: float) -> None:
        """Change a zone's target temperature, as the app's +/- buttons do.
        The heating assistant is the only caller; it checks the bounds."""
        if not 5 <= target <= 32:  # Hive's own range
            raise ValueError(f"target {target} outside Hive's range")
        # The app sends values as strings (as pyhiveapi does).
        await self._request("POST", f"/nodes/heating/{zone_id}", json={"target": f"{target:.1f}"})

    async def set_mode(self, zone_id: str, mode: str, target: float | None = None) -> None:
        """OFF, MANUAL (at `target`) or SCHEDULE, as the app does."""
        body: dict[str, Any] = {"mode": mode}
        if target is not None:
            body["target"] = f"{target:.1f}"
        await self._request("POST", f"/nodes/heating/{zone_id}", json=body)

    async def boost(self, zone_id: str, minutes: int, target: float) -> None:
        await self._request("POST", f"/nodes/heating/{zone_id}", json={"mode": "BOOST", "boost": str(minutes), "target": f"{target:.1f}"})

    async def cancel_boost(self, zone: dict[str, Any]) -> None:
        """Back to what it was doing before the boost (as the app does)."""
        prev = zone.get("previous") or {}
        mode = prev.get("mode") if prev.get("mode") in ("MANUAL", "OFF", "SCHEDULE") else "SCHEDULE"
        await self.set_mode(zone["id"], mode, prev.get("target") or 7 if mode in ("MANUAL", "OFF") else None)

    def on_target(self, zone_id: str) -> float:
        """The target to turn back on at: the last one while it was on."""
        return float((load_json(LAST_PATH) or {}).get(zone_id) or self.settings.get("on_target", 19))

    def remember(self, zones: list[dict[str, Any]]) -> None:
        last = load_json(LAST_PATH) or {}
        changed = False
        for z in zones:
            if z["mode"] in ("MANUAL", "SCHEDULE") and z["target"] and z["target"] > 7 and last.get(z["id"]) != z["target"]:
                last[z["id"]] = z["target"]
                changed = True
        if changed:
            save_private_json(LAST_PATH, last)

    async def fetch(self) -> dict[str, Any]:
        r = await self._request("GET", "/nodes/all", params={"products": "true", "devices": "true", "actions": "false"})
        data = parse(r.json().get("products", []), datetime.now())

        wanted = self.settings.get("zones")  # optional: which zones to show, in order
        if wanted:
            by_name = {z["name"].lower(): z for z in data["zones"]}
            data["zones"] = [by_name[n.lower()] for n in wanted if n.lower() in by_name]
        if not self.settings.get("show_offline", False):
            # A thermostat that's offline (out of range, dead batteries) has
            # nothing useful to show. Keep them all if none is online.
            data["zones"] = [z for z in data["zones"] if z["online"]] or data["zones"]
        if not self.settings.get("hot_water", True):
            data["hot_water"] = None
        self.remember(data["zones"])
        return data


class ZoneChange(BaseModel):
    action: str  # on | off | schedule | target | boost | cancel_boost
    target: float | None = None
    minutes: int | None = None  # boost length


@router.put("/zones/{zone_id}", dependencies=admin)
async def change_zone(zone_id: str, body: ZoneChange, request: Request):
    """From the phone page. A change made while the heating assistant has the
    heating turned down counts as someone changing it: it leaves it alone."""
    return await change(request.app.state.hub, zone_id, body, getattr(request.state, "where", "the phone"))


async def change(hub: Any, zone_id: str, body: ZoneChange, where: str) -> dict[str, Any]:
    """A thermostat changed by someone (the phone page, the office speaker). Raises HTTPException."""
    h: Hive | None = hub.providers.get("hive")
    if h is None:
        raise HTTPException(404, "Hive isn't enabled in config.yaml")
    zone = next((z for z in ((hub.get("hive") or {}).get("data") or {}).get("zones", []) if z["id"] == zone_id), None)
    if zone is None:
        raise HTTPException(404, "No such thermostat")
    target = body.target
    if target is not None and not 5 <= target <= 32:
        raise HTTPException(400, "Target: 5 to 32°C")
    # Keeping a room warm (room_hold.py) ends when someone changes the thermostat themselves.
    hold = hub.providers.get("room_hold")
    if hold is not None:
        await hold.cancel_for_change(f"from {where}")
    try:
        if body.action == "off":
            await h.set_mode(zone_id, "OFF")
        elif body.action == "schedule":
            await h.set_mode(zone_id, "SCHEDULE")  # back to Hive's own schedule
        elif body.action == "on":
            await h.set_mode(zone_id, "MANUAL", target or h.on_target(zone_id))
        elif body.action == "target":
            if target is None:
                raise HTTPException(400, "Which temperature?")
            if zone["mode"] in ("OFF", "BOOST"):
                await h.set_mode(zone_id, "MANUAL", target)  # setting a temperature turns it on, as on the thermostat
            else:
                await h.set_target(zone_id, target)
        elif body.action == "boost":
            minutes = body.minutes or 60
            if not 15 <= minutes <= 360:
                raise HTTPException(400, "Boost: 15 minutes to 6 hours")
            await h.boost(zone_id, minutes, target or max(21.0, (zone.get("target") or 0) + 1))
        elif body.action == "cancel_boost":
            await h.cancel_boost(zone)
        else:
            raise HTTPException(400, "on, off, schedule, target, boost or cancel_boost")
    except HTTPException:
        raise
    except Exception as e:
        log.warning("hive: couldn't change %s: %s", zone_id, e)
        raise HTTPException(502, f"Hive didn't take it: {e}")
    entry = await hub.refresh_now("hive")
    return entry.get("data") or {}
