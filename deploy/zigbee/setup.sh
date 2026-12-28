#!/usr/bin/env bash
# Sets up Zigbee on the Pi for the dashboard's room sensors and smart plugs:
#   1. Node.js, in ~/.local/node (Zigbee2MQTT is a Node.js program)
#   2. Zigbee2MQTT, in ~/zigbee2mqtt, with data/configuration.yaml from this folder
#   3. Mosquitto, the MQTT broker they talk through (apt; local connections only)
#   4. a zigbee2mqtt service that starts at boot, and the dashboard's MQTT library
#
# Run it on the Pi as the dashboard's user, with the dongle plugged in. It asks
# for your password when it needs sudo (steps 3 and 4):
#   bash ~/family-dashboard/deploy/zigbee/setup.sh
# Running it again is safe: it skips what's already done, and never replaces
# ~/zigbee2mqtt/data/configuration.yaml (that holds the Zigbee network's keys).
set -euo pipefail

NODE_VERSION=v24.22.1
Z2M_VERSION=2.14.2
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$(cd "$HERE/../.." && pwd)"
NODE_DIR="$HOME/.local/node"
Z2M_DIR="$HOME/zigbee2mqtt"

echo "== 1/4 Node.js $NODE_VERSION"
if [ "$("$NODE_DIR/bin/node" -v 2>/dev/null || true)" != "$NODE_VERSION" ]; then
  tmp="$(mktemp -d)"
  file="node-$NODE_VERSION-linux-arm64.tar.xz"
  curl -fsSL -o "$tmp/$file" "https://nodejs.org/dist/$NODE_VERSION/$file"
  # Check the download against nodejs.org's published checksum.
  curl -fsSL "https://nodejs.org/dist/$NODE_VERSION/SHASUMS256.txt" | grep " $file\$" | (cd "$tmp" && sha256sum -c -)
  rm -rf "$NODE_DIR" && mkdir -p "$NODE_DIR"
  tar -xJf "$tmp/$file" -C "$NODE_DIR" --strip-components=1
  rm -rf "$tmp"
fi
export PATH="$NODE_DIR/bin:$PATH" COREPACK_ENABLE_DOWNLOAD_PROMPT=0
node -v

echo "== 2/4 Zigbee2MQTT $Z2M_VERSION (takes several minutes on the Pi)"
if [ ! -d "$Z2M_DIR/.git" ]; then
  git clone --depth 1 --branch "$Z2M_VERSION" https://github.com/Koenkk/zigbee2mqtt.git "$Z2M_DIR"
fi
cd "$Z2M_DIR"
corepack enable --install-directory "$NODE_DIR/bin"
pnpm install --frozen-lockfile
pnpm run build
mkdir -p data
if [ ! -f data/configuration.yaml ]; then
  dongle="$(ls /dev/serial/by-id/*Sonoff*Dongle* 2>/dev/null | head -1 || true)"
  if [ -z "$dongle" ]; then
    echo "Can't find the Sonoff dongle under /dev/serial/by-id. Is it plugged in?" >&2
    exit 1
  fi
  sed "s#__DONGLE__#$dongle#" "$HERE/configuration.yaml" > data/configuration.yaml
  chmod 600 data/configuration.yaml
fi

echo "== 3/4 Mosquitto (asks for your password)"
sudo apt-get install -y mosquitto
sudo install -m 644 "$HERE/mosquitto.conf" /etc/mosquitto/conf.d/family-dashboard.conf
sudo systemctl enable mosquitto
sudo systemctl restart mosquitto

echo "== 4/4 Services"
sed "s#__USER__#$USER#g; s#__HOME__#$HOME#g" "$HERE/zigbee2mqtt.service" | sudo tee /etc/systemd/system/zigbee2mqtt.service > /dev/null
sudo systemctl daemon-reload
sudo systemctl enable zigbee2mqtt
sudo systemctl restart zigbee2mqtt
"$APP/.venv/bin/pip" install -q -r "$APP/backend/requirements.txt"
sudo systemctl restart family-dashboard

echo
echo "Done. Zigbee2MQTT's log:  journalctl -u zigbee2mqtt -f"
echo "Then pair the sensors and the plug on the dashboard's admin page (Zigbee devices)."
