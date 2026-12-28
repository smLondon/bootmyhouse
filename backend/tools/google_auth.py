"""One-off Google sign-in for the Photos Picker, Gmail (read-only) and the Google Sheets log.

    .venv/bin/python -m backend.tools.google_auth

Prints a link; open it in any browser and approve. If the browser is on this
machine, it finishes by itself. If it's on another device (e.g. your phone
while you're SSH'd into the Pi), the final page won't load - copy the address
from the address bar and paste it here.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import queue
import secrets
import sys
import threading
import time
import urllib.parse

import httpx

from ..core.config import load_config
from ..core.google_auth import SCOPES, TOKEN_PATH, TOKEN_URL, client_credentials, save_token

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"


def main() -> None:
    load_config()  # loads .env
    cid, secret = client_credentials()

    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    codes: queue.Queue[str] = queue.Queue()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            codes.put(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h2>Done - you can close this tab and return to the terminal.</h2>")

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    redirect_uri = f"http://127.0.0.1:{server.server_port}/"
    threading.Thread(target=server.serve_forever, daemon=True).start()

    url = AUTH_URL + "?" + urllib.parse.urlencode(
        {
            "client_id": cid,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "access_type": "offline",
            "prompt": "consent",  # always return a refresh token
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    print("\n1. Open this link in a browser and sign in with the Google account that has your photos and email.")
    print('   Leave all the permissions ticked: your photos, "View your email messages and settings", and')
    print('   "See, edit, create and delete only the specific Google Drive files you use with this app" (the Sheets log):\n')
    print(f"   {url}\n")
    print("2. If the browser is on another device, the last page will fail to load.")
    print("   Copy its full address from the address bar and paste it here, then press Enter:\n")

    def read_stdin():
        for line in sys.stdin:
            if line.strip():
                codes.put(line.strip())
                return

    threading.Thread(target=read_stdin, daemon=True).start()

    while True:
        got = codes.get()
        query = urllib.parse.parse_qs(urllib.parse.urlparse(got).query)
        if "code" in query:
            break
        if "error" in query:
            sys.exit(f"Google returned an error: {query['error'][0]}")
        print("That doesn't contain an authorisation code; try pasting the full address again.")

    if query.get("state", [""])[0] != state:
        sys.exit("State mismatch; please run the tool again.")
    server.shutdown()

    r = httpx.post(
        TOKEN_URL,
        data={
            "client_id": cid,
            "client_secret": secret,
            "code": query["code"][0],
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
    )
    if r.status_code != 200:
        sys.exit(f"Token exchange failed: {r.text}")
    tok = r.json()
    if "refresh_token" not in tok:
        sys.exit("Google didn't return a refresh token; remove the app's access in your Google Account and retry.")
    save_token(
        {
            "refresh_token": tok["refresh_token"],
            "access_token": tok["access_token"],
            "expires_at": time.time() + tok.get("expires_in", 3600),
            "scope": tok.get("scope"),
        }
    )
    print(f"\nConnected. Token saved to {TOKEN_PATH}.")
    granted = (tok.get("scope") or "").split()
    for scope in SCOPES:
        if scope not in granted:
            print(f"Warning: you didn't grant {scope.rsplit('/', 1)[-1]}; that screen won't work. Run this again to fix.")
    print("Open http://<dashboard>/admin to pick photos, and restart the dashboard.")


if __name__ == "__main__":
    main()
