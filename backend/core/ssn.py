"""The sports-news dashboard (/ssn): the house as a rolling sports news channel, for the office TV.

The page (backend/phone/ssn.html) is a studio with two presenters (a photo of them, with speech
bubbles saying the house's news) or the latest videos from YouTube channels (muted), a tall panel
of cards down the right, a headline bar, and a strip with the clock and a scrolling ticker. It's
all filled from the dashboard's own information: Teletext's snapshot (core/teletext.py) and the
DOS stream's messages (core/stream.py).

    GET /ssn                   the page (open on the home network, as /dos and /teletext are)
    GET /ssn/presenters.jpg    the presenters' photo: data/ssn/presenters.jpg (personal: never in git),
                               or in demo mode data/ssn/presenters-demo.jpg (stand-ins)
    GET /api/ssn?since=<id>    the snapshot, the stream lines after <id> each with what the
                               presenters say about it, and the videos to play
    The videos: before each run the presenters introduce them, from Gemini's one-sentence intro
    for each video (written once, when it's first fetched: _write_intros), or else its title.
    GET /ssn/reporter/<n>.jpg  the n-th reporter's photo (data/ssn/reporters/; personal: never in git,
                               and not in demo mode)
    POST /api/ssn/test-ad      (admin) an advert break now on every screen showing the sports news
                               (at the end of what it's saying; not in demo mode)
    POST /api/ssn/test-goal    (admin) a pretend Premier League goal: the cut to the reporter
    GET /api/ssn/match         {"live", "since"}: a PL or CL match on, asked each minute by the
                               dashboards (App.svelte, dos.html, teletext.html): the kitchen tablet, the
                               office TV and the dining room TV switch to the sports news for it
                               (/ssn?match=1&back=...), and it goes back after. It keeps the scores watched.
    Goals: in the Premier League and the Champions League, a reporter at the ground says what's
    happened (core/ssn_goals.py), as soon as the presenters are on.
    POST /api/ssn/sound        {"on": true|false} (admin: the phone page's TV buttons): the videos'
                               sound. Back to muted at the end of each run of videos (the page
                               goes by "at"), and never kept over a restart.

What the presenters say: Gemini turns each new stream line into a line or two of presenter chat,
a batch at a time (at most one call every CHAT_GAP_S), only while a page is watching, for
CHATS_PER_DAY calls a day; past that, or while Gemini's failing (no credit), the Oracle server's
Ollama does (OLLAMA_CHATS_PER_DAY; slow, so the lines come a minute or two late). A line neither
has done is said as it is. The video intros the same way (_ask). Goal reports: Gemini or plain. The videos: each channel's public feed
(youtube.com/feeds/videos.xml, no key), every FEED_EVERY while a page is watching; Shorts left out.
The stories: headlines with their pictures from RSS feeds (BBC News, BBC Sport, Sky Sports News),
every STORY_EVERY while a page is watching. A screen whose browser won't play the videos shows
these in their place, as a slideshow.

Config (config.yaml, `sports_news:`): presenters (two names: left and right in the photo),
channels (YouTube channel ids and names), reporters (name, photo in data/ssn/reporters/, side), stories (RSS feeds: name and url), studio_s / video_s (how long each part lasts), videos_in_row, model,
brand (the three words of the logo).
"""

from __future__ import annotations

import asyncio
import logging
import os
import io
import re
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from html import unescape
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from fastapi.responses import FileResponse, Response

from . import boilercam, demo, ssn_cricket, ssn_goals, stream, teletext
from .admin import admin
from .config import DATA_DIR
from . import ollama
from .gemini import generate_json
from .storage import load_json, save_private_json
from ..providers import news

log = logging.getLogger(__name__)

PAGE = Path(__file__).resolve().parent.parent / "phone" / "ssn.html"
DIR = DATA_DIR / "ssn"
PHOTO = DIR / "presenters.jpg"
DEMO_PHOTO = DIR / "presenters-demo.jpg"  # in demo mode (stand-in presenters); never the real one then
CHAT = DIR / "chat.json"
VIDEOS = DIR / "videos.json"
STORIES = DIR / "stories.json"

MODEL = "gemini-3.5-flash-lite"
# Gemini's kept for a few calls a day (1 Jan 2027: the credit ran out, the presenter lines being
# most of the calls); past that, or when Gemini fails, the Oracle server's Ollama writes them (slow:
# a minute or two, one job at a time, so capped too). See _ask.
CHATS_PER_DAY = 40  # presenter lines by Gemini
OLLAMA_CHATS_PER_DAY = 80  # ...and by Ollama
CHAT_GAP_S = 5 * 60  # at most one call this often: new lines wait and go together
GEMINI_REST_S = 30 * 60  # after Gemini fails (no credit, down), it isn't asked for this long
BATCH = 12  # stream lines per call
FRESH_S = 6 * 3600  # older lines are said as they are
FEED_EVERY = 15 * 60  # (1 Jan 2027: 30 minutes kept new videos waiting; the feeds are free)
VIDEO_DAYS = 10  # older videos aren't played
# The weather report (1 Jan 2027, the user's choices): the Met Office's newest daily UK forecast,
# kept apart from the other videos and played in full, about every weather_every_min minutes.
WEATHER_VIDEO = {"id": "UC40Tw2tFuMzK305mi7nj8rg", "name": "Met Office", "match": "Weather Forecast UK"}
WEATHER_HOURS = 24  # an older forecast isn't played
# The podcasts (the user, 2 Jan 2027): each show's latest episode (its newest upload that isn't a
# Short, a clip under PODCAST_MIN_S or a live stream, in its last PODCAST_LOOK uploads and
# PODCAST_DAYS), 20 s of each from 5 minutes in, about every 2 hours (the page: podcasts_every_min)
PODCAST_MIN_S = 25 * 60
PODCAST_LOOK = 8
PODCAST_DAYS = 21
# The news videos (news_channels: Sky News; 1 Jan 2027, the user's choices): runs of their own
# taking turns with the sports runs, 2 at a time, cut at video_s like the rest; clips only (over
# NEWS_MAX_S, or live, is a programme, left out). Most of what Sky News posts is Shorts (left out too).
NEWS_DAYS = 2
NEWS_PER_CHANNEL = 12
NEWS_MAX_S = 10 * 60
PER_CHANNEL = 8
FEED = "https://www.youtube.com/feeds/videos.xml?channel_id={}"
STORY_EVERY = 10 * 60
PER_FEED = 10
STORY_DAYS = 2  # older stories aren't shown
DEFAULT_STORIES = [
    {"name": "BBC News", "url": "https://feeds.bbci.co.uk/news/rss.xml"},
    {"name": "BBC Sport", "url": "https://feeds.bbci.co.uk/sport/rss.xml"},
    {"name": "Sky Sports News", "url": "https://www.skysports.com/rss/12040"},
]
UA = {"User-Agent": "Mozilla/5.0 (home-dashboard/1.0)"}

router = APIRouter(tags=["ssn"])

_chat: dict[str, list[dict[str, str]]] | None = None
_calls: list[float] = []
_ollama_calls: list[float] = []
_chat_at = 0.0
_gemini_rest_until = 0.0
_chat_task: asyncio.Task | None = None
_videos: dict[str, Any] | None = None
_video_task: asyncio.Task | None = None
_stories: dict[str, Any] | None = None
_story_task: asyncio.Task | None = None

SYSTEM = """You write what two presenters say on a family's own rolling sports news channel,
which shows their house's news on a TV at home. The presenters are {a} (sitting on the left)
and {b} (on the right). You get numbered items from the house's feed: each has a kind (GOAL,
CRICKET, TFL, HEATING, DOOR, PRAYER, WEATHER, EMAIL, ...), a level (alert, warn, good, info) and
its text.

For each item write one or two short lines (each at most 28 words) that a presenter says on air,
in British English, with everyday contractions (it's, there's, we've): warm and lively, like a sports news studio, with a little gentle banter
between the two when it fits. Rules:
- Never invent anything: no facts, numbers, scores, names, times or places that aren't in the item.
- Keep every fact in the item that matters (scores, times, temperatures, line names, who).
- alert items are serious: say it plainly, no jokes ("Breaking news..." is fine). warn items
  (a delay, a device not answering) are worth a mention, not breaking news.
- Football, cricket and sport: whoever fits; the house, travel, weather, prayer and the rest:
  share them out, so both presenters speak.
- If there are two lines, they can be one presenter, or one each (a question and its answer).
- No emojis, hashtags or stage directions. Don't greet the viewers on every item."""

SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "n": {"type": "integer"},
                    "lines": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {"who": {"type": "string", "enum": ["a", "b"]}, "say": {"type": "string"}},
                            "required": ["who", "say"],
                        },
                    },
                },
                "required": ["n", "lines"],
            },
        }
    },
    "required": ["items"],
}


def cfg(hub: Any) -> dict[str, Any]:
    return (hub.config.raw.get("sports_news") or {}) if hub else {}


def presenters(c: dict[str, Any]) -> list[str]:
    p = [str(x) for x in (c.get("presenters") or []) if x][:2]
    return p if len(p) == 2 else ["Presenter one", "Presenter two"]


# --- asking a model --------------------------------------------------------------------------------

def gemini_resting() -> bool:
    """Gemini failed lately (no credit, down): not asked again yet (ssn_goals too)."""
    return time.time() < _gemini_rest_until


def gemini_failed(e: Exception) -> None:
    global _gemini_rest_until
    _gemini_rest_until = time.time() + GEMINI_REST_S
    log.warning("sports news: Gemini failed, not asked for %d minutes (%s)", GEMINI_REST_S // 60, str(e)[:160])


async def _ask(hub: Any, job: str, system: str, content: str, schema: dict[str, Any], calls: list[float], per_day: int,
               ollama_calls: list[float], ollama_per_day: int, thinking: int, max_out: int) -> dict[str, Any] | None:
    """Gemini, while under its day's allowance (calls, per_day) and not resting after a failure;
    otherwise, or if it fails, Ollama on the Oracle server, under its own allowance. None: neither."""
    now = time.time()
    calls[:] = [t for t in calls if t > now - 86400]
    ollama_calls[:] = [t for t in ollama_calls if t > now - 86400]
    key = os.environ.get("GEMINI_API_KEY", "")
    why = "no Gemini key" if not key else "Gemini resting after a failure" if gemini_resting() else "today's Gemini allowance used"
    if key and not gemini_resting() and len(calls) < per_day:
        calls.append(now)
        try:
            reply, _ = await generate_json(hub._http, key, cfg(hub).get("model", MODEL), system, content, schema,
                                           thinking_budget=thinking, max_output_tokens=max_out)
            return reply
        except Exception as e:
            gemini_failed(e)
            why = "Gemini failed"
    o = ollama.settings(hub.config)
    if not o or len(ollama_calls) >= ollama_per_day:
        log.info("sports news: no %s this time (%s; %s)", job, why, "Ollama's allowance used too" if o else "no Ollama")
        return None
    ollama_calls.append(now)
    log.info("sports news: %s by Ollama (%s)", job, why)
    try:
        reply, _ = await ollama.generate_json(hub._http, o, system, content, schema, max_output_tokens=max(1500, max_out))
        return reply
    except Exception as e:
        log.warning("sports news: no %s from Ollama either (%s)", job, e)
        return None


# --- what the presenters say ---------------------------------------------------------------------

def _load_chat() -> dict[str, list[dict[str, str]]]:
    global _chat
    if _chat is None:
        _chat = load_json(CHAT) or {}
    return _chat


def _save_chat(keep_ids: set[int]) -> None:
    chat = _load_chat()
    for k in [k for k in chat if int(k) not in keep_ids]:
        del chat[k]
    DIR.mkdir(parents=True, exist_ok=True)
    save_private_json(CHAT, chat)


async def _write_chat(hub: Any, lines: list[dict[str, Any]]) -> None:
    """The presenter lines for the newest stream lines that have none, a batch at a time (_ask:
    Gemini or Ollama)."""
    global _chat_at
    c = cfg(hub)
    chat = _load_chat()
    now = time.time()
    todo = [r for r in lines if str(r["id"]) not in chat and r.get("t", 0) > now - FRESH_S][-BATCH:]
    if not todo:
        return
    _chat_at = now
    a, b = presenters(c)
    content = "\n".join(f"{i}. [{r.get('kind')}, {r.get('level')}] {r.get('text')}" for i, r in enumerate(todo))
    reply = await _ask(hub, "presenter lines", SYSTEM.format(a=a, b=b), content, SCHEMA, _calls, CHATS_PER_DAY,
                       _ollama_calls, OLLAMA_CHATS_PER_DAY, thinking=512, max_out=3000)
    if reply is None:
        for r in todo:  # said as they are, not asked about again
            chat[str(r["id"])] = []
        _save_chat({r["id"] for r in stream.after(0)} | {r["id"] for r in todo})
        return
    done = 0
    for item in reply.get("items") or []:
        n = item.get("n")
        if not isinstance(n, int) or not 0 <= n < len(todo):
            continue
        said = [
            {"who": a if ln.get("who") == "a" else b, "say": str(ln.get("say") or "").strip()[:240]}
            for ln in (item.get("lines") or [])[:2]
            if str(ln.get("say") or "").strip()
        ]
        chat[str(todo[n]["id"])] = said
        done += 1
    for r in todo:
        chat.setdefault(str(r["id"]), [])
    _save_chat({r["id"] for r in stream.after(0)} | {r["id"] for r in todo})
    log.info("sports news: presenter lines for %d of %d messages", done, len(todo))


def _kick_chat(hub: Any) -> None:
    global _chat_task
    if (_chat_task and not _chat_task.done()) or time.time() - _chat_at < CHAT_GAP_S:
        return
    lines = stream.after(0)
    chat = _load_chat()
    now = time.time()
    if any(str(r["id"]) not in chat and r.get("t", 0) > now - FRESH_S for r in lines):
        _chat_task = asyncio.create_task(_write_chat(hub, lines))


# --- the videos ----------------------------------------------------------------------------------

def _entries(xml: str) -> list[dict[str, Any]]:
    out = []
    for e in re.findall(r"<entry>(.*?)</entry>", xml, re.S):
        vid = re.search(r"<yt:videoId>([\w-]{11})</yt:videoId>", e)
        title = re.search(r"<title>(.*?)</title>", e, re.S)
        pub = re.search(r"<published>(.*?)</published>", e)
        if vid and title and pub:
            out.append({"id": vid.group(1), "title": unescape(title.group(1)).strip(), "published": pub.group(1)})
    return out


async def _short(hub: Any, vid: str) -> bool | None:
    """A Short (vertical, no good in the studio): /shorts/<id> answers 200, a video redirects to
    /watch. None: couldn't tell (asked again at the next fetch). The SOCS cookie says no to
    YouTube's cookie-consent page, which from the UK it otherwise sends every request to (1 Jan
    2027: so every Short was taken for a video, and played)."""
    try:
        r = await hub._http.head(f"https://www.youtube.com/shorts/{vid}", headers=UA, cookies={"SOCS": "CAI"},
                                 follow_redirects=False, timeout=10)
    except Exception:
        return None
    if r.status_code == 200:
        return True
    if r.status_code in (301, 302, 303, 307, 308) and "/watch" in r.headers.get("location", ""):
        return False
    return None


async def _length(hub: Any, vid: str) -> int | None:
    """A video's length in seconds, from its watch page (None: couldn't tell). A live stream (or
    a recording of one: The Wrap is) counts as endless: a programme, not a clip."""
    try:
        r = await hub._http.get(f"https://www.youtube.com/watch?v={vid}", headers=UA, cookies={"SOCS": "CAI"}, timeout=15)
        if '"isLiveContent":true' in r.text:
            return 10**6
        m = re.search(r'"lengthSeconds":"(\d+)"', r.text)
        return int(m[1]) or None if m else None
    except Exception:
        return None


async def _channel_videos(hub: Any, chans: list[dict[str, Any]], known: dict[str, Any], skip: set[str], days: float,
                          per_channel: int, max_s: int | None = None) -> list[dict[str, Any]]:
    """Each channel's newest videos (up to per_channel, under `days` old), Shorts left out (and
    noted in skip). With max_s: longer ones left out too (a programme, not a clip; noted in skip)."""
    out: list[dict[str, Any]] = []
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - days * 86400))
    for ch in chans:
        cid, name = ch.get("id"), ch.get("name") or ""
        if not cid:
            continue
        try:
            r = await hub._http.get(FEED.format(cid), headers=UA, timeout=15)
            r.raise_for_status()
        except Exception as e:
            log.warning("sports news: %s's videos not fetched (%s)", name or cid, e)
            out += [v for v in known.values() if v.get("channel") == name]
            continue
        n = 0
        for e in _entries(r.text):
            if n >= per_channel or e["published"] < cutoff:
                break
            if e["id"] in skip:
                continue
            was = known.get(e["id"], {})
            checked = was.get("checked", False)
            if not checked:
                is_short = await _short(hub, e["id"])
                if is_short:
                    skip.add(e["id"])
                    continue
                checked = is_short is False
            secs = was.get("secs")
            if max_s and secs is None:
                secs = await _length(hub, e["id"])
                if secs and secs > max_s:
                    skip.add(e["id"])
                    continue
            out.append(e | {"channel": name, "checked": checked, **({"secs": secs} if secs else {})})
            n += 1
    out.sort(key=lambda v: v["published"], reverse=True)
    for v in out:  # the presenters' intros already written
        if "intro" in known.get(v["id"], {}):
            v["intro"] = known[v["id"]]["intro"]
    return out


async def _refresh_videos(hub: Any) -> None:
    global _videos
    c = cfg(hub)
    old = _load_videos()
    known = {v["id"]: v for v in (old.get("videos") or []) + (old.get("news") or [])}
    shorts = set(old.get("shorts") or [])
    out = await _channel_videos(hub, c.get("channels") or [], known, shorts, VIDEO_DAYS, PER_CHANNEL)
    # The news (Sky News), apart from the sports videos: its own runs, taking turns with theirs
    news = await _channel_videos(hub, c.get("news_channels") or [], known, shorts, NEWS_DAYS, NEWS_PER_CHANNEL, NEWS_MAX_S)
    await _write_intros(hub, [v for v in out + news if "intro" not in v])
    weather = await _weather_video(hub, c, old.get("weather"), shorts)
    was = {p.get("channel"): p for p in old.get("podcasts") or []}
    podcasts = [p for p in [await _podcast(hub, ch, was.get(ch.get("name")), shorts) for ch in c.get("podcasts") or []] if p]
    _videos = {"at": time.time(), "videos": out, "news": news, "weather": weather, "podcasts": podcasts, "shorts": sorted(shorts)[-400:]}
    DIR.mkdir(parents=True, exist_ok=True)
    save_private_json(VIDEOS, _videos)
    log.info("sports news: %d videos from %d channels, %d news videos", len(out), len(c.get("channels") or []), len(news))


async def _podcast(hub: Any, ch: dict[str, Any], old: dict[str, Any] | None, skip: set[str]) -> dict[str, Any] | None:
    """A podcast channel's latest episode (see PODCAST_MIN_S); the one found last time if the feed
    won't load. What isn't an episode (Shorts, clips, live streams) goes in skip, not looked at again."""
    name = ch.get("name") or ""
    if not ch.get("id"):
        return None
    try:
        r = await hub._http.get(FEED.format(ch["id"]), headers=UA, timeout=15)
        r.raise_for_status()
    except Exception as e:
        log.warning("sports news: %s's episodes not fetched (%s)", name, e)
        return old
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - PODCAST_DAYS * 86400))
    for e in _entries(r.text)[:PODCAST_LOOK]:
        if e["published"] < cutoff:
            break
        if old and old.get("id") == e["id"]:
            return old
        if e["id"] in skip:
            continue
        secs = await _length(hub, e["id"])
        if not secs or secs < PODCAST_MIN_S or secs >= 10**6 or await _short(hub, e["id"]):
            if secs:  # (couldn't tell: tried again next time)
                skip.add(e["id"])
            continue
        log.info("sports news: %s's latest episode is %s", name, e["title"][:80])
        return e | {"channel": name, "secs": secs}
    return old


async def _weather_video(hub: Any, c: dict[str, Any], old: dict[str, Any] | None, shorts: set[str]) -> dict[str, Any] | None:
    """The weather channel's newest report whose title matches (the Met Office's daily UK
    forecasts), not a Short, under WEATHER_HOURS old. The last one found if the feed won't load."""
    w = WEATHER_VIDEO | (c.get("weather_video") or {})
    if not w.get("id"):
        return None
    try:
        r = await hub._http.get(FEED.format(w["id"]), headers=UA, timeout=15)
        r.raise_for_status()
    except Exception as e:
        log.warning("sports news: the weather report not fetched (%s)", e)
        return old
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - WEATHER_HOURS * 3600))
    pattern = re.compile(re.escape(str(w.get("match") or "")), re.I)
    for e in _entries(r.text):
        if e["published"] < cutoff:
            break
        if e["id"] in shorts or not pattern.search(e["title"]):
            continue
        if old and old.get("id") == e["id"]:
            return old
        if await _short(hub, e["id"]):
            shorts.add(e["id"])
            continue
        log.info("sports news: the weather report is %s", e["title"][:80])
        return e | {"channel": w.get("name") or "Weather"}
    return None


INTROS_PER_DAY = 30  # by Gemini (one call at a fetch that finds new videos, every 15 minutes at most)
OLLAMA_INTROS_PER_DAY = 60  # (the user, 1 Jan 2027: fine with Ollama doing more)
_intro_calls: list[float] = []
_ollama_intro_calls: list[float] = []

INTRO_SYSTEM = """You write what a presenter on a family's own rolling sports news channel says to
introduce the video clips coming up. You get numbered clips, each with its YouTube channel and its
title. For each, write one short spoken sentence (at most 18 words) saying what the clip is, in
British English, warm and lively, like a sports news studio. Rules:
- Never invent anything: no facts, scores, names or results that aren't in the title.
- Keep every name and score that is in the title (a score like 2-2 must be said).
- Plain words: no emojis, hashtags, capitals for shouting, or quote marks around the whole thing.
- Don't start with "Coming up", "Next", "Up next" or "Then" (the presenter adds those)."""

INTRO_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {"type": "object", "properties": {"n": {"type": "integer"}, "say": {"type": "string"}}, "required": ["n", "say"]},
        }
    },
    "required": ["items"],
}


async def _write_intros(hub: Any, todo: list[dict[str, Any]]) -> None:
    """A one-sentence intro for each new video (in place: "intro"), all in one call (_ask: Gemini
    or Ollama). If neither can, they're tried again at the next fetch, and the page reads the title
    in the meantime."""
    todo = todo[:30]
    if not todo:
        return
    content = "\n".join(f"{i}. [{v.get('channel')}] {v.get('title')}" for i, v in enumerate(todo))
    reply = await _ask(hub, "video intros", INTRO_SYSTEM, content, INTRO_SCHEMA, _intro_calls, INTROS_PER_DAY,
                       _ollama_intro_calls, OLLAMA_INTROS_PER_DAY, thinking=256, max_out=3000)
    if reply is None:
        return
    done = 0
    for item in reply.get("items") or []:
        n, say = item.get("n"), str(item.get("say") or "").strip()
        if isinstance(n, int) and 0 <= n < len(todo) and say:
            todo[n]["intro"] = say[:200]
            done += 1
    log.info("sports news: intros for %d of %d new videos", done, len(todo))


def _load_videos() -> dict[str, Any]:
    global _videos
    if _videos is None:
        _videos = load_json(VIDEOS) or {}
    return _videos


def _kick_videos(hub: Any) -> None:
    global _video_task
    if (_video_task and not _video_task.done()) or _load_videos().get("at", 0) > time.time() - FEED_EVERY:
        return
    _video_task = asyncio.create_task(_refresh_videos(hub))


# --- the stories (headlines with pictures, for a screen that can't play the videos) -------------

MEDIA = "{http://search.yahoo.com/mrss/}"


def _big(url: str) -> str:
    """The picture at studio size: the BBC's come 240 px wide, Sky's 1920x1080."""
    url = re.sub(r"(ichef\.bbci\.co\.uk/ace/standard/)\d+/", r"\g<1>1536/", url)
    return re.sub(r"(365dm\.com/\d+/\d+/)\d+x\d+/", r"\g<1>1600x900/", url)


def _items(xml: str, name: str) -> list[dict[str, Any]]:
    """A feed's stories that have a picture (media:thumbnail, media:content or an image enclosure)."""
    out = []
    cutoff = time.time() - STORY_DAYS * 86400
    for it in ET.fromstring(xml.lstrip("\ufeff")).iter("item"):
        title = unescape(it.findtext("title") or "").strip()
        img = None
        for el in (it.find(f"{MEDIA}thumbnail"), it.find(f"{MEDIA}content"), it.find("enclosure")):
            if el is not None and el.get("url") and (el.tag != "enclosure" or (el.get("type") or "").startswith("image")):
                img = el.get("url")
                break
        try:
            pub = parsedate_to_datetime(it.findtext("pubDate") or "").timestamp()
        except Exception:
            pub = None
        if not title or not img or (pub and pub < cutoff):
            continue
        summary = re.sub(r"<[^>]+>", "", unescape(it.findtext("description") or "")).strip()
        out.append({"title": title, "summary": summary if summary != title else "", "image": _big(img), "source": name, "published": pub})
        if len(out) >= PER_FEED:
            break
    return out


async def _refresh_stories(hub: Any) -> None:
    global _stories
    feeds = cfg(hub).get("stories") or DEFAULT_STORIES
    old = (_load_stories().get("stories") or [])
    lists: list[tuple[str, list[dict[str, Any]]]] = []
    for f in feeds:
        name, url = f.get("name") or "", f.get("url")
        if not url:
            continue
        try:
            r = await hub._http.get(url, headers=UA, timeout=15, follow_redirects=True)
            r.raise_for_status()
            lists.append((name, _items(r.text, name)))
        except Exception as e:
            log.warning("sports news: %s's stories not fetched (%s)", name or url, e)
            lists.append((name, [s for s in old if s.get("source") == name]))
    # A story two feeds carry (the BBC's and Sky's of one signing) is shown once, from the first
    out = [{k: v for k, v in s.items() if k != "also"} for s in news.merge(lists, PER_FEED * len(lists))]
    _stories = {"at": time.time(), "stories": out}
    DIR.mkdir(parents=True, exist_ok=True)
    save_private_json(STORIES, _stories)


def _load_stories() -> dict[str, Any]:
    global _stories
    if _stories is None:
        _stories = load_json(STORIES) or {}
    return _stories


def _kick_stories(hub: Any) -> None:
    global _story_task
    if (_story_task and not _story_task.done()) or _load_stories().get("at", 0) > time.time() - STORY_EVERY:
        return
    _story_task = asyncio.create_task(_refresh_stories(hub))


# --- the routes ----------------------------------------------------------------------------------

@router.get("/ssn")
def page():
    return FileResponse(PAGE, headers={"Cache-Control": "no-cache"})


@router.get("/ssn/reporter/{n}.jpg")
def reporter_photo(n: int, request: Request):
    path = None if demo.on() else ssn_goals.reporter_photo(cfg(request.app.state.hub), n)
    if not path:
        raise HTTPException(404, "No photo for that reporter")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-cache"})


_match_test = {"until": 0.0}


def _week(hub: Any, c: dict[str, Any]) -> list[dict[str, Any]]:
    """The next WEEK_DAYS days with something on in the family calendar (week_calendars: Family,
    the user's words; these screens are in shared rooms), up to 3 events each, for the week graphic."""
    cals = set(c.get("week_calendars") or ["Family"])
    tz = ZoneInfo((hub.config.location.get("timezone") if hub else None) or "Europe/London")
    today = datetime.now(tz).date()
    days: dict[str, list[dict[str, Any]]] = {}
    for e in (teletext._data(hub, "calendar").get("events") or []):
        if e.get("calendar") not in cals or not e.get("start"):
            continue
        try:
            st = datetime.fromisoformat(e["start"]).astimezone(tz) if not e.get("all_day") else None
            d = st.date() if st else date.fromisoformat(e["start"][:10])
        except ValueError:
            continue
        if d < today:
            continue
        days.setdefault(d.isoformat(), []).append({
            "time": st.strftime("%H:%M") if st else "", "title": e.get("title") or "",
            "people": [str(p).title() for p in e.get("people") or []]})
    out = []
    faces = _faces(hub)
    used: dict[str, int] = {}
    for iso in sorted(days)[:WEEK_DAYS]:
        d = date.fromisoformat(iso)
        n = (d - today).days
        label = "Today" if n == 0 else "Tomorrow" if n == 1 else d.strftime("%A") if n < 7 else d.strftime("Next %A")
        evs = sorted(days[iso], key=lambda x: (x["time"] != "", x["time"]))
        # The day's picture (the user, 2 Jan 2027): one of the family its events are about, matched
        # as the family screen does (name, role, match words); of several, whoever's had fewest so
        # far this week, then whoever's named first. Nobody (or demo mode): the date, as before.
        who = []
        for e in evs[:3] + evs[3:]:
            for f in faces:
                if f["id"] not in who and f["pattern"].search(e["title"]):
                    who.append(f["id"])
        face = None
        if who:
            pick = min(who, key=lambda i: (used.get(i, 0), who.index(i)))
            used[pick] = used.get(pick, 0) + 1
            face = next({"name": f["name"], "photo": f["photo"]} for f in faces if f["id"] == pick)
        out.append({"date": iso, "label": label, "day": d.strftime("%-d %b"), "events": evs[:3], "more": max(0, len(evs) - 3), "face": face})
    return out


def _faces(hub: Any) -> list[dict[str, Any]]:
    """The family members with a portrait (the family screen's, data/family/<id>.jpg), and what
    in an event's title means them. None in demo mode: the portraits are never shown then."""
    if demo.on() or not hub:
        return []
    from ..providers.family import PHOTOS, _matcher, member_id

    out = []
    for m in ((hub.config.raw.get("providers") or {}).get("family") or {}).get("members") or []:
        m = {"name": m} if isinstance(m, str) else m
        mid = member_id(m["name"])
        photo = PHOTOS / f"{mid}.jpg"
        pattern = _matcher([m["name"], *([m["role"]] if m.get("role") else []), *(m.get("match") or [])])
        if photo.exists() and pattern:
            out.append({"id": mid, "name": m["name"], "pattern": pattern,
                        "photo": f"/api/family/photo/{mid}?v={int(photo.stat().st_mtime)}"})
    return out


WEEK_DAYS = 5


def _agenda(hub: Any, c: dict[str, Any]) -> dict[str, Any]:
    """Today's and tomorrow's events in the family calendar (week_calendars, as the week graphic),
    for what the presenters say when they're back (the user, 2 Jan 2027): what's on now, what's
    still to come today, and in the evening what's on tomorrow. Times are London's, as HH:MM."""
    cals = set(c.get("week_calendars") or ["Family"])
    tz = ZoneInfo((hub.config.location.get("timezone") if hub else None) or "Europe/London")
    now = datetime.now(tz)
    today = now.date()
    out: dict[str, Any] = {"now": now.strftime("%H:%M"), "today": [], "tomorrow": []}
    for e in (teletext._data(hub, "calendar").get("events") or []):
        if e.get("calendar") not in cals or not e.get("start"):
            continue
        try:
            if e.get("all_day"):
                first = date.fromisoformat(e["start"][:10])
                after = date.fromisoformat((e.get("end") or e["start"])[:10])  # (the day after its last)
                after = max(after, first + timedelta(days=1))
                days = [d for d in (today, today + timedelta(days=1)) if first <= d < after]
                st = en = None
            else:
                st = datetime.fromisoformat(e["start"]).astimezone(tz)
                en = datetime.fromisoformat(e.get("end") or e["start"]).astimezone(tz)
                days = [st.date()]
        except ValueError:
            continue
        for d in days:
            key = "today" if d == today else "tomorrow" if (d - today).days == 1 else None
            if key:
                out[key].append({"title": e.get("title") or "", "all_day": bool(e.get("all_day")),
                                 "start": st.strftime("%H:%M") if st else "", "end": en.strftime("%H:%M") if en and en.date() == st.date() else ("23:59" if en else "")})
    for k in ("today", "tomorrow"):
        out[k].sort(key=lambda x: (not x["all_day"], x["start"]))
    return out


def _bedtime(c: dict[str, Any]) -> dict[str, Any] | None:
    """Who's told it's time for bed, and when (sports_news.bedtime: the children's names and the hour,
    e.g. 7 to 8 pm). None in demo mode: the names are the family's."""
    b = c.get("bedtime") or {}
    if demo.on() or not b.get("people"):
        return None
    return {"people": list(b["people"]), "from": str(b.get("from") or "19:00"), "to": str(b.get("to") or "20:00")}


def takeover_now(hub: Any) -> dict[str, Any] | None:
    """The athaan's card or the alarm, on now: only the normal dashboard shows them, so a screen
    on another view goes there for it (/?after=...) and comes back (also core/views.py)."""
    try:
        from ..providers.speaker import athaan_card

        sec = hub.providers.get("security")
        siren = sec.siren_card() if sec else None
        card = athaan_card(hub)
        if siren:
            return {"screen": "alarm", "id": f"alarm-{round(siren['at'])}"}
        if card and card["until"] - time.time() > 15:
            return {"screen": "athaan", "id": f"athaan-{round(card['until'])}"}
    except Exception as e:
        log.debug("sports news: no takeover check (%s)", e)
    return None


AD_DIR = DIR / "ad"  # the advert's logo and font (sports_news.ad; kept out of git, as the photos are)
AD_FILES = {"logo-dark.svg": "image/svg+xml", "logo-light.svg": "image/svg+xml", "logo-orange.svg": "image/svg+xml",
            "bricolage.woff2": "font/woff2"}


def _ad(c: dict[str, Any]) -> dict[str, Any] | None:
    """The advert break's slides, for the page (None: no advert, or demo mode: never then)."""
    ad = c.get("ad") or {}
    if demo.on() or not ad.get("slides") or ad.get("enabled") is False or not (AD_DIR / "logo-dark.svg").exists():
        return None
    return {"every_min": float(ad.get("every_min") or 60), "seconds": float(ad.get("seconds") or 20),
            "slides": ad.get("slides"), "end": ad.get("end"), "per_break": int(ad.get("per_break") or 3)}


@router.get("/ssn/qr/{vid}.svg")
def qr(vid: str):
    """A QR code opening a video on YouTube (a phone scans it off the screen): in a corner of the video."""
    if not re.fullmatch(r"[\w-]{11}", vid):
        raise HTTPException(404)
    import segno

    buf = io.BytesIO()  # (the full SVG: an <img> won't draw svg_inline's, which has no xmlns)
    segno.make(f"https://youtu.be/{vid}", error="m").save(buf, kind="svg", scale=10, border=2, dark="#000", light="#fff", xmldecl=False)
    return Response(buf.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "max-age=86400"})


@router.get("/ssn/ad/{name}")
def ad_file(name: str):
    if name not in AD_FILES or demo.on() or not (AD_DIR / name).exists():
        raise HTTPException(404)
    return FileResponse(AD_DIR / name, media_type=AD_FILES[name], headers={"Cache-Control": "max-age=86400"})


@router.get("/api/ssn/match")
async def match(request: Request):  # (async: it starts the score watcher's look)
    ssn_goals.kick(request.app.state.hub)
    if time.time() < _match_test["until"]:
        return {"live": True, "since": round(_match_test["since"]), "test": True}
    return ssn_goals.match_on()


class MatchTest(BaseModel):
    minutes: float = 10


@router.post("/api/ssn/test-match", dependencies=admin)
async def test_match(body: MatchTest):
    """A pretend match for a few minutes (0 ends it): the screens switch, then go back."""
    now = time.time()
    _match_test.update(until=now + max(0.0, min(body.minutes, 180)) * 60, since=now)
    log.info("sports news: a pretend match for %g minutes", body.minutes)
    return {"until": _match_test["until"]}


class Event(BaseModel):
    what: str
    video: str | None = None
    why: str | None = None


@router.post("/api/ssn/event")
async def event(body: Event, request: Request):
    """A screen saying a video failed, or that it's given up on videos for a day (for the log)."""
    host = request.client.host if request.client else "?"
    log.info("sports news: %s: %s%s%s", host, body.what[:40], f" ({body.video[:20]})" if body.video else "", f": {body.why[:60]}" if body.why else "")
    return {"ok": True}


_ad_test = {"id": "", "until": 0.0}
_gfx_test = {"id": "", "kind": "", "until": 0.0}


@router.post("/api/ssn/test-gfx", dependencies=admin)
async def test_gfx(kind: str = "week"):
    """One of the graphics now, for a look (week, football or cricket: the last only while a
    match is on): each screen on the sports news shows it once, cutting a video short. 5 minutes."""
    if kind not in ("week", "football", "cricket", "podcasts"):
        raise HTTPException(400, "kind: week, football, cricket or podcasts")
    now = time.time()
    _gfx_test.update(id=f"gfx-{kind}-{round(now)}", kind=kind, until=now + 300)
    log.info("sports news: a test graphic (%s)", kind)
    return {"id": _gfx_test["id"]}


@router.post("/api/ssn/test-ad", dependencies=admin)
async def test_ad():
    """An advert break now, for a look: each screen on the sports news plays one (once) within a
    poll or so, cutting a video short. Good for 5 minutes."""
    now = time.time()
    _ad_test.update(id=f"ad-{round(now)}", until=now + 300)
    log.info("sports news: a test advert break")
    return {"id": _ad_test["id"], "ad": not demo.on()}


@router.post("/api/ssn/test-goal", dependencies=admin)
async def test_goal(request: Request):
    return await ssn_goals.test(request.app.state.hub)


@router.get("/ssn/presenters.jpg")
def photo():
    path = DEMO_PHOTO if demo.on() else PHOTO
    if not path.exists():
        raise HTTPException(404, f"No presenters' photo (data/ssn/{path.name})")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-cache"})


# The videos' sound, asked for on the phone page: on applies to the run of videos playing (or the
# next run), and the page mutes again once that run's over (sound on at a time before the run ended)
_sound: dict[str, Any] = {"on": False, "at": 0.0}


class Sound(BaseModel):
    on: bool


@router.post("/api/ssn/sound", dependencies=admin)
async def set_sound(body: Sound):
    _sound.update(on=body.on, at=time.time())
    log.info("sports news: sound %s", "on" if body.on else "off")
    return dict(_sound)


DOOR_PICTURE_S = 10 * 60  # Ring's picture of a ring or motion: offered to the page this long


def _door_picture() -> dict[str, Any] | None:
    """Ring's newest picture of a ring or motion at the door (providers/ring.py keeps them in
    data/ring/, served by /api/ring/image/...), if it's recent. Not in demo mode. The page cuts to
    it after the presenters say the door's line."""
    if demo.on():
        return None
    try:
        from ..providers.ring import IMAGE_NAME, IMAGES
    except Exception:
        return None
    best = None
    for f in IMAGES.glob("*.jpg"):
        m = IMAGE_NAME.fullmatch(f.name)
        if m and m[3] in ("ding", "motion") and (not best or int(m[2]) > best[0]):
            best = (int(m[2]), f.name, m[3])
    if not best or time.time() - best[0] > DOOR_PICTURE_S:
        return None
    return {"url": f"/api/ring/image/{best[1]}", "at": best[0], "kind": best[2]}


@router.get("/api/ssn")
async def get_ssn(request: Request, since: int = 0):  # (async: it starts background tasks)
    hub = request.app.state.hub
    c = cfg(hub)
    _kick_chat(hub)
    ssn_cricket.kick(hub)
    _kick_videos(hub)
    _kick_stories(hub)
    ssn_goals.kick(hub)
    snap = teletext.snapshot(demo.view(hub))
    snap.pop("stream", None)
    if not demo.on() and snap.get("football"):  # kicked-off fixtures: the score now, from ESPN
        snap["football"] = ssn_goals.with_scores(snap["football"])
    chat = _load_chat()
    # (copies: the stream's own rows aren't changed). "said": None = not done yet, [] = as it is
    lines = [r | {"said": chat.get(str(r["id"]))} for r in stream.after(since)]
    # The athaan's card or the alarm now: a screen switched here for a match goes to the dashboard
    # for it (/?after=...), and comes back
    takeover = takeover_now(hub)
    try:
        boiler = boilercam.summary(hub)  # what the camera in the loft last saw on the boiler
    except Exception:
        boiler = None
    return {
        **snap,
        "boiler": boiler and {k: boiler.get(k) for k in ("state", "shown", "bar", "low", "quiet", "photo_at", "left_h")},
        "demo": demo.on(),
        "ad": _ad(c),  # the advert break (never in demo mode)
        "week": _week(demo.view(hub), c),
        "agenda": _agenda(demo.view(hub), c),  # what the presenters mention when they're back: today, and tomorrow in the evening
        "bedtime": _bedtime(c),  # "What's on this week": the family calendar's next days with something on
        "cricket_card": ssn_cricket.card(),  # England's or Pakistan's international on now: the scorecard
        "ad_test": _ad_test["id"] if time.time() < _ad_test["until"] else None,  # POST /api/ssn/test-ad
        "gfx_test": {"id": _gfx_test["id"], "kind": _gfx_test["kind"]} if time.time() < _gfx_test["until"] else None,  # POST /api/ssn/test-gfx
        "lines": lines,
        "presenters": presenters(c),
        "photo": (DEMO_PHOTO if demo.on() else PHOTO).exists(),
        "brand": c.get("brand") or ["home", "sports", "news"],
        "studio_s": int(c.get("studio_s") or 90),
        "video_s": int(c.get("video_s") or 150),
        "videos_in_row": max(1, int(c.get("videos_in_row") or 3)),
        "sound": dict(_sound),
        "videos": [{k: v.get(k) for k in ("id", "title", "published", "channel", "intro")} for v in _load_videos().get("videos") or []],
        # (not "news": that's the headlines, from the snapshot; 2 Jan 2027, the clash left the presenters only the weather to fill with)
        "news_videos": [{k: v.get(k) for k in ("id", "title", "published", "channel", "intro")} for v in _load_videos().get("news") or []],
        "news_in_row": max(1, int(c.get("news_in_row") or 2)),
        "weather_video": _load_videos().get("weather"),  # the Met Office's newest UK forecast: played in full
        "weather_every_min": int(c.get("weather_every_min") or 60),
        "podcasts": [{k: v.get(k) for k in ("id", "title", "published", "channel", "secs")} for v in _load_videos().get("podcasts") or []],
        "podcasts_every_min": int(c.get("podcasts_every_min") or 120),
        "page": int(PAGE.stat().st_mtime),  # a new page on the Pi: the screens reload (between videos)
        "stories": _load_stories().get("stories") or [],
        # goals, with a reporter at the ground (in demo mode: no names or photos of theirs)
        "reporters": [{"name": "Pitchside reporter" if demo.on() else r["name"], "side": r["side"],
                       "photo": not demo.on() and bool(ssn_goals.reporter_photo(c, i))} for i, r in enumerate(ssn_goals.reporters(c))],
        "reports": [r | {"say": r["plain"], "reporter_name": None} if demo.on() else r for r in ssn_goals.recent()],
        "match": await match(request),
        "takeover": takeover,
        "door": _door_picture(),
    }
