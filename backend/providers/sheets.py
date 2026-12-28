"""A Google Sheet of the house's records, kept up to date by the dashboard:

- Temperatures: a row every 5 minutes with whether the heating is on (the
  boiler firing for the thermostat), what it's set to, the thermostat's
  reading, each room sensor's temperature and humidity, and outside, with whether it's
  raining and the light outside (lux), from the rain sensor (rain.py; added 8 Dec 2026).
- Occupancy: each time someone comes home or goes out (presence.py), who's
  home after it, and whether the house is occupied or empty.
- Dishwasher (each appliance in zigbee.py): each cycle's start, end, length,
  electricity, cost and the tablets left.

Rows are queued on the Pi (data/sheets.json) and sent in a batch every
`flush_minutes` (default 15): a handful of requests rather than one per
reading, and nothing is lost while Google or the internet is unreachable.
The first time, it makes the spreadsheet in your Google Drive ("Family
dashboard log"), with the history already on the Pi: the thermostat
readings and comings and goings since the heating assistant started, and
the appliance cycles so far.

Needs the Google sign-in to include the "drive.file" permission (only the
files the dashboard makes itself) and the Google Sheets API enabled in the
Google Cloud project: see the README.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request

from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.google_auth import SHEETS_SCOPE, access_token, has_scope
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json
from . import heating_model as hm
from .presence import LOG_PATH as PRESENCE_LOG
from .zigbee import CYCLES_LOG

log = logging.getLogger(__name__)

API = "https://sheets.googleapis.com/v4/spreadsheets"
STATE_PATH = DATA_DIR / "sheets.json"  # the spreadsheet's id, the queue, how far each log has been read
SAMPLE_EVERY = 5 * 60
MAX_BATCH = 500  # rows per request
FIXED_COLUMNS = ["Time", "Heating", "Set to", "Mode"]
OCCUPANCY = ["Time", "Person", "Event", "Home now", "House"]
CYCLES = ["Start", "End", "Minutes", "kWh", "Cost (£)", "Tablets left"]

router = APIRouter(prefix="/api/sheets", tags=["sheets"])


def read_lines(path: Path, start: int) -> tuple[list[dict[str, Any]], int]:
    """New entries in an append-only JSON-lines log, from line `start`; and the new line count."""
    if not path.exists():
        return [], start
    lines = path.read_text().splitlines()
    out = []
    for line in lines[start:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out, len(lines)


@register
class Sheets(Provider):
    id = "sheets"
    refresh = timedelta(minutes=5)
    router = router

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.state: dict[str, Any] = load_json(STATE_PATH) or {}
        self.state.setdefault("queue", {"Temperatures": [], "Occupancy": [], "Dishwasher": []})
        self.state.setdefault("read", {})  # log name -> lines already queued
        self.state.setdefault("started_at", time.time())  # live rows from here; older ones come from the logs

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.config.location.get("timezone", "Europe/London"))

    def when(self, t: float) -> str:
        """A time Sheets reads as a date and time."""
        return datetime.fromtimestamp(t, self.tz).strftime("%Y-%m-%d %H:%M:%S")

    def _get(self, pid: str) -> dict[str, Any]:
        return ((self.hub.get(pid) if self.hub else None) or {}).get("data") or {}

    # --- what's recorded ----------------------------------------------------------

    def columns(self) -> list[str]:
        """The Temperatures tab's columns: new rooms are added on the right, so old rows stay lined up."""
        cols = self.state.setdefault("columns", list(FIXED_COLUMNS))
        zone = self.zone()
        wanted = ([f"{zone['name']} °C"] if zone else []) + [
            c for r in self._get("zigbee").get("rooms", []) for c in (f"{r['name']} °C", f"{r['name']} humidity %")
        ] + ["Outside °C"] + (["Raining", "Outside light (lx)"] if self._get("rain") else [])
        for c in wanted:
            if c not in cols:
                cols.append(c)
        return cols

    def zone(self) -> dict[str, Any] | None:
        zones = [z for z in self._get("hive").get("zones", []) if z.get("online")]
        return zones[0] if zones else None

    def sample(self, now: float) -> None:
        cols = self.columns()
        row: dict[str, Any] = {"Time": self.when(now)}
        zone = self.zone()
        if zone:
            row.update({"Heating": "On" if zone.get("heating") else "Off", "Set to": zone.get("target"), "Mode": zone.get("mode"), f"{zone['name']} °C": zone.get("current")})
        for r in self._get("zigbee").get("rooms", []):
            if not r.get("stale"):
                row[f"{r['name']} °C"] = r.get("temperature")
                row[f"{r['name']} humidity %"] = r.get("humidity")
        row["Outside °C"] = (self._get("weather").get("current") or {}).get("temp")
        rain = self._get("rain")
        if rain and (rain.get("sensor") or {}).get("known"):
            row["Raining"] = "Yes" if rain.get("raining") else "No"
        if rain and rain.get("light"):
            row["Outside light (lx)"] = rain["light"]["lux"]
        self.state["queue"]["Temperatures"].append([row.get(c) for c in cols])
        self.state["last_sample"] = now

    def occupancy(self) -> None:
        names = {m["id"]: m["name"] for m in (self.hub.providers["presence"].members() if self.hub and "presence" in self.hub.providers else [])}
        home = set(self.state.get("home", []))
        events, n = read_lines(PRESENCE_LOG, self.state["read"].get("presence", 0))
        for e in events:
            who = names.get(e.get("person"), e.get("person"))
            (home.add if e.get("event") == "arrived" else home.discard)(who)
            self.state["queue"]["Occupancy"].append(
                [self.when(e["t"]), who, "Came home" if e.get("event") == "arrived" else "Went out", ", ".join(sorted(home)) or "Nobody", "Occupied" if home else "Empty"]
            )
        self.state["home"], self.state["read"]["presence"] = sorted(home), n

    def cycles(self) -> None:
        cycles, n = read_lines(CYCLES_LOG, self.state["read"].get("cycles", 0))
        for c in cycles:
            tab = c.get("appliance", "Dishwasher")
            self.state["queue"].setdefault(tab, []).append(
                [
                    self.when(c["start"]),
                    self.when(c["end"]),
                    c.get("minutes"),
                    c.get("kwh"),
                    round(c["pence"] / 100, 2) if c.get("pence") is not None else None,
                    c.get("tablets_left"),
                ]
            )
        self.state["read"]["cycles"] = n

    def backfill(self) -> None:
        """Once, when the sheet's made: the thermostat readings the heating
        assistant kept before this started, ahead of the rows queued since."""
        cols, zone = self.columns(), self.zone()
        name = f"{zone['name']} °C" if zone else None
        rows = []
        for s in hm.read_samples(0):
            if s["t"] >= self.state["started_at"]:
                break
            row = {"Time": self.when(s["t"]), "Heating": "On" if s.get("on") else "Off", "Set to": s.get("target"), "Mode": s.get("mode"), "Outside °C": s.get("out")}
            if name:
                row[name] = s.get("in")
            rows.append([row.get(c) for c in cols])
        self.state["queue"]["Temperatures"][:0] = rows

    # --- Google Sheets ----------------------------------------------------------------

    async def call(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        token = await access_token(self.http)
        r = await self.http.request(method, API + path, headers={"Authorization": f"Bearer {token}"}, timeout=60, **kw)
        if r.status_code == 403 and "SERVICE_DISABLED" in r.text:
            raise RuntimeError("Turn on the Google Sheets API in your Google Cloud project (see README)")
        if not r.is_success:
            raise RuntimeError(f"Google Sheets said {r.status_code}: {r.text[:300]}")
        return r.json()

    def tabs(self) -> list[str]:
        appliances = self.hub.providers["zigbee"].appliances() if self.hub and "zigbee" in self.hub.providers else []
        return ["Temperatures", "Occupancy", *[a["name"] for a in appliances]]

    def header(self, tab: str) -> list[str]:
        return self.columns() if tab == "Temperatures" else OCCUPANCY if tab == "Occupancy" else CYCLES

    async def create(self) -> None:
        tabs = self.tabs()
        body = {
            "properties": {"title": self.settings.get("title", "Family dashboard log"), "locale": "en_GB", "timeZone": str(self.tz)},
            "sheets": [{"properties": {"title": t, "gridProperties": {"frozenRowCount": 1}}} for t in tabs],
        }
        sheet = await self.call("POST", "", json=body)
        self.state.update(id=sheet["spreadsheetId"], url=sheet["spreadsheetUrl"], tabs=tabs, headers={})
        # Bold headers.
        await self.call(
            "POST",
            f"/{sheet['spreadsheetId']}:batchUpdate",
            json={
                "requests": [
                    {
                        "repeatCell": {
                            "range": {"sheetId": s["properties"]["sheetId"], "startRowIndex": 0, "endRowIndex": 1},
                            "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                            "fields": "userEnteredFormat.textFormat.bold",
                        }
                    }
                    for s in sheet["sheets"]
                ]
            },
        )
        log.info("sheets: made %s", sheet["spreadsheetUrl"])
        self.backfill()

    async def add_tabs(self) -> None:
        """Tabs for appliances added since the sheet was made (the washing machine, 17 Nov)."""
        missing = [t for t in self.tabs() if t not in self.state.get("tabs", [])]
        if not missing:
            return
        r = await self.call(
            "POST",
            f"/{self.state['id']}:batchUpdate",
            json={"requests": [{"addSheet": {"properties": {"title": t, "gridProperties": {"frozenRowCount": 1}}}} for t in missing]},
        )
        ids = [rep["addSheet"]["properties"]["sheetId"] for rep in r.get("replies", []) if "addSheet" in rep]
        if ids:
            await self.call(
                "POST",
                f"/{self.state['id']}:batchUpdate",
                json={
                    "requests": [
                        {
                            "repeatCell": {
                                "range": {"sheetId": i, "startRowIndex": 0, "endRowIndex": 1},
                                "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                                "fields": "userEnteredFormat.textFormat.bold",
                            }
                        }
                        for i in ids
                    ]
                },
            )
        self.state["tabs"] = [*self.state.get("tabs", []), *missing]
        save_private_json(STATE_PATH, self.state)
        log.info("sheets: added tabs %s", ", ".join(missing))

    async def flush(self) -> None:
        sid = self.state["id"]
        await self.add_tabs()
        for tab in self.state.get("tabs", []):
            if tab not in self.state["queue"]:
                continue
            header = self.header(tab)
            if self.state["headers"].get(tab) != header:
                await self.call("PUT", f"/{sid}/values/{tab}!A1", params={"valueInputOption": "RAW"}, json={"values": [header]})
                self.state["headers"][tab] = header
            rows = self.state["queue"][tab]
            while rows:
                batch = rows[:MAX_BATCH]
                await self.call(
                    "POST",
                    f"/{sid}/values/{tab}!A1:append",
                    params={"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS"},
                    json={"values": [["" if v is None else v for v in r] for r in batch]},
                )
                del rows[: len(batch)]
                save_private_json(STATE_PATH, self.state)  # sent rows never go twice
        self.state["flushed_at"] = time.time()

    async def fetch(self) -> dict[str, Any]:
        now = time.time()
        if now - self.state.get("last_sample", 0) >= SAMPLE_EVERY - 30:
            self.sample(now)
        self.occupancy()
        self.cycles()
        save_private_json(STATE_PATH, self.state)

        error = None
        due = now - self.state.get("flushed_at", 0) >= float(self.settings.get("flush_minutes", 15)) * 60
        if due:
            try:
                if not has_scope(SHEETS_SCOPE):
                    raise RuntimeError("The Google sign-in needs the Sheets permission: run  .venv/bin/python -m backend.tools.google_auth")
                if not self.state.get("id"):
                    await self.create()
                await self.flush()
            except Exception as e:
                error = str(e)
                self.state["error"] = {"at": now, "text": error}
                log.warning("sheets: couldn't send the rows (they'll go next time): %s", e)
            else:
                self.state.pop("error", None)
            save_private_json(STATE_PATH, self.state)
        return {
            "made": bool(self.state.get("id")),
            "flushed_at": self.state.get("flushed_at"),
            "queued": {k: len(v) for k, v in self.state["queue"].items()},
            "error": self.state.get("error"),
        }


@router.get("", dependencies=admin)
def sheet_link(request: Request):
    s = request.app.state.hub.providers.get("sheets")
    if s is None:
        raise HTTPException(404, "The Google Sheets log isn't enabled in config.yaml")
    return {"url": s.state.get("url")}


@router.post("/send", dependencies=admin)
async def send_now(request: Request):
    """Send what's queued now rather than at the next batch."""
    s = request.app.state.hub.providers.get("sheets")
    if s is None:
        raise HTTPException(404, "The Google Sheets log isn't enabled in config.yaml")
    s.state["flushed_at"] = 0
    entry = await request.app.state.hub.refresh_now("sheets")
    data = entry.get("data") or {}
    if data.get("error") and data["error"]["at"] > time.time() - 60:
        raise HTTPException(502, data["error"]["text"])
    return {"ok": True, "url": s.state.get("url")}
