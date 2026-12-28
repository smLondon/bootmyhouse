"""The local police neighbourhood, for the DOS dashboard's stream (core/stream.py), from the UK
Police data API (data.police.uk, no key).

Only the neighbourhoods are asked about, never a point: it was found once from the home's position
rounded to about 1 km, and its code is in config.yaml. Crimes are asked for within the
neighbourhood's own (public) boundary.

    crimes        when a new month is published (usually two months behind): how many, the
                  commonest kinds, burglaries, against the month before, and the streets with most
    events        the neighbourhood team's events (street meetings and such), the day before and
                  on the day
    priorities    a new priority the team has set

Kept in data/police.json (the boundary, the last month said, what's been said).

Config (config.yaml, under providers:):
    police:
      force: metropolitan
      neighbourhoods: [E05000000]   # the ward codes, found from the home's rough position
"""

from __future__ import annotations

import asyncio
import html
import re
import time
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ..core import stream
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

API = "https://data.police.uk/api"
UA = {"User-Agent": "home-dashboard/1.0"}
STATE_PATH = DATA_DIR / "police.json"
WORDS = {"anti-social-behaviour": "anti-social behaviour", "violent-crime": "violence", "vehicle-crime": "vehicle crime",
         "other-theft": "theft", "theft-from-the-person": "theft from the person", "public-order": "public order",
         "criminal-damage-arson": "criminal damage", "bicycle-theft": "bike theft", "possession-of-weapons": "weapons",
         "other-crime": "other"}


def plain(s: str | None) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


@register
class Police(Provider):
    id = "police"
    refresh = timedelta(hours=6)

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.state: dict[str, Any] = load_json(STATE_PATH) or {}
        self.state.setdefault("said", {})

    async def get(self, path: str) -> Any:
        r = await self.http.get(f"{API}/{path}", headers=UA, timeout=30)
        r.raise_for_status()
        return r.json()

    def once(self, key: str, kind: str, text: str, level: str = "info") -> None:
        if key not in self.state["said"]:
            self.state["said"][key] = time.time()
            stream.add(kind, text, level)

    async def fetch(self) -> dict[str, Any]:
        tz = ZoneInfo(self.config.location.get("timezone", "Europe/London"))
        force = self.settings.get("force", "metropolitan")
        codes = self.settings.get("neighbourhoods") or [self.settings["neighbourhood"]]
        areas = self.state.setdefault("areas", {})
        if "for" in self.state:  # (kept for one neighbourhood before: carried over)
            old = self.state.pop("for").split("/")[-1]
            areas[old] = {k: self.state.pop(k) for k in ("name", "poly", "month", "summary") if k in self.state}
        month = (await self.get("crime-last-updated"))["date"][:7]
        out = []
        for code in codes:
            a = areas.setdefault(code, {})
            out.append(await self.area(f"{force}/{code}", a, month, tz))
        for code in list(areas):
            if code not in codes:
                del areas[code]
        cut = time.time() - 90 * 86400
        self.state["said"] = {k: v for k, v in self.state["said"].items() if v >= cut}
        save_private_json(STATE_PATH, self.state)
        return {"month": month, "neighbourhoods": out}

    async def area(self, where: str, a: dict[str, Any], month: str, tz: ZoneInfo) -> dict[str, Any]:
        first = "month" not in a
        if "poly" not in a:
            info = await self.get(where)
            pts = await self.get(f"{where}/boundary")
            a.update(name=info.get("name") or where, poly=":".join(f"{p['latitude']},{p['longitude']}" for p in pts))
        name = a["name"]
        if month != a.get("month"):
            now_c = await self.crimes(month, a["poly"])
            prev = (date.fromisoformat(month + "-01") - timedelta(days=1)).strftime("%Y-%m")
            was_c = await self.crimes(prev, a["poly"])
            kinds = Counter(c["category"] for c in now_c)
            top = ", ".join(f"{n} {WORDS.get(k, k.replace('-', ' '))}" for k, n in kinds.most_common(3))
            burg = kinds.get("burglary", 0)
            streets = Counter(re.sub(r"^On or near ", "", c["location"]["street"]["name"]) for c in now_c
                              if c["category"] != "anti-social-behaviour").most_common(3)
            trend = "up" if len(now_c) > len(was_c) else "down" if len(now_c) < len(was_c) else "the same"
            text = (f"{name}, {datetime.strptime(month, '%Y-%m'):%B}: {len(now_c)} crimes reported ({trend} from {len(was_c)}): {top}"
                    f"; {burg} burglar{'y' if burg == 1 else 'ies'}. Most at or near: {', '.join(s for s, _ in streets)}.")
            stream.add("POLICE", text, "info")  # (the first time too: it's only monthly)
            a.update(month=month, summary=text)

        events = await self.get(f"{where}/events") or []
        today = datetime.now(tz).date()
        for e in events:
            try:
                start = datetime.fromisoformat(e["start_date"])
            except (KeyError, ValueError, TypeError):
                continue
            days = (start.date() - today).days
            if days in (0, 1):
                at = f" at {e['address']}" if e.get("address") else ""
                when = "Today" if days == 0 else "Tomorrow"
                self.once(f"event:{e.get('title')}:{e['start_date']}:{days}", "POLICE",
                          f"{when} {start:%H:%M}: {plain(e.get('title'))}{at} ({name} police team).")

        prios = await self.get(f"{where}/priorities") or []
        for p in prios:
            key = f"prio:{where}:{p.get('issue-date')}:{plain(p.get('issue'))[:40]}"
            if first or key.replace(f"{where}:", "") in self.state["said"]:  # (the old key, before areas)
                self.state["said"].setdefault(key, time.time())
            else:
                self.once(key, "POLICE", f"New {name} police priority: {plain(p.get('issue'))}")
        return {"name": name, "summary": a.get("summary"), "events": len(events),
                "priorities": [plain(p.get("issue")) for p in prios]}

    async def crimes(self, month: str, poly: str) -> list[dict[str, Any]]:
        for wait in (2, 5, 15, 0):  # it answers 429 to a quick second ask: wait and ask again
            r = await self.http.post(f"{API}/crimes-street/all-crime", data={"poly": poly, "date": month},
                                     headers=UA, timeout=60)
            if r.status_code != 429 or not wait:
                break
            await asyncio.sleep(wait)
        r.raise_for_status()
        return r.json()
