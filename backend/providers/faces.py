"""Who's been at the door: the faces in each Ring motion and ring, found by our own server
(deploy/faces/: OpenCV on the Oracle server, over Tailscale; not Gemini) and named here.

After each ring or motion (the "ring_event" from backend/providers/ring.py) it waits `delay_s`
(Ring needs a minute or so to finish the video), then sends the event's video to the server,
or, with no video (no Ring Protect, or not ready), the doorbell's picture from that moment. The
server sends back each person seen once: a crop of their face and a fingerprint (128 numbers).
Here each fingerprint is compared with the faces people have been tagged with: the closest, if
close enough (`match`, cosine), gives the name; otherwise "unknown person". Nothing waits on it:
the doorbell alert is as before.

Names come only from tagging: on the phone page ("Who's been at the door") a face is tapped and
named, and its fingerprint is kept for that person (data/faces/people.json, with the crop). Family
and the people the family name (the family's choice, 21 Dec 2026); strangers stay "unknown",
with no profile kept. Earlier unknown faces that match a newly tagged one are named too.

Kept for `keep_days` (30): each event's result (data/faces/log.json) and its face crops
(data/faces/crops/). The tagged faces stay until removed. A logbook line for each event with a
face ("At the door (bell): Adam and an unknown person").

    faces:            (config.yaml, under providers:)
      url: ${FACES_URL}    # http://<server>:5001 (Tailscale), in the Pi's .env
      key: ${FACES_KEY}    # the server's /etc/faces.env
      # delay_s: 90
      # match: 0.37        # SFace cosine; OpenCV's own suggestion is 0.363
      # keep_days: 30

    GET    /api/faces                    (admin) the last 30 days and the people known
    GET    /api/faces/crop/{file}        (admin) a face's picture
    POST   /api/faces/{face}/name {name} (admin) "this is <name>": teaches it, names its look-alikes
    POST   /api/faces/{face}/unknown     (admin) not that person after all (and not taught)
    DELETE /api/faces/people/{name}      (admin) forget a person's faces
    POST   /api/faces/look-back {hours, redo} (admin) the events of the last hours (max 48) not yet
                                         looked at; with redo, those already looked at again too
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import shutil
import time
from datetime import timedelta
from typing import Any

import numpy as np
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..core import logbook
from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

DIR = DATA_DIR / "faces"
CROPS = DIR / "crops"  # each event's faces, kept keep_days
TAUGHT = DIR / "people"  # the faces people were tagged with, kept
LOG = DIR / "log.json"
PEOPLE = DIR / "people.json"
# match: SFace cosine. On our doorbell's videos one person scores 0.3-0.46 against themselves
# (head turned, blur) and different people at most 0.3; OpenCV's own suggestion is 0.363.
DEFAULTS: dict[str, Any] = {"delay_s": 90, "match": 0.37, "keep_days": 30}
RING_IMAGES = DATA_DIR / "ring"
RING_IMAGE = re.compile(r"(\d+)-(\d+)-(\w+)\.jpg")
SAFE = re.compile(r"[^A-Za-z0-9_.-]")

router = APIRouter()


def _unit(v: list[float]) -> np.ndarray:
    a = np.asarray(v, dtype=np.float32)
    return a / (np.linalg.norm(a) or 1)


def drop_logbook_lines(since: float) -> None:
    """This watcher's logbook lines since then (before they're written again)."""
    path = logbook.LOG_PATH
    if not path.exists():
        return
    import json

    keep = []
    for line in path.read_text().splitlines():
        try:
            e = json.loads(line)
            if e.get("icon") == "face" and e.get("t", 0) >= since:
                continue
        except ValueError:
            pass
        keep.append(line)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(f"{x}\n" for x in keep))
    tmp.replace(path)


def names_text(names: list[str | None]) -> str:
    """["Adam", None, None] -> "Adam and 2 unknown people"."""
    known = [n for n in dict.fromkeys(n for n in names if n)]
    unknown = sum(1 for n in names if not n)
    parts = known + ([f"{unknown} unknown people" if unknown > 1 else "an unknown person"] if unknown else [])
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


@register
class Faces(Provider):
    id = "faces"
    refresh = timedelta(minutes=10)
    router = router

    def __init__(self, *a: Any, **kw: Any):
        super().__init__(*a, **kw)
        for d in (DIR, CROPS, TAUGHT):
            d.mkdir(parents=True, exist_ok=True)
        self.entries: list[dict[str, Any]] = (load_json(LOG) or {}).get("entries", [])
        self.people: dict[str, list[dict[str, Any]]] = (load_json(PEOPLE) or {}).get("people", {})
        self._busy = asyncio.Semaphore(1)  # one event at a time: the server's CPU, Ring's patience
        self._tasks: set[asyncio.Task] = set()

    def opt(self, key: str) -> Any:
        return self.settings.get(key, DEFAULTS.get(key))

    # --- what the phone page shows --------------------------------------------------------

    async def fetch(self) -> dict[str, Any]:
        self.prune()
        return self.summary()

    def summary(self) -> dict[str, Any]:
        """For /api/data (open to the screens on the home network): no names, no faces. Those are
        in /api/faces, behind the admin password."""
        return {"ready": bool(self.opt("url") and self.opt("key")), "events": len(self.entries), "people": len(self.people)}

    def public(self) -> dict[str, Any]:
        def face(f: dict[str, Any]) -> dict[str, Any]:
            return {k: f.get(k) for k in ("id", "name", "taught", "similarity", "size")} | {"crop": f"/api/faces/crop/{f['id']}.jpg"}

        return {
            "ready": bool(self.opt("url") and self.opt("key")),
            "entries": [{k: v for k, v in e.items() if k != "faces"} | {"faces": [face(f) for f in e.get("faces", [])]} for e in self.entries[::-1][:60]],
            "people": [
                {"name": n, "faces": len(fs), "crop": f"/api/faces/crop/{fs[-1]['crop']}" if fs and fs[-1].get("crop") else None}
                for n, fs in sorted(self.people.items())
            ],
        }

    def save(self) -> None:
        save_private_json(LOG, {"entries": self.entries})
        save_private_json(PEOPLE, {"people": self.people})

    def changed(self) -> None:
        self.save()
        self.hub.set_data(self.id, self.summary())

    def prune(self) -> None:
        """Older than keep_days: gone, with their crops (the taught faces stay)."""
        cutoff = time.time() - float(self.opt("keep_days")) * 86400
        old = [e for e in self.entries if e["t"] < cutoff]
        if not old:
            return
        for e in old:
            for f in e.get("faces", []):
                (CROPS / f"{f['id']}.jpg").unlink(missing_ok=True)
        self.entries = [e for e in self.entries if e["t"] >= cutoff]
        self.save()
        log.info("faces: %d events over %s days old cleared", len(old), self.opt("keep_days"))

    # --- the work: each Ring event, a while later ---------------------------------------

    async def start(self) -> None:
        q = self.events.subscribe()
        try:
            while True:
                event, payload = await q.get()
                if event == "ring_event" and isinstance(payload, dict) and self.opt("url") and self.opt("key"):
                    t = asyncio.create_task(self.later(payload))
                    self._tasks.add(t)
                    t.add_done_callback(self._tasks.discard)
        finally:
            self.events.unsubscribe(q)

    async def later(self, ev: dict[str, Any]) -> None:
        await asyncio.sleep(float(self.opt("delay_s")))
        async with self._busy:
            try:
                await self.look(ev)
            except Exception:
                log.exception("faces: event %s", ev.get("id"))

    async def server(self, path: str, body: bytes) -> dict[str, Any]:
        r = await self.http.post(f"{str(self.opt('url')).rstrip('/')}{path}", content=body, headers={"X-Key": str(self.opt("key"))}, timeout=120)
        r.raise_for_status()
        return r.json()

    def picture_for(self, ev: dict[str, Any]) -> bytes | None:
        """The doorbell's picture from that moment (taken when the event came, or just after)."""
        best = None
        for f in RING_IMAGES.glob(f"{ev.get('device_id')}-*.jpg"):
            m = RING_IMAGE.fullmatch(f.name)
            if m and -15 <= int(m[2]) - ev["at"] <= 180 and (best is None or abs(int(m[2]) - ev["at"]) < abs(int(best[0]) - ev["at"])):
                best = (int(m[2]), f)
        return best[1].read_bytes() if best else None

    async def look(self, ev: dict[str, Any]) -> None:
        ring = self.hub.providers.get("ring")
        video = await ring.recording(ev["device_id"], ev["id"]) if ring and ev.get("id") else None
        source, result = None, None
        if video:
            source, result = "video", await self.server("/video", video)
        else:
            pic = self.picture_for(ev)
            if pic:
                source, result = "picture", await self.server("/image", pic)
        found = (result or {}).get("faces") or []
        entry: dict[str, Any] = {"id": str(ev.get("id") or int(ev["at"])), "t": ev["at"], "kind": ev.get("kind"), "source": source, "faces": []}
        for i, f in enumerate(found):
            fid = f"{entry['id']}-{i}"
            if f.get("crop"):
                (CROPS / f"{fid}.jpg").write_bytes(base64.b64decode(f["crop"]))
            views = f.get("embeddings") or [f["embedding"]]  # the same person, up to 3 frames
            name, sim = self.match(views)
            entry["faces"].append(
                {"id": fid, "name": name, "similarity": sim, "taught": False, "size": f.get("size"), "seen": f.get("seen", 1), "embedding": f["embedding"], "views": views}
            )
        self.entries.append(entry)
        self.changed()
        where = "At the door (bell)" if ev.get("kind") == "ding" else "Motion at the door"
        if entry["faces"]:
            text = f"{where}: {names_text([f['name'] for f in entry['faces']])}"
            logbook.record("security", text, "face", **({"t": ev["at"]} if time.time() - ev["at"] > 600 else {}))
        else:
            text = f"{where}: {'no face seen' if source else 'no video or picture to look at'}"
        log.info("faces: %s (%s, %d faces)", text, source or "nothing", len(entry["faces"]))

    async def look_back(self, hours: float, redo: bool = False) -> int:
        """The Ring events of the last `hours` not looked at yet (e.g. from before this was set up),
        oldest first, in the background. Returns how many. With `redo`, the ones already looked at
        too: their results, crops and logbook lines replaced (the tagged faces stay)."""
        ring = self.hub.providers.get("ring")
        if ring is None:
            raise HTTPException(404, "ring is not enabled")
        client = await ring._client()
        since = time.time() - hours * 3600
        if redo:
            for e in [e for e in self.entries if e["t"] >= since]:
                for f in e.get("faces", []):
                    (CROPS / f"{f['id']}.jpg").unlink(missing_ok=True)
            self.entries = [e for e in self.entries if e["t"] < since]
            drop_logbook_lines(since)
            self.changed()
        seen = {e["id"] for e in self.entries}
        todo = []
        for d in ring._doorbells(client):
            for h in await d.async_history(limit=100):
                at = h["created_at"].timestamp()
                if h.get("kind") in ("ding", "motion") and at >= since and str(h["id"]) not in seen:
                    todo.append({"id": h["id"], "kind": h["kind"], "device_id": d.id, "device": d.name, "at": at})
        todo.sort(key=lambda e: e["at"])

        async def run() -> None:
            for ev in todo:
                async with self._busy:
                    try:
                        await self.look(ev)
                    except Exception:
                        log.exception("faces: looking back at %s", ev["id"])
            self.entries.sort(key=lambda e: e["t"])
            self.changed()
            log.info("faces: looked back at %d events", len(todo))

        t = asyncio.create_task(run())
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return len(todo)

    def match(self, views: list[list[float]]) -> tuple[str | None, float | None]:
        """The tagged person this face (one or more views of it) is closest to, if close enough."""
        best, best_sim = None, -1.0
        for v in views:
            e = _unit(v)
            for name, faces in self.people.items():
                for f in faces:
                    for t in f.get("views") or [f["embedding"]]:
                        sim = float(np.dot(e, _unit(t)))
                        if sim > best_sim:
                            best, best_sim = name, sim
        if best_sim < 0:
            return None, None
        return (best if best_sim >= float(self.opt("match")) else None), round(best_sim, 3)

    # --- tagging ------------------------------------------------------------------------

    def find(self, fid: str) -> dict[str, Any]:
        for e in self.entries:
            for f in e.get("faces", []):
                if f["id"] == fid:
                    return f
        raise HTTPException(404, "no such face (gone after 30 days?)")

    def teach(self, fid: str, name: str) -> int:
        """This face is <name>: kept as one of theirs, and the unknown faces like it named too."""
        f = self.find(fid)
        name = " ".join(name.split())[:40]
        if not name:
            raise HTTPException(400, "a name")
        crop = f"taught-{SAFE.sub('_', name)}-{fid}.jpg"
        if (CROPS / f"{fid}.jpg").exists():
            shutil.copyfile(CROPS / f"{fid}.jpg", TAUGHT / crop)
        self.untaught(fid)
        self.people.setdefault(name, []).append(
            {"face": fid, "embedding": f["embedding"], "views": f.get("views") or [f["embedding"]], "crop": crop, "at": time.time()}
        )
        f.update(name=name, taught=True, similarity=1.0)
        more = 0
        for e in self.entries:
            for g in e.get("faces", []):
                if not g["name"]:
                    n, sim = self.match(g.get("views") or [g["embedding"]])
                    if n and n not in g.get("not", []):
                        g.update(name=n, similarity=sim)
                        more += 1
        self.changed()
        log.info("faces: %s tagged as %s (%d earlier faces named too)", fid, name, more)
        return more

    def untaught(self, fid: str) -> None:
        for name in list(self.people):
            self.people[name] = [p for p in self.people[name] if p["face"] != fid]
            if not self.people[name]:
                del self.people[name]


def _faces(request: Request) -> Faces:
    p = request.app.state.hub.providers.get("faces")
    if p is None:
        raise HTTPException(404, "faces is not enabled in config.yaml")
    return p


@router.get("/api/faces", dependencies=admin)
def get_faces(request: Request):
    return _faces(request).public()


@router.get("/api/faces/crop/{file}", dependencies=admin)
def crop(file: str):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.jpg", file):
        raise HTTPException(404)
    for d in (CROPS, TAUGHT):
        if (d / file).is_file():
            return FileResponse(d / file, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})
    raise HTTPException(404)


class Name(BaseModel):
    name: str


@router.post("/api/faces/{fid}/name", dependencies=admin)
def name_face(fid: str, body: Name, request: Request):
    more = _faces(request).teach(fid, body.name)
    return {"ok": True, "also_named": more}


@router.post("/api/faces/{fid}/unknown", dependencies=admin)
def unknown_face(fid: str, request: Request):
    p = _faces(request)
    f = p.find(fid)
    p.untaught(fid)
    if f.get("name"):
        f["not"] = [*f.get("not", []), f["name"]]  # not named them again by a later tagging
    f.update(name=None, taught=False)
    p.changed()
    return {"ok": True}


class LookBack(BaseModel):
    hours: float = 24
    redo: bool = False


@router.post("/api/faces/look-back", dependencies=admin)
async def look_back(body: LookBack, request: Request):
    p = _faces(request)
    if not (p.opt("url") and p.opt("key")):
        raise HTTPException(409, "FACES_URL and FACES_KEY not set")
    return {"ok": True, "events": await p.look_back(min(max(body.hours, 0.1), 48), body.redo)}


@router.delete("/api/faces/people/{name}", dependencies=admin)
def forget_person(name: str, request: Request):
    p = _faces(request)
    if name not in p.people:
        raise HTTPException(404, "no one by that name")
    for f in p.people.pop(name):
        (TAUGHT / f["crop"]).unlink(missing_ok=True)
    for e in p.entries:
        for g in e.get("faces", []):
            if g["name"] == name:
                g.update(name=None, taught=False)
    p.changed()
    return {"ok": True}
