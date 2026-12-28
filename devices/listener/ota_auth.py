# For updates over Wi-Fi (env cyd-ota): the password from include/secrets.h, so it's kept in one place.
import re
from pathlib import Path

Import("env")  # noqa: F821  (PlatformIO provides it)

secrets = Path(env["PROJECT_INCLUDE_DIR"]) / "secrets.h"  # noqa: F821
m = re.search(r'#define\s+OTA_PASSWORD\s+"([^"]*)"', secrets.read_text()) if secrets.exists() else None
if m:
    env.Append(UPLOAD_FLAGS=[f"--auth={m.group(1)}"])  # noqa: F821
