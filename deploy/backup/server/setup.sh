#!/bin/sh
# The Pi's second backup, on our own server: restic's rest-server, APPEND-ONLY (the Pi can add
# backups but never delete or change old ones), on 127.0.0.1:8000, shared on Tailscale only.
# The backups arrive encrypted by the Pi; this server never has the password, so it can't read them.
# Run there from this folder, with the Pi's backup login on stdin (made on the Pi, see
# deploy/backup/README.md, "The second copy"):  FROM_STDIN=1 sh setup.sh
# Safe to run again (without FROM_STDIN it keeps the login).
set -e
V=0.15.0
[ -z "${FROM_STDIN:-}" ] || { read -r PASS; [ -n "$PASS" ] || { echo "no password on stdin"; exit 1; }; }
case "$(uname -m)" in aarch64) A=arm64 ;; x86_64) A=amd64 ;; *) echo "unknown CPU"; exit 1 ;; esac
if ! /usr/local/bin/rest-server --version 2>/dev/null | grep -q "$V"; then
  T=$(mktemp -d)
  curl -sSL -o "$T/r.tgz" "https://github.com/restic/rest-server/releases/download/v$V/rest-server_${V}_linux_$A.tar.gz"
  curl -sSL -o "$T/SHA256SUMS" "https://github.com/restic/rest-server/releases/download/v$V/SHA256SUMS"
  (cd "$T" && grep " rest-server_${V}_linux_$A.tar.gz\$" SHA256SUMS | awk '{print $1 "  r.tgz"}' | sha256sum -c --quiet)
  tar -xzf "$T/r.tgz" -C "$T" && sudo install -m 755 "$T"/rest-server_*/rest-server /usr/local/bin/rest-server
  rm -rf "$T"
fi
command -v htpasswd >/dev/null || sudo apt-get install -y -q apache2-utils >/dev/null
# restic itself, only for clearing out old backups by hand (README); never given the password to keep.
command -v restic >/dev/null || sudo apt-get install -y -q restic >/dev/null
id restic >/dev/null 2>&1 || sudo useradd --system --home-dir /srv/restic --shell /usr/sbin/nologin restic
sudo mkdir -p /srv/restic && sudo chown restic:restic /srv/restic && sudo chmod 700 /srv/restic
if [ -n "${PASS:-}" ]; then
  echo "$PASS" | sudo htpasswd -B -i -c /srv/restic/.htpasswd pi 2>/dev/null
  sudo chown restic:restic /srv/restic/.htpasswd && sudo chmod 600 /srv/restic/.htpasswd
fi
sudo test -f /srv/restic/.htpasswd || { echo "no login yet: run with FROM_STDIN=1"; exit 1; }
sudo cp rest-server.service /etc/systemd/system/rest-server.service
sudo systemctl daemon-reload && sudo systemctl enable rest-server && sudo systemctl restart rest-server
sudo tailscale serve --bg --tcp 8000 tcp://127.0.0.1:8000
sleep 2
curl -s -o /dev/null -w "rest-server: %{http_code} (401 = running, login needed)\n" localhost:8000/pi/config
