"""Runs every enabled provider on its schedule, caches results (in memory and
on disk, so a restart shows data immediately) and announces updates."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import timedelta
from typing import Any

import httpx

from .config import DATA_DIR, Config
from .events import EventBus
from .provider import REGISTRY, Provider

log = logging.getLogger(__name__)

MIN_RETRY = timedelta(seconds=30)


class Hub:
    def __init__(self, config: Config, events: EventBus):
        self.config = config
        self.events = events
        self.providers: dict[str, Provider] = {}
        self.entries: dict[str, dict[str, Any]] = {}
        self._tasks: list[asyncio.Task[None]] = []
        self._http = httpx.AsyncClient(timeout=20, headers={"User-Agent": "family-dashboard/0.1"})
        self._cache_dir = DATA_DIR / "cache"

    async def start(self) -> None:
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        for pid in self.config.providers:
            if pid not in REGISTRY:
                log.warning("config enables unknown provider %r", pid)
        for pid, cls in REGISTRY.items():
            settings = self.config.provider_settings(pid)
            if settings is None:
                continue
            self.providers[pid] = cls(settings, self.config, self._http, self.events)
            self.providers[pid].hub = self
            self._load_cached(pid)
            self._tasks.append(asyncio.create_task(self._run(pid), name=f"provider:{pid}"))
            self._tasks.append(asyncio.create_task(self.providers[pid].start(), name=f"provider-start:{pid}"))
        log.info("providers running: %s", ", ".join(self.providers) or "(none)")

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self._http.aclose()

    def get(self, pid: str) -> dict[str, Any] | None:
        return self.entries.get(pid)

    def set_data(self, pid: str, data: dict[str, Any]) -> None:
        """Replace a provider's data without fetching (e.g. after an edit in /admin)."""
        entry = self.entries.setdefault(pid, {"id": pid, "data": None, "updated_at": None, "error": None})
        entry["data"] = data
        self._save_cached(pid)
        self.events.publish("data", entry)

    async def refresh_now(self, pid: str) -> dict[str, Any]:
        await self._fetch_once(self.providers[pid])
        return self.entries[pid]

    async def _run(self, pid: str) -> None:
        provider = self.providers[pid]
        failures = 0
        while True:
            ok = await self._fetch_once(provider)
            failures = 0 if ok else failures + 1
            if ok:
                delay = provider.next_refresh(self.entries[pid]["data"])
            else:
                # Exponential backoff, capped at the normal refresh interval.
                delay = min(provider.refresh, MIN_RETRY * 2 ** (failures - 1))
            # Sleep until the next refresh, or until the provider asks for one.
            try:
                await asyncio.wait_for(provider._wake.wait(), timeout=delay.total_seconds())
            except asyncio.TimeoutError:
                pass
            provider._wake.clear()

    async def _fetch_once(self, provider: Provider) -> bool:
        pid = provider.id
        entry = self.entries.setdefault(pid, {"id": pid, "data": None, "updated_at": None, "error": None})
        try:
            entry["data"] = await provider.fetch()
            entry["updated_at"] = time.time()
            entry["error"] = None
            self._save_cached(pid)
            ok = True
        except Exception as e:  # keep last good data; surface the error
            log.exception("provider %s failed", pid)
            entry["error"] = f"{type(e).__name__}: {e}"
            ok = False
        self.events.publish("data", entry)
        return ok

    def _cache_path(self, pid: str):
        return self._cache_dir / f"{pid}.json"

    def _load_cached(self, pid: str) -> None:
        path = self._cache_path(pid)
        if path.exists():
            try:
                self.entries[pid] = json.loads(path.read_text())
            except (OSError, ValueError):
                log.warning("ignoring unreadable cache for %s", pid)

    def _save_cached(self, pid: str) -> None:
        tmp = self._cache_path(pid).with_suffix(".tmp")
        tmp.write_text(json.dumps(self.entries[pid]))
        tmp.replace(self._cache_path(pid))
