#!/usr/bin/env bash
# Keeps the Pi on the Wi-Fi (it once dropped off overnight and stayed off
# until rebooted). Run on the Pi; it asks for your password:
#   bash ~/family-dashboard/deploy/wifi/setup.sh
#   1. Wi-Fi power saving off (the Pi's Wi-Fi chip drops out with it on)
#   2. NetworkManager keeps trying to reconnect, rather than giving up after 4 tries
#   3. a watchdog every 2 minutes: Wi-Fi off and on if the router can't be
#      reached, a reboot if that doesn't help within about 10 minutes
#   4. the system log kept across reboots, so the next problem can be traced
# Running it again is safe.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

con="$(nmcli -g NAME,TYPE connection show | awk -F: '$2 == "802-11-wireless" {print $1; exit}')"
echo "== Wi-Fi connection: $con"
sudo nmcli connection modify "$con" 802-11-wireless.powersave 2 connection.autoconnect-retries 0
# Power saving off takes effect when the connection next comes up; this does it now.
sudo iw dev wlan0 set power_save off || true

echo "== Watchdog"
sudo install -m 755 "$HERE/watchdog.sh" /usr/local/sbin/wifi-watchdog
sudo install -m 644 "$HERE/wifi-watchdog.service" "$HERE/wifi-watchdog.timer" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wifi-watchdog.timer

echo "== Keeping the system log across reboots"
sudo mkdir -p /var/log/journal
sudo mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nStorage=persistent\nSystemMaxUse=200M\n' | sudo tee /etc/systemd/journald.conf.d/persistent.conf > /dev/null
sudo systemctl restart systemd-journald
sudo journalctl --flush  # start writing to /var/log/journal now, not at the next boot

echo
nmcli -g 802-11-wireless.powersave,connection.autoconnect-retries connection show "$con" | paste -sd' ' | sed 's/^/powersave (2 = off), retries (0 = forever): /'
iw dev wlan0 get power_save
systemctl list-timers wifi-watchdog.timer --no-pager | head -2
echo "Done. The watchdog's log:  journalctl -t wifi-watchdog"
