"""The provider contract. A provider fetches data for one screen (or several)
on its own refresh interval. To add one, drop a module in backend/providers/
that defines a @register-decorated Provider subclass, then enable it under
`providers:` in config.yaml."""

from __future__ import annotations

import asyncio
import importlib
import pkgutil
from abc import ABC, abstractmethod
from datetime import timedelta
from typing import TYPE_CHECKING, Any, ClassVar

import httpx
from fastapi import APIRouter

if TYPE_CHECKING:
    from .config import Config
    from .events import EventBus


class Provider(ABC):
    id: ClassVar[str]
    refresh: ClassVar[timedelta] = timedelta(minutes=15)
    # Optional extra HTTP endpoints (e.g. /api/photos/...). Handlers can reach
    # the running instance via request.app.state.hub.providers[id].
    router: ClassVar[APIRouter | None] = None

    def __init__(self, settings: dict[str, Any], config: Config, http: httpx.AsyncClient, events: EventBus):
        self.settings = settings
        self.config = config
        self.http = http
        self.events = events
        self._wake = asyncio.Event()
        # Set by the hub, so a provider can read another's latest data
        # (e.g. travel reads calendar events): self.hub.get("calendar").
        self.hub: Any = None

    @abstractmethod
    async def fetch(self) -> dict[str, Any]:
        """Return JSON-serialisable data. Raise on failure; the hub keeps the
        last good result and retries with backoff."""

    def request_refresh(self) -> None:
        """Ask the hub to run fetch() again now rather than at the next interval."""
        self._wake.set()

    def next_refresh(self, data: dict[str, Any]) -> timedelta:
        """How long to wait after a successful fetch. Override to poll faster
        at times that matter (e.g. while a match is live)."""
        return self.refresh

    async def start(self) -> None:
        """Optional hook for long-lived work (e.g. a push listener that
        publishes interrupts). Called once after the first fetch is scheduled."""


REGISTRY: dict[str, type[Provider]] = {}


def register(cls: type[Provider]) -> type[Provider]:
    if cls.id in REGISTRY:
        raise ValueError(f"Duplicate provider id: {cls.id}")
    REGISTRY[cls.id] = cls
    return cls


def discover() -> None:
    """Import every module in backend.providers so their @register runs."""
    from .. import providers

    for mod in pkgutil.iter_modules(providers.__path__):
        importlib.import_module(f"{providers.__name__}.{mod.name}")
