"""The cricket scorecard for the sports news (2 Jan 2027, the user's choices): while England or
Pakistan's men play an international, the batting side's card (batters, how out, runs, balls,
extras, overs, total) and the bowling figures, from ESPN's public match summary. The page puts it
up every 10 minutes or so, and straight after a wicket.

Looked at only while a page asks (kick(), from /api/ssn): the scoreboard every LIVE_EVERY during
a match, else every IDLE_EVERY; the match summary with it. The teams are the scores provider's
(`cricket:` in its settings: ESPN's names, exactly, so "England Women" isn't England).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

log = logging.getLogger(__name__)

BOARD = "https://site.web.api.espn.com/apis/personalized/v2/scoreboard/header?sport=cricket"
SUMMARY = "https://site.web.api.espn.com/apis/site/v2/sports/cricket/{league}/summary?event={event}"
UA = {"User-Agent": "Mozilla/5.0 (home-dashboard/1.0)"}
LIVE_EVERY = 120
IDLE_EVERY = 15 * 60
HOW = {"caught": "caught", "bowled": "bowled", "lbw": "lbw", "run out": "run out", "stumped": "stumped", "not out": "not out",
       "hit wicket": "hit wicket", "retired hurt": "retired hurt", "retired out": "retired", "handled the ball": "handled ball",
       "obstructing the field": "obstructing", "timed out": "timed out"}

_state: dict[str, Any] = {"at": 0.0, "card": None}
_task: asyncio.Task | None = None


def _teams(hub: Any) -> set[str]:
    s = ((hub.config.raw.get("providers") or {}).get("scores") or {}) if hub else {}
    return set(s.get("cricket") or ["England", "Pakistan"])


def _short(name: str) -> str:
    """"Joe Root" -> "J Root" (the card's style); a name already short stays."""
    parts = str(name or "").split()
    if len(parts) < 2 or len(parts[0]) <= 2:
        return " ".join(parts)
    return f"{parts[0][0]} {' '.join(parts[1:])}"


def _card(summary: dict[str, Any], event: dict[str, Any], mine: set[str]) -> dict[str, Any] | None:
    cards = summary.get("matchcards") or []
    bat = [c for c in cards if str(c.get("headline", "")).lower().startswith("bat")]
    if not bat:
        return None
    inn = max(bat, key=lambda c: int(c.get("inningsNumber") or 0))
    bowl = next((c for c in cards if str(c.get("headline", "")).lower().startswith("bowl")
                 and c.get("inningsNumber") == inn.get("inningsNumber")), None)
    team = inn.get("teamName") or ""
    # The batting side, its score and overs: the header's current innings (the card's team name
    # can be a short one: "Police Club" for "Nepal Police Club")
    overs, total, wkts = "", "", None
    for c in (((summary.get("header") or {}).get("competitions") or [{}])[0]).get("competitors") or []:
        for ls in c.get("linescores") or []:
            if ls.get("isBatting") and ls.get("isCurrent"):
                team = ((c.get("team") or {}).get("displayName") or team)
                overs = str(ls.get("overs") or "").removesuffix(".0")
                wkts = ls.get("wickets")
                runs = ls.get("runs")
                if runs is not None:
                    total = f"{runs}-{wkts}" if wkts not in (None, 10) else f"{runs}"
    batters, seen = [], set()
    for p in inn.get("playerDetails") or []:
        how = str(p.get("dismissal") or "").strip().lower()
        seen.add(str(p.get("playerID")))
        yet = not how  # (in the card, yet to bat: no dismissal, not "not out")
        batters.append({"name": _short(p.get("playerName")), "how": HOW.get(how, how), "r": "" if yet else p.get("runs") or "0",
                        "b": "" if yet else p.get("ballsFaced") or "0", "in": how == "not out", "dnb": yet})
    # Yet to bat: the rest of the side (the match's squad), in their order
    for r in summary.get("rosters") or []:
        if ((r.get("team") or {}).get("displayName") or "") != team:
            continue
        for p in r.get("roster") or []:
            a = p.get("athlete") or {}
            if str(a.get("id")) not in seen and len(batters) < 11 and r.get("roster"):
                batters.append({"name": _short(a.get("displayName")), "how": "", "r": "", "b": "", "in": False, "dnb": True})
    total = total or str(inn.get("runs") or "")
    n = int(inn.get("inningsNumber") or 1)
    desc = (event.get("description") or "").split(",")[0]  # "1st Test"
    return {
        "id": str(event.get("id")), "team": team, "ours": team in mine,
        "match": event.get("name") or "", "sub": f"{desc} · {['1st', '2nd', '3rd', '4th'][min(n, 4) - 1]} innings".strip(" ·"),
        "batters": batters, "extras": str(sum(int(x) for x in re.findall(r"\d+", str(inn.get("extras") or ""))) if re.search(r"\d", str(inn.get("extras") or "")) else ""), "overs": overs, "total": total,
        "wickets": wkts if isinstance(wkts, int) else sum(1 for b in batters if b["how"] and not b["in"]),
        "bowling": [{"name": _short(b.get("playerName")), "o": b.get("overs"), "m": b.get("maidens"), "r": b.get("conceded"),
                     "w": b.get("wickets")} for b in (bowl or {}).get("playerDetails") or []],
        "status": ((event.get("fullStatus") or {}).get("longSummary") or event.get("summary") or ""),
        "at": time.time(),
    }


async def _refresh(hub: Any, teams: set[str] | None = None) -> None:
    _state["at"] = time.time()
    mine = teams or _teams(hub)
    try:
        r = await hub._http.get(BOARD, headers=UA, timeout=15)
        r.raise_for_status()
        board = r.json()
    except Exception as e:
        log.info("sports news: the cricket scoreboard not read (%s)", e)
        return
    found = None
    for lg in ((board.get("sports") or [{}])[0]).get("leagues") or []:
        for e in lg.get("events") or []:
            names = {c.get("displayName") for c in e.get("competitors") or []}
            if e.get("status") == "in" and mine & names:
                found = (lg.get("id"), e)
                break
        if found:
            break
    if not found:
        _state["card"] = None
        return
    league, event = found
    try:
        r = await hub._http.get(SUMMARY.format(league=league, event=event["id"]), headers=UA, timeout=20)
        r.raise_for_status()
        card = _card(r.json(), event, mine)
    except Exception as e:
        log.info("sports news: the cricket scorecard not read (%s)", e)
        return
    if card and (not _state["card"] or _state["card"]["wickets"] != card["wickets"]):
        log.info("sports news: scorecard %s %s (%s ov)", card["team"], card["total"], card["overs"])
    _state["card"] = card


def kick(hub: Any) -> None:
    global _task
    every = LIVE_EVERY if _state["card"] else IDLE_EVERY
    if time.time() - _state["at"] < every or (_task and not _task.done()):
        return
    _task = asyncio.create_task(_refresh(hub))


def card() -> dict[str, Any] | None:
    c = _state["card"]
    return c if c and time.time() - c["at"] < 20 * 60 else None
