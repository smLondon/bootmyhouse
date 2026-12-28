"""Football results, fixtures and league table from football-data.org (v4).

Needs a free API token: register at https://www.football-data.org/client/register
and put FOOTBALL_DATA_TOKEN=... in .env. The free tier covers the Premier
League (PL) and Champions League (CL) at 10 requests/minute.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from ..core.provider import Provider, register

API = "https://api.football-data.org/v4"
LIVE = {"IN_PLAY", "PAUSED", "LIVE"}
DONE = {"FINISHED", "AWARDED"}
NOT_OVER = LIVE | {"SCHEDULED", "TIMED"}
# football-data.org's server keeps copies of its answers, shared between everyone who asks the
# same question, and sometimes hands out one that's hours old (21 Nov 2026: at 22:28, the 12:30
# and 15:00 kick-offs still not started). Asking for a slightly different date range gets a fresh one.
STALE_AFTER = timedelta(hours=3)  # kicked off this long ago and still not over: an old copy


def _team(t: dict[str, Any]) -> dict[str, Any]:
    return {"name": t.get("shortName") or t.get("name") or "TBC", "tla": t.get("tla"), "crest": t.get("crest")}


def _match(m: dict[str, Any]) -> dict[str, Any]:
    ft = (m.get("score") or {}).get("fullTime") or {}
    return {
        "id": m["id"],
        "comp": m["competition"]["code"],
        "utc": m["utcDate"],
        "status": m["status"],
        "minute": m.get("minute"),
        "home": _team(m["homeTeam"]),
        "away": _team(m["awayTeam"]),
        "score": {"home": ft.get("home"), "away": ft.get("away")},
    }


@register
class Football(Provider):
    id = "football"
    refresh = timedelta(minutes=15)

    async def _get(self, path: str, **params: Any) -> dict[str, Any]:
        token = self.settings.get("token")
        if not token:
            raise RuntimeError("No API token: set FOOTBALL_DATA_TOKEN in .env (free from football-data.org)")
        r = await self.http.get(f"{API}{path}", params=params, headers={"X-Auth-Token": token})
        r.raise_for_status()
        return r.json()

    async def fetch(self) -> dict[str, Any]:
        comps: list[str] = self.settings.get("competitions", ["PL", "CL"])
        table_comp: str | None = self.settings.get("table", "PL")
        today = datetime.now(timezone.utc).date()
        window = {
            "dateFrom": (today - timedelta(days=int(self.settings.get("days_back", 7)))).isoformat(),
            "dateTo": (today + timedelta(days=int(self.settings.get("days_ahead", 14)))).isoformat(),
        }

        matches: list[dict[str, Any]] = []
        competitions: dict[str, dict[str, Any]] = {}
        now = datetime.now(timezone.utc)
        for code in comps:  # sequential: the free tier is rate limited
            data = await self._get(f"/competitions/{code}/matches", **window)
            if self.stale(data.get("matches", []), now):
                wider = window | {"dateTo": (today + timedelta(days=int(self.settings.get("days_ahead", 14)) + 1)).isoformat()}
                data = await self._get(f"/competitions/{code}/matches", **wider)
                data["matches"] = [m for m in data.get("matches", []) if m["utcDate"][:10] <= window["dateTo"]]
            c = data.get("competition") or {}
            competitions[code] = {"name": c.get("name", code), "emblem": c.get("emblem")}
            matches += [_match(m) for m in data.get("matches", [])]

        matches.sort(key=lambda m: m["utc"])
        live = [m for m in matches if m["status"] in LIVE]
        results = [m for m in matches if m["status"] in DONE][::-1]
        fixtures = [m for m in matches if m["status"] in ("SCHEDULED", "TIMED")]

        table = None
        if table_comp:
            st = await self._get(f"/competitions/{table_comp}/standings")
            total = next((s for s in st.get("standings", []) if s.get("type") == "TOTAL"), None)
            if total:
                table = {
                    "comp": table_comp,
                    "rows": [
                        {
                            "pos": r["position"],
                            "team": _team(r["team"]),
                            "played": r["playedGames"],
                            "gd": r["goalDifference"],
                            "points": r["points"],
                        }
                        for r in total["table"]
                    ],
                }

        return {
            "competitions": competitions,
            "favourites": self.settings.get("favourite_teams", []),
            "live": live,
            "results": results[: int(self.settings.get("max_results", 10))],
            "fixtures": fixtures[: int(self.settings.get("max_fixtures", 10))],
            "table": table,
        }

    @staticmethod
    def stale(matches: list[dict[str, Any]], now: datetime) -> bool:
        return any(
            m.get("status") in NOT_OVER and now - datetime.fromisoformat(m["utcDate"].replace("Z", "+00:00")) > STALE_AFTER
            for m in matches
        )

    def next_refresh(self, data: dict[str, Any]) -> timedelta:
        # Poll every minute while a match is on or about to start (3 requests
        # per poll, well inside the free tier's 10/minute).
        if data.get("live"):
            return timedelta(minutes=1)
        now = datetime.now(timezone.utc)
        for m in data.get("fixtures", []):
            kickoff = datetime.fromisoformat(m["utc"].replace("Z", "+00:00"))
            # The lower bound stops a match stuck in "TIMED" (e.g. postponed late) polling forever.
            if now - timedelta(hours=3) <= kickoff <= now + timedelta(minutes=10):
                return timedelta(minutes=1)
        return self.refresh
