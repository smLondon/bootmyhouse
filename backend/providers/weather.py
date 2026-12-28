"""Weather from Open-Meteo (free, no API key). https://open-meteo.com/en/docs"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from ..core.provider import Provider, register

API = "https://api.open-meteo.com/v1/forecast"
WIND_LABELS = {"mph": "mph", "kmh": "km/h", "ms": "m/s", "kn": "kn"}


@register
class Weather(Provider):
    id = "weather"
    refresh = timedelta(minutes=20)

    async def fetch(self) -> dict[str, Any]:
        loc = self.config.location
        wind_unit = self.settings.get("wind_unit", "mph")
        params = {
            "latitude": loc["lat"],
            "longitude": loc["lon"],
            "timezone": loc.get("timezone", "auto"),
            "forecast_days": 7,
            # Hourly: the last 6 hours too (the rain measured, to check the rain sensor), and 2 days on
            "past_hours": 6,
            "forecast_hours": 48,
            "wind_speed_unit": wind_unit,
            "temperature_unit": self.settings.get("temperature_unit", "celsius"),
            "current": "temperature_2m,apparent_temperature,weather_code,is_day,"
            "wind_speed_10m,relative_humidity_2m,precipitation",
            "hourly": "temperature_2m,precipitation_probability,weather_code,is_day,precipitation,wind_gusts_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
            "precipitation_probability_max,sunrise,sunset,uv_index_max",
        }
        r = await self.http.get(API, params=params)
        r.raise_for_status()
        raw = r.json()

        cur, hourly, daily = raw["current"], raw["hourly"], raw["daily"]

        # Next 12 hours, starting from the current hour (times are local, no tz suffix).
        now_hour = datetime.fromisoformat(cur["time"]).replace(minute=0)
        hours = []
        recent = []  # the rain (mm) in each of the last 6 hours and this one: rain.py checks its sensor by it
        for i, t in enumerate(hourly["time"]):
            if datetime.fromisoformat(t) <= now_hour:
                recent.append({"time": t, "mm": hourly["precipitation"][i]})
            if datetime.fromisoformat(t) < now_hour:
                continue
            hours.append(
                {
                    "time": t,
                    "temp": round(hourly["temperature_2m"][i]),
                    "pop": hourly["precipitation_probability"][i],
                    "code": hourly["weather_code"][i],
                    "is_day": bool(hourly["is_day"][i]),
                    "gusts": round((hourly.get("wind_gusts_10m") or [0] * (i + 1))[i] or 0),  # in the wind unit (mph)
                }
            )
            if len(hours) == 12:
                break

        days = [
            {
                "date": daily["time"][i],
                "code": daily["weather_code"][i],
                "high": round(daily["temperature_2m_max"][i]),
                "low": round(daily["temperature_2m_min"][i]),
                "pop": daily["precipitation_probability_max"][i],
            }
            for i in range(len(daily["time"]))
        ]

        return {
            "units": {"temp": raw["current_units"]["temperature_2m"], "wind": WIND_LABELS.get(wind_unit, wind_unit)},
            "current": {
                "temp": round(cur["temperature_2m"]),
                "feels_like": round(cur["apparent_temperature"]),
                "code": cur["weather_code"],
                "is_day": bool(cur["is_day"]),
                "wind": round(cur["wind_speed_10m"]),
                "humidity": cur["relative_humidity_2m"],
                "precip": cur.get("precipitation"),  # mm in the last 15 minutes
            },
            "recent_rain": recent,
            "today": {
                "sunrise": daily["sunrise"][0],
                "sunset": daily["sunset"][0],
                "uv": daily["uv_index_max"][0],
            },
            "hourly": hours,
            "daily": days,
        }
