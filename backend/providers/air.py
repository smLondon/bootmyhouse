"""London's air quality forecast from the TfL API (api.tfl.gov.uk/AirQuality, from londonair.org.uk;
no key needed). For the DOS dashboard's stream: providers/stream.py says the day's band at 07:00,
and again whenever it rises above "Low" or falls back.

Config (config.yaml, under providers:):
    air: {}
"""

from __future__ import annotations

import html
import re
from datetime import timedelta
from typing import Any

from ..core.provider import Provider, register

URL = "https://api.tfl.gov.uk/AirQuality"
UA = {"User-Agent": "home-dashboard/1.0"}


def plain(s: str | None) -> str:
    s = html.unescape(html.unescape(s or ""))
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s)).strip()


@register
class Air(Provider):
    id = "air"
    refresh = timedelta(hours=1)

    async def fetch(self) -> dict[str, Any]:
        r = await self.http.get(URL, headers=UA, timeout=20)
        r.raise_for_status()
        out = {}
        for f in r.json().get("currentForecast") or []:
            text = plain(f.get("forecastText"))
            out[(f.get("forecastType") or "").lower()] = {
                "band": f.get("forecastBand"),
                "summary": plain(f.get("forecastSummary")),
                "text": re.split(r"(?<=[.!])\s", text)[0] if text else "",
                "pollutants": {k: f.get(k + "Band") for k in ("nO2", "o3", "pM10", "pM25", "sO2")},
            }
        return out
