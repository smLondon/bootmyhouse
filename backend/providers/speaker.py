"""The office speaker (a Waveshare ESP32-S3 audio board running xiaozhi firmware, built for us in
devices/speaker/): ask it about the dashboard, and it plays the athaan and the alerts.

Asking: say "Hi ESP", then the question ("what's my summary for today?", "is the house locked up?",
"when's the next prayer?"). The board streams the question here (WebSocket /xiaozhi/v1/, Opus at
16 kHz). When it stops (`silence_ms` of quiet after speech), the audio goes to Gemini with the
dashboard's latest data, Gemini works out what was said and answers from that data only, and the
answer comes back as speech (Gemini's text-to-speech, sentence by sentence, Opus at 24 kHz). It then
listens for a follow-up for `follow_up_s` seconds before going back to sleep. It also switches the
lamps, the heating and the TVs when asked ("turn on the dining room lamps", "boost the heating"):
Gemini names them from devices() and act() does it, as the phone page would.

Sounds (while it's idle): the board's own small web server (port 8080, family_http.cc in the
firmware, only answering the Pi) is told to play an Ogg Opus file from /xiaozhi/sounds/:
- the athaan at each prayer's start (not sunrise): `athaan.fajr` for Fajr, quieter by
  `athaan.fajr_gain_db`; `athaan.other` for the rest. Skipped prayers: `athaan.skip`.
- the alerts (backend/providers/alerts.py), as the kitchen tablet plays them
  (frontend/src/shell/AlertSounds.svelte): a chime (info), two notes (warning), urgent beeps
  (critical: again every `critical_every_s` for up to `critical_for_s`, until someone speaks to
  it), the doorbell's ding-dong; from `quiet` only the critical ones, the doorbell and the athaan.
  Since 22 Dec 2026 each alert's chime is followed by its words (alert_words: the title and
  detail; the dishwasher finishing is "Dishwasher completed"), once; the critical repeats are
  the beeps alone. Said as soon as the board's free: tried every 5 s for 2 minutes, not dropped.
- Arsenal's goals (backend/providers/goals.py): the "goal" fanfare and who scored ("Goal for
  Arsenal! Bukayo Saka, in the 23rd minute. Arsenal 1, Chelsea 0."), and the result at full time.
  Quiet hours or not (the family's choice). Goals and alerts are made into data/speaker/sounds/announce.ogg
  each time, one at a time.

Setting up: the board asks POST /xiaozhi/ota/ on start (its CONFIG_OTA_URL) and is given the
WebSocket's address and `token`, but only if its MAC is under `devices:`. The MP3s live in
data/speaker/ on the Pi (not in git) and are converted to Ogg Opus by ffmpeg when they change.

    speaker:
      token: ${SPEAKER_TOKEN}
      api_key: ${GEMINI_API_KEY}
      devices: { "aa:bb:cc:dd:ee:01": { name: Office speaker, room: Office } }
      # model: gemini-3.5-flash-lite      # hears and answers
      # tts_model: gemini-3.8-flash-lite-tts
      # voice: Kore
      # tts: piper                       # a British voice by Piper instead (see DEFAULTS)
      # piper_url: ${PIPER_URL}          # Piper's web server on our own server; none = on the Pi
      athaan:
        fajr: fajr_athan.mp3             # in data/speaker/
        other: Abdul-Basit.mp3
        # fajr_gain_db: -18
        # skip: []                       # prayer ids: fajr, dhuhr, asr, maghrib, isha
      # alerts: true
      # quiet: ["20:30", "07:00"]

    GET  /api/speaker               (admin) the board, what it last heard and said
    POST /api/speaker/play {sound}  (admin) play a sound now: athaan_fajr, athaan, info, warning,
                                     critical, bell, goal
    POST /api/speaker/ask {text}    (admin) the answer Gemini would give, as text (no audio)
"""

from __future__ import annotations

import array
import asyncio
import base64
import io
import json
import logging
import math
import os
import re
import secrets
import struct
import subprocess
import time
import wave
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..core import logbook, opus
from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

DIR = DATA_DIR / "speaker"
SOUNDS = DIR / "sounds"
STATE = DIR / "state.json"
GEMINI = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
INTERACTIONS = "https://generativelanguage.googleapis.com/v1beta/interactions"

DEFAULTS: dict[str, Any] = {
    "model": "gemini-3.5-flash-lite",
    "tts_model": "gemini-3.8-flash-lite-tts",
    "voice": "Kore",
    # "piper": a British voice by Piper (no Gemini rate limit). With `piper_url` it's made by Piper's
    # web server on our own server (over Tailscale), and if that can't be reached Gemini's voice says
    # it instead; without, it's made on the Pi itself, the voice's .onnx and .onnx.json in
    # data/speaker/piper/ (huggingface.co/rhasspy/piper-voices).
    "tts": "gemini",
    "piper_voice": "en_GB-southern_english_female-low",
    "piper_url": "",
    "silence_ms": 800,  # quiet after speech: the question's over
    "no_speech_s": 7,  # nothing said this long after "Hi ESP": go back to sleep
    "max_question_s": 15,
    "follow_up_s": 6,
    "alerts": True,
    "quiet": ["20:30", "07:00"],
    "rehear_h": 6,
    "critical_every_s": 30,
    "critical_for_s": 180,
    "athaan": {},
    # The LG TVs it can switch, by what they're called: {spoken name: part of the TV's name}. A
    # Chromecast TV with an IR blaster (lights: rooms: tv:) is "<its room> TV" by itself.
    "tvs": {},
}
ATHAAN_DEFAULTS = {"fajr_gain_db": -18, "skip": [], "late_s": 120}

IN_RATE = 16000  # the board's microphones
OUT_RATE = 24000  # Gemini's speech, and the board's loudspeaker
FRAME_MS = 60
VOLUME_MIN = 5  # by voice: never so quiet it can't be heard saying so
MIN_SPEECH_RMS = 70.0  # 16-bit samples, about -53 dBFS: the board's microphones are quiet (speech about 300, a quiet room about 17)

# The dashboard's providers worth asking about, and how much of each (characters of JSON).
CONTEXT = {
    "today": 6000, "calendar": 4000, "weather": 2500, "prayer": 2500, "security": 1500, "hive": 600,
    "heating": 1500, "lights": 2500, "presence": 400, "ble": 800, "zigbee": 1500, "alerts": 1500,
    "rain": 1000, "ring": 800, "tv": 400, "spotify": 1200, "shopping": 600, "inbox": 2000,
    "birthdays": 1200, "family": 1600, "briefing": 1400, "football": 3000, "goals": 1500, "travel": 4500,
    "bike": 300, "octopus": 1500, "news": 2000,
}
DROP_KEYS = {"photo", "image", "url", "art", "logo", "verses", "token", "snapshot", "thumbnail", "icon_url", "preview"}

SYSTEM = """You are the family's home speaker, in the office. Someone has just said something to you;
the audio is their words. The house's dashboard data (JSON, the latest from each source) and the
time are below. Work out what they said, then answer it, from the data only.

- Answer in plain spoken English, as you'd say it aloud: no lists, symbols, emoji or markdown.
  Times as people say them ("quarter past seven", "7:15"), with am or pm, or "tonight", unless it's
  obvious (the data's times are 24-hour: 23:57 is 11:57 pm). Temperatures in degrees.
- Short: one to three sentences, unless they ask for a summary of the day, which can be up to
  eight sentences (events in order with times, who they're for, things not to forget, the weather,
  the next prayer, anything needing attention).
- Go by the time now: anything already over is in the past tense, and only say good morning,
  afternoon or evening if it is. The data's own greetings (the morning briefing) aren't yours.
- If the data doesn't say, say you don't know that from the dashboard. Never make things up.
- You can switch things anywhere in the house, not just the office: every device in the list
  below (actions), in any room. When they ask you to switch something, do it: never send them to
  the phone page for something in the list. Only for a question about it ("are the lamps on?")
  or background talk, do nothing. Match what they say to the list: "the bedside lamps" or "the
  bedroom lamps" are the Master Bedroom lamps. You're in the Office, so with no room named "the
  TV" is the Office TV and "the lights" or "the lamp" are the Office lamps. "Every lamp in the
  house" only when they say all, every or everything ("all the lights", "everything off").
  Each action is a device from the list and what to do, with temperature (degrees), minutes or
  steps if they say:
  - lamps (every lamp in the house, a room's, or one lamp): on, off, follow_movement (back on
    the sensor, back to coming on with movement, automatic again: for a lamp, its room's lamps)
  - heating: on (at a temperature, if they say), off, temperature (set it to), boost (minutes:
    60 unless they say; a temperature if they say), cancel_boost, schedule (back to its own times)
  - TVs: on, off, volume_up, volume_down (steps: 3 unless they say; "a lot" 6, "a bit" 1), mute
  Answer in a few words with what you've done ("The office lamps are on.", "The heating's boosted
  for an hour."). Only what isn't in the list (the alarm, night mode, the cameras, a lamp's
  colour) you can't do: say so, and that it can be done on the phone page. Otherwise actions is
  empty.
- Your own volume (0 to 100; the current one is given below): "volume 20",
  "quieter", "louder", "turn it down a bit". Set volume to the new level (quieter or louder:
  10 down or up; "a lot" 20; "as quiet as you can" 10) and answer with just the new level
  ("Volume 20."). "Mute", "silent" or below 5: set 5 and answer "Volume 5, as quiet as I go."
  Otherwise volume is null.
- If the audio isn't a question or request for you (background talk, noise, nothing), set heard
  to "" and answer to "".
- end: true if they're saying thanks, goodbye, or that's all."""

SCHEMA = {
    "type": "object",
    "properties": {
        "heard": {"type": "string"},
        "answer": {"type": "string"},
        "end": {"type": "boolean"},
        "volume": {"type": "integer", "nullable": True},
    },
    "required": ["heard", "answer", "end", "volume"],
}
DOS = ["on", "off", "follow_movement", "temperature", "boost", "cancel_boost", "schedule", "volume_up", "volume_down", "mute"]
CAN = {  # what each kind of device can be told
    "all": {"on", "off", "follow_movement"},
    "lamps": {"on", "off", "follow_movement"},
    "lamp": {"on", "off", "follow_movement"},
    "heating": {"on", "off", "temperature", "boost", "cancel_boost", "schedule"},
    "tv": {"on", "off", "volume_up", "volume_down", "mute"},
}
ALL_LAMPS = "every lamp in the house"
# Words that must be in what was heard, whatever Gemini makes of it: "lights off" isn't the whole
# house, and "everything off" never the heating.
SAID_ALL = re.compile(r"\b(all|every|everything|whole)\b", re.I)
SAID_HEATING = re.compile(r"heat|boost|warm|cold|temperature|degree|thermostat|radiator|hive", re.I)
ACT_TIMEOUT = 15  # seconds for one action (a TV switching on carries on afterwards)


class Said(Exception):
    """Why an action didn't work, said after the device's name ("the Desk Lamp" "didn't answer")."""


def guard(actions: list[dict[str, Any]], heard: str, devices: dict[str, dict[str, Any]], home: str) -> tuple[list[dict[str, Any]], bool]:
    """Gemini's actions, held to what was said (see SAID_ALL, SAID_HEATING): every lamp in the
    house without "all" is the speaker's own room's; the heating not mentioned, left alone. And
    whether anything changed (then its answer no longer fits)."""
    out: list[dict[str, Any]] = []
    changed = False
    for a in actions:
        kind = devices[a["device"]]["kind"]
        if kind == "all" and not SAID_ALL.search(heard):
            changed = True
            mine = f"{home} lamps"
            if mine in devices and not any(b["device"] == mine for b in out):
                out.append(a | {"device": mine})
            continue
        if kind == "heating" and not SAID_HEATING.search(heard):
            changed = True
            continue
        out.append(a)
    return out, changed


DONE = {"on": "on", "off": "off", "follow_movement": "back on the sensor", "temperature": "set", "boost": "boosted",
        "cancel_boost": "back from its boost", "schedule": "back on its schedule", "volume_up": "turned up",
        "volume_down": "turned down", "mute": "muted"}


def confirm(actions: list[dict[str, Any]]) -> str:
    """What was done, said plainly (when Gemini's own answer no longer fits)."""
    if not actions:
        return "Sorry, I wasn't sure what to switch. Could you say it again, with the room?"
    said = [
        ("every lamp in the house is" if a["device"] == ALL_LAMPS else f"the {a['device']} {'are' if a['device'].endswith('lamps') else 'is'}")
        + f" {DONE[a['do']]}"
        for a in actions
    ]
    text = said[0] if len(said) == 1 else ", ".join(said[:-1]) + " and " + said[-1]
    return text[0].upper() + text[1:] + "."


def schema_for(devices: list[str]) -> dict[str, Any]:
    """SCHEMA, with the actions it can take on these devices (none: no actions)."""
    if not devices:
        return SCHEMA
    action = {
        "type": "object",
        "properties": {
            "device": {"type": "string", "enum": devices},
            "do": {"type": "string", "enum": DOS},
            "temperature": {"type": "number", "nullable": True},
            "minutes": {"type": "integer", "nullable": True},
            "steps": {"type": "integer", "nullable": True},
        },
        "required": ["device", "do"],
    }
    return SCHEMA | {
        "properties": SCHEMA["properties"] | {"actions": {"type": "array", "items": action}},
        "required": SCHEMA["required"] + ["actions"],
    }


# --- sounds ------------------------------------------------------------------------------------


def resample(pcm: bytes, rate: int) -> bytes:
    """16-bit mono PCM at `rate`, brought to OUT_RATE."""
    if rate == OUT_RATE or not pcm:
        return pcm
    import numpy as np

    a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    n = int(len(a) * OUT_RATE / rate)
    out = np.interp(np.arange(n) * (rate / OUT_RATE), np.arange(len(a)), a)
    return np.clip(out, -32768, 32767).astype(np.int16).tobytes()


ATHAAN_SCREEN_S = 180  # the athaan card on the screens: about as long as the athaan itself


def athaan_card(hub: Any) -> dict[str, Any] | None:
    """The athaan card if it's showing now (for the iPad, which asks /api/phone every 10 s)."""
    sp = hub.providers.get("speaker")
    a = getattr(sp, "athaan_screen", None) if sp else None
    if a and time.time() - a["at"] < ATHAAN_SCREEN_S:
        return {"prayer": a["prayer"], "at": a["at"], "until": a["at"] + ATHAAN_SCREEN_S}
    return None


def alert_words(a: dict[str, Any]) -> str:
    """What the speaker says for an alert (backend/providers/alerts.py): its title and detail,
    except the dishwasher finishing, which is "Dishwasher completed" (the family's words,
    22 Dec 2026), and a failing service's detail (an error message, not for reading out)."""
    aid, title, detail = str(a.get("id") or ""), str(a.get("title") or ""), str(a.get("detail") or "")
    if aid.startswith("done:") and "dish" in aid.lower():
        return "Dishwasher completed"
    words = title if aid.startswith("failing:") or not detail else f"{title.rstrip('.')}. {detail}"
    return words.replace("%", " percent")


def _tones(notes: list[tuple[float, float, float, float, str]], length: float, rate: int = OUT_RATE) -> bytes:
    """[(freq, at, dur, vol, shape)] as 16-bit PCM, the kitchen tablet's sounds."""
    buf = array.array("f", [0.0] * int(length * rate))
    for freq, at, dur, vol, shape in notes:
        start = int(at * rate)
        for i in range(int(dur * rate)):
            t = i / rate
            env = min(1.0, t / 0.02) * math.exp(-5.5 * t / dur)
            ph = (freq * t) % 1.0
            if shape == "square":
                w = 1.0 if ph < 0.5 else -1.0
                w *= 0.5
            elif shape == "triangle":
                w = 4 * abs(ph - 0.5) - 1
            else:
                w = math.sin(2 * math.pi * ph)
            if start + i < len(buf):
                buf[start + i] += w * vol * env
    return b"".join(struct.pack("<h", max(-32767, min(32767, int(v * 30000)))) for v in buf)


CHIMES = {
    "bell": ([(659, 0, 1.3, 0.5, "triangle"), (523, 0.5, 1.8, 0.5, "triangle"), (659, 2.4, 1.3, 0.5, "triangle"), (523, 2.9, 1.8, 0.5, "triangle")], 4.8),
    "critical": ([(880 if i % 2 == 0 else 660, i * 0.28, 0.24, 0.35, "square") for i in range(8)], 2.5),
    "warning": ([(587, 0, 0.4, 0.45, "sine"), (880, 0.22, 0.6, 0.45, "sine")], 1.0),
    "info": ([(1047, 0, 1.0, 0.3, "sine"), (1319, 0.14, 1.2, 0.25, "sine")], 1.5),
    # The house alarm in away mode (security.py, siren()): a two-tone wail, played over and over.
    "siren": ([(960 if i % 2 == 0 else 720, i * 0.5, 0.48, 0.6, "square") for i in range(12)], 6.0),
    # Arsenal scoring (backend/providers/goals.py): a fanfare, then who scored.
    "goal": ([(523, 0, 0.3, 0.4, "triangle"), (659, 0.16, 0.3, 0.4, "triangle"), (784, 0.32, 0.3, 0.4, "triangle"),
              (1047, 0.48, 0.55, 0.45, "triangle"), (784, 0.86, 0.22, 0.4, "triangle"), (1047, 1.02, 1.3, 0.5, "triangle")], 2.4),
}


def _ffmpeg_ogg(src: Path | None, dest: Path, pcm: bytes | None = None, gain_db: float = 0) -> None:
    """To mono Ogg Opus at 24 kHz, as the board's notify player wants."""
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    if pcm is not None:
        cmd += ["-f", "s16le", "-ar", str(OUT_RATE), "-ac", "1", "-i", "pipe:0"]
    else:
        cmd += ["-i", str(src)]
    cmd += ["-vn", "-map_metadata", "-1", "-ac", "1", "-ar", str(OUT_RATE)]
    if gain_db:
        cmd += ["-af", f"volume={gain_db}dB"]
    cmd += ["-c:a", "libopus", "-b:a", "32k", "-frame_duration", "60", "-application", "audio", str(dest)]
    subprocess.run(cmd, input=pcm, check=True, timeout=180, capture_output=True)


# --- the conversation --------------------------------------------------------------------------


class Turn:
    """One question: the audio from the board until the speaker's done."""

    def __init__(self, silence_ms: int, no_speech_s: float, max_s: float):
        self.pcm = bytearray()
        self.started = time.monotonic()
        self.speech = 0  # frames of speech so far
        self.quiet = 0  # frames of quiet since the last speech
        self.floor: float | None = None  # the background's loudness, learnt as it goes
        self.frames = 0
        self.loudest = 0.0
        self.silence_frames = max(1, silence_ms // FRAME_MS)
        self.no_speech_s = no_speech_s
        self.max_s = max_s

    def add(self, pcm: bytes) -> str | None:
        """'done' (speech then quiet, or too long), 'nothing' (no speech in time), or None."""
        self.pcm += pcm
        samples = array.array("h", pcm)
        rms = math.sqrt(sum(s * s for s in samples) / len(samples)) if samples else 0
        self.frames += 1
        self.loudest = max(self.loudest, rms)
        # The room's own noise: the quietest it's been, creeping up slowly (so soft speech never
        # counts as the room; on 19 Dec it did, and a question was cut off after 1.5 s).
        if self.floor is None:
            self.floor = min(rms, 30.0)
        elif rms < self.floor:
            self.floor = rms
        else:
            self.floor *= 1.01
        # Speech: well over that (the board's echo cancelling leaves it quiet, so no fixed level),
        # and over a small minimum so the hiss of silence doesn't count.
        loud = rms > max(MIN_SPEECH_RMS, self.floor * 3.0)
        if loud:
            self.speech += 1
            self.quiet = 0
        else:
            self.quiet += 1
        elapsed = time.monotonic() - self.started
        if self.speech >= 3 and self.quiet >= self.silence_frames:
            return "done"
        if elapsed > self.max_s:
            return "done" if self.speech >= 3 else "nothing"
        if self.speech < 3 and elapsed > self.no_speech_s:
            return "nothing"
        return None

    def stats(self) -> str:
        return f"{self.frames} frames, {self.speech} loud, loudest {self.loudest:.0f}, room {self.floor or 0:.0f}"

    def wav(self) -> bytes:
        b = io.BytesIO()
        with wave.open(b, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(IN_RATE)
            w.writeframes(bytes(self.pcm))
        return b.getvalue()


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    out: list[str] = []
    for p in parts:  # very short ones join the next, so each spoken piece sounds natural
        if out and len(out[-1]) < 25:
            out[-1] += " " + p
        else:
            out.append(p)
    out = [p for p in out if p]
    # the first piece short, so the answer starts sooner: up to its first comma
    if out and len(out[0]) > 70:
        cut = out[0].find(", ", 20)
        if 0 < cut < 70:
            out[:1] = [out[0][: cut + 1], out[0][cut + 2 :]]
    return out


class Pacer:
    """Sends Opus frames about a second ahead of playback (the board's queue holds about 1.2 s).
    After a gap (waiting for the next sentence) it starts counting again."""

    def __init__(self, ws: WebSocket):
        self.ws = ws
        self.t0 = 0.0
        self.sent = 0.0  # seconds of audio sent since t0

    async def send(self, frame: bytes) -> None:
        now = time.monotonic()
        if self.sent < now - self.t0:  # the board ran dry: a new start
            self.t0, self.sent = now, 0.0
        await self.ws.send_bytes(frame)
        self.sent += FRAME_MS / 1000
        ahead = self.sent - (time.monotonic() - self.t0)
        if ahead > 1.0:
            await asyncio.sleep(ahead - 1.0)


router = APIRouter(tags=["speaker"])


@register
class Speaker(Provider):
    id = "speaker"
    refresh = timedelta(minutes=1)
    router = router

    def __init__(self, *a: Any, **kw: Any):
        super().__init__(*a, **kw)
        DIR.mkdir(parents=True, exist_ok=True)
        SOUNDS.mkdir(parents=True, exist_ok=True)
        self.state: dict[str, Any] = load_json(STATE) or {}
        self.state.setdefault("played", {})  # prayer id -> date played
        self.heard_alerts: dict[str, float] = self.state.setdefault("heard_alerts", {})
        self.alerts_seen: set[str] | None = None
        self.critical: dict[str, dict[str, float]] = {}
        self.connected = False  # a conversation open now
        self.last: dict[str, Any] = self.state.get("last") or {}
        self._task: asyncio.Task | None = None
        self._piper: Any = None  # the loaded voice
        self._piper_lock = asyncio.Lock()  # one sentence at a time: the Pi's CPU is shared
        self._piper_down = False  # the server's Piper failed last time (logged once, not per sentence)
        self._switching: set[asyncio.Task] = set()  # TVs switching on, goals being said (kept, or they can be garbage collected)
        self._announce_lock = asyncio.Lock()  # one at a time: announce.ogg is made afresh for each
        self.siren_until = 0.0  # the alarm's siren (siren()) is going until then
        self.athaan_screen: dict[str, Any] | None = None  # the last athaan shown on the screens: {prayer, at}

    def opt(self, key: str) -> Any:
        return self.settings.get(key, DEFAULTS.get(key))

    def athaan(self, key: str) -> Any:
        return (self.opt("athaan") or {}).get(key, ATHAAN_DEFAULTS.get(key))

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.config.location.get("timezone", "Europe/London"))

    def save(self) -> None:
        self.state["last"] = self.last
        save_private_json(STATE, self.state)

    async def fetch(self) -> dict[str, Any]:
        return {
            "name": self.name(),
            "host": self.state.get("host"),
            "seen": self.state.get("seen"),
            "connected": self.connected,
            "last": self.last,
            "played": self.state.get("played"),
        }

    # --- sounds -------------------------------------------------------------------------

    def prepare_sounds(self) -> None:
        """The chimes and the athaan as Ogg Opus, made again when the MP3 or the gain changes."""
        for name, (notes, length) in CHIMES.items():
            dest = SOUNDS / f"{name}.ogg"
            if not dest.exists():
                _ffmpeg_ogg(None, dest, pcm=_tones(notes, length))
        for name, key, gain in (("athaan_fajr", "fajr", float(self.athaan("fajr_gain_db"))), ("athaan", "other", 0.0)):
            src = self.athaan(key)
            if not src:
                continue
            src_path = DIR / src
            dest = SOUNDS / f"{name}.ogg"
            stamp = f"{src_path.stat().st_mtime if src_path.exists() else 0}:{gain}"
            if not src_path.exists():
                log.warning("speaker: %s isn't in %s", src, DIR)
                continue
            if dest.exists() and self.state.get(f"made:{name}") == stamp:
                continue
            _ffmpeg_ogg(src_path, dest, gain_db=gain)
            self.state[f"made:{name}"] = stamp
            self.save()
            log.info("speaker: %s made from %s (%+g dB)", dest.name, src, gain)

    def base_url(self) -> str:
        return (self.settings.get("url") or "http://localhost").rstrip("/")

    async def play(self, sound: str) -> bool:
        """Have the board play data/speaker/sounds/<sound>.ogg. False if it's busy or away."""
        host = self.state.get("host")
        if not host or not (SOUNDS / f"{sound}.ogg").exists():
            return False
        url = f"{self.base_url()}/xiaozhi/sounds/{sound}.ogg?v={int((SOUNDS / f'{sound}.ogg').stat().st_mtime)}"
        try:
            r = await self.http.get(f"http://{host}:8080/notify", params={"url": url}, timeout=5)
            ok = r.status_code == 200 and r.json().get("ok") is True
        except Exception as e:
            log.info("speaker: couldn't play %s: %s", sound, e)
            return False
        if not ok:
            log.info("speaker: busy, %s not played", sound)
        return ok

    async def board(self, path: str, **params: Any) -> dict[str, Any] | None:
        host = self.state.get("host")
        if not host:
            return None
        try:
            r = await self.http.get(f"http://{host}:8080/{path}", params=params, timeout=5)
            return r.json()
        except Exception:
            return None

    def quiet(self, now: float) -> bool:
        start, end = self.opt("quiet")
        hm = datetime.fromtimestamp(now, self.tz).strftime("%H:%M")
        return (hm >= start or hm < end) if start > end else start <= hm < end

    # --- the loop: prayer times, alerts, the doorbell -----------------------------------

    async def start(self) -> None:
        try:
            await asyncio.to_thread(self.prepare_sounds)
        except Exception as e:
            log.warning("speaker: couldn't make the sounds: %s", e)
        self._task = asyncio.create_task(self.loop())

    async def loop(self) -> None:
        q = self.events.subscribe()
        if self.opt("tts") == "piper" and not self.opt("piper_url"):  # loaded now, not at the first question (it takes a few seconds)
            try:
                await self.speech("Ready.")
            except Exception as e:
                log.warning("speaker: Piper isn't working (%s): no answers until it is", e)
        next_tick = 0.0
        while True:
            try:
                try:
                    event, payload = await asyncio.wait_for(q.get(), timeout=5)
                except (TimeoutError, asyncio.TimeoutError):
                    event, payload = None, None
                if event == "interrupt" and isinstance(payload, dict) and payload.get("screen") == "doorbell":
                    await self.play("bell")
                elif event == "data" and isinstance(payload, dict) and payload.get("id") == "alerts":
                    await self.check_alerts()
                elif event == "football" and isinstance(payload, dict) and payload.get("text"):
                    self.later(self.football(payload))  # not here: the speech takes a moment
                if time.time() >= next_tick:
                    next_tick = time.time() + 5
                    await self.check_prayers()
                    if self.critical:
                        await self.check_alerts()
            except asyncio.CancelledError:
                self.events.unsubscribe(q)
                raise
            except Exception:
                log.exception("speaker: loop")
                await asyncio.sleep(5)

    def athaan_prayers(self, now: datetime) -> list[tuple[str, str, datetime]]:
        """Today's prayers the athaan is for: (id, name, start). Not sunrise, nor `athaan.skip`.
        The LG TV's athaan (backend/providers/tv.py) goes by this list too."""
        if not self.athaan("other") and not self.athaan("fajr"):
            return []
        days = (((self.hub.get("prayer") or {}).get("data")) or {}).get("days") or []
        day = next((d for d in days if d.get("date") == now.date().isoformat()), None)
        out = []
        for p in (day or {}).get("prayers") or []:
            pid = p.get("id")
            if pid == "sunrise" or pid in (self.athaan("skip") or []) or not p.get("start"):
                continue
            h, m = (int(x) for x in p["start"].split(":"))
            out.append((pid, str(p.get("name") or pid.title()), now.replace(hour=h, minute=m, second=0, microsecond=0)))
        return out

    async def check_prayers(self) -> None:
        now = datetime.now(self.tz)
        today = now.date().isoformat()
        for pid, name, at in self.athaan_prayers(now):
            late = (now - at).total_seconds()
            if not 0 <= late <= float(self.athaan("late_s")):
                continue
            shown = self.state.setdefault("shown", {})
            if shown.get(pid) != today:  # the screens, once, whether or not the board's there
                shown[pid] = today
                self.save()
                self.show_athaan(name)
            if self.state["played"].get(pid) == today:
                continue
            sound = "athaan_fajr" if pid == "fajr" else "athaan"
            if await self.play(sound):
                self.state["played"][pid] = today
                self.save()
                log.info("speaker: the athaan for %s (%s)", name, at.strftime("%H:%M"))
                logbook.record("speaker", f"Athaan for {name} on the office speaker", "mosque")

    def show_athaan(self, prayer: str) -> None:
        """The athaan card on the screens (frontend/src/screens/athaan/) for ATHAAN_SCREEN_S, about
        the athaan's length; a tap closes it. The iPad gets it from /api/phone (athaan_card())."""
        self.athaan_screen = {"prayer": prayer, "at": time.time()}
        self.events.publish("interrupt", {"screen": "athaan", "seconds": ATHAAN_SCREEN_S, "options": {"prayer": prayer}})
        log.info("speaker: the athaan card for %s on the screens", prayer)

    async def football(self, p: dict[str, Any]) -> None:
        """An Arsenal goal (the fanfare, then who scored) or the full-time result."""
        await self.announce(p["text"], "goal" if p.get("kind") == "goal" else None)

    async def announce(self, text: str, chime: str | None = None) -> None:
        """A chime (CHIMES), then the words, said as soon as the board's free (it may be answering
        someone, or playing the athaan): tried every 5 seconds for 2 minutes. Without speech
        (Piper and Gemini both failing), the chime alone."""
        try:
            pcm = await self.speech(text)
        except Exception as e:
            log.warning("speaker: couldn't say %r: %s", text, e)
            pcm = b""
        if chime:
            pcm = _tones(*CHIMES[chime]) + (bytes(int(0.2 * OUT_RATE) * 2) + pcm if pcm else b"")
        if not pcm:
            return
        async with self._announce_lock:
            await asyncio.to_thread(_ffmpeg_ogg, None, SOUNDS / "announce.ogg", pcm)
            for _ in range(24):
                if await self.play("announce"):
                    log.info("speaker: said %r", text)
                    await asyncio.sleep(len(pcm) / 2 / OUT_RATE + 2)  # played out before the next is made
                    return
                await asyncio.sleep(5)
            log.info("speaker: busy for 2 minutes, %r not said", text)

    async def siren(self, until: float) -> None:
        """The house alarm in away mode (security.py): the volume to its maximum and the siren over and
        over until `until` (10 minutes) or stop_siren() at disarming; then the volume back as it was."""
        self.siren_until = until
        status = await self.board("status") or {}
        was = status.get("volume")
        await self.board("volume", v=100)
        log.info("speaker: the alarm's siren, at full volume (was %s)", was)
        length = CHIMES["siren"][1]
        try:
            while time.time() < self.siren_until:
                await asyncio.sleep(length if await self.play("siren") else 2)
        finally:
            self.siren_until = 0.0
            if isinstance(was, (int, float)):
                await self.board("volume", v=int(was))
            log.info("speaker: the siren's stopped (volume back to %s)", was)

    def stop_siren(self) -> None:
        self.siren_until = 0.0

    def later(self, coro: Any) -> None:
        """Run it in the background (the loop carries on), kept until it's done."""
        t = asyncio.create_task(coro)
        self._switching.add(t)
        t.add_done_callback(self._switching.discard)

    async def check_alerts(self) -> None:
        if not self.opt("alerts"):
            return
        alerts = (((self.hub.get("alerts") or {}).get("data")) or {}).get("alerts") or []
        now = time.time()
        first = self.alerts_seen is None
        ids = set()
        for a in alerts:
            aid = a.get("id")
            ids.add(aid)
            if a.get("level") == "critical":
                if aid == "alarm" and self.siren_until:
                    continue  # the siren's saying it
                c = self.critical.setdefault(aid, {"from": now, "last": 0, "hushed": 0})
                if not c["hushed"] and now - c["from"] < self.opt("critical_for_s") and now - c["last"] >= self.opt("critical_every_s"):
                    if not c["last"]:  # the first time: the alarm chime, then what it is
                        c["last"] = now
                        self.later(self.announce(alert_words(a), "critical"))
                    elif await self.play("critical"):  # then the chime alone, every critical_every_s
                        c["last"] = now
                continue
            if self.alerts_seen is not None and aid in self.alerts_seen:
                continue
            before = self.heard_alerts.get(aid)
            self.heard_alerts[aid] = now
            if first or (before and now - before < self.opt("rehear_h") * 3600) or self.quiet(now):
                continue
            self.later(self.announce(alert_words(a), "warning" if a.get("level") == "warning" else "info"))
        for aid in list(self.critical):
            if aid not in ids:
                del self.critical[aid]
        for aid in list(self.heard_alerts):
            if now - self.heard_alerts[aid] > 2 * 86400:
                del self.heard_alerts[aid]
        self.alerts_seen = ids
        self.save()

    # --- answering ----------------------------------------------------------------------

    def context(self) -> str:
        """The dashboard's data for Gemini, trimmed: the latest from each source."""

        def strip(o: Any) -> Any:
            if isinstance(o, dict):
                return {k: strip(v) for k, v in o.items() if k not in DROP_KEYS}
            if isinstance(o, list):
                return [strip(v) for v in o]
            return o

        out = {}
        for pid, cap in CONTEXT.items():
            data = (self.hub.get(pid) or {}).get("data")
            if not data:
                continue
            if pid == "prayer":
                data = {"days": (data.get("days") or [])[:2], "jumuah": data.get("jumuah")}
            elif pid == "travel":
                data = self.travel(data, self.tz)
            text = json.dumps(strip(data), separators=(",", ":"), default=str)
            out[pid] = text[:cap]
        now = datetime.now(self.tz)
        lines = [f"Now: {now:%A %d %B %Y, %H:%M} ({self.tz.key})."]
        nxt = self.next_prayer(now)
        if nxt:
            lines.append(f"Next prayer (worked out, use this): {nxt}")
        lines += [f"{pid}: {text}" for pid, text in out.items()]
        return "\n".join(lines)

    @staticmethod
    def travel(data: dict[str, Any], tz: ZoneInfo | None = None) -> dict[str, Any]:
        """The travel screen, shorter, so the trains and drives fit too: only the Tube lines with
        problems, each train's main facts, the next buses at the local stops, and the drives to
        calendar places."""
        tube = data.get("tube") or []
        rail = data.get("rail") or {}
        out: dict[str, Any] = {
            "tube_problems": [{k: l.get(k) for k in ("name", "status", "reason")} for l in tube if l.get("level") != "good"],
            "tube_good_service": [l.get("name") for l in tube if l.get("level") == "good"],
        }
        if rail:
            out["trains"] = {
                "station": rail.get("station"),
                "lines": [{k: l.get(k) for k in ("name", "status")} for l in rail.get("lines") or []],
                "departures": [
                    {k: d.get(k) for k in ("due", "expected", "destination", "platform", "operator", "cancelled", "reason") if d.get(k) not in (None, False)}
                    | ({"calls_at": d["stops"][:6]} if d.get("stops") else {})
                    for d in (rail.get("departures") or [])[:6]
                ],
                "messages": rail.get("messages") or [],
            }
        if data.get("buses"):
            # Worked out now, as words: "in 4 min (21:05)", not the screen's timestamps.
            now = time.time()

            def when(t: float) -> str | None:
                m = int((t - now) // 60)
                if m < -1:
                    return None  # gone
                hhmm = datetime.fromtimestamp(t, tz).strftime("%H:%M")
                return f"due now ({hhmm})" if m <= 0 else f"in {m} min ({hhmm})"

            out["buses"] = [
                {
                    "stop": f"{s.get('letter')} {s.get('name')}",
                    "towards": s.get("towards"),
                    "routes": [
                        {"route": r.get("route"), "to": r.get("destination"), "next": [w for t in r.get("at") or [] if (w := when(t))]}
                        for r in s.get("routes") or []
                    ],
                }
                for s in data["buses"]
            ]
        out["drives"] = [  # to calendar places, with traffic; leave_by is when to set off
            {k: t.get(k) for k in ("title", "start", "location", "duration_s", "typical_s", "km", "via", "leave_by") if t.get(k) is not None}
            for t in data.get("trips") or []
        ]
        if data.get("road_news"):
            out["road_news"] = data["road_news"]
        return out

    def next_prayer(self, now: datetime) -> str | None:
        """'Fajr tomorrow at 06:20 (jamaat 06:30), in 8 h 5 min': models get "next" wrong."""
        days = (((self.hub.get("prayer") or {}).get("data")) or {}).get("days") or []
        for d in days:
            try:
                date = datetime.fromisoformat(d["date"]).date()
            except (KeyError, ValueError):
                continue
            for p in d.get("prayers") or []:
                if p.get("id") == "sunrise" or not p.get("start"):
                    continue
                h, m = (int(x) for x in p["start"].split(":"))
                at = datetime(date.year, date.month, date.day, h, m, tzinfo=self.tz)
                if at <= now:
                    continue
                mins = int((at - now).total_seconds() // 60)
                when = "today" if date == now.date() else "tomorrow" if (date - now.date()).days == 1 else f"on {at:%A}"
                return (f"{p.get('name')} {when} at {p['start']}" + (f" (jamaat {p['jamaat']})" if p.get("jamaat") else "")
                        + f", in {mins // 60} h {mins % 60} min")
        return None

    def key(self) -> str:
        k = self.settings.get("api_key") or os.environ.get("GEMINI_API_KEY", "")
        if not k or k.startswith("${"):
            raise RuntimeError("No Gemini API key (GEMINI_API_KEY in .env)")
        return k

    async def answer(self, wav: bytes | None = None, text: str | None = None, volume: int | None = None) -> dict[str, Any]:
        parts: list[dict[str, Any]] = [{"text": "Dashboard data:\n" + self.context()}]
        if volume is not None:
            parts.append({"text": f"Your volume now: {volume}."})
        devices = self.devices()
        if devices:
            parts.append({"text": "Devices you can switch: " + "; ".join(devices) + "."})
        if wav is not None:
            parts.append({"inline_data": {"mime_type": "audio/wav", "data": base64.b64encode(wav).decode()}})
        if text is not None:
            parts.append({"text": f"They said: {text}"})
        r = await self.http.post(
            GEMINI.format(model=self.opt("model")),
            headers={"x-goog-api-key": self.key()},
            json={
                "systemInstruction": {"parts": [{"text": SYSTEM}]},
                "contents": [{"role": "user", "parts": parts}],
                "generationConfig": {
                    "temperature": 0.3,
                    "maxOutputTokens": 800,
                    "responseMimeType": "application/json",
                    "responseSchema": schema_for(list(devices)),
                    "thinkingConfig": {"thinkingLevel": "minimal"},
                },
            },
            timeout=30,
        )
        if r.status_code >= 400:
            raise RuntimeError(f"Gemini {r.status_code}: {r.text[:300]}")
        body = r.json()
        cand = (body.get("candidates") or [{}])[0]
        reply = json.loads("".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts") or []) or "{}")
        vol = reply.get("volume")
        actions = [a for a in reply.get("actions") or [] if isinstance(a, dict) and a.get("device") in devices and a.get("do") in CAN[devices[a["device"]]["kind"]]]
        heard = reply.get("heard") or text or ""
        actions, changed = guard(actions, heard, devices, self.home())
        if changed:
            log.info("speaker: actions held to what was said (%r): %s", heard, [f"{a['device']} {a['do']}" for a in actions])
            reply["answer"] = confirm(actions)
        return {
            "heard": reply.get("heard") or "",
            "answer": reply.get("answer") or "",
            "end": bool(reply.get("end")),
            "volume": max(VOLUME_MIN, min(100, int(vol))) if isinstance(vol, (int, float)) else None,
            "actions": actions,
        }

    # --- switching things (the lamps, the heating, the TVs) ------------------------------------

    def devices(self) -> dict[str, dict[str, Any]]:
        """What it can switch, by the name Gemini is given: each room's lamps and each lamp, the
        heating, and the TVs."""
        out: dict[str, dict[str, Any]] = {}
        hub = self.hub
        if hub is None:
            return out
        lights = hub.providers.get("lights")
        if lights and lights.rooms():
            out[ALL_LAMPS] = {"kind": "all"}
        for room in lights.rooms() if lights else []:
            lamps = lights.lamps(room)
            if lamps:
                out[f"{room['name']} lamps"] = {"kind": "lamps", "room": room["name"]}
                for _, lamp in lamps:
                    out.setdefault(lamp, {"kind": "lamp", "room": room["name"], "lamp": lamp})
        zones = ((hub.get("hive") or {}).get("data") or {}).get("zones") or []
        if hub.providers.get("hive") and zones:
            out["heating"] = {"kind": "heating", "zone": zones[0]["id"]}
        tvp = hub.providers.get("tv")
        if tvp is not None:
            for tv_id, rec in list(getattr(tvp, "tvs", {}).items()):
                if rec.get("kind") == "chromecast" and (room := tvp.ir_room(rec)):
                    out[f"{tvp.room_of(rec)} TV"] = {"kind": "tv", "tv": tv_id, "ir": room[1]["ir"], "room": tvp.room_of(rec)}
            for spoken, part in (self.opt("tvs") or {}).items():
                found = tvp.lg(str(part))
                if found:
                    out[str(spoken)] = {"kind": "tv", "tv": found[0], "room": None}
        return out

    def home(self) -> str:
        """The room the speaker's in (devices: room:), for "the lights" with no room named."""
        devices = {k.lower(): v for k, v in (self.settings.get("devices") or {}).items()}
        mine = devices.get(str(self.state.get("device") or "").lower()) or next(iter(devices.values()), {})
        return mine.get("room") or "Office"

    async def act(self, actions: list[dict[str, Any]]) -> list[str]:
        """Carry out Gemini's actions, as from the phone page. What went wrong, to be said."""
        devices = self.devices()
        where = f"the {self.name()}"
        problems: list[str] = []
        for a in actions:
            name, do = a["device"], a["do"]
            d = devices.get(name)
            if d is None:
                continue
            log.info("speaker: %s %s %s", name, do, {k: a[k] for k in ("temperature", "minutes", "steps") if a.get(k) is not None})
            try:
                await asyncio.wait_for(self.act_one(name, d, a, where), ACT_TIMEOUT)
            except (TimeoutError, asyncio.TimeoutError):
                problems.append(f"the {name} didn't answer")
            except Said as e:
                problems.append(f"the {name} {e}")
            except HTTPException as e:  # the heating's own checks (as on the phone page)
                log.warning("speaker: %s %s: %s", name, do, e.detail)
                problems.append(f"the {name} didn't take it" if e.status_code >= 500 else f"the {name}: {str(e.detail).rstrip('.')}")
            except Exception as e:
                log.warning("speaker: %s %s failed: %s", name, do, e)
                problems.append(f"the {name} didn't do it")
        return problems

    async def act_one(self, name: str, d: dict[str, Any], a: dict[str, Any], where: str) -> None:
        hub = self.hub
        do = a["do"]
        if d["kind"] == "all":
            lights = hub.providers["lights"]
            errors: list[str] = []
            for room in lights.rooms():
                if lights.lamps(room):
                    if do == "follow_movement":
                        await lights.switch_room(room["name"], where, auto=True)
                    else:
                        errors += await lights.switch_room(room["name"], where, on=do == "on")
            if errors:
                log.warning("speaker: %s %s: %s", name, do, "; ".join(errors))
                raise Said("didn't all answer")
            return
        if d["kind"] in ("lamps", "lamp"):
            lights = hub.providers["lights"]
            lamp = d.get("lamp")
            if do == "follow_movement":
                await lights.switch_room(d["room"], where, auto=True)
                return
            errors = await lights.switch_room(d["room"], where, on=do == "on", lamp=lamp)
            if errors:
                log.warning("speaker: %s %s: %s", name, do, "; ".join(errors))
                raise Said("didn't answer" if lamp else "didn't all answer")
            return
        if d["kind"] == "heating":
            from .hive import ZoneChange, change

            temp = a.get("temperature")
            minutes = a.get("minutes")
            body = {
                "on": ZoneChange(action="on", target=temp),
                "off": ZoneChange(action="off"),
                "temperature": ZoneChange(action="target", target=temp),
                "boost": ZoneChange(action="boost", target=temp, minutes=minutes or 60),
                "cancel_boost": ZoneChange(action="cancel_boost"),
                "schedule": ZoneChange(action="schedule"),
            }[do]
            if do == "temperature" and temp is None:
                raise Said("needs a temperature")
            await change(hub, d["zone"], body, where)
            what = {
                "on": "on" + (f" at {temp:g}°" if temp else ""),
                "off": "off",
                "temperature": f"set to {temp:g}°" if temp else "",
                "boost": f"boosted for {minutes or 60} min" + (f" at {temp:g}°" if temp else ""),
                "cancel_boost": "boost cancelled",
                "schedule": "back on its schedule",
            }[do]
            logbook.record("heating", f"Heating {what} (from {where})", "flame-off" if do == "off" else "flame")
            return
        tvp = hub.providers["tv"]
        rec = tvp.tvs[d["tv"]]
        cast = rec.get("kind") == "chromecast"
        if do == "on":
            if await tvp.is_on(rec):
                return
            logbook.record("lights", f"{name}: on (from {where})", "tv", room=d.get("room"))
            # Switching on takes up to a minute or two (the Chromecast, then its input): on its own.
            task = asyncio.create_task(tvp.command(d["tv"], "show") if cast else tvp.wake(rec))
            self._switching.add(task)
            task.add_done_callback(self._switching.discard)
            task.add_done_callback(lambda t: t.cancelled() or not t.exception() or log.warning("speaker: the %s didn't come on: %s", name, t.exception()))
            return
        if do == "off":
            if not await tvp.is_on(rec):
                return
            await tvp.command(d["tv"], "off")
            logbook.record("lights", f"{name}: off (from {where})", "tv", room=d.get("room"))
            lights = hub.providers.get("lights")
            if cast and lights and d.get("room"):
                async with lights.lock:  # switched off by someone: not back on while the room's in use
                    rs = lights.room_state(d["room"])
                    rs.update(tv_held=True, tv_ours=False)
                    lights.save()
            return
        steps = max(1, min(15, int(a.get("steps") or 3)))
        if cast:
            z = hub.providers.get("zigbee")
            button = "mute" if do == "mute" else do
            if button not in (z.ir_codes.get(d["ir"]) or {}):
                raise Said("can't do that: the IR blaster hasn't learned that button")
            for i in range(1 if do == "mute" else steps):
                if i:
                    await asyncio.sleep(0.4)
                await z.send_ir(d["ir"], button)
            return
        if not await tvp.is_on(rec):
            raise Said("is off")
        remote = tvp.remote(d["tv"])
        button = {"volume_up": "VOLUMEUP", "volume_down": "VOLUMEDOWN", "mute": "MUTE"}[do]
        for i in range(1 if do == "mute" else steps):
            if i:
                await asyncio.sleep(0.2)
            await remote.button(button)

    def piper_pcm(self, text: str) -> bytes:
        """The sentence spoken by Piper, at OUT_RATE (blocking: run in a thread)."""
        if self._piper is None:
            from piper import PiperVoice

            path = DIR / "piper" / f"{self.opt('piper_voice')}.onnx"
            self._piper = PiperVoice.load(str(path))
            log.info("speaker: Piper voice %s loaded", path.stem)
        pcm, rate = b"", OUT_RATE
        for chunk in self._piper.synthesize(text):
            pcm += chunk.audio_int16_bytes
            rate = chunk.sample_rate
        return resample(pcm, rate)

    async def remote_piper(self, text: str) -> bytes:
        """The sentence spoken by Piper's web server on our own server, at OUT_RATE."""
        r = await self.http.post(
            self.opt("piper_url").rstrip("/") + "/synthesize",
            json={"text": text, "voice": self.opt("piper_voice")},
            timeout=15,
        )
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
        with wave.open(io.BytesIO(r.content)) as w:
            if w.getsampwidth() != 2 or w.getnchannels() != 1:
                raise RuntimeError(f"unexpected audio: {w.getsampwidth() * 8}-bit, {w.getnchannels()} channels")
            return resample(w.readframes(w.getnframes()), w.getframerate())

    async def speech(self, text: str) -> bytes:
        """The sentence spoken: 16-bit PCM at 24 kHz."""
        if self.opt("tts") == "piper" and self.opt("piper_url"):
            try:
                pcm = await self.remote_piper(text)
                if self._piper_down:
                    log.info("speaker: the server's Piper is back")
                    self._piper_down = False
                return pcm
            except Exception as e:
                if not self._piper_down:
                    log.warning("speaker: the server's Piper failed (%s): Gemini's voice until it's back", e or type(e).__name__)
                    self._piper_down = True
            return await self.gemini_speech(text)
        if self.opt("tts") == "piper":
            async with self._piper_lock:
                return await asyncio.to_thread(self.piper_pcm, text)
        return await self.gemini_speech(text)

    async def gemini_speech(self, text: str) -> bytes:
        """The sentence spoken by Gemini: 16-bit PCM at 24 kHz."""
        r = await self.http.post(
            INTERACTIONS,
            headers={"x-goog-api-key": self.key()},
            json={
                "model": self.opt("tts_model"),
                "input": [{"type": "user_input", "content": [{"type": "text", "text": text}]}],
                "response_format": {"type": "audio", "mime_type": "audio/l16", "sample_rate": OUT_RATE},
                "generation_config": {"speech_config": [{"voice": self.opt("voice")}]},
            },
            timeout=60,
        )
        if r.status_code >= 400:
            raise RuntimeError(f"Gemini speech {r.status_code}: {r.text[:300]}")
        for step in r.json().get("steps") or []:
            for c in step.get("content") or []:
                if c.get("type") == "audio" and c.get("data"):
                    return base64.b64decode(c["data"])
        raise RuntimeError("Gemini speech: no audio")

    async def speech_stream(self, text: str):
        """The sentence spoken, streamed: 16-bit PCM at 24 kHz, in pieces as Gemini makes them."""
        if self.opt("tts") == "piper":  # quick enough whole
            yield await self.speech(text)
            return
        async with self.http.stream(
            "POST",
            INTERACTIONS + "?alt=sse",
            headers={"x-goog-api-key": self.key()},
            json={
                "model": self.opt("tts_model"),
                "stream": True,
                "input": [{"type": "user_input", "content": [{"type": "text", "text": text}]}],
                "response_format": {"type": "audio", "mime_type": "audio/l16", "sample_rate": OUT_RATE},
                "generation_config": {"speech_config": [{"voice": self.opt("voice")}]},
            },
            timeout=60,
        ) as r:
            if r.status_code >= 400:
                raise RuntimeError(f"Gemini speech {r.status_code}: {(await r.aread())[:300]!r}")
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                try:
                    ev = json.loads(line[5:])
                except ValueError:
                    continue
                delta = ev.get("delta") or {}
                if delta.get("type") == "audio" and delta.get("data"):
                    yield base64.b64decode(delta["data"])

    async def say(self, ws: WebSocket, session: str, text: str) -> None:
        """Speak `text` on the board. The first piece streams (sooner); the rest are made while it
        plays, two ahead."""
        enc = opus.Encoder(OUT_RATE, FRAME_MS)
        pacer = Pacer(ws)
        step = enc.samples * 2
        await ws.send_json({"session_id": session, "type": "tts", "state": "start"})
        pieces = _sentences(text)
        jobs: list[asyncio.Task | None] = [None] + [asyncio.create_task(self.speech(p)) for p in pieces[1:3]]
        try:
            for i, piece in enumerate(pieces):
                if 3 <= i + 2 < len(pieces):
                    jobs.append(asyncio.create_task(self.speech(pieces[i + 2])))
                await ws.send_json({"session_id": session, "type": "tts", "state": "sentence_start", "text": piece})
                if i == 0:
                    rest = b""
                    async for chunk in self.speech_stream(piece):
                        rest += chunk
                        whole = len(rest) - len(rest) % step
                        for f in enc.frames(rest[:whole]) if whole else []:
                            await pacer.send(f)
                        rest = rest[whole:]
                    for f in enc.frames(rest) if rest else []:
                        await pacer.send(f)
                else:
                    for f in enc.frames(await jobs[i]):
                        await pacer.send(f)
                await ws.send_json({"session_id": session, "type": "tts", "state": "sentence_end", "text": piece})
        except Exception as e:
            log.warning("speaker: speech failed: %s", e)
        finally:
            for j in jobs:
                if j is not None:
                    j.cancel()
        await ws.send_json({"session_id": session, "type": "tts", "state": "stop"})

    async def converse(self, ws: WebSocket, device: str) -> None:
        hello = await asyncio.wait_for(ws.receive_json(), timeout=10)
        if hello.get("type") != "hello":
            await ws.close()
            return
        session = secrets.token_hex(8)
        await ws.send_json({
            "type": "hello",
            "transport": "websocket",
            "session_id": session,
            "audio_params": {"format": "opus", "sample_rate": OUT_RATE, "channels": 1, "frame_duration": FRAME_MS},
        })
        for c in self.critical.values():
            c["hushed"] = 1  # someone's at the speaker: the alarm's beeps have been heard
        dec = opus.Decoder(IN_RATE)
        turn: Turn | None = None
        follow_up = False
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                return
            if msg.get("bytes") is not None:
                if turn is None:
                    continue
                result = turn.add(dec.decode(msg["bytes"]))
                if result is None:
                    continue
                done, turn = turn, None
                self.keep(done)
                log.info("speaker: %s (%s)", "heard something" if result == "done" else "nothing said", done.stats())
                if result == "nothing":
                    await ws.close()
                    return
                end = await self.respond(ws, session, done)
                if end is None:  # nothing Gemini could make out: listen on, for what's left of the wait
                    waited = time.monotonic() - done.started
                    left = float(self.opt("follow_up_s") if follow_up else self.opt("no_speech_s")) - waited
                    if left > 1.5:
                        o = self.opt
                        turn = Turn(int(o("silence_ms")), left, float(o("max_question_s")))
                        continue
                    await ws.close()
                    return
                if end:
                    await ws.close()
                    return
                follow_up = True
                continue
            try:
                m = json.loads(msg.get("text") or "{}")
            except ValueError:
                continue
            kind = m.get("type")
            log.info("speaker: the board says %s", {k: v for k, v in m.items() if k != "session_id"})
            if kind == "listen" and m.get("state") == "start":
                o = self.opt
                turn = Turn(int(o("silence_ms")), float(o("follow_up_s") if follow_up else o("no_speech_s")), float(o("max_question_s")))
            elif kind == "listen" and m.get("state") == "stop" and turn is not None:
                done, turn = turn, None
                if done.speech >= 3:
                    await self.respond(ws, session, done)
            elif kind == "abort":
                turn = None

    def name(self) -> str:
        devices = {k.lower(): v for k, v in (self.settings.get("devices") or {}).items()}
        return (devices.get(str(self.state.get("device") or "").lower()) or {}).get("name") or "Speaker"

    def keep(self, turn: Turn) -> None:
        """The last question's audio, for working out why it was or wasn't heard (overwritten)."""
        try:
            (DIR / "last_question.wav").write_bytes(turn.wav())
        except OSError:
            pass

    async def respond(self, ws: WebSocket, session: str, turn: Turn) -> bool | None:
        """Answer one question. True if that's the end of the conversation; None if nothing was
        made out (it listens on)."""
        t0 = time.monotonic()
        status = await self.board("status") or {}
        try:
            reply = await self.answer(wav=turn.wav(), volume=status.get("volume"))
        except Exception as e:
            log.warning("speaker: Gemini failed: %s", e)
            reply = {"heard": "", "answer": "Sorry, I couldn't reach Gemini just now.", "end": True}
        if reply["heard"]:
            await ws.send_json({"session_id": session, "type": "stt", "text": reply["heard"]})
        log.info("speaker: heard %r, answering %r (%.1f s)", reply["heard"], reply["answer"][:120], time.monotonic() - t0)
        self.last = {"at": time.time(), "heard": reply["heard"], "answer": reply["answer"]}
        self.save()
        if reply["heard"]:
            said = reply["answer"] if len(reply["answer"]) <= 160 else reply["answer"][:157].rstrip() + "…"
            logbook.record("speaker", f"{self.name()}: \u201c{reply['heard']}\u201d \u2192 {said or '(no answer)'}", "speaker")
        if reply.get("volume") is not None and reply["volume"] != status.get("volume"):
            done = await self.board("volume", v=reply["volume"])  # before the answer, so it's heard at the new level
            log.info("speaker: volume %s -> %s", status.get("volume"), (done or {}).get("volume"))
        if reply.get("actions"):
            problems = await self.act(reply["actions"])
            if problems:
                some = len(problems) < len(reply["actions"])
                reply["answer"] = ("I did the rest, but " if some else "Sorry, ") + "; ".join(problems) + "."
                log.info("speaker: %s", reply["answer"])
        if not reply["answer"]:
            return None if not reply["heard"] else True
        await self.say(ws, session, reply["answer"])
        return reply["end"]


def _speaker(request: Request) -> Speaker:
    p = request.app.state.hub.providers.get("speaker")
    if p is None:
        raise HTTPException(404, "The speaker isn't enabled in config.yaml")
    return p


@router.post("/xiaozhi/ota/")
@router.get("/xiaozhi/ota/")
async def ota(request: Request):
    """The board asks this on start: where to talk to, and the time. Only known boards are told."""
    p = _speaker(request)
    device = (request.headers.get("device-id") or "").lower()
    devices = {k.lower(): v for k, v in (p.settings.get("devices") or {}).items()}
    if device not in devices:
        log.warning("speaker: an unknown board asked to connect (%s)", device or "no id")
        raise HTTPException(403, "Unknown device")
    host = request.client.host if request.client else None
    if host and host != p.state.get("host"):
        log.info("speaker: %s is at %s", devices[device].get("name", device), host)
    p.state.update(host=host, seen=time.time(), device=device, agent=request.headers.get("user-agent"))
    p.save()
    now = datetime.now(p.tz)
    offset = int(now.utcoffset().total_seconds() // 60) if now.utcoffset() else 0
    try:
        version = (await request.json()).get("application", {}).get("version", "")
    except Exception:
        version = ""
    return {
        "server_time": {"timestamp": int(time.time() * 1000), "timezone_offset": offset},
        "firmware": {"version": version, "url": ""},  # never updated from here
        "websocket": {"url": p.base_url().replace("http", "ws", 1) + "/xiaozhi/v1/", "token": p.settings.get("token") or "", "version": 1},
    }


@router.websocket("/xiaozhi/v1/")
async def conversation(ws: WebSocket):
    p: Speaker | None = ws.app.state.hub.providers.get("speaker")
    if p is None:
        await ws.close(code=1008)
        return
    token = p.settings.get("token") or ""
    device = (ws.headers.get("device-id") or "").lower()
    devices = {k.lower() for k in (p.settings.get("devices") or {})}
    if not token or ws.headers.get("authorization") != f"Bearer {token}" or device not in devices:
        log.warning("speaker: refused a connection from %s", ws.client.host if ws.client else "?")
        await ws.close(code=1008)
        return
    await ws.accept()
    p.connected = True
    try:
        await p.converse(ws, device)
    except (WebSocketDisconnect, TimeoutError, asyncio.TimeoutError):
        pass
    except Exception:
        log.exception("speaker: conversation")
    finally:
        p.connected = False


@router.get("/xiaozhi/sounds/{name}.ogg")
def sound(name: str):
    """The board fetches its sounds here (it has no password); only the sounds folder."""
    f = SOUNDS / f"{name}.ogg"
    if not re.fullmatch(r"[a-z_]+", name) or not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, media_type="audio/ogg")


@router.get("/api/speaker", dependencies=admin)
async def status(request: Request):
    p = _speaker(request)
    return (await p.fetch()) | {"board": await p.board("status")}


class Play(BaseModel):
    sound: str


@router.post("/api/speaker/play", dependencies=admin)
async def play_now(body: Play, request: Request):
    p = _speaker(request)
    if body.sound not in {"athaan_fajr", "athaan", *CHIMES}:
        raise HTTPException(400, "athaan_fajr, athaan, info, warning, critical, bell or goal")
    return {"ok": await p.play(body.sound)}


class AthaanTest(BaseModel):
    prayer: str = "Dhuhr"


@router.post("/api/speaker/athaan-screen", dependencies=admin)
async def athaan_screen_test(body: AthaanTest, request: Request):
    """The athaan card on the screens now, to try it (no sound)."""
    _speaker(request).show_athaan(" ".join(body.prayer.split())[:20] or "Dhuhr")
    return {"ok": True}


class Volume(BaseModel):
    volume: int


@router.post("/api/speaker/volume", dependencies=admin)
async def set_volume(body: Volume, request: Request):
    """From the phone page's slider."""
    p = _speaker(request)
    done = await p.board("volume", v=max(VOLUME_MIN, min(100, body.volume)))
    if done is None:
        raise HTTPException(503, "The speaker isn't answering")
    return done


@router.post("/api/speaker/stop", dependencies=admin)
async def stop(request: Request):
    """Stops the athaan or a chime."""
    p = _speaker(request)
    done = await p.board("stop")
    if done is None:
        raise HTTPException(503, "The speaker isn't answering")
    return done


class Ask(BaseModel):
    text: str
    act: bool = False  # carry out its actions too (otherwise they're only returned)


@router.post("/api/speaker/ask", dependencies=admin)
async def ask(body: Ask, request: Request):
    p = _speaker(request)
    reply = await p.answer(text=body.text)
    if body.act and reply["actions"]:
        reply["problems"] = await p.act(reply["actions"])
    return reply
