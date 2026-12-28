"""One-off Hive sign-in.

    .venv/bin/python -m backend.tools.hive_auth

Asks for your Hive email and password, then the code Hive texts you, and
registers this machine as a trusted device so the dashboard can sign itself
back in later without a code. Saves to data/hive_auth.json (mode 600).
"""

from __future__ import annotations

import asyncio
import getpass
import socket
import sys

from ..providers.hive import AUTH_PATH, auth_client, store_tokens


async def run() -> None:
    username = input("Hive email: ").strip()
    password = getpass.getpass("Hive password: ")
    saved = {"username": username, "password": password}
    auth = auth_client(saved)

    try:
        result = await auth.login()
    except Exception as e:
        sys.exit(f"Sign-in failed: {type(e).__name__} {e}")
    if not result:
        sys.exit("Sign-in failed: check your email and password.")

    if result.get("ChallengeName") == auth.SMS_MFA_CHALLENGE:
        code = input("Code from the text Hive just sent you: ").strip()
        result = await auth.sms_2fa(code, result)
        if not result or "AuthenticationResult" not in result:
            sys.exit("That code wasn't accepted. Run this again to get a new one.")
    elif "AuthenticationResult" not in result:
        sys.exit(f"Hive asked for an unsupported sign-in step: {result.get('ChallengeName')}")

    meta = result["AuthenticationResult"].get("NewDeviceMetadata")
    if meta:
        # Become a trusted device, so later sign-ins skip the SMS code.
        auth.access_token = result["AuthenticationResult"]["AccessToken"]
        auth.device_group_key = meta["DeviceGroupKey"]
        auth.device_key = meta["DeviceKey"]
        await auth.device_registration(f"Family dashboard ({socket.gethostname()})")
        saved.update(
            device_group_key=auth.device_group_key,
            device_key=auth.device_key,
            device_password=auth.device_password,
        )
    store_tokens(saved, result)
    print(f"Connected. Saved to {AUTH_PATH}")
    if not meta:
        print("Note: Hive didn't offer device registration; you may need to run this again when the session expires.")


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
