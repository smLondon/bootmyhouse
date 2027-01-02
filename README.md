# Boot My House: a family dashboard and smart home

The software behind [@bootmyhouse](https://www.instagram.com/bootmyhouse/): a family's home dashboard and smart home, run from one Raspberry Pi. It started as a screen on the wall that cycles through the calendar, the weather and the trains. It grew into the house's brain: it runs the lamps and the heating, the doorbell and the alarm, and the screens all over the house, from a 1990s DOS terminal on the office TV to an "OK to wake" clock in the kids' room.

![The Teletext dashboard's pages, a doorbell ring, then the DOS dashboard booting up and showing the day's events (demo mode, made-up names)](docs/housefax.gif)

Everything here runs at home, on the house's own network. The only things that go out to the internet are what each data source needs.

> This is a working copy of one family's setup, published as it is. It isn't a product. Expect to read the code and change it for your own home: device names, which services you use, what goes on which screen. Personal details have been taken out, and the names in examples are made up.

## What it does

**Screens**
- **The wall dashboard** (`frontend/`). A full-screen rotation of calendar, Today, travel, prayer times, weather, birthdays, shopping, what's in the loft (one tap when a thing runs out), the car's trips (from an OBD adapter: each trip's fuel cost at the local station's price that day, every control unit's fault codes), football, news, photos, music, and the house in 3D with its lights, movement, temperatures, TV and doorbell. It runs in Chromium kiosk mode, on a TV's browser or on an old tablet. Sizes scale with the screen height, so it looks the same at 720p and 4K. A second, compiled-down build keeps it working on old browsers: LG webOS, Fire tablets, an iPad 4 on iOS 10.
- **The DOS dashboard** (`/dos`). The house's goings-on as a scrolling MS-DOS screen, with a 486 boot sequence: who came home, the doorbell, the heating, the dishwasher finishing, goals, local news.
- **The Teletext dashboard** (`/teletext`). The same, as a 1980s Ceefax service: numbered pages, a carousel and coloured buttons.
- **The phone pages** (`/home`, `/phone`). The house from a phone: rooms, lamps, heating, cameras, the doorbell, away mode, stats and the logbook.
- **The admin page** (`/admin`). Settings, pairing Zigbee devices, connecting accounts, and the house's health.

**The house**
- **Heating.** A Hive thermostat, turned down when the motion sensors say everyone's out. It warms up for whoever's usually back first, and the AI reviews the logs each evening.
- **Lamps.** They come on with movement when it's dark and go off when the room's empty. Works with Kasa, Tapo, SONOFF (eWeLink), Tuya / Smart Life and Zigbee plugs. A bed sensor and bedside buttons run the bedroom lamps.
- **Away mode.** Armed from an NFC tag at the front door. Movement brings phone alerts (ntfy), the Blink cameras arm, and an Echo alarm sounds if it isn't disarmed in time. Night mode ignores upstairs.
- **Zigbee** through Zigbee2MQTT. Room temperature and humidity (with damp warnings), motion and presence sensors, a rain sensor (to bring the washing in), smart plugs that notice when the dishwasher finishes, and a vibration sensor on the washing machine.
- **The doorbell.** Ring presses take over every screen. Faces at the door are found by a small OpenCV service on your own server.
- **Voice.** A morning briefing and "welcome home" on the Amazon Echos (through Voice Monkey). An ESP32-S3 speaker answers "Hi ESP" questions about the house, plays the athaan at prayer times and sounds the alerts.
- **Energy.** Octopus Energy electricity and gas use and cost.
- **Football.** Goal alerts with a "GOAL!" card on every screen and a fanfare on the speaker.
- **A logbook and a story of the day.** Everything that happens is logged. Each morning, afternoon and evening is told in a few sentences by a local AI model (Ollama).

**The devices** (`devices/`, ESP32 firmware with PlatformIO)

| Folder | Board | What it is |
|---|---|---|
| `bedside` | ESP32-2432S028R ("CYD", 2.8") | A bedside clock with the next alarm, the weather and the house |
| `kidsroom` | ESP32-4848S040 (4" square) | An "OK to wake" clock and the children's day: school kit, countdowns, the weather and what to wear |
| `office` | JC3248W535 (3.5") | A desk panel: the house, the heating and the lamps |
| `car` | ESP32-2432S028R | The DOS stream in the car, on a phone's hotspot, over Tailscale Funnel; with an OBD adapter (Bluetooth LE), an 80s-style dashboard of the car's gauges, and every trip sent home |
| `flightradar` | ESP32-2432S028R | The planes flying overhead (adsb.lol) |
| `listener` | Any ESP32 | Bluetooth listeners: which room everyone's in, from the phones' beacons (display only) |
| `speaker` | ESP32-S3 audio board | A patch for the open-source xiaozhi firmware, so it talks only to the Pi |

## How it fits together

```
backend/            Python 3 and FastAPI
  app.py            the web server: the API, server-sent events, the phone and admin pages
  core/             the hub (runs the providers), config, the logbook, the DOS stream, demo mode, ...
  providers/        one file per data source or job, each with its own setup notes at the top
  phone/ admin/     the phone, DOS, Teletext and admin pages (plain HTML and JavaScript)
  tools/            one-off sign-ins (Google, Hive, Ring, Blink) and checks
frontend/           Svelte 5 and Vite: the wall dashboard's screens (src/screens/<name>/)
devices/            ESP32 firmware for the displays, listeners and the speaker
deploy/             systemd services and setup scripts: the Pi, Zigbee, backups, Wi-Fi watchdog, optional servers
config.example.yaml every setting, with comments: copy it to config.yaml
.env.example        the secrets: copy it to .env
```

- **Providers** (`backend/providers/*.py`) each fetch one thing on a schedule: the weather, the calendar, Hive, Zigbee and so on. Each one caches what it got, and the browsers get the change over server-sent events. If a fetch fails, the last good data stays on screen and the provider tries again later. Some providers listen instead of fetching, like the doorbell, Zigbee over MQTT and Bluetooth. Others act on what they see, like the heating, the lamps and away mode.
- **Each provider's setup is in its docstring:** which keys it needs, how to sign in, and what its settings do. Start there when you turn one on.
- **Settings** are all in `config.yaml`. Secrets stay in `.env` and are referenced as `${NAME}`. Listing a provider under `providers:` turns it on.
- **The AI** is Google's Gemini for the Today summary, the email to-dos, the heating review and the speaker's answers. Ollama on your own server is the fallback, and does the story of the day. Everything works without either, just more plainly.

## Getting started

```bash
cp config.example.yaml config.yaml     # then edit: your location, family, devices
cp .env.example .env                   # then fill in the keys for what you use

python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
npm --prefix frontend install

./dev.sh                               # then open http://localhost:5173
```

- **Start small.** Take most of the providers out of `config.yaml` and add them back one at a time. A screen whose data source has never loaded is skipped.
- **Moving around the screens:** `→` and `←` change screen and `Space` pauses. `?screen=weather` pins one screen.

### On a Raspberry Pi

It runs on a Raspberry Pi 4 (1 GB) with Raspberry Pi OS, from an SSD rather than the SD card (`deploy/ssd/move-to-ssd.sh`). Build the frontend on another machine (Node isn't needed on the Pi), then copy the project across:

```bash
npm --prefix frontend run build
rsync -az --exclude .venv --exclude node_modules --exclude .git ./ <user>@<pi>.local:family-dashboard/

# On the Pi, once:
cd ~/family-dashboard && python3 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt
sed -e "s#User=pi#User=$USER#" -e "s#/home/pi/#$HOME/#g" -e "s#--host 127.0.0.1#--host 0.0.0.0#" \
  deploy/family-dashboard.service | sudo tee /etc/systemd/system/family-dashboard.service
sudo systemctl enable --now family-dashboard
```

It serves on port 80, so the screens open `http://<pi-address>/`. Logs: `journalctl -u family-dashboard -f`. The other setup scripts are in `deploy/`: Zigbee2MQTT and Mosquitto, the Wi-Fi watchdog, backups with restic, and optional services for a second server (Ollama, Piper for the speaker's voice, the face finder).

**Some lessons from the Pi:**
- Plug the SSD into a **black (USB 2)** port. USB 3 gives off radio noise around 2.4 GHz and knocks the Pi off the Wi-Fi.
- Keep the Zigbee dongle 30 cm from the SSD.
- Without a monitor, skip the kiosk browser, which takes a third of a 1 GB Pi's memory. Let the tablets and TVs load the dashboard over the network instead.

## Adding a screen

1. **A provider**, if the screen needs data: `backend/providers/<name>.py`.

   ```python
   @register
   class Football(Provider):
       id = "football"
       refresh = timedelta(minutes=5)

       async def fetch(self) -> dict:
           r = await self.http.get(..., headers={"X-Auth-Token": self.settings["token"]})
           r.raise_for_status()
           return {...}   # anything JSON-serialisable
   ```

   Turn it on under `providers:` in `config.yaml`; its settings arrive as `self.settings`.
2. **A component**: `frontend/src/screens/<name>/<Name>Screen.svelte`. It gets `data` (the provider's payload) and `options`. Register it in `frontend/src/screens/index.ts`.
3. **The rotation**: add `{ screen: <name>, seconds: 20 }` to `rotation:` in `config.yaml`.

**Old browsers:** the JavaScript is compiled down for them, but newer CSS isn't. Avoid `inset`, `aspect-ratio`, `:has()` and `:is()`. Then run `.venv/bin/python -m backend.tools.check_compat` before deploying.

## Demo mode

For filming the screens: `POST /api/admin/demo {"on": true}` (with the admin password). Every screen then swaps the family's names and local places for stand-ins (the `demo:` section of `config.yaml`), and shows made-up calendars, to-dos, birthdays and shopping. Simulated DOS lines, goals and doorbell rings can be sent with `/api/admin/demo/line`, `/goal` and `/doorbell`. Turning it off clears them. See `backend/core/demo.py`.

## Privacy

- **The screens' addresses:** only on the home network, or over Tailscale. The car display's one address is the only thing open to the internet, through Tailscale Funnel.
- **Phones and Bluetooth** are display only: who's home and which room they're in is shown, but nothing switches because of them (phones asleep on the Wi-Fi look like people leaving). The one exception is the spoken "welcome home".
- **The flight radar and the police news** are asked about a wide area, never the house's own position.
- **Backups** are encrypted (restic) before they leave the house.

## Credits

- **Fonts:** [PxPlus IBM VGA 8x16](https://int10h.org/oldschool-pc-fonts/) by VileR (CC BY-SA 4.0) and [Bedstead](https://bjh21.me.uk/bedstead/) by Ben Harris (public domain).
- **Data:** Open-Meteo, TfL, National Rail, football-data.org, ESPN's scores feed, the BBC's RSS feeds, alquran.cloud, data.police.uk, London Fire Brigade, adsb.lol.
- **Libraries:** FastAPI, Svelte, LVGL, Zigbee2MQTT, pyhiveapi, python-ring-doorbell, blinkpy, and the xiaozhi-esp32 firmware.
- **Built with:** [Claude Code](https://claude.com/claude-code).

## Licence

MIT: see [LICENSE](LICENSE). The fonts keep their own licences (above).
