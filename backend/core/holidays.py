"""Holiday deals for Teletext's P250 (2 Jan 2027, the user's choices): real deals from
HolidayPirates' public RSS feed, flying from London only, newest first, each as destination,
nights, board, stars, price and month, the way the old Teletext holiday pages had them.

    GET /api/teletext/holidays   {"at", "deals": [{title, place, nights, board, stars, price,
                                  month, airport, link}], "source"}

Fetched at most every FETCH_EVERY, and only while a page asks (a screen on P250). Nothing about
the house is sent: a plain GET of the public feed, with the dashboard's generic user agent.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from typing import Any

from fastapi import APIRouter, Request

log = logging.getLogger(__name__)
router = APIRouter()

FEED = "https://www.holidaypirates.com/feed"
SOURCE = "HolidayPirates"
UA = {"User-Agent": "Mozilla/5.0 (home-dashboard/1.0)"}
FETCH_EVERY = 60 * 60
KEEP = 16
LOOK_AT = 40  # the feed's newest items looked at (a deal page read for those whose summary names no airport)

_pages: dict[str, dict[str, Any]] = {}  # deal link -> {"airports", "text"}: each page read once

_state: dict[str, Any] = {"at": 0.0, "deals": [], "tried": 0.0}
_task: asyncio.Task | None = None

LONDON = r"(?:London(?:\s+(?:Heathrow|Gatwick|Stansted|Luton|City|Southend))?|Heathrow|Gatwick|Stansted|Luton|St\.? Pancras)"
OTHER = r"(?:Manchester|Birmingham|Bristol|Edinburgh|Glasgow|Newcastle|Leeds|Liverpool|East Midlands|Belfast|Cardiff|Aberdeen|Exeter|Southampton|Norwich|Doncaster|Newquay|Bournemouth|Dublin)"
NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
       "eleven": 11, "twelve": 12, "fourteen": 14}
MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
NOT_HOLIDAYS = re.compile(r"\b(theatre|show tickets|concert|sale on|voucher|discount code|gift card|festival tickets|car hire|parking|mega sale|seat sale|million seats|flash sale)\b", re.I)


def _plain(s: str) -> str:
    s = html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", s or ""))
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _no_emoji(s: str) -> str:
    s = re.sub(r"[\U0001F000-\U0001FFFF\u2600-\u27BF\uFE0F\u200D\u2B50\u2B06\u2194-\u21FF]", " ", s)
    return re.sub(r"\s+", " ", s).strip(" -|:")


STOP = {"all", "inclusive", "all-inclusive", "bargain", "deal", "stunning", "luxury", "luxurious", "amazing", "cheap", "last-minute",
        "last", "minute", "winter", "spring", "summer", "autumn", "sun", "beach", "city", "break", "holiday", "holidays", "week",
        "weekend", "mini-break", "mini-cruise", "the", "a", "an", "new", "top", "half-board", "under", "radisson", "boutique", "adults-only",
        "magical", "long", "escape", "getaway", "trip", "cruise", "brand-new", "incredible", "gorgeous", "dreamy", "relaxing"}


def _place(title: str) -> str:
    """Where to: "... in Agadir, Morocco" -> Agadir; "Rome: 2-night break" -> Rome; else the first
    capitalised word that's not a description ("5 all-inclusive Hurghada break" -> Hurghada)."""
    m = re.search(r"\b(?:in|to|at)\s+(?:the\s+)?((?:[A-Z][\w'’.-]+\s?){1,3})", title)
    if m and m[1].strip().lower() not in STOP and not m[1].strip().isupper():
        return re.sub(r"\s+(?:With|For|And|Near|From)$", "", m[1].strip())
    m = re.match(r"\s*([A-Z][\w'’ .-]{1,24}?)\s*:", title)
    if m:
        return m[1].strip()
    for w in re.findall(r"[A-Z][\w'’-]+(?:\s[A-Z][\w'’-]+)?", title):
        parts = [p for p in w.split() if p.lower() not in STOP and not p.isupper()]
        if parts:
            return " ".join(parts)
    return title[:24]


def _departure(text: str) -> str | None:
    dep = re.search(rf"\b(?:fly(?:ing)?|flights?|depart(?:ing|ures?)?|return flights?)\b[^.]{{0,40}}?\bfrom\s+(?:the\s+)?({LONDON}|{OTHER})", text, re.I) \
        or re.search(rf"\bfrom\s+({LONDON}|{OTHER})\b", text, re.I)
    return dep[1] if dep else None


def _parse(title: str, text: str, link: str, page: dict[str, Any] | None = None) -> dict[str, Any] | None:
    # (the details from the title and summary first; the deal page's opening only where they say nothing)
    both = f"{title}. {text}" + (f" || {page['text']}" if page else "")
    if NOT_HOLIDAYS.search(f"{title}. {text}"):
        return None
    # Where it flies from: London only (the user's choice); a deal from another airport is left
    # out. The summary's airport, else its page's "Flights from ..." (or London among its airports)
    dep_name = _departure(f"{title}. {text}") or (page and (_departure(page["text"]) or
                                                              next((a for a in page["airports"] if re.match(LONDON, a, re.I)), None)))
    if page and dep_name and not re.match(LONDON, dep_name, re.I):
        dep_name = next((a for a in page["airports"] if re.match(LONDON, a, re.I)), dep_name)
    if not dep_name or not re.match(LONDON, dep_name, re.I):
        return None
    dep = [None, dep_name]
    # "from £193", "£1,670 per person", "under £1k" (the summary's first, then the page's)
    prices = []
    for m in re.finditer(r"(under |less than |below )?£\s?(\d[\d,]*(?:\.\d)?)(k\b)?", both, re.I):
        v = float(m[2].replace(",", "")) * (1000 if m[3] else 1)
        if v >= 30:
            prices.append((round(v), bool(m[1])))
    if not prices:
        return None
    def first(fn):  # the summary's answer, else the page's
        for src in (f"{title}. {text}", page["text"] if page else ""):
            v = fn(src)
            if v is not None:
                return v
        return None

    def nights_in(src):
        m = re.search(r"\b(\d{1,2}|" + "|".join(NUM) + r")[- ](?:nights?|night)\b", src, re.I)
        if m:
            return int(m[1]) if m[1].isdigit() else NUM[m[1].lower()]
        return 7 if re.search(r"\bweek\b", src, re.I) else None

    def board_in(src):  # the one named first
        found = []
        for pat, name in ((r"all[- ]inclusive", "All inc"), (r"half[- ]board", "Half board"), (r"full[- ]board", "Full board"),
                          (r"bed (?:and|&) breakfast|with breakfast|breakfast included|\bB&B\b", "B&B"), (r"room only", "Room only"),
                          (r"self[- ]catering", "Self cat")):
            m = re.search(pat, src, re.I)
            if m:
                found.append((m.start(), name))
        return min(found)[1] if found else None

    def stars_in(src):
        m = re.search(r"\b([3-5])\s?(?:⭐|\*|-star|\s?star)", src) or re.search(r"\b(three|four|five)[- ]star", src, re.I)
        return (int(m[1]) if m[1].isdigit() else NUM[m[1].lower()]) if m else None

    nights, board, stars = first(nights_in), first(board_in), first(stars_in)
    month = re.search(rf"\b(?:in|during|from|until|for)\s+(?:early |late |mid-)?({MONTHS})\b", both)
    t = _no_emoji(title)
    t = re.sub(r"^(BARGAIN|DEAL|WOW|HOT|ERROR FARE|LAST[- ]MINUTE)[!:]*\s+", "", t, flags=re.I)
    place = _place(t)
    return {"title": t, "place": place, "nights": nights, "board": board, "stars": stars,
            "price": prices[0][0], "under": prices[0][1], "month": month[1][:3] if month else None,
            "airport": re.sub(r"^London\s+", "", dep[1]) if not re.fullmatch(r"London", dep[1], re.I) else "London", "link": link}


async def _refresh(hub: Any) -> None:
    _state["tried"] = time.time()
    try:
        r = await hub._http.get(FEED, headers=UA, timeout=20, follow_redirects=True)
        r.raise_for_status()
    except Exception as e:
        log.warning("holidays: the deals not fetched (%s)", e)
        return
    deals = []
    for item in re.findall(r"<item>(.*?)</item>", r.text, re.S)[:LOOK_AT]:
        get = lambda tag: _plain((re.search(rf"<{tag}>(.*?)</{tag}>", item, re.S) or [None, ""])[1])
        title, text, link = get("title"), get("description"), get("link")
        page = None
        if not _departure(f"{title}. {text}") and not NOT_HOLIDAYS.search(f"{title}. {text}") and link.startswith("https://www.holidaypirates.com/"):
            page = await _page(hub, link)
        d = _parse(title, text, link, page)
        if d:
            deals.append(d)
        if len(deals) >= KEEP:
            break
    _state.update(at=time.time(), deals=deals)
    log.info("holidays: %d deals from London", len(deals))


async def _page(hub: Any, link: str) -> dict[str, Any] | None:
    """A deal's page, read once: the airports it names and its opening text (the summary line
    "Flights from London Luton | All-inclusive stay for 2 people ..." and the first paragraph)."""
    if link in _pages:
        return _pages[link]
    await asyncio.sleep(1)  # (one page at a time, gently)
    try:
        r = await hub._http.get(link, headers=UA, timeout=20, follow_redirects=True)
        r.raise_for_status()
    except Exception as e:
        log.info("holidays: a deal page not read (%s)", e)
        return None
    txt = _plain(re.sub(r"<script.*?</script>|<style.*?</style>", " ", r.text, flags=re.S))
    m = re.search(r"Flights? from", txt)
    start = max(0, (m.start() if m else 0) - 200)
    _pages[link] = {"airports": sorted(set(re.findall(rf"\b({LONDON}|{OTHER})\b", txt))), "text": txt[start:start + 700]}
    if len(_pages) > 300:
        _pages.pop(next(iter(_pages)))
    return _pages[link]


def kick(hub: Any) -> None:
    global _task
    if time.time() - _state["tried"] < (FETCH_EVERY if _state["deals"] else 10 * 60):
        return
    if _task and not _task.done():
        return
    _task = asyncio.create_task(_refresh(hub))


@router.get("/api/teletext/holidays")
async def get_holidays(request: Request):
    kick(request.app.state.hub)
    return {"at": _state["at"], "deals": _state["deals"], "source": SOURCE}
