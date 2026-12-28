#!/usr/bin/env bash
# Moves the Pi from its SD card onto an SSD in a USB enclosure: SD cards wear out and
# corrupt on a power cut far more readily than an SSD. Run on the Pi; it asks for your
# password, and wipes the SSD (it asks first):
#   bash ~/family-dashboard/deploy/ssd/move-to-ssd.sh
#   1. finds the one USB disk (plug the SSD into a blue USB 3 port first)
#   2. stops the dashboard, Zigbee2MQTT and Mosquitto, so their files are copied whole
#   3. makes the same two partitions as the SD card (boot 512 MB, the rest for the system)
#      and copies everything across, with the SSD's own partition IDs in the boot settings
#   4. leaves the services stopped: then `sudo poweroff`, take the SD card out, and
#      power on. The Pi 4 starts from USB when there's no SD card.
# Keep the SD card: it's the Pi as it was just now, and putting it back starts from it.
set -euo pipefail

root_disk="/dev/$(lsblk -no PKNAME "$(findmnt -no SOURCE /)")"
mapfile -t usb < <(lsblk -dpno NAME,TRAN,TYPE | awk '$2 == "usb" && $3 == "disk" {print $1}')
if [ "${#usb[@]}" -ne 1 ]; then
  echo "Expected one USB disk, found ${#usb[@]}: ${usb[*]:-none}. Plug in just the SSD." >&2
  exit 1
fi
ssd="${usb[0]}"
if [ "$ssd" = "$root_disk" ]; then
  echo "$ssd is already the disk the Pi runs from." >&2
  exit 1
fi

echo "== The SSD"
lsblk -o NAME,SIZE,MODEL,FSTYPE,LABEL "$ssd"
used=$(df --output=used -B1 / | tail -1)
size=$(lsblk -bdno SIZE "$ssd")
if [ "$size" -lt $((used + 2 * 1024 ** 3)) ]; then
  echo "It's too small for what's on the SD card ($((used / 1024 ** 3)) GB)." >&2
  exit 1
fi
mnt=/mnt/ssd
log="$HOME/move-to-ssd.log"
sudo umount -R "$mnt" 2>/dev/null || true
# An earlier run's copy (the same two partitions): carry on from it, as rsync only sends what's missing.
fresh=yes
if [ "$(lsblk -lno LABEL "$ssd" | sed '/^$/d' | tr '\n' ' ')" = "bootfs rootfs " ]; then
  read -rp "The SSD has a copy from an earlier run. Carry on from it (c), or wipe it and start again (w)? " answer
  case "$answer" in
    c) fresh=no ;;
    w) ;;
    *) echo "Stopped, nothing changed."; exit 1 ;;
  esac
fi
if [ "$fresh" = yes ]; then
  read -rp "Everything on $ssd will be wiped. Type yes to go on: " answer
  [ "$answer" = "yes" ] || { echo "Stopped, nothing changed."; exit 1; }
fi

services="family-dashboard zigbee2mqtt mosquitto"
restart() { echo "== Something went wrong: starting the services again"; sudo systemctl start $services; }
trap restart ERR

echo "== Stopping $services"
sudo systemctl stop $services

if [ "$fresh" = yes ]; then
  echo "== Partitions"
  sudo umount "$ssd"?* 2>/dev/null || true
  sudo wipefs -aq "$ssd"
  printf 'label: dos\nstart=8192, size=1048576, type=c\nstart=1056768, type=83\n' | sudo sfdisk -q "$ssd"
  sudo partprobe "$ssd"
  sudo udevadm settle
fi
p1="$(lsblk -lpno NAME "$ssd" | sed -n 2p)"
p2="$(lsblk -lpno NAME "$ssd" | sed -n 3p)"
if [ "$fresh" = yes ]; then
  sudo mkfs.vfat -F 32 -n bootfs "$p1" > /dev/null
  sudo mkfs.ext4 -q -F -L rootfs "$p2"
fi

echo "== Copying the system (over USB 2, about an hour the first time; its messages go to $log)"
sudo mkdir -p "$mnt"
sudo mount "$p2" "$mnt"
sudo mkdir -p "$mnt/boot/firmware"
sudo mount "$p1" "$mnt/boot/firmware"
# -x: just the system's own files, not /proc, /sys, /run or the boot partition (copied next)
# Files that change or vanish while it copies (logs, temporary files) are expected on a running
# system: rsync says 24 (vanished) or 23 (some not copied); anything else stops here.
code=0
sudo rsync -aHAXx --delete --numeric-ids --info=progress2 --no-inc-recursive / "$mnt/" 2> "$log" || code=$?
if [ "$code" -eq 23 ] || [ "$code" -eq 24 ]; then
  echo "(rsync $code: some files changed while copying, as expected on a running system; see $log)"
  grep -v "vanished" "$log" | head -20 || true
elif [ "$code" -ne 0 ]; then
  echo "The copy failed (rsync $code):" >&2
  tail -20 "$log" >&2
  false
fi
sudo rsync -rt --delete /boot/firmware/ "$mnt/boot/firmware/"
sudo mkdir -p "$mnt"/{proc,sys,dev,run,tmp,mnt}
sudo chmod 1777 "$mnt/tmp"

echo "== Pointing the SSD's boot settings at its own partitions"
old1=$(findmnt -no PARTUUID /boot/firmware)
old2=$(findmnt -no PARTUUID /)
new1=$(sudo blkid -s PARTUUID -o value "$p1")
new2=$(sudo blkid -s PARTUUID -o value "$p2")
sudo sed -i -e "s/$old1/$new1/" -e "s/$old2/$new2/" "$mnt/etc/fstab"
sudo sed -i "s/$old2/$new2/" "$mnt/boot/firmware/cmdline.txt"
grep -v '^#' "$mnt/etc/fstab"
cat "$mnt/boot/firmware/cmdline.txt"
grep -q "$new2" "$mnt/boot/firmware/cmdline.txt" && grep -q "$new2" "$mnt/etc/fstab"

sync
sudo umount "$mnt/boot/firmware" "$mnt"
trap - ERR

cat <<'EOF'

== Done. The SSD has a copy of the Pi. The dashboard is stopped until it restarts:
   1. sudo poweroff
   2. once the green light stops flashing, unplug the power and take out the SD card
   3. plug the power back in (it takes about a minute longer the first time)
   Keep the SD card. Putting it back starts the Pi as it was before the copy.
EOF
