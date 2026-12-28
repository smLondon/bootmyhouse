"""Family photo frame.

Photos are chosen with the Google Photos Picker (Google no longer lets apps
read albums directly), downloaded once into data/photos/, and shown from
there. Any JPEG/PNG/WebP you copy into that folder is shown too.

Flow: /admin -> "Add photos" -> scan the QR code (or open the link) -> pick
photos in Google Photos -> they appear on the dashboard a minute later.
API: https://developers.google.com/photos/picker
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import re
import time
from datetime import timedelta
from typing import Any

import segno
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.google_auth import GoogleAuthError, access_token, is_connected
from ..core.provider import Provider, register

log = logging.getLogger(__name__)

API = "https://photospicker.googleapis.com/v1"
FOLDER = DATA_DIR / "photos"
MANIFEST = FOLDER / "manifest.json"
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}
CONTENT_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}

router = APIRouter(prefix="/api/photos", tags=["photos"])


def _duration(s: str | None, default: float) -> float:
    """Google's Duration JSON format, e.g. "5s" or "3.5s"."""
    m = re.fullmatch(r"([\d.]+)s", s or "")
    return float(m.group(1)) if m else default


def _load_manifest() -> dict[str, Any]:
    return json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}


def _save_manifest(m: dict[str, Any]) -> None:
    tmp = MANIFEST.with_suffix(".tmp")
    tmp.write_text(json.dumps(m, indent=1))
    tmp.replace(MANIFEST)


@register
class Photos(Provider):
    id = "photos"
    refresh = timedelta(minutes=10)
    router = router

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.job: dict[str, Any] = {"state": "idle"}
        self._task: asyncio.Task[None] | None = None

    async def fetch(self) -> dict[str, Any]:
        FOLDER.mkdir(parents=True, exist_ok=True)
        manifest = _load_manifest()
        photos = []
        for f in sorted(FOLDER.iterdir()):
            if f.suffix.lower() not in IMAGE_EXT:
                continue
            meta = manifest.get(f.name, {})
            photos.append(
                {
                    "url": f"/photos/{f.name}",
                    "name": f.name,
                    "taken": meta.get("taken"),
                    "width": meta.get("width"),
                    "height": meta.get("height"),
                }
            )
        if self.settings.get("shuffle", True):
            # Stable for the day, so the order doesn't jump on every refresh.
            random.Random(time.strftime("%Y-%m-%d")).shuffle(photos)
        return {"photos": photos}

    # --- Google Photos Picker -------------------------------------------------

    async def _auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {await access_token(self.http)}"}

    async def start_picking(self) -> dict[str, Any]:
        if self._task and not self._task.done():
            return self.job  # reuse the open session
        r = await self.http.post(f"{API}/sessions", headers=await self._auth(), json={})
        r.raise_for_status()
        session = r.json()
        self.job = {
            "state": "waiting",
            "picker_uri": session["pickerUri"],
            "session_id": session["id"],
            "added": 0,
            "skipped": 0,
        }
        self._task = asyncio.create_task(self._follow(session))
        return self.job

    async def _follow(self, session: dict[str, Any]) -> None:
        sid = session["id"]
        try:
            poll = session.get("pollingConfig", {})
            interval = _duration(poll.get("pollInterval"), 5)
            deadline = time.monotonic() + _duration(poll.get("timeoutIn"), 30 * 60)
            while True:
                await asyncio.sleep(interval)
                r = await self.http.get(f"{API}/sessions/{sid}", headers=await self._auth())
                r.raise_for_status()
                s = r.json()
                if s.get("mediaItemsSet"):
                    break
                poll = s.get("pollingConfig", poll)
                interval = _duration(poll.get("pollInterval"), interval)
                if time.monotonic() > deadline:
                    self.job["state"] = "expired"
                    return

            self.job["state"] = "downloading"
            await self._download_all(sid)
            self.job["state"] = "done"
            self.request_refresh()
        except Exception as e:
            log.exception("photo picking failed")
            self.job.update(state="error", error=str(e))
        finally:
            try:  # sessions hold access to the picked items; tidy up
                await self.http.delete(f"{API}/sessions/{sid}", headers=await self._auth())
            except Exception:
                pass

    async def _download_all(self, sid: str) -> None:
        manifest = _load_manifest()
        max_w = int(self.settings.get("max_width", 2560))
        max_h = int(self.settings.get("max_height", 1600))
        sem = asyncio.Semaphore(4)

        async def one(item: dict[str, Any]) -> None:
            if item.get("type") != "PHOTO":
                self.job["skipped"] += 1  # videos aren't shown
                return
            mf = item["mediaFile"]
            stem = hashlib.sha1(item["id"].encode()).hexdigest()[:16]
            if any(name.startswith(stem) for name in manifest):
                return  # already have it
            async with sem:
                r = await self.http.get(
                    f"{mf['baseUrl']}=w{max_w}-h{max_h}", headers=await self._auth(), follow_redirects=True
                )
                r.raise_for_status()
            ext = CONTENT_EXT.get(r.headers.get("content-type", "").split(";")[0], ".jpg")
            name = stem + ext
            (FOLDER / name).write_bytes(r.content)
            meta = mf.get("mediaFileMetadata", {})
            manifest[name] = {
                "taken": item.get("createTime"),
                "width": meta.get("width"),
                "height": meta.get("height"),
                "filename": mf.get("filename"),
            }
            self.job["added"] += 1

        page_token = None
        while True:
            params = {"sessionId": sid, "pageSize": 100}
            if page_token:
                params["pageToken"] = page_token
            r = await self.http.get(f"{API}/mediaItems", headers=await self._auth(), params=params)
            r.raise_for_status()
            body = r.json()
            await asyncio.gather(*(one(it) for it in body.get("mediaItems", [])))
            page_token = body.get("nextPageToken")
            if not page_token:
                break
        _save_manifest(manifest)

    def delete(self, name: str) -> None:
        path = FOLDER / name
        if path.parent != FOLDER or path.suffix.lower() not in IMAGE_EXT or not path.exists():
            raise FileNotFoundError(name)
        path.unlink()
        manifest = _load_manifest()
        manifest.pop(name, None)
        _save_manifest(manifest)
        self.request_refresh()


def _provider(request: Request) -> Photos:
    p = request.app.state.hub.providers.get("photos")
    if p is None:
        raise HTTPException(404, "photos provider is not enabled in config.yaml")
    return p


@router.get("/status", dependencies=admin)
def status(request: Request):
    p = _provider(request)
    entry = request.app.state.hub.get("photos") or {}
    return {
        "connected": is_connected(),
        "count": len((entry.get("data") or {}).get("photos", [])),
        "job": {k: v for k, v in p.job.items() if k != "session_id"},
    }


@router.post("/pick", dependencies=admin)
async def pick(request: Request):
    try:
        job = await _provider(request).start_picking()
    except GoogleAuthError as e:
        raise HTTPException(400, str(e))
    return {k: v for k, v in job.items() if k != "session_id"}


@router.get("/pick/qr.svg", dependencies=admin)
def pick_qr(request: Request):
    uri = _provider(request).job.get("picker_uri")
    if not uri:
        raise HTTPException(404, "No picking session")
    svg = segno.make(uri, error="m").svg_inline(scale=8, dark="#000", light="#fff", border=2)
    return Response(svg, media_type="image/svg+xml")


@router.delete("/{name}", dependencies=admin)
def delete(name: str, request: Request):
    try:
        _provider(request).delete(name)
    except FileNotFoundError:
        raise HTTPException(404, "No such photo")
    return {"ok": True}
