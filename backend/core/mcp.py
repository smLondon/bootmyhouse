"""The house, read-only, for an AI assistant (Muse) over MCP.

An MCP server (modelcontextprotocol.io, "streamable HTTP", JSON replies only, no sessions) with
a few tools that only read: the rooms (temperature, humidity, someone there, lamps), the heating,
the lamps, the TVs and other devices, the appliances, energy use and the house's alerts.

What it never gives: the alarm, away or night mode, cameras or the doorbell's pictures, who's
home or which person is in which room, the calendar, e-mail, the girls' room, or any control.

    POST /mcp                 Authorization: Bearer <MUSE_TOKEN>
    POST /mcp/<MUSE_TOKEN>    for apps that only take a URL

`MUSE_TOKEN` is in .env; without it the endpoint is off. Each tool used goes in the logbook.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import time
from datetime import datetime
from typing import Any, Callable
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from . import logbook

log = logging.getLogger(__name__)
router = APIRouter(tags=["mcp"])

PROTOCOLS = ["2025-06-18", "2025-03-26", "2024-11-05"]
INSTRUCTIONS = (
    "The family's house in London: its rooms, heating, lamps, TVs and other devices, appliances and "
    "energy use, live from the house's own dashboard. Read-only: it can't switch anything. Times are "
    "the house's local time. 'house_status' gives everything at once; the others give one part in more detail."
)
HIDDEN_ALERTS = ("alarm", "presence-off")  # the alarm, and whether the house knows who's home


# --- helpers ----------------------------------------------------------------------------


def _data(hub: Any, pid: str) -> dict[str, Any]:
    return ((hub.get(pid) or {}).get("data")) or {}


def _tz(hub: Any) -> ZoneInfo:
    return ZoneInfo(hub.config.location.get("timezone", "Europe/London"))


def _when(t: Any, tz: ZoneInfo) -> str | None:
    """'14:05 (12 min ago)', or with the day if it isn't today."""
    if not isinstance(t, (int, float)) or t <= 0:
        return None
    d, now = datetime.fromtimestamp(t, tz), datetime.now(tz)
    mins = int((now.timestamp() - t) // 60)
    ago = "just now" if mins < 1 else f"{mins} min ago" if mins < 60 else f"{mins // 60} h {mins % 60} min ago" if mins < 24 * 60 else None
    stamp = d.strftime("%H:%M") if d.date() == now.date() else d.strftime("%a %d %b %H:%M")
    return f"{stamp} ({ago})" if ago else stamp


def _key(name: str) -> str:
    return name.lower().replace("’", "'").strip()


# --- the tools --------------------------------------------------------------------------


def rooms(hub: Any) -> list[dict[str, Any]]:
    tz = _tz(hub)
    out: dict[str, dict[str, Any]] = {}

    def room(name: str) -> dict[str, Any]:
        return out.setdefault(_key(name), {"room": name})

    for r in _data(hub, "zigbee").get("rooms") or []:
        x = room(r["name"])
        x["temperature_c"] = r.get("temperature")
        x["humidity_pct"] = r.get("humidity")
        if r.get("stale"):
            x["sensor"] = "not reporting"
    for r in _data(hub, "lights").get("rooms") or []:
        x = room(r["name"])
        if r.get("sensor"):
            x["someone_there"] = bool(r.get("occupied"))
            x["last_movement"] = _when(r.get("motion_at"), tz)
        lamps = r.get("lamps") or []
        if lamps:
            x["lamps"] = [{"name": l.get("name"), "on": l.get("on"), **({"not_answering": True} if l.get("error") else {})} for l in lamps]
        if r.get("light"):
            x["light_level"] = r.get("light")  # from the motion sensor: dark, dim or bright
    for z in _data(hub, "hive").get("zones") or []:
        if z.get("online"):
            x = room(z.get("name") or "Thermostat")
            x["thermostat"] = {"now_c": z.get("current"), "set_to_c": z.get("target"), "heating": z.get("heating"), "mode": z.get("mode")}
    return list(out.values())


def heating(hub: Any) -> dict[str, Any]:
    hive, assistant = _data(hub, "hive"), _data(hub, "heating")
    zones = [
        {
            "name": z.get("name"),
            "online": z.get("online"),
            "temperature_now_c": z.get("current"),
            "set_to_c": z.get("target"),
            "mode": z.get("mode"),
            "boiler_firing": z.get("heating"),
            **({"boost_minutes_left": z["boost_minutes"]} if z.get("boost_minutes") else {}),
        }
        for z in hive.get("zones") or []
    ]
    out: dict[str, Any] = {"thermostats": zones}
    if hive.get("hot_water") is not None:
        out["hot_water"] = hive["hot_water"]
    if assistant:
        out["heating_assistant"] = {"mode": assistant.get("mode"), "status": assistant.get("status")}
    hold = hub.providers.get("room_hold")
    if hold is not None:
        try:
            h = (hold.public() or {}).get("hold")
            if h:  # not who started it
                out["keeping_a_room_warm"] = {k: v for k, v in h.items() if k in ("room", "target", "until", "phase", "room_temp")}
        except Exception:
            pass
    return out


def lights(hub: Any) -> list[dict[str, Any]]:
    tz = _tz(hub)
    out = []
    for r in _data(hub, "lights").get("rooms") or []:
        for l in r.get("lamps") or []:
            out.append({
                "lamp": l.get("name"),
                "room": r.get("name"),
                "on": l.get("on"),
                **({"not_answering": True} if l.get("error") else {}),
                **({"colour": l["colour"]} if l.get("colour") else {}),
            })
        if r.get("sensor"):
            out.append({
                "room": r.get("name"),
                "lamps_follow_movement": bool(r.get("auto")),
                "lit_by_movement": bool(r.get("by_motion")),
                "last_movement": _when(r.get("motion_at"), tz),
            })
    return out


def devices(hub: Any) -> dict[str, Any]:
    tz = _tz(hub)
    out: dict[str, Any] = {
        "tvs": [{"name": t.get("name"), "on": t.get("on"), **({"playing": t["playing"]} if t.get("playing") else {})} for t in _data(hub, "tv").get("tvs") or []],
        "consoles": [
            {"name": c.get("name"), "state": c.get("state"), "since": _when(c.get("since"), tz), **({"app": c["app"]} if c.get("app") else {})}
            for c in _data(hub, "playstation").get("consoles") or []
        ],
    }
    spk = hub.providers.get("speaker")
    if spk is not None:
        out["office_speaker"] = {"known_address": bool(spk.state.get("host")), "last_seen": _when(spk.state.get("seen"), tz)}
    bike = _data(hub, "bike")
    if bike:
        # Not whether it's at home or out: that says who's out.
        out["e_bike"] = {k: v for k, v in bike.items() if k in ("name", "battery", "low", "odometer_km", "week_km", "month_km")}
    batteries = []
    for r in _data(hub, "zigbee").get("rooms") or []:
        if r.get("battery") is not None:
            batteries.append({"sensor": f"{r['name']} temperature", "battery_pct": r["battery"]})
    for r in _data(hub, "lights").get("rooms") or []:
        if r.get("sensor_battery") is not None:
            batteries.append({"sensor": f"{r['name']} motion", "battery_pct": r["sensor_battery"]})
    out["sensor_batteries"] = batteries
    z = _data(hub, "zigbee")
    if z:
        out["zigbee_connected"] = z.get("connected")
    return out


def appliances(hub: Any) -> list[dict[str, Any]]:
    tz = _tz(hub)
    out = []
    for a in _data(hub, "zigbee").get("appliances") or []:
        x: dict[str, Any] = {"name": a.get("name"), "state": a.get("state"), "since": _when(a.get("since"), tz)}
        if a.get("power"):
            x["power_w"] = a["power"]
        last = a.get("last") or {}
        if last.get("end"):
            x["last_run"] = {
                "started": _when(last.get("start"), tz),
                "finished": _when(last.get("end"), tz),
                "minutes": last.get("minutes"),
                **({"kwh": last["kwh"]} if last.get("kwh") is not None else {}),
                **({"cost_pence": last["pence"]} if last.get("pence") is not None else {}),
            }
        sup = a.get("supplies") or {}
        if sup:
            x["supplies"] = {k: v for k, v in sup.items() if k in ("tablets", "low", "due")}
        out.append(x)
    return out


def energy(hub: Any, days: int = 7) -> dict[str, Any]:
    days = max(1, min(31, int(days or 7)))
    out = []
    for f in _data(hub, "octopus").get("fuels") or []:
        ds = [d for d in f.get("days") or [] if d.get("complete")][-days:]
        out.append({
            "fuel": f.get("fuel"),
            "tariff": f.get("tariff"),
            "unit_rate_pence_per_kwh": f.get("unit_rate"),
            "standing_charge_pence_per_day": f.get("standing_charge"),
            "days": [{"date": d.get("date"), "kwh": d.get("kwh"), "cost_pence": d.get("cost")} for d in ds],
            "total_kwh": round(sum(d.get("kwh") or 0 for d in ds), 2),
            "total_cost_pounds": round(sum(d.get("cost") or 0 for d in ds) / 100, 2),
        })
    return {"note": "Octopus reports a day's use the next day or so: the latest complete days.", "fuels": out}


def alerts(hub: Any) -> list[dict[str, Any]]:
    return [
        {k: a.get(k) for k in ("level", "title", "detail")}
        for a in _data(hub, "alerts").get("alerts") or []
        if not str(a.get("id", "")).startswith(HIDDEN_ALERTS)
    ]


def house_status(hub: Any) -> dict[str, Any]:
    now = datetime.now(_tz(hub))
    weather = _data(hub, "weather").get("current") or {}
    return {
        "now": now.strftime("%A %d %B %Y, %H:%M"),
        "outside_c": weather.get("temp"),
        "alerts": alerts(hub),
        "rooms": rooms(hub),
        "heating": heating(hub),
        "appliances": appliances(hub),
        "devices": devices(hub),
        "energy_last_3_days": energy(hub, 3)["fuels"],
    }


NO_ARGS = {"type": "object", "properties": {}, "additionalProperties": False}
TOOLS: dict[str, dict[str, Any]] = {
    "house_status": {"fn": house_status, "title": "House status", "description": "Everything at once: alerts, each room (temperature, humidity, whether someone's there, lamps), the heating, appliances, TVs and devices, and the last few days' energy. Start here."},
    "rooms": {"fn": rooms, "title": "Rooms", "description": "Each room: temperature and humidity, whether someone's there now (motion and presence sensors) and when there was last movement, its lamps, and its thermostat."},
    "heating": {"fn": heating, "title": "Heating", "description": "The Hive thermostats (temperature now, what it's set to, schedule/manual/off/boost, whether the boiler's firing), hot water, and the heating assistant's mode."},
    "lights": {"fn": lights, "title": "Lights", "description": "Every lamp, on or off, by room; and for rooms with a motion sensor, whether the lamps follow movement and when there was last movement."},
    "devices": {"fn": devices, "title": "TVs and devices", "description": "The TVs and Chromecast (on or off, what's playing), the PlayStation, the office speaker, the e-bike, and the sensors' batteries."},
    "appliances": {"fn": appliances, "title": "Appliances", "description": "The dishwasher and washing machine: running, finished or idle, since when, their last run (length, kWh, cost), and dishwasher tablets, salt and rinse aid."},
    "energy": {
        "fn": energy,
        "title": "Energy use",
        "description": "Electricity and gas from Octopus: each day's kWh and cost, the totals, the tariff and unit rates.",
        "schema": {"type": "object", "properties": {"days": {"type": "integer", "minimum": 1, "maximum": 31, "description": "How many days back (default 7)."}}, "additionalProperties": False},
    },
    "alerts": {"fn": alerts, "title": "Alerts", "description": "What needs attention in the house now: low batteries, sensors gone quiet, damp, an appliance finished, the boiler not warming the house, a service not working."},
}


# --- MCP over HTTP ----------------------------------------------------------------------


def _token_ok(request: Request, given: str | None) -> bool:
    want = os.environ.get("MUSE_TOKEN", "")
    if not want:
        return False
    if given is None:
        h = request.headers.get("authorization", "")
        given = h[7:].strip() if h.lower().startswith("bearer ") else ""
    return bool(given) and secrets.compare_digest(given.encode(), want.encode())


_logged: dict[str, float] = {}


def _note(tool: str) -> None:
    """In the logbook, at most once in 5 minutes for each tool (an assistant asks in bursts)."""
    if time.time() - _logged.get(tool, 0) < 300:
        return
    _logged[tool] = time.time()
    logbook.record("muse", f"Muse read the house: {TOOLS[tool]['title'].lower()}", "muse")


def _handle(hub: Any, msg: dict[str, Any]) -> dict[str, Any] | None:
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:  # a notification ("initialized", "cancelled"): nothing to say back
        return None

    def ok(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def err(code: int, text: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}

    if method == "initialize":
        asked = params.get("protocolVersion")
        return ok({
            "protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "family-dashboard", "title": "Family dashboard (house, read-only)", "version": "1.0"},
            "instructions": INSTRUCTIONS,
        })
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": [
            {
                "name": name,
                "title": t["title"],
                "description": t["description"],
                "inputSchema": t.get("schema", NO_ARGS),
                "annotations": {"title": t["title"], "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
            }
            for name, t in TOOLS.items()
        ]})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in TOOLS:
            return err(-32602, f"Unknown tool: {name}")
        fn: Callable[..., Any] = TOOLS[name]["fn"]
        try:
            result = fn(hub, **({"days": args["days"]} if name == "energy" and "days" in args else {}))
        except Exception as e:
            log.warning("mcp: %s failed: %s", name, e)
            return ok({"content": [{"type": "text", "text": f"Couldn't read that just now: {e}"}], "isError": True})
        _note(name)
        structured = result if isinstance(result, dict) else {"items": result}
        return ok({"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, default=str)}], "structuredContent": structured, "isError": False})
    if method in ("resources/list", "prompts/list"):
        return ok({method.split("/")[0]: []})
    return err(-32601, f"Not supported: {method}")


async def _serve(request: Request, token: str | None) -> Response:
    if not os.environ.get("MUSE_TOKEN"):
        return JSONResponse({"error": "MCP isn't set up (no MUSE_TOKEN)"}, status_code=404)
    if not _token_ok(request, token):
        log.warning("mcp: refused a request from %s (wrong or no token)", request.client.host if request.client else "?")
        return JSONResponse({"error": "unauthorized"}, status_code=401, headers={"WWW-Authenticate": 'Bearer realm="family-dashboard"'})
    if request.method != "POST":
        return Response(status_code=405, headers={"Allow": "POST"})  # no server-to-client stream
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}, status_code=400)
    hub = request.app.state.hub
    if isinstance(body, list):
        replies = [r for r in (_handle(hub, m) for m in body if isinstance(m, dict)) if r is not None]
        return JSONResponse(replies) if replies else Response(status_code=202)
    if not isinstance(body, dict):
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}, status_code=400)
    reply = _handle(hub, body)
    return JSONResponse(reply) if reply is not None else Response(status_code=202)


@router.api_route("/mcp", methods=["GET", "POST", "DELETE"])
async def mcp(request: Request):
    return await _serve(request, None)


@router.api_route("/mcp/{token}", methods=["GET", "POST", "DELETE"])
async def mcp_with_token(token: str, request: Request):
    return await _serve(request, token)
