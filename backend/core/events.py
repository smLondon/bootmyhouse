"""In-process pub/sub that fans events out to every connected browser (via SSE)."""

from __future__ import annotations

import asyncio
from typing import Any


class EventBus:
    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[tuple[str, Any]]] = set()

    def subscribe(self) -> asyncio.Queue[tuple[str, Any]]:
        q: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[tuple[str, Any]]) -> None:
        self._subscribers.discard(q)

    def publish(self, event: str, payload: Any) -> None:
        """event is "data" (provider refreshed) or "interrupt" (take over the
        screen, e.g. {"screen": "doorbell", "seconds": 30})."""
        for q in list(self._subscribers):
            try:
                q.put_nowait((event, payload))
            except asyncio.QueueFull:
                pass  # slow client; it'll resync on reconnect
