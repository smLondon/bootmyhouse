"""One-off Ring sign-in.

    .venv/bin/python -m backend.tools.ring_auth

Asks for your Ring email and password, then the 2-step verification code
Ring sends you. Saves a token to data/ring_token.json (mode 600); your
password is not stored. The dashboard appears in the Ring app under
Control Center > Authorized Client Devices, where you can revoke it.
"""

from __future__ import annotations

import asyncio
import getpass
import sys
import uuid

from ..providers.ring import TOKEN_PATH, make_auth


async def run() -> None:
    from ring_doorbell import AuthenticationError, Requires2FAError

    username = input("Ring email: ").strip()
    password = getpass.getpass("Ring password: ")
    saved = {"hardware_id": str(uuid.uuid4())}
    auth = make_auth(saved)  # saves the token as soon as Ring issues it
    try:
        try:
            await auth.async_fetch_token(username, password)
        except Requires2FAError:
            code = input("2-step verification code (from text, email or app): ").strip()
            await auth.async_fetch_token(username, password, code)
    except AuthenticationError as e:
        sys.exit(f"Sign-in failed: {e}")
    finally:
        await auth.async_close()
    print(f"Connected. Saved to {TOKEN_PATH}")
    print("Restart the dashboard so it starts listening for doorbell presses.")


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
