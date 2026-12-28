#!/usr/bin/env bash
# Run every 2 minutes as root (wifi-watchdog.timer). If the Pi can't reach
# its router, it turns Wi-Fi off and on again; if that hasn't helped after
# about 10 minutes, it reboots (at most once an hour, so a router that's
# switched off doesn't keep the Pi rebooting). Logs: journalctl -t wifi-watchdog
set -u
STATE=/run/wifi-watchdog-failures   # cleared by a reboot
LAST_REBOOT=/var/lib/wifi-watchdog/last-reboot
mkdir -p /var/lib/wifi-watchdog

say() { logger -t wifi-watchdog "$*"; }

# Not long after boot: give the network time to come up first.
[ "$(cut -d. -f1 /proc/uptime)" -lt 300 ] && exit 0

gw="$(ip -4 route show default | awk '{print $3; exit}')"
if [ -n "$gw" ] && ping -c 3 -W 3 -q "$gw" > /dev/null 2>&1; then
  [ -f "$STATE" ] && say "router $gw reachable again"
  rm -f "$STATE"
  exit 0
fi

n=$(( $(cat "$STATE" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$STATE"
say "can't reach the router (${gw:-no default route}), check $n"

if [ "$n" -ge 5 ]; then
  last=$(cat "$LAST_REBOOT" 2>/dev/null || echo 0)
  if [ $(( $(date +%s) - last )) -ge 3600 ]; then
    say "still offline after Wi-Fi restarts: rebooting"
    date +%s > "$LAST_REBOOT"
    sync
    systemctl reboot
    exit 0
  fi
fi
if [ "$n" -ge 2 ]; then
  say "turning Wi-Fi off and on"
  nmcli radio wifi off
  sleep 5
  nmcli radio wifi on
  sleep 20
  nmcli connection up "$(nmcli -g NAME,TYPE connection show | awk -F: '$2 == "802-11-wireless" {print $1; exit}')" > /dev/null 2>&1 || true
fi
