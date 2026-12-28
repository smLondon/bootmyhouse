"""Small helpers for the private JSON files under data/ (sign-in tokens etc.)."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def load_json(path: Path) -> dict[str, Any] | None:
    return json.loads(path.read_text()) if path.exists() else None


def save_private_json(path: Path, obj: Any) -> None:
    """Write atomically, readable only by the dashboard's user."""
    write_atomic(path, json.dumps(obj, indent=1))


def write_atomic(path: Path, text: str) -> None:
    """Replace a file's contents all at once: a power cut leaves the old file or the new one,
    never half of one. Readable only by the dashboard's user."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Its own temporary file: two saves at once (two ticks on the admin page) mustn't share one
    # (on 20 Nov they did, and left the end of the longer one behind the shorter).
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())  # on the disk before it takes the old one's place
        os.replace(name, path)  # mkstemp makes it 0600 already
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
