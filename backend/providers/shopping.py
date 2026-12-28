"""Shopping list from LystBot (lystbot.com).

In the LystBot app: Settings > AI Agents > create an API key, and put it in
.env as LYSTBOT_API_KEY. By default every shopping-type list the key can
see is shown; `lists: [Groceries]` picks lists by title, in that order.

Read-only: items are ticked off in the app, and leave the screen within a
couple of minutes.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from ..core.provider import Provider, register

API = "https://lystbot.com/api/v1"
OTHER = "Other"


def tidy(lst: dict[str, Any]) -> dict[str, Any]:
    """A list's unticked items, grouped by category in the app's order."""
    cats = sorted(lst.get("categories") or [], key=lambda c: c.get("position") or 0)
    names = {c["id"]: c["name"] for c in cats}
    groups: dict[str, list[dict[str, Any]]] = {c["name"]: [] for c in cats}
    groups[OTHER] = []
    ticked = 0
    for it in sorted(lst.get("items") or [], key=lambda i: i.get("position") or 0):
        if it.get("checked"):
            ticked += 1
            continue
        qty = it.get("quantity") or 1
        groups[names.get(it.get("category_id"), OTHER)].append(
            {
                "id": it["id"],
                "text": (it.get("text") or "").strip(),
                # "2 litres", "x3"; nothing for the usual single item.
                "amount": f"{qty:g} {it['unit']}" if it.get("unit") else (f"×{qty:g}" if qty != 1 else None),
            }
        )
    return {
        "id": lst["id"],
        "title": lst.get("title") or "Shopping",
        "emoji": lst.get("emoji"),
        "groups": [{"name": n, "items": items} for n, items in groups.items() if items],
        "count": sum(len(v) for v in groups.values()),
        "ticked": ticked,
        "updated_at": lst.get("updated_at"),
    }


@register
class Shopping(Provider):
    id = "shopping"
    refresh = timedelta(minutes=2)  # free plan allows 100 requests a minute

    async def get(self, path: str) -> Any:
        r = await self.http.get(
            self.settings.get("base_url", API) + path,
            headers={"Authorization": f"Bearer {self.settings['api_key']}"},
        )
        if r.status_code in (401, 403):
            raise RuntimeError("LystBot rejected the API key: check LYSTBOT_API_KEY in .env")
        r.raise_for_status()
        return r.json()

    async def fetch(self) -> dict[str, Any]:
        if not self.settings.get("api_key"):
            raise RuntimeError("Set LYSTBOT_API_KEY in .env (LystBot app > Settings > AI Agents)")
        lists = (await self.get("/lists")).get("lists", [])
        wanted = [t.casefold() for t in self.settings.get("lists") or []]
        if wanted:
            lists = sorted(
                (l for l in lists if (l.get("title") or "").casefold() in wanted),
                key=lambda l: wanted.index(l["title"].casefold()),
            )
        else:
            lists = [l for l in lists if l.get("type") == "shopping"]
        if not lists:
            raise RuntimeError(
                "No LystBot shopping lists found: create one in the app, or check `lists:` in config.yaml"
            )
        return {"lists": [tidy(await self.get(f"/lists/{l['id']}")) for l in lists]}
