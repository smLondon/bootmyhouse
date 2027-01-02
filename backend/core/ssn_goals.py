"""Goals in the Premier League and the Champions League, for the sports-news dashboard (/ssn): when
one goes in and the presenters are on screen, the page cuts to a reporter at the ground, who says
what's happened, then hands back to the studio (asked for 1 Jan 2027).

The scores come from ESPN's public scoreboards (site.api.espn.com, as the Arsenal goal alerts use:
no key), one per competition. They're looked at only while a page is watching (kick() is called
from GET /api/ssn): every LOOK_EVERY to see what's on, and every LIVE_EVERY from BEFORE_KO before a
kick-off until the matches are over. A goal is a side's score going up. The scorer and the minute
come from the match's list of goals, which can be a few seconds behind the score: a goal waits up
to WAIT_SCORER_S for it, then is reported without. A score going down (VAR) is only noted. What's
been seen is kept in data/ssn/matches.json, so a restart mid-match doesn't report the goals again.

What the reporter says: Gemini writes it (two or three sentences, from the facts only), at most
REPORTS_PER_DAY calls a day; until it's written, or if it can't be, the page has a plain version.
Each report is in GET /api/ssn ("reports") for KEEP_S; the page plays the ones it hasn't played,
up to 10 minutes old, as soon as the presenters are on (it doesn't stop a video for one).

The reporters (config.yaml, sports_news: reporters:), each a name and a photo in data/ssn/reporters/
(personal: never in git, and not shown in demo mode), and which side of the picture their words go
(side: left or right, away from their face; right if not said). Each match keeps the same reporter.
With none, the page draws a floodlit ground instead.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from .config import DATA_DIR
from .gemini import generate_json
from .storage import load_json, save_private_json

log = logging.getLogger(__name__)

ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer/{}/scoreboard"
COMPETITIONS = {"eng.1": "Premier League", "uefa.champions": "Champions League"}
STATE = DATA_DIR / "ssn" / "matches.json"
REPORTERS_DIR = DATA_DIR / "ssn" / "reporters"
LOOK_EVERY = 30 * 60
LIVE_EVERY = 20
BEFORE_KO = timedelta(minutes=10)
WAIT_SCORER_S = 45
KEEP_S = 15 * 60
REPORTS_PER_DAY = 100
AFTER_FT_S = 5 * 60  # "a match is on" lasts this long after the last final whistle
UA = {"User-Agent": "Mozilla/5.0 (home-dashboard/1.0)"}

SYSTEM = """You are a football reporter at the ground for a family's own rolling sports news channel,
on camera straight after a goal. Write what you say, in British English: two or three short,
lively sentences, as live from the stadium. Say where you are, who scored and when (if given),
and the score now. You may add a touch of atmosphere (the noise, the celebrations), but never
invent a fact: no names, minutes, scores, tactics or details that aren't given. If no scorer is
given, don't name one. End by handing back to the studio (without naming anyone there)."""

SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {"type": "object", "properties": {"n": {"type": "integer"}, "say": {"type": "string"}}, "required": ["n", "say"]},
        }
    },
    "required": ["items"],
}

_state: dict[str, Any] | None = None
_reports: list[dict[str, Any]] = []
_calls: list[float] = []
_task: asyncio.Task | None = None
_next = 0.0  # when the scores are looked at next
_scores: dict[str, dict[str, Any]] = {}  # ESPN's matches at the last look (id -> parse()), for with_scores


def _load() -> dict[str, Any]:
    global _state
    if _state is None:
        _state = load_json(STATE) or {}
        _state.setdefault("matches", {})
    return _state


def _save() -> None:
    s = _load()
    cutoff = time.time() - 2 * 86400
    s["matches"] = {k: v for k, v in s["matches"].items() if v.get("seen", 0) > cutoff}
    STATE.parent.mkdir(parents=True, exist_ok=True)
    save_private_json(STATE, s)


def reporters(c: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for r in c.get("reporters") or []:
        if isinstance(r, dict) and r.get("name"):
            out.append({"name": str(r["name"]), "photo": str(r.get("photo") or ""), "side": "left" if r.get("side") == "left" else "right"})
    return out


def reporter_photo(c: dict[str, Any], n: int):
    """The n-th reporter's photo (a path), or None."""
    rs = reporters(c)
    if not 0 <= n < len(rs) or not rs[n]["photo"]:
        return None
    p = (REPORTERS_DIR / rs[n]["photo"]).resolve()
    return p if p.parent == REPORTERS_DIR.resolve() and p.exists() else None


def _side(x: dict[str, Any]) -> dict[str, Any]:
    t = x.get("team") or {}
    raw = x.get("score")
    raw = raw.get("value") if isinstance(raw, dict) else raw
    try:
        score = int(float(raw or 0))
    except (TypeError, ValueError):
        score = 0
    return {"id": str(t.get("id") or ""), "name": t.get("shortDisplayName") or t.get("displayName") or "?",
            "full": t.get("displayName") or t.get("shortDisplayName") or "?", "abbr": t.get("abbreviation") or "", "score": score}


def parse(ev: dict[str, Any]) -> dict[str, Any] | None:
    c = (ev.get("competitions") or [{}])[0]
    teams = c.get("competitors") or []
    home = next((x for x in teams if x.get("homeAway") == "home"), None)
    away = next((x for x in teams if x.get("homeAway") == "away"), None)
    if not home or not away:
        return None
    kind = ((c.get("status") or ev.get("status") or {}).get("type")) or {}
    goals = []
    for d in c.get("details") or []:
        if not d.get("scoringPlay") or d.get("shootout"):
            continue
        who = (d.get("athletesInvolved") or [{}])[0]
        goals.append({"team": str((d.get("team") or {}).get("id") or ""), "name": who.get("displayName") or "",
                      "minute": (d.get("clock") or {}).get("displayValue") or "", "at": (d.get("clock") or {}).get("value") or 0,
                      "penalty": bool(d.get("penaltyKick")), "own_goal": bool(d.get("ownGoal"))})
    goals.sort(key=lambda g: g["at"])
    return {"id": str(ev.get("id")), "date": ev.get("date") or "", "state": kind.get("state"), "detail": kind.get("shortDetail") or "", "venue": ((c.get("venue") or {}).get("fullName")) or "",
            "home": _side(home), "away": _side(away), "goals": goals}


def _kickoff(date: str) -> datetime | None:
    try:
        return datetime.fromisoformat(date.replace("Z", "+00:00"))
    except ValueError:
        return None


def _minute_words(clock: str) -> str:
    from ..providers.goals import minute_words

    return minute_words(clock)


def plain(r: dict[str, Any]) -> str:
    """The report said plainly (before Gemini's, or without it)."""
    where = f"Goal here at {r['venue']}!" if r.get("venue") else "Goal!"
    words = [where]
    if r.get("scorer"):
        how = f"An own goal by {r['scorer']}, for {r['team']}" if r.get("own_goal") else f"{r['scorer']} scores for {r['team']}" + (" from the penalty spot" if r.get("penalty") else "")
        when = _minute_words(r.get("minute") or "")
        words.append(f"{how}{', ' + when if when else ''}.")
    else:
        words.append(f"{r['team']} have scored.")
    words.append(f"It's {r['home']} {r['hs']}, {r['away']} {r['as']}. Back to the studio.")
    return " ".join(words)


def _report(c: dict[str, Any], comp: str, p: dict[str, Any], side: str, goal: dict[str, Any] | None, test: bool = False) -> dict[str, Any]:
    rs = reporters(c)
    n = int(p["id"]) % len(rs) if rs and p["id"].isdigit() else 0
    team = p[side]
    r = {
        "id": f"{p['id']}-{p['home']['score']}-{p['away']['score']}" + (f"-test{int(time.time())}" if test else ""),
        "at": time.time(),
        "comp": comp,
        "venue": p["venue"],
        "home": p["home"]["name"], "away": p["away"]["name"],
        "home_abbr": p["home"]["abbr"], "away_abbr": p["away"]["abbr"],
        "hs": p["home"]["score"], "as": p["away"]["score"],
        "team": team["name"], "side": side,
        "scorer": goal["name"] if goal else None,
        "minute": goal["minute"] if goal else None,
        "penalty": bool(goal and goal["penalty"]), "own_goal": bool(goal and goal["own_goal"]),
        "reporter": n if rs else None,
        "reporter_name": rs[n]["name"] if rs else None,
        "test": test,
        "say": None,
    }
    r["plain"] = plain(r)
    return r


async def _write(hub: Any, todo: list[dict[str, Any]]) -> None:
    """Gemini's words for new reports (in place: "say"); they keep the plain version if it can't."""
    key = os.environ.get("GEMINI_API_KEY", "")
    now = time.time()
    _calls[:] = [t for t in _calls if t > now - 86400]
    from .ssn import gemini_resting

    # Gemini or the plain words: never Ollama (it can take minutes; a goal's news is now)
    if not todo or not key or len(_calls) >= REPORTS_PER_DAY or gemini_resting():
        for r in todo:
            r["say"] = r["plain"]
        return
    _calls.append(now)
    lines = []
    for i, r in enumerate(todo):
        facts = {k: r[k] for k in ("comp", "venue", "home", "away", "team", "scorer", "penalty", "own_goal") if r.get(k) not in (None, "", False)}
        facts["score"] = f"{r['home']} {r['hs']}, {r['away']} {r['as']}"
        if r.get("minute"):
            facts["when"] = _minute_words(r["minute"])
        if r.get("reporter_name"):
            facts["you are"] = r["reporter_name"]
        lines.append(f"{i}. {json.dumps(facts, ensure_ascii=False)}")
    try:
        from .ssn import MODEL, cfg

        reply, _ = await generate_json(hub._http, key, cfg(hub).get("model", MODEL), SYSTEM, "\n".join(lines), SCHEMA,
                                       thinking_budget=256, max_output_tokens=2000)
        for item in reply.get("items") or []:
            n, say = item.get("n"), str(item.get("say") or "").strip()
            if isinstance(n, int) and 0 <= n < len(todo) and say:
                todo[n]["say"] = say[:400]
    except Exception as e:
        from .ssn import gemini_failed

        gemini_failed(e)
    for r in todo:
        if not r["say"]:
            r["say"] = r["plain"]
        log.info("sports news: goal report, %s: %s", r["comp"], r["say"])


def _check(c: dict[str, Any], comp: str, p: dict[str, Any], now: float) -> list[dict[str, Any]]:
    """New goals in one match: reports (once their scorers are in, or they've waited long enough)."""
    ms = _load()["matches"]
    m = ms.get(p["id"])
    hs, as_ = p["home"]["score"], p["away"]["score"]
    if m is None:  # first look: whatever's happened so far isn't news
        ms[p["id"]] = {"hs": hs, "as": as_, "ng": len(p["goals"]), "seen": now}
        return []
    m["seen"] = now
    if hs < m["hs"] or as_ < m["as"]:
        log.info("sports news: %s v %s score went down to %d-%d (VAR?)", p["home"]["name"], p["away"]["name"], hs, as_)
        m.update(hs=hs, **{"as": as_}, ng=len(p["goals"]))
        m.pop("wait", None)
        return []
    new = (hs - m["hs"]) + (as_ - m["as"])
    if new <= 0:
        m["ng"] = len(p["goals"])
        return []
    fresh = p["goals"][m.get("ng", 0):]
    if len(fresh) < new and now - m.setdefault("wait", now) < WAIT_SCORER_S:
        return []  # the scorer's not in the list yet: a little longer
    out = []
    # One report per goal, in order, each with the score as it stood then
    h, a = m["hs"], m["as"]
    for i in range(new):
        g = fresh[i] if i < len(fresh) else None
        if g and g["team"] == p["home"]["id"] and not g["own_goal"] or g and g["own_goal"] and g["team"] == p["away"]["id"]:
            side = "home"
        elif g:
            side = "away"
        else:
            side = "home" if h < hs else "away"
        if side == "home" and h >= hs:  # the list and the score disagree: go by the score
            side = "away"
        elif side == "away" and a >= as_:
            side = "home"
        if side == "home":
            h += 1
        else:
            a += 1
        snap = {**p, "home": {**p["home"], "score": h}, "away": {**p["away"], "score": a}}
        out.append(_report(c, comp, snap, side, g))
    m.update(hs=hs, **{"as": as_}, ng=len(p["goals"]))
    m.pop("wait", None)
    return out


async def _refresh(hub: Any) -> None:
    global _next
    from .ssn import cfg

    c = cfg(hub)
    now = time.time()
    _next = now + LOOK_EVERY  # (a failed look tries again then)
    soon = False
    playing = False
    next_ko = now + LOOK_EVERY
    found: list[dict[str, Any]] = []
    for slug, comp in COMPETITIONS.items():
        try:
            r = await hub._http.get(ESPN.format(slug), headers=UA, timeout=15)
            r.raise_for_status()
            events = r.json().get("events") or []
        except Exception as e:
            log.warning("sports news: %s scores: %s", comp, e)
            continue
        for ev in events:
            p = parse(ev)
            if not p:
                continue
            _scores[p["id"]] = p | {"comp": comp, "seen": now}
            ko = _kickoff(p["date"])
            if p["state"] == "in" or (p["state"] == "pre" and ko and ko - BEFORE_KO <= datetime.now(timezone.utc) <= ko + timedelta(hours=1)):
                soon = True
            elif p["state"] == "pre" and ko:
                next_ko = min(next_ko, (ko - BEFORE_KO).timestamp())
            if p["state"] == "in":
                playing = True
            if p["state"] in ("in", "post"):
                found += _check(c, comp, p, now)
    _next = now + LIVE_EVERY if soon else max(now + 60, next_ko)
    s = _load()
    if playing:
        if now - s.get("last_in", 0) > AFTER_FT_S:  # a new spell of matches: the screens switch again
            s["since"] = now
            log.info("sports news: a match is on: the screens switch to the sports news")
        s["last_in"] = now
    _save()
    if found:
        _reports.extend(found)
        await _write(hub, found)
    _reports[:] = [r for r in _reports if r["at"] > time.time() - KEEP_S]
    for k in [k for k, v in _scores.items() if v["seen"] < now - 86400]:
        del _scores[k]


def _words(*names: Any) -> set[str]:
    return {str(n).lower().split()[0] for n in names if n and str(n).split()}


def _espn_for(m: dict[str, Any]) -> dict[str, Any] | None:
    """ESPN's match for one of football-data's: the same kick-off (within 10 minutes), and one of
    the teams the same (its three letters, or the first word of its name: "Leeds United" / "Leeds")."""
    ko = _kickoff(str(m.get("utc") or ""))
    if not ko:
        return None
    for p in _scores.values():
        pko = _kickoff(p["date"])
        if not pko or abs((pko - ko).total_seconds()) > 600:
            continue
        for side in ("home", "away"):
            ours, theirs = m.get(side), p[side]
            tla = m.get(side + "_tla")
            if (tla and tla == theirs["abbr"]) or (_words(ours) & _words(theirs["name"], theirs["full"])):
                return p
    return None


def with_scores(football: dict[str, Any] | None) -> dict[str, Any] | None:
    """football-data.org's free feed is often late to notice a match has started (1 Jan 2027: still
    "TIMED" 37 minutes in); ESPN (looked at every LIVE_EVERY while a match is on) isn't. So each
    fixture that's kicked off by ESPN gets "now": its score, and "37'", "HT" or "FT"."""
    if not football or not _scores:
        return football
    fixtures = []
    for m in football.get("fixtures") or []:
        p = _espn_for(m)
        if p and p["state"] in ("in", "post"):
            m = m | {"now": {"home": p["home"]["score"], "away": p["away"]["score"], "live": p["state"] == "in", "detail": p["detail"]}}
        fixtures.append(m)
    return football | {"fixtures": fixtures}


def kick(hub: Any) -> None:
    """Called while a page is watching: a look at the scores, if it's time."""
    global _task
    if _task and not _task.done():
        return
    if time.time() >= _next:
        _task = asyncio.create_task(_refresh(hub))


def match_on() -> dict[str, Any]:
    """Whether a Premier League or Champions League match is on (or finished under AFTER_FT_S ago),
    and since when: the screens that switch to the sports news for it (kitchen tablet, office TV,
    dining room TV) switch once per spell, so one sent back by hand stays back."""
    s = _load()
    live = time.time() - s.get("last_in", 0) < AFTER_FT_S
    return {"live": live, "since": round(s.get("since", 0)) if live else 0}


def recent() -> list[dict[str, Any]]:
    return [r for r in _reports if r["at"] > time.time() - KEEP_S]


async def test(hub: Any) -> dict[str, Any]:
    """A pretend goal (admin: POST /api/ssn/test-goal), to see the cut to the ground."""
    from .ssn import cfg

    p = {"id": "999", "venue": "Elland Road", "home": {"id": "1", "name": "Leeds", "full": "Leeds United", "abbr": "LEE", "score": 1},
         "away": {"id": "2", "name": "Everton", "full": "Everton", "abbr": "EVE", "score": 0}}
    r = _report(cfg(hub), "Premier League", p, "home", {"name": "Test Player", "minute": "23'", "penalty": False, "own_goal": False}, test=True)
    _reports.append(r)
    await _write(hub, [r])
    return r
