#!/usr/bin/env bash
# One-off setup of the nightly backup to Google Drive (backup.sh). Run on the Pi:
#   bash ~/family-dashboard/deploy/backup/setup.sh
#   1. installs restic and rclone (asks for your password)
#   2. makes the backup password, in ~/.config/restic/password
#   3. connects rclone to Google Drive (with access only to the files it makes)
#   4. creates the encrypted backup folder on Drive and makes the first backup
#   5. runs it every night at 03:30 (cron)
# Running it again is safe.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

echo "== Installing restic and rclone"
command -v restic > /dev/null && command -v rclone > /dev/null || sudo apt-get install -y restic rclone

echo "== Backup password"
mkdir -p "$HOME/.config/restic" && chmod 700 "$HOME/.config/restic"
if [ ! -s "$HOME/.config/restic/password" ]; then
  (umask 077; openssl rand -base64 33 > "$HOME/.config/restic/password")
  echo "Made a new one. Copy it into your password manager now (the backups can't be opened without it):"
  echo "    cat ~/.config/restic/password"
fi

echo "== Google Drive"
if ! rclone listremotes | grep -qx 'gdrive:'; then
  cat <<'MSG'
rclone will print a link (http://127.0.0.1:53682/...). Open it in the laptop's browser and
sign in to Google. That works if this SSH session was started with the sign-in passed through:
    ssh -i ~/.ssh/id_ed25519_familydashboard -L 53682:localhost:53682 <user>@<the Pi's address>
(otherwise press Ctrl-C, reconnect like that, and run this again).
MSG
  # (its output would show the new access token: only the sign-in link, on stderr, is needed)
  rclone config create gdrive drive scope=drive.file config_is_local=true config_change_team_drive=false > /dev/null
fi

echo "== Backup folder on Drive"
export RESTIC_REPOSITORY="rclone:gdrive:family-dashboard-backup" RESTIC_PASSWORD_FILE="$HOME/.config/restic/password"
restic cat config > /dev/null 2>&1 || restic init

echo "== First backup"
mkdir -p "$HOME/.local/state"
bash "$HERE/backup.sh" 2>&1 | tee -a "$HOME/.local/state/backup.log"

echo "== Every night at 03:30"
line="30 3 * * * bash $HERE/backup.sh >> $HOME/.local/state/backup.log 2>&1"
( crontab -l 2>/dev/null | grep -v 'deploy/backup/backup.sh' || true; echo "$line" ) | crontab -
crontab -l | grep backup
echo "Done."
