"""Headlines from RSS feeds (BBC by default; any RSS 2.0 feed works).

A feed is one `url`, or several `sources` merged into one list (the Teletext cricket page:
BBC Sport and Cricinfo). Merged, the newest come first and a story both sites carry is shown once,
from the source listed first (`same_story` decides; the other site goes in its `also`).
"""

from __future__ import annotations

import asyncio
import math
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


# Words that say nothing about which story it is.
_STOP = set("""a an the and or but of to in on at for by with from as is are was were be been has have had
it its this that these those after before over into up out off new v vs says say said will can could
would his her their they he she we you who what when how why not no all more than first last""".split())


def _words(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z0-9]+", text.lower().replace("\u2019", "'").replace("'s ", " ")):
        if len(w) < 3 or w in _STOP:
            continue
        if len(w) > 5 and w.endswith("ing"):
            w = w[:-3]  # hitting/hit(t)
        elif len(w) > 4 and w.endswith("s"):
            w = w[:-1]  # wickets/wicket, hits/hit
        out.add(w)
    return out


def same_story(a: dict[str, Any], b: dict[str, Any], rare: dict[str, float]) -> bool:
    """Two sites' headlines for one story. Each word counts by how rare it is among all the
    stories (`rare`): "England", "Test" and "series" count for little, "Markram" or "Leach" a lot.
    The same story when the words they share make up 30% of the weight of the shorter one's (the
    headlines alone, or with their summaries), with at least two words in common, within two days.
    Tried on BBC Sport's and Cricinfo's cricket stories: it found the three both carried, and
    nothing else."""
    if a.get("published") and b.get("published") and abs(a["published"] - b["published"]) > 2 * 86400:
        return False

    def score(x: set[str], y: set[str]) -> float:
        both = x & y
        if len(both) < 2:
            return 0.0
        return sum(rare.get(w, 0) for w in both) / max(1e-9, min(sum(rare.get(w, 0) for w in x), sum(rare.get(w, 0) for w in y)))

    ta, tb = _words(a["title"]), _words(b["title"])
    fa, fb = ta | _words(a.get("summary") or ""), tb | _words(b.get("summary") or "")
    return max(score(ta, tb), score(fa, fb)) >= 0.3


def merge(lists: list[tuple[str, list[dict[str, Any]]]], limit: int) -> list[dict[str, Any]]:
    """Several sources' stories in one list, newest first, each story once (from the first source
    that has it; the others in its `also`)."""
    docs = [_words(f"{it['title']} {it.get('summary') or ''}") for _, items in lists for it in items]
    seen: dict[str, int] = {}
    for d in docs:
        for w in d:
            seen[w] = seen.get(w, 0) + 1
    rare = {w: math.log(len(docs) / n) for w, n in seen.items()}
    kept: list[dict[str, Any]] = []
    for name, items in lists:
        for it in items:
            twin = next((k for k in kept if k["source"] != name and same_story(k, it, rare)), None)
            if twin:
                if name not in twin["also"]:
                    twin["also"].append(name)
                twin["published"] = max(twin.get("published") or 0, it.get("published") or 0) or None  # as new as its latest telling
                continue
            kept.append({**it, "source": name, "also": []})
    kept.sort(key=lambda it: it.get("published") or 0, reverse=True)
    return kept[:limit]


@register
class News(Provider):
    id = "news"
    refresh = timedelta(minutes=10)

    async def fetch(self) -> dict[str, Any]:
        feeds: dict[str, dict[str, Any]] = self.settings.get("feeds") or DEFAULT_FEEDS
        limit = int(self.settings.get("max_items", 8))
        # Family screen: optionally hide stories mentioning these words.
        exclude: list[str] = self.settings.get("exclude", [])

        async def get(url: str, n: int, skip: list[str] = ()) -> list[dict[str, Any]]:
            r = await self.http.get(url, follow_redirects=True)
            r.raise_for_status()
            return parse_rss(r.text, n, [*exclude, *skip])

        async def one(key: str, feed: dict[str, Any]):
            if not feed.get("sources"):
                return key, {"title": feed.get("title", key), "items": await get(feed["url"], limit)}
            srcs = feed["sources"]
            got = await asyncio.gather(*(get(s["url"], limit * 2, feed.get("exclude") or []) for s in srcs), return_exceptions=True)
            lists = [(s.get("name") or s["url"], g) for s, g in zip(srcs, got) if not isinstance(g, BaseException)]
            if not lists:
                raise next(g for g in got if isinstance(g, BaseException))
            return key, {"title": feed.get("title", key), "items": merge(lists, limit)}

        results = await asyncio.gather(*(one(k, f) for k, f in feeds.items()), return_exceptions=True)
        ok = dict(r for r in results if not isinstance(r, BaseException))
        if not ok:
            raise next(r for r in results if isinstance(r, BaseException))
        return {"feeds": ok}
