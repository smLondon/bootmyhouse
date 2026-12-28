"""Face finder for the family dashboard (runs on the Oracle server, /opt/faces).

Finds faces in a doorbell picture or video and returns, for each person seen, a crop of their
face and a 128-number "fingerprint" (OpenCV's SFace). It keeps nothing: who's who is worked out
on the Pi, which holds the tagged faces.

    POST /image  (body: a JPEG)     -> {"faces": [...]}
    POST /video  (body: an MP4)     -> {"faces": [...], "frames": n}
    GET  /health                    -> {"ok": true}

Each face: {"box": [x, y, w, h], "score": 0.93, "size": 74, "quality": 0.8, "at": 2.5 (video
seconds), "embedding": [128 floats, unit length], "crop": "<base64 JPEG>", "seen": frames,
"embeddings": [up to 3 of that person's fingerprints, the clearest first]}. From a video, the
same person in several frames comes back once, the clearest one: faces are grouped when alike
enough to any face already in the group (so a turn of the head is followed frame to frame).

Models (opencv_zoo, in models/): YuNet face detection (MIT) and SFace recognition (Apache 2.0).
Requests need the header X-Key: $FACES_KEY (from /etc/faces.env).
"""

from __future__ import annotations

import asyncio
import base64
import os
import tempfile
import threading

import cv2
import numpy as np
from fastapi import FastAPI, Header, HTTPException, Request

HERE = os.path.dirname(os.path.abspath(__file__))
KEY = os.environ.get("FACES_KEY", "")
MIN_SCORE = 0.8  # the detector's confidence
MIN_SIZE = 28  # px: smaller faces can't be told apart
# cosine: two faces in one video this alike are the same person. Measured on our doorbell's
# videos: one person across frames 0.3-0.46, two different people at most 0.3.
SAME_PERSON = 0.35
FRAMES = 16  # from a video, at most this many frames, spread over its first MAX_SECONDS
MAX_SECONDS = 20
MAX_BYTES = 40 * 1024 * 1024

app = FastAPI()
_lock = threading.Lock()  # the OpenCV models aren't safe to share between threads
_det = cv2.FaceDetectorYN.create(os.path.join(HERE, "models/face_detection_yunet_2023mar.onnx"), "", (320, 320), MIN_SCORE, 0.3, 50)
_rec = cv2.FaceRecognizerSF.create(os.path.join(HERE, "models/face_recognition_sface_2021dec.onnx"), "")


def check(key: str | None) -> None:
    if not KEY or key != KEY:
        raise HTTPException(401, "X-Key")


def faces_in(img: np.ndarray, at: float | None = None) -> list[dict]:
    """Every face in one picture, with its fingerprint and crop."""
    h, w = img.shape[:2]
    # Small pictures (the doorbell's 640x360) are doubled first: the detector misses small faces.
    scale = 2.0 if max(h, w) < 1000 else 1.0
    big = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC) if scale != 1 else img
    out = []
    with _lock:
        _det.setInputSize((big.shape[1], big.shape[0]))
        _, found = _det.detect(big)
        for f in found if found is not None else []:
            size = float(min(f[2], f[3]) / scale)
            if f[14] < MIN_SCORE or size < MIN_SIZE:
                continue
            aligned = _rec.alignCrop(big, f)
            emb = _rec.feature(aligned).flatten().astype(np.float32)
            emb /= np.linalg.norm(emb) or 1
            sharp = cv2.Laplacian(cv2.cvtColor(aligned, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var()
            # A bigger, surer, sharper face is a better one to keep and to show.
            quality = float(f[14]) * min(1.0, size / 80) * min(1.0, sharp / 150)
            x, y, bw, bh = (f[:4] / scale).tolist()
            pad = 0.35
            x0, y0 = max(0, int(x - bw * pad)), max(0, int(y - bh * pad))
            x1, y1 = min(w, int(x + bw * (1 + pad))), min(h, int(y + bh * (1 + pad)))
            ok, jpg = cv2.imencode(".jpg", img[y0:y1, x0:x1], [cv2.IMWRITE_JPEG_QUALITY, 90])
            out.append({
                "box": [round(x), round(y), round(bw), round(bh)],
                "score": round(float(f[14]), 3),
                "size": round(size),
                "quality": round(quality, 3),
                "at": at,
                "embedding": [round(float(v), 5) for v in emb],
                "crop": base64.b64encode(jpg.tobytes()).decode() if ok else None,
            })
    return out


def best_per_person(faces: list[dict]) -> list[dict]:
    """The same person in several frames: kept once, the best-quality one."""
    if not faces:
        return []
    e = np.array([f["embedding"] for f in faces], dtype=np.float32)
    alike = e @ e.T >= SAME_PERSON
    group = list(range(len(faces)))  # each face's group, joined when any two faces are alike

    def root(i: int) -> int:
        while group[i] != i:
            group[i] = group[group[i]]
            i = group[i]
        return i

    for i in range(len(faces)):
        for j in range(i + 1, len(faces)):
            if alike[i, j]:
                group[root(i)] = root(j)
    people: dict[int, list[dict]] = {}
    for i, f in enumerate(faces):
        people.setdefault(root(i), []).append(f)
    out = []
    for fs in people.values():
        fs.sort(key=lambda f: -f["quality"])
        out.append(fs[0] | {"seen": len(fs), "embeddings": [f["embedding"] for f in fs[:3]]})
    return sorted(out, key=lambda f: -f["quality"])


async def body(request: Request) -> bytes:
    data = await request.body()
    if not data:
        raise HTTPException(400, "no body")
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "too big")
    return data


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/image")
async def image(request: Request, x_key: str | None = Header(None)):
    check(x_key)
    img = cv2.imdecode(np.frombuffer(await body(request), np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(400, "not a picture")
    return {"faces": await asyncio.to_thread(lambda: best_per_person(faces_in(img)))}


@app.post("/video")
async def video(request: Request, x_key: str | None = Header(None)):
    check(x_key)
    data = await body(request)
    return await asyncio.to_thread(video_faces, data)


def video_faces(data: bytes) -> dict:
    with tempfile.NamedTemporaryFile(suffix=".mp4") as tmp:
        tmp.write(data)
        tmp.flush()
        cap = cv2.VideoCapture(tmp.name)
        if not cap.isOpened():
            raise HTTPException(400, "not a video")
        fps = cap.get(cv2.CAP_PROP_FPS) or 15
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or int(fps * MAX_SECONDS)
        last = min(total, int(fps * MAX_SECONDS)) - 1
        wanted = sorted({int(i * last / (FRAMES - 1)) for i in range(FRAMES)}) if last > 0 else [0]
        faces, n, i = [], 0, 0
        want = iter(wanted)
        nxt = next(want, None)
        while nxt is not None:
            ok = cap.grab()
            if not ok:
                break
            if i == nxt:
                ok, frame = cap.retrieve()
                if ok:
                    n += 1
                    faces += faces_in(frame, at=round(i / fps, 1))
                nxt = next(want, None)
            i += 1
        cap.release()
    return {"faces": best_per_person(faces), "frames": n}
