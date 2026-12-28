"""Headlines from RSS feeds (BBC by default; any RSS 2.0 feed works)."""

from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from datetime import timedelta
from email.utils import parsedate_to_datetime
from typing import Any

from ..core.provider import Provider, register

MEDIA_NS = "{http://search.yahoo.com/mrss/}"

DEFAULT_FEEDS = {
    "news": {"title": "BBC News", "url": "https://feeds.bbci.co.uk/news/rss.xml"},
    "sport": {"title": "BBC Sport", "url": "https://feeds.bbci.co.uk/sport/rss.xml"},
}

# BBC thumbnails are 240px wide; the same image server will resize on request.
_BBC_SIZE = re.compile(r"(ichef\.bbci\.co\.uk/ace/standard/)\d+/")


def _resize(url: str | None, width: int) -> str | None:
    return _BBC_SIZE.sub(rf"\g<1>{width}/", url) if url else None


def parse_rss(xml: str, limit: int, exclude: list[str] = ()) -> list[dict[str, Any]]:
    root = ET.fromstring(xml)
    items, seen = [], set()
    blocked = [w.lower() for w in exclude]
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        summary = (it.findtext("description") or "").strip()
        if not title or title in seen:
            continue
        seen.add(title)
        text = f"{title} {summary}".lower()
        if any(w in text for w in blocked):
            continue
        thumb = it.find(f"{MEDIA_NS}thumbnail")
        image = thumb.get("url") if thumb is not None else None
        pub = it.findtext("pubDate")
        items.append(
            {
                "title": title,
                "summary": summary,
                "published": parsedate_to_datetime(pub).timestamp() if pub else None,
                "image": _resize(image, 976),
                "thumb": _resize(image, 480),
            }
        )
        if len(items) == limit:
            break
    return items


@register
class News(Provider):
    id = "news"
    refresh = timedelta(minutes=10)

    async def fetch(self) -> dict[str, Any]:
        feeds: dict[str, dict[str, str]] = self.settings.get("feeds") or DEFAULT_FEEDS
        limit = int(self.settings.get("max_items", 8))
        # Family screen: optionally hide stories mentioning these words.
        exclude: list[str] = self.settings.get("exclude", [])

        async def one(key: str, feed: dict[str, str]):
            r = await self.http.get(feed["url"], follow_redirects=True)
            r.raise_for_status()
            return key, {"title": feed.get("title", key), "items": parse_rss(r.text, limit, exclude)}

        results = await asyncio.gather(*(one(k, f) for k, f in feeds.items()), return_exceptions=True)
        ok = dict(r for r in results if not isinstance(r, BaseException))
        if not ok:
            raise next(r for r in results if isinstance(r, BaseException))
        return {"feeds": ok}
