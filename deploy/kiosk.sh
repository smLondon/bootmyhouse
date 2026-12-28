#!/usr/bin/env bash
# Launches Chromium full-screen on the dashboard. On Raspberry Pi OS (Bookworm
# or later, labwc) add this line to ~/.config/labwc/autostart:
#   lwrespawn /home/pi/family-dashboard/deploy/kiosk.sh &
URL="${DASHBOARD_URL:-http://localhost}"

# Wait for the backend to come up.
until curl -sf "$URL/api/config" >/dev/null; do sleep 2; done

# Newer Raspberry Pi OS ships "chromium"; older images use "chromium-browser".
BROWSER="$(command -v chromium || command -v chromium-browser)"

exec "$BROWSER" \
  --kiosk --noerrdialogs --disable-infobars --no-first-run \
  --disable-session-crashed-bubble --disable-features=Translate \
  --check-for-update-interval=31536000 \
  --password-store=basic \
  --ozone-platform=wayland \
  "$URL"
