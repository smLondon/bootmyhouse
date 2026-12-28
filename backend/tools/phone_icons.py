"""Draws the phone page's app icons (backend/phone/icon-192.png, icon-512.png):
a house on the dashboard's dark blue, filling the square so Android can crop
it to any shape. No image library needed:

    .venv/bin/python -m backend.tools.phone_icons
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "phone"
BG = (11, 15, 23)
HOUSE = (106, 168, 255)
DOOR = BG
SAMPLES = 4  # per side, for smooth edges


def inside(x: float, y: float) -> tuple[int, int, int] | None:
    """The colour at (x, y) on a 0..1 square, or None for the background.
    Everything stays inside the middle 60%, Android's safe zone for maskable icons."""
    if 0.44 <= x <= 0.56 and 0.58 <= y <= 0.74:
        return DOOR
    if 0.30 <= x <= 0.70 and 0.47 <= y <= 0.74:
        return HOUSE
    # Roof: a triangle from (0.24, 0.50) to (0.76, 0.50) up to (0.5, 0.26).
    if 0.26 <= y <= 0.50 and abs(x - 0.5) <= (y - 0.26) / 0.24 * 0.26:
        return HOUSE
    return None


def draw(size: int) -> bytes:
    rows = []
    for py in range(size):
        row = bytearray([0])  # PNG filter: none
        for px in range(size):
            acc = [0, 0, 0]
            for sy in range(SAMPLES):
                for sx in range(SAMPLES):
                    c = inside((px + (sx + 0.5) / SAMPLES) / size, (py + (sy + 0.5) / SAMPLES) / size) or BG
                    for i in range(3):
                        acc[i] += c[i]
            row += bytes(round(a / SAMPLES**2) for a in acc)
        rows.append(bytes(row))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"".join(rows), 9))
        + chunk(b"IEND", b"")
    )


if __name__ == "__main__":
    for size in (192, 512):
        (OUT / f"icon-{size}.png").write_bytes(draw(size))
        print(f"wrote {OUT / f'icon-{size}.png'}")
