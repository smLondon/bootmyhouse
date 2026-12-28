"""One-off Blink sign-in.

    .venv/bin/python -m backend.tools.blink_auth

Asks for your Blink email and password, then the code Blink sends you by
email or text. Saves Blink's tokens (not your password) to
data/blink_auth.json (mode 600); the dashboard keeps them fresh after that.
Run it on the machine that runs the dashboard; it picks the sign-in up within a minute.
"""

from __future__ import annotations

import asyncio
import getpass
import sys

import aiohttp
from blinkpy.auth import Auth, BlinkTwoFARequiredError
from blinkpy.blinkpy import Blink

from ..core.storage import save_private_json
from ..providers.blink import AUTH_PATH


async def run() -> None:
    username = input("Blink email: ").strip()
    password = getpass.getpass("Blink password: ")
    async with aiohttp.ClientSession() as session:
        blink = Blink(session=session)
        blink.auth = Auth({"username": username, "password": password}, no_prompt=True, session=session)
        try:
            ok = await blink.start()
        except BlinkTwoFARequiredError:
            code = input("Code Blink just sent you: ").strip()
            ok = await blink.send_2fa_code(code)
        except Exception as e:
            sys.exit(f"Sign-in failed: {type(e).__name__} {e}")
        if not ok:
            sys.exit("Sign-in failed: check your email, password and code, and try again.")
        data = {k: v for k, v in blink.auth.login_attributes.items() if k != "password"}
        save_private_json(AUTH_PATH, data)
        print(f"Connected. Systems: {', '.join(blink.sync) or 'none'}; cameras: {', '.join(blink.cameras) or 'none'}")
        print(f"Saved to {AUTH_PATH}. The dashboard starts using it within a minute.")


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
