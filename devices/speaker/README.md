# Office speaker firmware (Waveshare ESP32-S3 audio board)

The board runs [xiaozhi-esp32](https://github.com/78/xiaozhi-esp32), built with four changes, all in `family.patch`:

- **"Hi ESP"** as the wake word, and English (the build script's `--language en-US --wake-word hiesp`)
- **The Pi as its only server:** `CONFIG_OTA_URL="http://192.168.1.50/xiaozhi/ota/"`, in a `family.json` build config for the board. Nothing goes to the xiaozhi company's servers.
- **`family_http.cc`:** a small web server on port 8080 that only answers the Pi (the host in `CONFIG_OTA_URL`):
  - `GET /notify?url=` plays a mono Ogg Opus file while idle: the athaan and the alerts' sounds
  - `GET /stop` stops it
  - `GET /volume?v=0..100` sets the volume
  - `GET /status` reports the state and volume
- **Wi-Fi always awake:** the board's `SetPowerSaveLevel` always picks `PERFORMANCE`. It's on USB power, and when idle xiaozhi asked for the deepest power saving, so the board missed the Pi's calls (no Fajr athaan on 20 Dec 2026).

The Pi's side is `backend/providers/speaker.py`. How it works is in the main README, under "Office speaker".

## Building

Built against xiaozhi commit `XIAOZHI_COMMIT` with ESP-IDF v6.1 (`~/esp/esp-idf`; it also needs `idf_tools.py install cmake ninja`):

    cd ~/esp/xiaozhi-esp32
    git checkout $(cat ~/Projects/family-dashboard/devices/speaker/XIAOZHI_COMMIT)
    git apply ~/Projects/family-dashboard/devices/speaker/family.patch
    . ~/esp/esp-idf/export.sh
    python3 scripts/build.py waveshare/esp32-s3-audio-board -c family.json --language en-US --wake-word hiesp

The first build takes about 30 minutes on the laptop. `scripts/build.py` hides cmake's errors ("reconfigure failed"): run its `idf.py ... reconfigure` line by hand to see them.

## Flashing (USB)

    . ~/esp/esp-idf/export.sh
    cd ~/esp/xiaozhi-esp32
    esptool.py --chip esp32s3 -p /dev/ttyACM0 -b 460800 write_flash 0 build/merged-binary.bin

That writes the whole image, which **wipes the Wi-Fi settings and volume** (the board then asks for Wi-Fi again, see First start). To update the firmware and keep them, write only the app:

    esptool.py --chip esp32s3 -p /dev/ttyACM0 -b 460800 write_flash 0x20000 build/xiaozhi.bin

After flashing, unplug and plug it in again (without BOOT) if it doesn't start by itself.

If the port doesn't appear, try another USB cable (some only carry power). If it still doesn't appear, hold BOOT while plugging it in.

**Back to the factory firmware** (xiaozhi 2.5.0, Chinese, the xiaozhi servers): `esptool.py -p /dev/ttyACM0 write_flash 0 ~/Projects/family-dashboard-backups/audio-board-factory-xiaozhi-2.5.0.bin`.

## First start

The board makes a Wi-Fi network called `Xiaozhi-XXXX`. Join it from a phone, open `http://192.168.4.1`, then choose the home Wi-Fi and type its password. The board then asks the Pi for its settings. It's only answered if its MAC (e.g. `aa:bb:cc:dd:ee:01`) is under `speaker: devices:` in `config.yaml`. Its address appears in `GET /api/speaker`.
