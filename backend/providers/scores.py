"""Football and cricket for the DOS dashboard's stream (core/stream.py), from ESPN's public feeds
(no key; the goal alerts use the same: providers/goals.py).

    football   every Premier League and Champions League match, and Arsenal's in the FA Cup and the
               League Cup: kick-off, each goal (with the scorer and minute when ESPN has them),
               half time and full time
    cricket    England's and Pakistan's men's internationals: the start (and the toss), each wicket,
               each 50 runs, the session breaks (lunch, tea, stumps), changes in where the match
               stands ("England need 45 runs from 30 balls", at most every 15 minutes) and the result

How often: every minute while a match is on or about to start (15 minutes before kick-off), every
2 minutes for live cricket, otherwise every 30 minutes. What's been said is kept in
data/scores.json, so a restart mid-match doesn't say it again.

Config (config.yaml, under providers:):
    scores:
      leagues: [eng.1, uefa.champions]          # all their matches
      team_cups: [eng.fa, eng.league_cup]       # only `team`'s matches
      team: Arsenal
      cricket: [England, Pakistan]              # the men's teams (ESPN's names, exactly)
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from ..core import stream
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

STATE_PATH = DATA_DIR / "scores.json"
SOCCER = "https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/scoreboard"
CRICKET = "https://site.web.api.espn.com/apis/personalized/v2/scoreboard/header?sport=cricket"
UA = {"User-Agent": "home-dashboard/1.0"}
NAMES = {"eng.1": "Premier League", "uefa.champions": "Champions League", "eng.fa": "FA Cup", "eng.league_cup": "League Cup"}
STANDS_EVERY = 15 * 60
KEEP_S = 3 * 86400


def runs_wickets(score: str) -> tuple[int, int] | None:
    """ "212/5 (40/50 ov)" -> (212, 5); "224 (38.3 ov)" -> (224, 10) (all out); "" -> None. The last
    innings when there are two ("250 & 120/3")."""
    last = (score or "").split("&")[-1].strip()
    m = re.match(r"(\d+)(?:/(\d+))?", last)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)) if m.group(2) else 10


@register
class Scores(Provider):
    id = "scores"
    refresh = timedelta(minutes=30)

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.state: dict[str, Any] = load_json(STATE_PATH) or {}
        self.state.setdefault("football", {})
        self.state.setdefault("cricket", {})
        self.busy = False  # something's on: ask often

    async def get(self, url: str) -> dict[str, Any]:
        r = await self.http.get(url, headers=UA, timeout=20)
        r.raise_for_status()
        return r.json()

    async def fetch(self) -> dict[str, Any]:
        self.busy = False
        errors = {}
        for league in self.settings.get("leagues", ["eng.1", "uefa.champions"]):
            try:
                self.football(league, await self.get(SOCCER.format(league=league)), only_team=False)
            except Exception as e:
                errors[league] = str(e)[:120]
        for league in self.settings.get("team_cups", ["eng.fa", "eng.league_cup"]):
            try:
                self.football(league, await self.get(SOCCER.format(league=league)), only_team=True)
            except Exception as e:
                errors[league] = str(e)[:120]
        if self.settings.get("cricket", ["England", "Pakistan"]):
            try:
                self.cricket(await self.get(CRICKET))
            except Exception as e:
                errors["cricket"] = str(e)[:120]
        cut = time.time() - KEEP_S
        for k in ("football", "cricket"):
            self.state[k] = {i: m for i, m in self.state[k].items() if m.get("seen", 0) >= cut}
        save_private_json(STATE_PATH, self.state)
        if errors:
            log.warning("scores: %s", errors)
        return {"busy": self.busy, "errors": errors or None,
                "football": len(self.state["football"]), "cricket": len(self.state["cricket"])}

    def next_refresh(self, data: dict[str, Any]) -> timedelta:
        if self.state.get("cricket_live"):
            return timedelta(minutes=2) if not self.busy else timedelta(minutes=1)
        return timedelta(minutes=1) if self.busy else self.refresh

    # --- football ------------------------------------------------------------

    def football(self, league: str, data: dict[str, Any], only_team: bool) -> None:
        team = self.settings.get("team", "Arsenal")
        comp = NAMES.get(league, league)
        now = datetime.now(timezone.utc)
        for e in data.get("events") or []:
            c = (e.get("competitions") or [{}])[0]
            sides = {x.get("homeAway"): x for x in c.get("competitors") or []}
            home, away = sides.get("home"), sides.get("away")
            if not home or not away:
                continue
            hn, an = home["team"]["displayName"], away["team"]["displayName"]
            if only_team and team not in (hn, an):
                continue
            st = (e.get("status") or {}).get("type") or {}
            state, detail = st.get("state"), st.get("detail") or ""
            ko = datetime.fromisoformat(e["date"].replace("Z", "+00:00"))
            if state == "in" or (state == "pre" and ko - timedelta(minutes=15) <= now):
                self.busy = True
            hs, as_ = int(home.get("score") or 0), int(away.get("score") or 0)
            m = self.state["football"].get(e["id"])
            if m is None:
                # First seen: no news for what's already happened (a restart, or a match already on)
                self.state["football"][e["id"]] = {"state": state, "h": hs, "a": as_, "ht": "HT" in detail or state == "post",
                                                   "goals": len([d for d in c.get("details") or [] if self.is_goal(d)]), "seen": time.time()}
                continue
            m["seen"] = time.time()
            score = f"{hn} {hs}-{as_} {an}"
            if m["state"] == "pre" and state == "in":
                stream.add("FOOTBALL", f"Kick-off: {hn} v {an} ({comp}).", "info")
            goals = [d for d in c.get("details") or [] if self.is_goal(d)]
            if (hs, as_) != (m["h"], m["a"]) and hs + as_ > m["h"] + m["a"]:
                new = goals[m["goals"]:] if len(goals) > m["goals"] else []
                who = ", ".join(self.scorer(d, home, away) for d in new)
                stream.add("GOAL", f"{score}" + (f" ({who})" if who else "") + f", {comp}.", "good" if team in (hn, an) else "info")
                m["goals"] = len(goals)
            elif (hs, as_) != (m["h"], m["a"]):  # a goal taken off (VAR)
                stream.add("FOOTBALL", f"Goal disallowed: {score} ({comp}).", "info")
                m["goals"] = len(goals)
            if not m.get("ht") and "HT" in detail:
                stream.add("FOOTBALL", f"Half time: {score}.", "info")
                m["ht"] = True
            if m["state"] != "post" and state == "post":
                stream.add("RESULT", f"Full time: {score} ({comp}).", "good" if team in (hn, an) else "info")
            m.update(state=state, h=hs, a=as_)

    @staticmethod
    def is_goal(d: dict[str, Any]) -> bool:
        return bool(d.get("scoringPlay")) or str((d.get("type") or {}).get("text", "")).startswith(("Goal", "Penalty - Scored", "Own Goal"))

    @staticmethod
    def scorer(d: dict[str, Any], home: dict[str, Any], away: dict[str, Any]) -> str:
        who = ((d.get("athletesInvolved") or [{}])[0]).get("shortName") or "?"
        t = str((d.get("type") or {}).get("text", ""))
        extra = " pen" if "Penalty" in t else " og" if "Own" in t else ""
        return f"{who} {(d.get('clock') or {}).get('displayValue', '')}{extra}".strip()

    # --- cricket -------------------------------------------------------------

    def cricket(self, data: dict[str, Any]) -> None:
        teams = set(self.settings.get("cricket", ["England", "Pakistan"]))
        live = False
        for league in ((data.get("sports") or [{}])[0]).get("leagues") or []:
            for e in league.get("events") or []:
                comps = e.get("competitors") or []
                if not teams & {c.get("displayName") for c in comps}:
                    continue  # (the women's sides are "England Women": not these)
                fs = e.get("fullStatus") or {}
                state = e.get("status")
                session = ((fs.get("type") or {}).get("description") or "")
                stands = fs.get("longSummary") or e.get("summary") or ""
                desc = (e.get("description") or "").split(",")[0]  # "3rd ODI"
                full = f"{e.get('name', '')}" + (f", {desc}" if desc else "")  # "England v Pakistan, 1st Test"
                name = desc or e.get("name", "")  # in brackets after a score, which has the teams
                scores = {c["displayName"]: c.get("score") or "" for c in comps}
                if state == "in":
                    live = True
                m = self.state["cricket"].get(e["id"])
                if m is None:
                    self.state["cricket"][e["id"]] = {"state": state, "scores": scores, "session": session, "stands": stands,
                                                      "stands_at": 0, "seen": time.time()}
                    continue
                m["seen"] = time.time()
                if m["state"] == "pre" and state == "in":
                    stream.add("CRICKET", f"{full} under way." + (f" {stands}." if stands else ""), "info")
                    m["stands"] = stands
                for team, score in scores.items():
                    now_rw, was_rw = runs_wickets(score), runs_wickets(m["scores"].get(team, ""))
                    if not now_rw or score == m["scores"].get(team):
                        continue
                    line = f"{team} {score}"
                    if was_rw and now_rw[1] > was_rw[1]:
                        stream.add("CRICKET", f"Wicket! {line} ({name}).", "info")
                    elif was_rw and now_rw[0] // 50 > was_rw[0] // 50:
                        stream.add("CRICKET", f"{line} ({name}).", "info")
                m["scores"] = scores
                if session and session != m.get("session") and re.search(r"lunch|tea|stumps|innings|drinks|rain|bad light", session, re.I):
                    stream.add("CRICKET", f"{session}: {self.both(scores)} ({name}).", "info")
                m["session"] = session
                if state == "post" and m["state"] != "post":
                    stream.add("RESULT", f"{stands or session}. {self.both(scores)} ({full}).", "good")
                elif stands and stands != m.get("stands") and time.time() - m.get("stands_at", 0) >= STANDS_EVERY and state == "in":
                    stream.add("CRICKET", f"{stands} ({name}).", "info")
                    m["stands_at"] = time.time()
                m["stands"] = stands
                m["state"] = state
        self.state["cricket_live"] = live

    @staticmethod
    def both(scores: dict[str, str]) -> str:
        return " v ".join(f"{t} {s}" for t, s in scores.items() if s) or "no score yet"
