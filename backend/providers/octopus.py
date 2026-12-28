"""Octopus Energy: daily electricity and gas use, and what it cost.

Uses the Octopus REST API with your personal API key (octopus.energy >
Account > Personal details > API access) and account number (A-1234ABCD).
Smart meter readings reach Octopus a day or so late, so the newest full day
is usually yesterday.

Cost per half-hour is the reading times the unit rate in force then (so
Agile, Go and Tracker prices work too), plus the daily standing charge.
Economy 7 style two-rate tariffs show usage only, as the API doesn't say
which readings fall in the night period.
"""

from __future__ import annotations

import bisect
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from ..core.provider import Provider, register

log = logging.getLogger(__name__)

API = "https://api.octopus.energy/v1"
# Gas meters (SMETS2) report cubic metres. kWh = m³ × volume correction × calorific value ÷ 3.6.
VOLUME_CORRECTION = 1.02264
DEFAULT_CALORIFIC_VALUE = 39.5
FUELS = {"electricity": ("electricity_meter_points", "mpan"), "gas": ("gas_meter_points", "mprn")}


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def current_agreements(agreements: list[dict[str, Any]], start: datetime) -> list[dict[str, Any]]:
    """The agreements (tariffs) in force at any point since `start`."""
    out = []
    for a in agreements:
        to = _dt(a.get("valid_to"))
        if to is None or to > start:
            out.append(a)
    return sorted(out, key=lambda a: a.get("valid_from") or "")


def product_code(tariff_code: str) -> str:
    """E-1R-VAR-22-11-01-C -> VAR-22-11-01."""
    return "-".join(tariff_code.split("-")[2:-1])


def single_rate(tariff_code: str) -> bool:
    return tariff_code.split("-")[1] == "1R"


class Rates:
    """Prices over time (pence inc. VAT), looked up by moment."""

    def __init__(self, rows: list[dict[str, Any]], payment: str):
        # Fixed tariffs list a price per payment method; time-of-use ones have none.
        rows = [r for r in rows if r.get("payment_method") in (None, payment)]
        rows.sort(key=lambda r: r["valid_from"])
        self._from = [_dt(r["valid_from"]) for r in rows]
        self._rows = rows

    def at(self, t: datetime) -> float | None:
        i = bisect.bisect_right(self._from, t) - 1
        if i < 0:
            return None
        to = _dt(self._rows[i].get("valid_to"))
        return self._rows[i]["value_inc_vat"] if to is None or t < to else None


def _clip(rows: list[dict[str, Any]], agreement: dict[str, Any]) -> list[dict[str, Any]]:
    """Limit prices to the agreement's dates, so after a tariff switch the old
    tariff's prices stop applying."""
    lo, hi = _dt(agreement.get("valid_from")), _dt(agreement.get("valid_to"))
    out = []
    for r in rows:
        frm, to = _dt(r["valid_from"]), _dt(r.get("valid_to"))
        if lo and (to is None or to > lo) and frm < lo:
            frm = lo
        if hi and (to is None or to > hi):
            to = hi
        if to is not None and frm is not None and to <= frm:
            continue
        out.append({**r, "valid_from": frm.isoformat() if frm else None, "valid_to": to.isoformat() if to else None})
    return out


def daily(
    readings: list[dict[str, Any]],
    unit: Rates | None,
    standing: Rates | None,
    tz: ZoneInfo,
    to_kwh: float = 1.0,
) -> list[dict[str, Any]]:
    """Half-hourly readings -> one entry per local day: kWh, cost (pence), and
    whether the day's readings are all in."""
    days: dict[date, dict[str, Any]] = {}
    for r in readings:
        start, end = _dt(r["interval_start"]), _dt(r["interval_end"])
        assert start and end
        day = start.astimezone(tz).date()
        d = days.setdefault(day, {"kwh": 0.0, "cost": 0.0, "seconds": 0, "priced": True})
        kwh = r["consumption"] * to_kwh
        d["kwh"] += kwh
        d["seconds"] += (end - start).total_seconds()
        price = unit.at(start) if unit else None
        if price is None:
            d["priced"] = False
        else:
            d["cost"] += kwh * price

    out = []
    for day in sorted(days):
        d = days[day]
        midnight = datetime.combine(day, datetime.min.time(), tz)
        length = (datetime.combine(day + timedelta(days=1), datetime.min.time(), tz) - midnight).total_seconds()
        charge = standing.at(midnight.astimezone(timezone.utc)) if standing else None
        priced = d["priced"] and charge is not None
        out.append(
            {
                "date": day.isoformat(),
                "kwh": round(d["kwh"], 2),
                "cost": round(d["cost"] + charge, 1) if priced else None,
                "complete": d["seconds"] >= length,
            }
        )
    return out


@register
class Octopus(Provider):
    id = "octopus"
    refresh = timedelta(hours=1)  # meter readings arrive in daily batches

    async def get(self, path: str, params: dict[str, Any] | None = None, auth: bool = False) -> dict[str, Any]:
        r = await self.http.get(
            path if path.startswith("http") else API + path,
            params=params,
            auth=(self.settings["api_key"], "") if auth else None,
        )
        if r.status_code == 401:
            raise RuntimeError("Octopus rejected the API key: check OCTOPUS_API_KEY in .env")
        r.raise_for_status()
        return r.json()

    async def get_all(self, path: str, params: dict[str, Any], auth: bool = False) -> list[dict[str, Any]]:
        """Every page of a paginated list."""
        page = await self.get(path, {**params, "page_size": 1500}, auth)
        rows = page["results"]
        while page.get("next"):
            page = await self.get(page["next"], auth=auth)
            rows += page["results"]
        return rows

    async def fetch(self) -> dict[str, Any]:
        if not self.settings.get("api_key") or not self.settings.get("account"):
            raise RuntimeError("Set OCTOPUS_API_KEY and OCTOPUS_ACCOUNT in .env")
        tz = ZoneInfo(self.config.location.get("timezone", "Europe/London"))
        today = datetime.now(tz).date()
        # The month so far, and at least the last 31 days (the phone's 30-day stats).
        first = min(today.replace(day=1), today - timedelta(days=31))
        start = datetime.combine(first, datetime.min.time(), tz)
        now = datetime.now(timezone.utc)
        payment = self.settings.get("payment", "DIRECT_DEBIT").upper()

        account = await self.get(f"/accounts/{self.settings['account']}/", auth=True)
        props = [p for p in account.get("properties", []) if not p.get("moved_out_at")]
        if not props:
            raise RuntimeError("No current property on this Octopus account")

        fuels = []
        for fuel, (key, id_field) in FUELS.items():
            points = [m for m in props[0].get(key, []) if not m.get("is_export")]
            if not points:
                continue
            point = points[0]
            agreements = current_agreements(point.get("agreements", []), start)
            readings = await self._readings(fuel, point[id_field], point.get("meters", []), start)

            unit = standing = None
            tariff = None
            if agreements:
                tariff = agreements[-1]["tariff_code"]
                unit, standing = await self._rates(fuel, agreements, start, payment)
            to_kwh = 1.0
            if fuel == "gas" and self.settings.get("gas_unit", "m3") == "m3":
                cv = float(self.settings.get("calorific_value", DEFAULT_CALORIFIC_VALUE))
                to_kwh = VOLUME_CORRECTION * cv / 3.6

            name = None
            if tariff:
                product = await self.get(f"/products/{product_code(tariff)}/")
                name = product.get("display_name")
            fuels.append(
                {
                    "fuel": fuel,
                    "tariff": name,
                    "unit_rate": unit.at(now) if unit else None,
                    "standing_charge": standing.at(now) if standing else None,
                    "days": daily(readings, unit, standing, tz, to_kwh),
                }
            )
        if not fuels:
            raise RuntimeError("No meters found on this Octopus account")
        return {"fuels": fuels}

    async def _readings(self, fuel: str, point_id: str, meters: list[dict[str, Any]], start: datetime):
        """Half-hourly readings since `start`. A meter point can list old,
        replaced meters too: use the first one with readings."""
        for meter in reversed(meters):
            rows = await self.get_all(
                f"/{fuel}-meter-points/{point_id}/meters/{meter['serial_number']}/consumption/",
                {"period_from": start.isoformat(), "order_by": "period"},
                auth=True,
            )
            if rows:
                return rows
        return []

    async def _rates(self, fuel: str, agreements: list[dict[str, Any]], start: datetime, payment: str):
        unit_rows: list[dict[str, Any]] = []
        standing_rows: list[dict[str, Any]] = []
        priced = True
        for a in agreements:
            code = a["tariff_code"]
            base = f"/products/{product_code(code)}/{fuel}-tariffs/{code}"
            frm = max(start, _dt(a.get("valid_from")) or start).isoformat()
            params = {"period_from": frm}
            if a.get("valid_to"):
                params["period_to"] = a["valid_to"]
            standing_rows += _clip(await self.get_all(f"{base}/standing-charges/", params), a)
            if single_rate(code):
                unit_rows += _clip(await self.get_all(f"{base}/standard-unit-rates/", params), a)
            else:
                priced = False
        return (Rates(unit_rows, payment) if priced else None), Rates(standing_rows, payment)
