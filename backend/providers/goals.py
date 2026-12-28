"""Arsenal's goals as they go in: the wall screens show a "GOAL!" card, the office speaker plays a
fanfare and says who scored, and the girls' room display shows it too. At the final whistle the
speaker says the result.

The scores come from ESPN's public scores feed (site.api.espn.com: no key, no official promises),
not football-data.org: that one's free plan gives scores late, and has no FA Cup or League Cup. The
Football screen still uses football-data.org.

How: every half hour the team's next match is looked up. From 10 minutes before kick-off the match
itself is asked every 15 seconds, until it's over. A goal is the team's score going up; the scorer
and the minute come from the match's list of goals (sometimes a few seconds behind the score: then
it's announced without them). The other side's goals, and goals taken off by VAR, only change the
score kept here. Scores are kept in data/goals.json, so a restart mid-match doesn't announce the
goals again.

    goals:            (config.yaml, under providers:)
      team: Arsenal
      team_id: "359"  # ESPN's id for the team

    GET  /api/providers/goals  the next or current match, and the latest goal (for 2 minutes)
    POST /api/goals/test       (admin) a pretend goal (or {"kind": "fulltime"}), to check the
                               screens and the speaker: "Test goal" on the screens

The goal goes out as an interrupt ({"screen": "goal", ...}: the Svelte screens) and as a
"football" event (the speaker: {"kind": "goal" | "fulltime", "text": ...}); the iPad and the girls'
room display ask for it (GET /api/phone, /api/kidsroom).
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from ..core import logbook
from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer"
STATE = DATA_DIR / "goals.json"
LOOK_AHEAD = timedelta(minutes=30)  # the next match looked up this often
LIVE_POLL = timedelta(seconds=15)  # the match asked this often while it's on
BEFORE = timedelta(minutes=10)  # from this long before kick-off
GIVE_UP = timedelta(hours=5)  # a match still not over this long after kick-off: stop watching
SHOW_FOR = 120  # seconds a goal stays in the data (the iPad and the girls' display ask every 10-60 s)
SCREEN_S = 30  # the Svelte screens' "GOAL!" card


def ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def minute_words(clock: str) -> str:
    """ESPN's "49'" or "45'+4'" as words: "in the 49th minute", "in first-half stoppage time"."""
    m = re.match(r"(\d+)'?(?:\+(\d+))?", clock or "")
    if not m:
        return ""
    base = int(m.group(1))
    if m.group(2):
        return {45: "in first-half stoppage time", 90: "in stoppage time", 105: "in extra-time stoppage time", 120: "in stoppage time"}.get(base, f"in the {ordinal(base)} minute")
    return f"in the {ordinal(base)} minute"


def parse(ev: dict[str, Any], team_id: str) -> dict[str, Any] | None:
    """One ESPN event as {state, us, them, home, away, clock, scorers (ours, in order)}."""
    c = (ev.get("competitions") or [{}])[0]
    teams = c.get("competitors") or []
    us = next((x for x in teams if str((x.get("team") or {}).get("id")) == team_id), None)
    them = next((x for x in teams if x is not us), None)
    if not us or not them:
        return None
    status = c.get("status") or ev.get("status") or {}
    kind = status.get("type") or {}

    def side(x: dict[str, Any]) -> dict[str, Any]:
        t = x.get("team") or {}
        raw = x.get("score")
        raw = raw.get("value") if isinstance(raw, dict) else raw
        try:
            score = int(float(raw or 0))
        except (TypeError, ValueError):
            score = 0
        return {"name": t.get("shortDisplayName") or t.get("displayName") or "?", "full": t.get("displayName") or t.get("shortDisplayName") or "?",
                "logo": t.get("logo"), "score": score, "home": x.get("homeAway") == "home"}

    ours = []
    for d in c.get("details") or []:
        if not d.get("scoringPlay") or d.get("shootout"):
            continue
        by_us = str((d.get("team") or {}).get("id")) == team_id
        if by_us or d.get("ownGoal"):  # an own goal: listed under either side, so checked below
            who = (d.get("athletesInvolved") or [{}])[0]
            ours.append({
                "by_us": by_us,
                "name": who.get("displayName") or "",
                "short": (who.get("shortName") or who.get("displayName") or "").split(". ")[-1],
                "minute": (d.get("clock") or {}).get("displayValue") or "",
                "penalty": bool(d.get("penaltyKick")),
                "own_goal": bool(d.get("ownGoal")),
            })
    a, b = side(us), side(them)
    # Own goals: keep the ones that count for us. If there are more listed than our score allows,
    # the feed lists own goals under the side that scored them: drop those by our own players.
    if len(ours) > a["score"]:
        ours = [g for g in ours if not (g["own_goal"] and g["by_us"])]
    return {
        "state": kind.get("state"),  # pre, in, post
        "completed": bool(kind.get("completed")),
        "detail": kind.get("shortDetail") or kind.get("detail") or "",
        "clock": status.get("displayClock") or "",
        "us": a,
        "them": b,
        "home": a if a["home"] else b,
        "away": b if a["home"] else a,
        "scorers": ours,
    }


router = APIRouter()


@register
class Goals(Provider):
    id = "goals"
    refresh = LOOK_AHEAD
    router = router

    def __init__(self, *a: Any, **kw: Any):
        super().__init__(*a, **kw)
        self.state: dict[str, Any] = load_json(STATE) or {}
        self.state.setdefault("matches", {})  # ESPN event id -> what we've seen of it
        self.looked_at = 0.0  # when the next match was last looked up
        self.latest: dict[str, Any] | None = self.state.get("latest")  # the latest goal

    @property
    def team(self) -> str:
        return str(self.settings.get("team") or "Arsenal")

    @property
    def team_id(self) -> str:
        return str(self.settings.get("team_id") or "359")

    def save(self) -> None:
        self.state["latest"] = self.latest
        save_private_json(STATE, self.state)

    async def _get(self, url: str) -> dict[str, Any]:
        r = await self.http.get(url, timeout=10)
        r.raise_for_status()
        return r.json()

    async def look_ahead(self) -> None:
        """The team's next match (or the one on now) into state["matches"]."""
        data = await self._get(f"{ESPN}/all/teams/{self.team_id}")
        for ev in (data.get("team") or {}).get("nextEvent") or []:
            eid, slug = str(ev.get("id")), ((ev.get("league") or {}).get("slug") or "")
            if not eid or not slug:
                continue
            m = self.state["matches"].setdefault(eid, {"slug": slug, "utc": ev.get("date"), "name": ev.get("name")})
            m["utc"] = ev.get("date") or m["utc"]  # kick-offs move
            m["comp"] = (ev.get("league") or {}).get("abbreviation") or (ev.get("league") or {}).get("name")
        self.looked_at = time.time()
        # Matches long gone: forgotten.
        cutoff = datetime.now().astimezone() - timedelta(days=3)
        for eid, m in list(self.state["matches"].items()):
            if self.kickoff(m) < cutoff:
                del self.state["matches"][eid]

    @staticmethod
    def kickoff(m: dict[str, Any]) -> datetime:
        return datetime.fromisoformat(str(m.get("utc") or "1970-01-01T00:00Z").replace("Z", "+00:00"))

    def watching(self, m: dict[str, Any], now: datetime) -> bool:
        k = self.kickoff(m)
        return not m.get("over") and k - BEFORE <= now <= k + GIVE_UP

    async def fetch(self) -> dict[str, Any]:
        now = datetime.now().astimezone()
        if time.time() - self.looked_at >= LOOK_AHEAD.total_seconds() or not self.state["matches"]:
            await self.look_ahead()
        shown: dict[str, Any] | None = None
        for eid, m in sorted(self.state["matches"].items(), key=lambda kv: self.kickoff(kv[1])):
            if self.watching(m, now):
                ev = await self._get(f"{ESPN}/{m['slug']}/scoreboard/{eid}")
                p = parse(ev, self.team_id)
                if p:
                    self.check(eid, m, p, ev)
                    shown = shown or {"id": eid, **p, "utc": m["utc"], "comp": m.get("comp")}
            elif not m.get("over") and self.kickoff(m) > now and not shown:
                shown = {"id": eid, "state": "pre", "utc": m["utc"], "name": m.get("name")}
        self.save()
        latest = self.latest if self.latest and time.time() - self.latest["at"] < SHOW_FOR else None
        return {"team": self.team, "match": shown, "live": bool(shown and shown.get("state") == "in"), "goal": latest}

    def check(self, eid: str, m: dict[str, Any], p: dict[str, Any], ev: dict[str, Any]) -> None:
        """A new goal of ours, or the final whistle: told to the screens and the speaker."""
        ours, theirs = p["us"]["score"], p["them"]["score"]
        if "ours" not in m:  # first look: whatever's happened so far isn't news
            m["ours"], m["theirs"] = ours, theirs
            m["live_seen"] = p["state"] == "in"
            if p["state"] == "post":
                m["over"] = True
            return
        if p["state"] == "in":
            m["live_seen"] = True
        if ours > m["ours"]:
            self.goal(eid, p, ours)
        elif ours < m["ours"]:
            log.info("goals: %s's score went down %d -> %d (taken off by VAR?)", self.team, m["ours"], ours)
        m["ours"], m["theirs"] = ours, theirs
        if p["state"] == "post" or p["completed"]:
            m["over"] = True
            if m.get("live_seen"):
                self.full_time(p)

    def score_words(self, p: dict[str, Any]) -> str:
        h, a = p["home"], p["away"]
        return f"{h['full']} {h['score']}, {a['full']} {a['score']}"

    def goal(self, eid: str, p: dict[str, Any], ours: int, record: bool = True) -> None:
        g = p["scorers"][ours - 1] if len(p["scorers"]) >= ours else None
        words = [f"Goal for {self.team}!"]
        if g and g["name"]:
            how = f"An own goal by {g['name']}" if g["own_goal"] else g["name"] + (", from the penalty spot" if g["penalty"] else "")
            when = minute_words(g["minute"])
            words.append(f"{how}{', ' + when if when else ''}.")
        words.append(f"{self.score_words(p)}.")
        text = " ".join(words)
        h, a = p["home"], p["away"]
        self.latest = {
            "id": f"{eid}-{ours}",
            "at": time.time(),
            "team": self.team,
            "scorer": (("OG " if g["own_goal"] else "") + g["short"]) if g and g["short"] else None,
            "scorer_full": g["name"] if g else None,
            "minute": g["minute"] if g else (p["clock"] or None),
            "penalty": bool(g and g["penalty"]),
            "own_goal": bool(g and g["own_goal"]),
            "home": {"name": h["name"], "score": h["score"], "logo": h["logo"], "ours": h is p["us"]},
            "away": {"name": a["name"], "score": a["score"], "logo": a["logo"], "ours": a is p["us"]},
            "text": text,
        }
        log.info("goals: %s", text)
        if record:
            logbook.record("football", text, "football")
        self.events.publish("interrupt", {"screen": "goal", "seconds": SCREEN_S, "options": self.latest})
        self.events.publish("football", {"kind": "goal", "text": text, "id": self.latest["id"]})

    def full_time(self, p: dict[str, Any], record: bool = True) -> None:
        us, them = p["us"]["score"], p["them"]["score"]
        result = f"{self.team} win." if us > them else "It's a draw." if us == them else f"{self.team} lose."
        text = f"Full time: {self.score_words(p)}. {result}"
        log.info("goals: %s", text)
        if record:
            logbook.record("football", text, "football")
        self.events.publish("football", {"kind": "fulltime", "text": text})

    def next_refresh(self, data: dict[str, Any]) -> timedelta:
        now = datetime.now().astimezone()
        soonest = LOOK_AHEAD
        for m in self.state["matches"].values():
            if m.get("over"):
                continue
            if self.watching(m, now):
                return LIVE_POLL
            until = self.kickoff(m) - BEFORE - now
            if timedelta(0) < until < soonest:
                soonest = until
        return soonest


class Test(BaseModel):
    kind: str = "goal"  # or "fulltime"


@router.post("/api/goals/test", dependencies=admin)
async def test(body: Test, request: Request):
    """A pretend goal: Arsenal 2, Test United 1, Bukayo Saka in the 23rd minute (not in the logbook)."""
    g: Goals = request.app.state.hub.providers["goals"]
    us = {"name": g.team, "full": g.team, "logo": "https://a.espncdn.com/i/teamlogos/soccer/500/359.png", "score": 2, "home": True}
    them = {"name": "Test Utd", "full": "Test United", "logo": None, "score": 1, "home": False}
    p = {"state": "in", "completed": False, "clock": "23'", "us": us, "them": them, "home": us, "away": them,
         "scorers": [{"by_us": True, "name": "Gabriel Jesus", "short": "Jesus", "minute": "8'", "penalty": False, "own_goal": False},
                     {"by_us": True, "name": "Bukayo Saka", "short": "Saka", "minute": "23'", "penalty": False, "own_goal": False}]}
    if body.kind == "fulltime":
        g.full_time(p, record=False)
    else:
        g.goal(f"test-{int(time.time())}", p, 2, record=False)
        g.request_refresh()  # into the data now: the iPad and the girls' display see it
    return {"ok": True, "goal": g.latest if body.kind != "fulltime" else None}


def fresh_goal(hub: Any) -> dict[str, Any] | None:
    """The latest goal if it's under SHOW_FOR old (the data itself may be a while old after a match)."""
    g = ((hub.get("goals") or {}).get("data") or {}).get("goal")
    return g if g and time.time() - float(g.get("at") or 0) < SHOW_FOR else None


def live(hub: Any) -> bool:
    return bool(((hub.get("goals") or {}).get("data") or {}).get("live"))
