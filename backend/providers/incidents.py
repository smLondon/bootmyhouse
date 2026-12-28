"""Local fire and police news for the DOS dashboard's stream (core/stream.py).

    fire      London Fire Brigade's incidents page (london-fire.gov.uk/incidents, the first page:
              the latest dozen or so): each new incident in a nearby borough, when it's live, and
              when it's over. LFB lists the bigger incidents it puts out news about, not every
              call-out.
    police    the Met's news feed (news.met.police.uk, "Current News"): press releases that name
              a nearby place. The Met has no public feed of live incidents, so this is appeals,
              charges and such, usually hours or days afterwards.

Checked every 10 minutes. What's been said is kept in data/incidents.json.

Config (config.yaml, under providers:):
    incidents:
      boroughs: [Camden, Islington]   # LFB's borough names
      places: [Camden, Kentish Town, NW1]   # a Met news item naming one of these goes in
"""

from __future__ import annotations

import html
import re
import time
import xml.etree.ElementTree as ET
from datetime import timedelta
from typing import Any

from ..core import stream
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

LFB = "https://www.london-fire.gov.uk/incidents/"
MET = "https://news.met.police.uk/rss/current_news/66871"
UA = {"User-Agent": "Mozilla/5.0 (compatible; home-dashboard/1.0)"}
STATE_PATH = DATA_DIR / "incidents.json"
KEEP_S = 30 * 86400


def plain(s: str | None) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def lfb_cards(page: str) -> list[dict[str, str]]:
    """The incidents on LFB's page: url, title, desc, borough, type, when, live ("Live"/"Past")."""
    out = []
    for card in re.findall(r'<div class="article-card[ "].*?</li>', page, re.S):
        def one(cls: str) -> str:
            m = re.search(rf'class="{cls}[^"]*"[^>]*>(.*?)</(?:div|p|span|a)>', card, re.S)
            return plain(m.group(1)) if m else ""
        m = re.search(r'<a href="([^"]+/incidents/20[^"]+)"[^>]*>(.*?)</a>', card, re.S)
        if not m:
            continue
        out.append({"url": m.group(1), "title": plain(m.group(2)), "desc": one("article-card__desc"),
                    "borough": one("article-card__loc"), "type": one("article-card__type"),
                    "when": f"{one('article-card__date')} {one('article-card__time')}".strip(),
                    "live": one("article-card__live")})
    return out


@register
class Incidents(Provider):
    id = "incidents"
    refresh = timedelta(minutes=10)

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.state: dict[str, Any] = load_json(STATE_PATH) or {}
        self.state.setdefault("said", {})  # key -> when
        self.state.setdefault("live", {})  # LFB url -> title, while it's live

    def once(self, key: str, kind: str, text: str, level: str, quiet: bool) -> None:
        if key in self.state["said"]:
            return
        self.state["said"][key] = time.time()
        if not quiet:
            stream.add(kind, text, level)

    async def fetch(self) -> dict[str, Any]:
        first = not self.state.get("started")
        errors, fires, news = {}, [], []
        boroughs = {b.lower() for b in self.settings.get("boroughs", [])}
        try:
            r = await self.http.get(LFB, headers=UA, timeout=30, follow_redirects=True)
            r.raise_for_status()
            cards = lfb_cards(r.text)
            if not cards:
                raise ValueError("no incidents found on the page (has it changed?)")
            for c in cards:
                if c["borough"].lower() not in boroughs:
                    continue
                fires.append(c)
                live = c["live"].lower() == "live"
                what = f"{c['title']} ({c['borough']})" + (f": {c['desc']}" if c["desc"] else "")
                self.once(f"lfb:{c['url']}", "FIRE", ("LIVE: " if live else "") + what, "alert" if live else "warn", first)
                if live:
                    self.state["live"][c["url"]] = c["title"]
                elif c["url"] in self.state["live"]:
                    title = self.state["live"].pop(c["url"])
                    self.once(f"lfb:{c['url']}:over", "FIRE", f"{title}: no longer live.", "info", first)
        except Exception as e:
            errors["lfb"] = str(e)[:150]
        try:
            places = self.settings.get("places") or []
            if not places:
                raise ValueError("no places: set incidents: places: in config.yaml")
            pat = re.compile(r"\b(" + "|".join(re.escape(p) for p in places) + r")\b", re.I)
            r = await self.http.get(MET, headers=UA, timeout=30, follow_redirects=True)
            r.raise_for_status()
            for it in ET.fromstring(r.content).iter("item"):
                title, desc = plain(it.findtext("title")), plain(it.findtext("description"))
                m = pat.search(f"{title} {desc}")
                if not m:
                    continue
                news.append(title)
                self.once(f"met:{it.findtext('guid') or it.findtext('link') or title}", "POLICE",
                          f"Met: {title}" + (f" {desc}" if desc and len(desc) < 160 else ""), "info", first)
        except Exception as e:
            errors["met"] = str(e)[:150]
        self.state["started"] = True
        cut = time.time() - KEEP_S
        self.state["said"] = {k: v for k, v in self.state["said"].items() if v >= cut}
        save_private_json(STATE_PATH, self.state)
        return {"fires": fires, "police": news, "errors": errors or None}
