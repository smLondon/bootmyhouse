"""Loads config.yaml and splits it into the public part (sent to the browser)
and the private provider settings (which may contain secrets)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("DASHBOARD_DATA", ROOT / "data"))

_ENV_REF = re.compile(r"\$\{([A-Z0-9_]+)\}")


def _expand_env(value: Any) -> Any:
    """Replace ${VAR} references with environment variables, so secrets can
    live in .env rather than config.yaml."""
    if isinstance(value, str):
        return _ENV_REF.sub(lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    return value


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


class Config:
    def __init__(self, raw: dict[str, Any]):
        self.raw = raw
        self.location: dict[str, Any] = raw.get("location", {})
        self.display: dict[str, Any] = raw.get("display", {})
        self.rotation: list[dict[str, Any]] = raw.get("rotation", [])
        self.providers: dict[str, dict[str, Any]] = raw.get("providers", {}) or {}

    def provider_settings(self, provider_id: str) -> dict[str, Any] | None:
        """Settings for a provider, or None if it isn't enabled in config."""
        if provider_id not in self.providers:
            return None
        settings = self.providers[provider_id] or {}
        if settings.get("enabled", True) is False:
            return None
        return settings

    def public(self) -> dict[str, Any]:
        """The subset of config that is safe to send to the browser."""
        return {
            "location": {k: v for k, v in self.location.items() if k in ("name", "timezone")},
            "display": self.display,
            "rotation": self.rotation,
            "night": self.raw.get("night") or None,
        }


def load_config() -> Config:
    _load_dotenv(ROOT / ".env")
    path = Path(os.environ.get("DASHBOARD_CONFIG", ROOT / "config.yaml"))
    with path.open() as f:
        raw = yaml.safe_load(f) or {}
    return Config(_expand_env(raw))
