# Backups

Every night at 03:30 `backup.sh` saves what lives only on the Pi to our own server and
to Google Drive (two separate backups, so either works without the other).
The copy is encrypted, and it goes to the folder `family-dashboard-backup`, which
holds encrypted restic files that can't be read without the password. It saves:

- `~/family-dashboard/.env`: the passwords and tokens
- `~/family-dashboard/data/`: photos, birthdays, sign-ins, plug keys and history. Not the
  doorbell's face crops (`data/faces/crops/`, kept 30 days on the Pi only); the tagged faces are saved
- `~/family-dashboard/config.yaml`
- `~/zigbee2mqtt/data/`: the Zigbee network key and paired devices, so nothing needs re-pairing

Our own server (Ollama, Piper, the face finder) isn't backed up: it holds nothing that
can't be fetched again. `deploy/ollama/setup.sh`, `deploy/piper/setup.sh` and
`deploy/faces/setup.sh` rebuild it; the faces one can take the key from the Pi's `.env`,
so the Pi needs no change.

It keeps 7 daily, 4 weekly and 6 monthly copies. If a backup fails (each copy is tried three
times), the phones get an ntfy alert saying which. The log is in `~/.local/state/backup.log`.

**The password is in `~/.config/restic/password` on the Pi. Keep a copy in a password
manager.** Without it, the backups can't be opened.

## The second copy (our own server)

Since 21 Dec 2026 the same backup also goes to the Oracle server over Tailscale, in case
Google Drive is unavailable or lost. It runs first (a few seconds), then Google Drive.

- **Append-only:** restic's `rest-server` there (`deploy/backup/server/`, port 8000, Tailscale
  only) lets the Pi add backups but never delete or change old ones. A compromised Pi can't
  wipe the server's history.
- **Encrypted on the Pi** with the same restic password, so the password manager's copy opens
  both. The server never keeps the password, so it can't read them.
- **The Pi's login** to it (address and password) is in `~/.config/restic/server-repo`. Without
  that file, the script backs up to Google Drive only.
- **Kept forever:** a few hundred MB a year, as nothing can delete them. To clear out (say,
  once a year), send the password from the Pi just for the command:
  ```
  ssh <pi> 'cat ~/.config/restic/password' | ssh <server> 'read -r RESTIC_PASSWORD; export RESTIC_PASSWORD;
    sudo --preserve-env=RESTIC_PASSWORD -u restic restic -r /srv/restic/pi forget --prune --keep-daily 30 --keep-weekly 26 --keep-monthly 24'
  ```
  (add `--dry-run` first to see what would go).
- **Setting it up again** on a new server: make the login on the Pi and send only its
  password across:
  ```
  ssh <pi> 'P=$(python3 -c "import secrets; print(secrets.token_urlsafe(24))"); umask 077;
    echo "rest:http://pi:$P@<server's Tailscale address>:8000/pi/" > ~/.config/restic/server-repo; echo "$P"' \
    | ssh <server> 'cd <this repo>/deploy/backup/server && FROM_STDIN=1 sh setup.sh'
  ssh <pi> 'env -u RESTIC_REPOSITORY restic --repository-file ~/.config/restic/server-repo -p ~/.config/restic/password init'
  ```
- **Looking at it** (on the Pi):
  ```
  export RESTIC_REPOSITORY_FILE=~/.config/restic/server-repo RESTIC_PASSWORD_FILE=~/.config/restic/password
  restic snapshots
  ```
  To restore from it rather than Google Drive, use those two settings in step 4 below
  (with `RESTIC_REPOSITORY` unset). The server must be reachable over Tailscale, so do
  `sudo tailscale up` first.
  If the Pi itself was lost, so was its login file (it isn't in the backup): make a new one
  as in "Setting it up again", without the `init` (the server's backups stay as they were).

## Setting it up (once)

```
bash ~/family-dashboard/deploy/backup/setup.sh
```

## Looking at the backups

```
export RESTIC_REPOSITORY=rclone:gdrive:family-dashboard-backup RESTIC_PASSWORD_FILE=~/.config/restic/password
restic snapshots                      # the copies
restic ls latest | less               # what's in the newest one
```

## Restoring onto a new SD card (or SSD)

The Pi runs from an SSD now (see the main README). If the SSD fails, the SD card it was copied from still starts the Pi, as it was on 21 Nov 2026; restore the newest backup onto it as in step 3. To start again from scratch:

1. Install Raspberry Pi OS Lite (64-bit). Set the user to `familydashboard`, and set
   up the Wi-Fi and the laptop's SSH key in Raspberry Pi Imager.
2. Copy the code from the laptop (the deploy `rsync` in the main README), then run
   the setup scripts: the main README for the dashboard, `deploy/zigbee/setup.sh`
   for Zigbee2MQTT, and `deploy/wifi/setup.sh` for the Wi-Fi watchdog.
3. Get the backup back:
   ```
   sudo apt-get install -y restic rclone
   mkdir -p ~/.config/restic && nano ~/.config/restic/password   # paste it from the password manager
   chmod 600 ~/.config/restic/password
   ```
   Then connect Google Drive: follow the "Google Drive" step in `setup.sh`, which
   needs the SSH tunnel for the sign-in.
4. Stop the services, put the files back, and start them again:
   ```
   sudo systemctl stop family-dashboard zigbee2mqtt
   export RESTIC_REPOSITORY=rclone:gdrive:family-dashboard-backup RESTIC_PASSWORD_FILE=~/.config/restic/password
   restic restore latest --target ~
   sudo systemctl start zigbee2mqtt family-dashboard
   ```
   Restic saved the files relative to the home folder (`/family-dashboard/.env`,
   `/zigbee2mqtt/data/...`), so `--target ~` puts each one back where it was.
5. Run `setup.sh` again so the nightly backups carry on, then re-run `sudo tailscale up`.
