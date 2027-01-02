"""What's in the loft: the bulkier food and things kept up there (the list that was on the fridge).

Each thing the house has ever kept up there is remembered, in the loft or not, so the kitchen
screen can put one back with a single tap. Kept in data/loft.json; `items:` under `loft:` in
config.yaml is only the starting list, used while that file doesn't exist.

    GET    /api/loft                      the list (also the "loft" provider's data)
    POST   /api/loft  {"name": "Crisps", "in": true}   up there (added if new) / run out
    DELETE /api/loft  {"name": "Crisps"}  forgotten altogether (no longer offered)

Like ticking off an email to-do on the wall screen, changes need no password: the kitchen
tablet isn't signed in, and the dashboard only answers on the home network and the tailnet.
"""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

STATE_PATH = DATA_DIR / "loft.json"
MAX_ITEMS = 80

router = APIRouter(prefix="/api/loft", tags=["loft"])


def tidy_name(name: str) -> str:
    """ "  tins of tomatoes " -> "Tins of tomatoes": one space between words, a capital first."""
    name = " ".join(name.split())[:40]
    return name[:1].upper() + name[1:]


@register
class Loft(Provider):
    id = "loft"
    refresh = timedelta(hours=6)  # nothing to fetch: it changes only by the endpoints below
    router = router

    def load(self) -> list[dict[str, Any]]:
        saved = load_json(STATE_PATH)
        if saved is not None:
            return saved.get("items") or []
        return [{"name": tidy_name(n), "in": True, "at": 0} for n in self.settings.get("items") or [] if str(n).strip()]

    def view(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        by_name = sorted(items, key=lambda i: i["name"].lower())
        return {
            "items": [i["name"] for i in by_name if i["in"]],
            "out": [i["name"] for i in by_name if not i["in"]],
            "changed": max((i.get("at") or 0 for i in items), default=0) or None,
        }

    async def fetch(self) -> dict[str, Any]:
        return self.view(self.load())

    def change(self, name: str, there: bool | None) -> dict[str, Any]:
        """Put a thing in the loft (True), mark it run out (False), or forget it (None)."""
        name = tidy_name(name)
        if not name:
            raise HTTPException(400, "No name")
        items = self.load()
        same = [i for i in items if i["name"].lower() == name.lower()]
        if there is None:
            items = [i for i in items if i not in same]
        elif same:
            same[0].update({"in": there, "at": time.time()})
        elif there:
            if len(items) >= MAX_ITEMS:
                raise HTTPException(400, f"The list is full ({MAX_ITEMS} things)")
            items.append({"name": name, "in": True, "at": time.time()})
        save_private_json(STATE_PATH, {"items": items})
        data = self.view(items)
        self.hub.set_data(self.id, data)
        return data


class Change(BaseModel):
    name: str = Field(max_length=60)
    # The JSON key is "in" (a Python keyword, hence the alias).
    there: bool = Field(True, alias="in")


class Forget(BaseModel):
    name: str = Field(max_length=60)


def _loft(request: Request) -> Loft:
    p = request.app.state.hub.providers.get("loft")
    if p is None:
        raise HTTPException(404, "loft isn't enabled under providers: in config.yaml")
    return p


@router.get("")
def get_loft(request: Request):
    return _loft(request).view(_loft(request).load())


@router.post("")
def set_item(body: Change, request: Request):
    return _loft(request).change(body.name, body.there)


@router.delete("")
def forget_item(body: Forget, request: Request):
    return _loft(request).change(body.name, None)
