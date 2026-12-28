#!/usr/bin/env bash
# Nightly backup of what lives only on the Pi, encrypted, to Google Drive and to our own
# server (append-only; deploy/backup/server/, if ~/.config/restic/server-repo is there):
#   ~/family-dashboard/.env       the passwords and tokens
#   ~/family-dashboard/data/      photos, birthdays, sign-ins, plug keys, history
#   ~/family-dashboard/config.yaml
#   ~/zigbee2mqtt/data/           the Zigbee network key and paired devices
# restic encrypts it with the password in ~/.config/restic/password (keep a copy
# in a password manager: without it the backups can't be opened) and keeps
# 7 daily, 4 weekly and 6 monthly copies on Google Drive (every night on the server). A failed run is tried again twice,
# 15 minutes apart; if all three fail, the family's phones get an ntfy alert (one for each copy). Run by cron at 03:30 (setup.sh); log: ~/.local/state/backup.log
# By hand: bash ~/family-dashboard/deploy/backup/backup.sh
set -uo pipefail
export RESTIC_REPOSITORY="${RESTIC_REPOSITORY:-rclone:gdrive:family-dashboard-backup}"
export RESTIC_PASSWORD_FILE="${RESTIC_PASSWORD_FILE:-$HOME/.config/restic/password}"
# Google slows rclone down at times (its sign-in is shared by every rclone user):
# give it 5 minutes to connect rather than restic's 1, and try a failed run again.
TRIES=3
WAIT=900  # seconds between tries
cd "$HOME"

alert() {
  topic="$(grep '^NTFY_TOPIC=' family-dashboard/.env 2>/dev/null | cut -d= -f2- | tr -d "\"'")"
  [ -n "$topic" ] && curl -s -m 20 -H "Title: Pi backup failed" -H "Tags: warning" -H "Priority: 4" \
    -d "$1 (log: ~/.local/state/backup.log on the Pi)" "https://ntfy.sh/$topic" > /dev/null || true
}

r() { restic -o rclone.timeout=5m "$@"; }
# The second copy, on our own server (deploy/backup/server/): append-only, so this Pi can add
# backups there but never delete them. Its address and login: ~/.config/restic/server-repo.
SERVER_REPO="$HOME/.config/restic/server-repo"
s() { env -u RESTIC_REPOSITORY restic --repository-file "$SERVER_REPO" "$@"; }  # (not with Drive's address too)

WHAT="family-dashboard/.env family-dashboard/config.yaml family-dashboard/data zigbee2mqtt/data"
# Not what can be fetched or made again: the speaker's Piper voice (60 MB, a public download)
# and its sounds (made from the athaan MP3s, which are kept). Uploading the voice on 20 Dec ran
# into Google's rate limit three times over and the night's backup failed.
# Nor the doorbell's face crops (data/faces/crops/): kept 30 days on the Pi, and the backups'
# monthly copies would keep strangers' faces for 6 months. The list and the tagged faces
# (data/faces/log.json, people.json, people/) are saved, so who's who survives a restore.
SKIP="--exclude family-dashboard/data/speaker/piper --exclude family-dashboard/data/speaker/sounds --exclude family-dashboard/data/faces/crops"

drive() {  # (set -e doesn't work inside "if", so each step says so itself)
  # shellcheck disable=SC2086
  r backup --quiet --tag nightly $SKIP $WHAT || return 1
  r forget --quiet --prune --keep-daily 7 --keep-weekly 4 --keep-monthly 6 || return 1
  # On Sundays, check the backups can be read back (a tenth of the data each time).
  if [ "$(date +%u)" = 7 ]; then
    r check --quiet --read-data-subset 10% || return 1
  fi
  r snapshots --compact --latest 1 | tail -n 3
}

server() {
  # shellcheck disable=SC2086
  s backup --quiet --tag nightly $SKIP $WHAT || return 1
  # No forget/prune: the server refuses deletes (that's the point). It keeps every night,
  # a few hundred MB a year; clearing out by hand is in deploy/backup/README.md.
  if [ "$(date +%u)" = 7 ]; then
    s check --quiet --read-data-subset 10% || return 1
  fi
  s snapshots --compact --latest 1 | tail -n 3
}

# Each copy tried up to TRIES times, WAIT apart; returns 1 if all failed.
attempt() {  # attempt <name> <function> <unlock function>
  for try in $(seq 1 $TRIES); do
    echo "== $(date '+%F %T') $1 (try $try of $TRIES)"
    if "$2"; then
      echo "== $1 done"
      return 0
    fi
    [ "$try" -lt "$TRIES" ] || break
    echo "== $1 failed; trying again in $((WAIT / 60)) minutes"
    sleep "$WAIT"
    "$3" unlock --quiet || true  # a lock left by the failed try (only stale ones are removed)
  done
  return 1
}

failed=0
# Our own server first: quick, and not held up by Google's retries.
if [ -f "$SERVER_REPO" ]; then
  attempt "backup to our own server" server s || { alert "The nightly backup to our own server failed $TRIES times"; failed=1; }
fi
attempt "backup to Google Drive" drive r || { alert "The nightly backup to Google Drive failed $TRIES times"; failed=1; }
exit $failed
