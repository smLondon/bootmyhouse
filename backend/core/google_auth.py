"""Google OAuth tokens for APIs that need a signed-in user (the Photos Picker, Gmail and Sheets).

One-off setup is done with `python -m backend.tools.google_auth`, which saves
a refresh token to data/google_token.json. This module turns that into
short-lived access tokens on demand.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import httpx

from .config import DATA_DIR
from .storage import save_private_json

TOKEN_URL = "https://oauth2.googleapis.com/token"
TOKEN_PATH = DATA_DIR / "google_token.json"
PHOTOS_SCOPE = "https://www.googleapis.com/auth/photospicker.mediaitems.readonly"
GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
# Only the files the dashboard makes itself (the Google Sheets log), not the rest of your Drive.
SHEETS_SCOPE = "https://www.googleapis.com/auth/drive.file"
SCOPES = [PHOTOS_SCOPE, GMAIL_SCOPE, SHEETS_SCOPE]


class GoogleAuthError(RuntimeError):
    pass


def client_credentials() -> tuple[str, str]:
    cid, secret = os.environ.get("GOOGLE_CLIENT_ID", ""), os.environ.get("GOOGLE_CLIENT_SECRET", "")
    if not cid or not secret:
        raise GoogleAuthError("Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env (see README)")
    return cid, secret


def save_token(token: dict[str, Any]) -> None:
    save_private_json(TOKEN_PATH, token)


def is_connected() -> bool:
    return TOKEN_PATH.exists()


def has_scope(scope: str) -> bool:
    """Whether the saved sign-in granted this permission (Google lets people
    untick individual permissions on the consent screen)."""
    if not TOKEN_PATH.exists():
        return False
    return scope in (json.loads(TOKEN_PATH.read_text()).get("scope") or "").split()


async def access_token(http: httpx.AsyncClient) -> str:
    if not TOKEN_PATH.exists():
        raise GoogleAuthError("Google account not connected: run  python -m backend.tools.google_auth")
    token = json.loads(TOKEN_PATH.read_text())
    if token.get("access_token") and token.get("expires_at", 0) > time.time() + 60:
        return token["access_token"]

    cid, secret = client_credentials()
    r = await http.post(
        TOKEN_URL,
        data={
            "client_id": cid,
            "client_secret": secret,
            "refresh_token": token["refresh_token"],
            "grant_type": "refresh_token",
        },
    )
    if r.status_code in (400, 401):
        # Typically "invalid_grant": access was revoked, or the OAuth app is still
        # in Testing mode (refresh tokens then expire after 7 days).
        raise GoogleAuthError(f"Google sign-in expired ({r.json().get('error')}); run the auth tool again")
    r.raise_for_status()
    fresh = r.json()
    token["access_token"] = fresh["access_token"]
    token["scope"] = fresh.get("scope", token.get("scope"))
    token["expires_at"] = time.time() + fresh.get("expires_in", 3600)
    save_token(token)
    return token["access_token"]
