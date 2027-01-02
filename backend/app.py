"""Family dashboard backend.

Run (dev):  .venv/bin/uvicorn backend.app:app --reload --port 8000
"""

from __future__ import annotations

import asyncio
import json
import time
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .core import admin as admin_api
from .core import bedside, boilercam, car, demo, holidays, kidsroom, logbook, mcp, office, phone, quiz, ssn, stats, stream, system, teletext, views
from .core.admin import admin
from .core.config import DATA_DIR, ROOT, load_config
from .core.events import EventBus
from .core.hub import Hub
from .core.provider import REGISTRY, discover

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# httpx logs every request URL, and some (calendar feeds) contain secrets.
logging.getLogger("httpx").setLevel(logging.WARNING)

config = load_config()
events = EventBus()
hub = Hub(config, events)
discover()
demo.setup(config)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await hub.start()
    sampler = asyncio.create_task(system.sampler())
    yield
    sampler.cancel()
    await hub.stop()


app = FastAPI(title="Family Dashboard", lifespan=lifespan)
app.state.hub = hub
app.include_router(admin_api.router)
app.include_router(phone.router)
app.include_router(logbook.router)
app.include_router(stats.router)
app.include_router(bedside.router)
app.include_router(kidsroom.router)
app.include_router(office.router)
app.include_router(mcp.router)
app.include_router(car.router)
app.include_router(boilercam.router)
app.include_router(stream.router)
app.include_router(teletext.router)
app.include_router(ssn.router)
app.include_router(quiz.router)
app.include_router(demo.router)
app.include_router(views.router)
app.include_router(holidays.router)


@app.middleware("http")
async def funnel_only_the_car(request: Request, call_next):
    """Tailscale Funnel brings requests in from the internet, and marks them with this header.
    It's set up for the car display's address only (core/car.py), but if it were ever set up
    wider, nothing else answers them: the rest of the dashboard is for the home and the tailnet."""
    if request.headers.get("tailscale-funnel-request") and request.url.path != "/api/car":
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    return await call_next(request)


@app.middleware("http")
async def demo_names(request: Request, call_next):
    """Demo mode (core/demo.py): the family's names and the local places swapped in every JSON
    answer the screens get. Not /api/admin/ (the admin page), nor the Muse's /mcp."""
    response = await call_next(request)
    path = request.url.path
    if (not demo.on() or request.method != "GET" or not path.startswith("/api/") or path.startswith("/api/admin")
            or not response.headers.get("content-type", "").startswith("application/json")):
        return response
    body = b"".join([chunk async for chunk in response.body_iterator])
    new = demo.scrub_json(body)
    headers = {k: v for k, v in response.headers.items() if k.lower() not in ("content-length", "etag")}
    return Response(new if new is not None else body, status_code=response.status_code, headers=headers, media_type="application/json")


for _cls in REGISTRY.values():
    if _cls.router is not None:
        app.include_router(_cls.router)


@app.get("/api/config")
def get_config():
    return config.public()


@app.get("/api/data")
def all_data():
    return demo.view(hub).entries


@app.get("/api/data/{pid}")
def provider_data(pid: str):
    entry = demo.view(hub).get(pid)
    if entry is None:
        raise HTTPException(404, f"No data for provider {pid!r}")
    return entry


@app.post("/api/refresh/{pid}", dependencies=admin)
async def refresh(pid: str):
    if pid not in hub.providers:
        raise HTTPException(404, f"Provider {pid!r} is not enabled")
    return await hub.refresh_now(pid)


@app.get("/api/events")
async def stream(request: Request):
    """Server-sent events: `data` when a provider refreshes, `interrupt` to
    take over the screen. Browsers reconnect automatically if this drops."""
    q = events.subscribe()
    from .providers.speaker import athaan_card

    card = athaan_card(request.app.state.hub)
    sec = request.app.state.hub.providers.get("security")
    siren = sec.siren_card() if sec else None

    async def gen():
        try:
            yield "retry: 3000\n\n"
            # The athaan's card, if it's on now: a screen that's only just connected (the LG TV, woken
            # for it, or one that reloaded) still shows it, for what's left of its 3 minutes.
            # The alarm's warning likewise (the TVs, switched on for it).
            if siren:
                it = {"screen": "alarm", "seconds": round(siren["until"] - time.time()), "options": {"source": siren["source"], "at": siren["at"]}}
                yield f"event: interrupt\ndata: {json.dumps(it)}\n\n"
            elif card and card["until"] - time.time() > 15:
                it = {"screen": "athaan", "seconds": round(card["until"] - time.time()), "options": {"prayer": card["prayer"]}}
                yield f"event: interrupt\ndata: {json.dumps(it)}\n\n"
            while not await request.is_disconnected():
                try:
                    event, payload = await asyncio.wait_for(q.get(), timeout=15)
                    if demo.on() and event != "control":
                        payload = demo.entry(payload) if event == "data" else demo.scrub(payload)
                    yield f"event: {event}\ndata: {json.dumps(payload)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            events.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.get("/admin", dependencies=admin)
def admin_page():
    """Management page: status, remote control, photos, to-dos. Needs ADMIN_PASSWORD from other devices."""
    # no-cache: browsers check for a newer page each time, so changes show straight away.
    return FileResponse(ROOT / "backend" / "admin" / "index.html", headers={"Cache-Control": "no-cache"})


# Downloaded / local photos for the photo frame screen.
_photos = DATA_DIR / "photos"
_photos.mkdir(parents=True, exist_ok=True)
app.mount("/photos", StaticFiles(directory=_photos), name="photos")

# Serve the built frontend in production (npm run build → frontend/dist).
_dist = ROOT / "frontend" / "dist"
if _dist.exists():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="frontend")
