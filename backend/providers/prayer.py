"""Prayer times from the local mosque's website.

Scrapes the mosque's own monthly timetable (start and jamaat times) from its
monthly page (month_page, asked for with ?mymosque_month=N) and the Friday jamaat times
from friday_page. The parser checks the table layout against GROUPS and SUBS. Each month is cached on
disk, so a website outage only matters if it outlasts the cache into a month
we have never fetched.

Also supplies a list of Qur'an verses (Arabic and English) for the prayer
screen to show one at a time. The whole Qur'an text (Arabic and the chosen
translation) is downloaded from api.alquran.cloud once and kept on disk.
"""

from __future__ import annotations

import html
import json
import logging
import re
import time
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import write_atomic

log = logging.getLogger(__name__)

# The mosque's monthly table (its "mymosque" layout, since December 2026): two heading rows,
# the prayers and then their columns, checked against these so a change to the layout fails
# loudly rather than showing wrong times. Each day's row is "1 Thu" and then 12 times.
GROUPS = ["Fajr", "Sunrise", "Dhuhr", "Asr", "Maghrib", "Isha"]
SUBS = ["Begins", "Jamaʿah", "Begins", "Jamaʿah", "Mithl 1", "Hanafi", "Jamaʿah", "Begins", "Jamaʿah", "Begins", "Jamaʿah"]
# The times have no am or pm: Fajr and sunrise are in the morning, Dhuhr is from 11 to
# about 1:30, and the rest are afternoon and evening. Columns as in the rows (day first).
COLUMNS = ["Day", "Fajr start", "Fajr Jamaat", "Sunrise", "Dhuhr start", "Dhuhr Jamaat",
           "Asr Mithl1", "Asr Hanafi", "Asr Jamaat", "Maghrib start", "Maghrib Jamaat",
           "Ishaa start", "Ishaa Jamaat"]  # fmt: skip
_PM_FROM = {4: 11, 5: 11}  # Dhuhr: 11:xx is am, 12:xx noon, 1:xx pm; the later columns: below 12 is pm

CACHE_MAX_AGE = timedelta(hours=12)  # the mosque occasionally adjusts jamaat times

_TABLE = re.compile(r'<table class="mymosque-month__table".*?</table>', re.S)
_ROW = re.compile(r"<tr.*?</tr>", re.S)
_CELL = re.compile(r"<t[hd][^>]*>(.*?)</t[hd]>", re.S)
_TAGS = re.compile(r"<[^>]+>")
# Only the run of times straight after the heading ("Jumuʿah this Friday 12:15, 12:45 and
# 1:25pm", am or pm sometimes only on the last); the rest of the page holds the day's other
# prayer times.
_FRIDAY = re.compile(r"Jumu\S{0,8}ah this Friday\s*((?:\d{1,2}:\d{2}(?:\s*[ap]m)?(?:\s*,\s*|\s+and\s+|\s*))+)", re.I)
_12H = re.compile(r"(\d{1,2}):(\d{2})\s*([ap]m)?", re.I)

QURAN_API = "https://api.alquran.cloud/v1/quran/{edition}"
# Short, self-contained verses that read well on their own. "94:5-6" is a run
# of verses shown together. Override with `verses:` in config.yaml.
VERSES = """
2:45 2:152 2:153 2:186 2:201 2:261 3:8 3:31 3:92 3:134 3:139 3:173 3:200
6:162 7:23 7:56 7:199 8:46 9:51 10:62 13:28 14:7 14:40-41 16:18 16:97 16:128
17:23 17:24 17:80 18:46 20:25-28 21:87 21:107 25:63 25:74 29:69 31:17 31:18
33:41-42 39:10 39:53 40:60 41:34 42:36 49:10 49:13 50:16 51:56 53:39 55:13
55:60 59:18 64:16 93:3-5 94:5-6 103:1-3 112:1-4 113:1-5
""".split()
ARABIC_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
_REF = re.compile(r"(\d{1,3}):(\d{1,3})(?:-(\d{1,3}))?")


def verse(ar: dict[str, Any], tr: dict[str, Any], ref: str) -> dict[str, Any]:
    """One verse (or run of verses) from two editions as stored by _quran()."""
    m = _REF.fullmatch(ref.strip())
    if not m:
        raise ValueError(f"not a verse reference like 94:5 or 94:5-6: {ref!r}")
    surah, first = int(m[1]), int(m[2])
    last = int(m[3] or first)
    bismillah = ar["ayahs"]["1:1"]  # the edition's own spelling of it
    arabic = []
    for n in range(first, last + 1):
        text = ar["ayahs"][f"{surah}:{n}"]
        # The first verse of each surah carries the Bismillah in front.
        if n == 1 and surah not in (1, 9) and text.startswith(bismillah):
            text = text[len(bismillah) :].strip()
        arabic.append(f"{text} \u06dd{str(n).translate(ARABIC_DIGITS)}")  # ۝ end-of-verse mark
    english = [tr["ayahs"][f"{surah}:{n}"] for n in range(first, last + 1)]
    return {
        "ref": f"{surah}:{first}" + (f"–{last}" if last > first else ""),
        "surah": ar["surahs"][surah - 1]["en"],
        "surah_ar": ar["surahs"][surah - 1]["ar"],
        "arabic": " ".join(arabic),
        "english": " ".join(english),
        "translation": tr["name"],
    }


def _cells(row_html: str) -> list[str]:
    return [html.unescape(_TAGS.sub("", c)).strip() for c in _CELL.findall(row_html)]


def _24h(col: int, t: str) -> str:
    """A table time ("1:00") as 24-hour ("13:00"), by its column: see _PM_FROM."""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", t)
    if not m:
        raise ValueError(f"Not a time in the timetable: {t!r}")
    h = int(m[1])
    if col >= 4 and h < _PM_FROM.get(col, 12):
        h += 12
    return f"{h:02d}:{m[2]}"


def parse_month(page: str) -> dict[int, list[str]]:
    """Returns {day_of_month: [13 columns as listed in COLUMNS]}, the times 24-hour."""
    m = _TABLE.search(page)
    if not m:
        raise ValueError("Timetable table not found; has the site changed?")
    rows = [_cells(r) for r in _ROW.findall(m.group(0))]
    if len(rows) < 3 or rows[0][1:] != GROUPS or rows[1] != SUBS:
        raise ValueError(f"Unexpected timetable headers: {rows[:2]}")
    out = {}
    for r in rows[2:]:
        day = r[0].split()[0] if r and r[0] else ""
        if len(r) != len(COLUMNS) or not day.isdigit():
            continue
        out[int(day)] = [day] + [_24h(i, t) for i, t in enumerate(r[1:], 1)]
    if len(out) < 28:
        raise ValueError(f"Only {len(out)} days in the timetable")
    return out


def _to_24h(text: str) -> str:
    """ "1:25pm" or "12:15" (a Friday time: before 11 with no am/pm is afternoon) -> "13:25"."""
    h, m, ampm = _12H.fullmatch(text.strip()).groups()  # type: ignore[union-attr]
    h = int(h)
    if ampm:
        h = h % 12 + (12 if ampm.lower() == "pm" else 0)
    elif h < 11:
        h += 12
    return f"{h:02d}:{m}"


def parse_friday(page: str) -> list[str]:
    m = _FRIDAY.search(_TAGS.sub(" ", page))
    if not m:
        return []
    times = [_to_24h(t.group(0)) for t in _12H.finditer(m.group(1))]
    return list(dict.fromkeys(times))[:6]  # de-duplicated; a mosque has a handful at most


@register
class Prayer(Provider):
    id = "prayer"
    refresh = timedelta(minutes=30)

    async def fetch(self) -> dict[str, Any]:
        tz = ZoneInfo(self.config.location.get("timezone", "Europe/London"))
        today = datetime.now(tz).date()
        tomorrow = today + timedelta(days=1)

        days = [await self._day(today)]
        try:
            days.append(await self._day(tomorrow))
        except Exception:  # tomorrow is a nice-to-have (shows Fajr after Isha)
            log.warning("could not load tomorrow's prayer times", exc_info=True)

        try:
            jumuah = await self._jumuah()
        except Exception:
            log.warning("could not load Friday jamaat times", exc_info=True)
            jumuah = []

        try:
            verses = await self._verses()
        except Exception:
            log.warning("could not load Qur'an verses", exc_info=True)
            verses = []

        return {
            "source": self.settings.get("label", "Mosque"),
            "days": days,
            "jumuah": jumuah,
            "verses": verses,
        }

    async def _day(self, d: date) -> dict[str, Any]:
        month = await self._month(d.year, d.month)
        row = month.get(str(d.day))
        if row is None:
            raise ValueError(f"No timetable row for {d}")
        (_, fajr, fajr_j, sunrise, dhuhr, dhuhr_j, asr1, asr2, asr_j, maghrib, maghrib_j, isha, isha_j) = row

        hanafi = self.settings.get("asr", "mithl1") == "hanafi"
        asr_start, asr_alt = (asr2, ("Mithl 1", asr1)) if hanafi else (asr1, ("Hanafi", asr2))

        def p(pid, name, start, jamaat=None, alt=None):
            return {"id": pid, "name": name, "start": start, "jamaat": jamaat or None,
                    "alt": {"label": alt[0], "time": alt[1]} if alt else None}  # fmt: skip

        return {
            "date": d.isoformat(),
            "prayers": [
                p("fajr", "Fajr", fajr, fajr_j),
                p("sunrise", "Sunrise", sunrise),
                p("dhuhr", "Dhuhr", dhuhr, dhuhr_j),
                p("asr", "Asr", asr_start, asr_j, asr_alt),
                p("maghrib", "Maghrib", maghrib, maghrib_j),
                p("isha", "Isha", isha, isha_j),
            ],
        }

    async def _month(self, year: int, month: int) -> dict[str, list[str]]:
        """A month's rows, from the disk cache if fresh, else the website. JSON
        keys are strings, so days are keyed as "1".."31"."""
        path = DATA_DIR / "prayer" / f"{self.settings.get('cache_name', 'timetable')}-{year}-{month:02d}.json"
        cached = json.loads(path.read_text()) if path.exists() else None
        if cached and time.time() - cached["fetched_at"] < CACHE_MAX_AGE.total_seconds():
            return cached["days"]

        try:
            # The site serves the current year's timetable for whichever month is
            # asked for. Across New Year that means "next January" is last
            # January's table, which is within a minute or two and only used for
            # tomorrow's Fajr on 31 December.
            r = await self.http.get(self.settings["month_page"], params={"mymosque_month": month}, follow_redirects=True)
            r.raise_for_status()
            days = {str(k): v for k, v in parse_month(r.text).items()}
        except Exception:
            if cached:
                log.warning("Timetable fetch failed; using cached %d-%02d", year, month, exc_info=True)
                return cached["days"]
            raise

        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, json.dumps({"fetched_at": time.time(), "days": days}))
        return days

    async def _jumuah(self) -> list[str]:
        r = await self.http.get(self.settings["friday_page"], follow_redirects=True)
        r.raise_for_status()
        return parse_friday(r.text)

    async def _verses(self) -> list[dict[str, Any]]:
        ar = await self._quran("quran-uthmani")
        tr = await self._quran(self.settings.get("translation", "en.sahih"))
        out = []
        for ref in self.settings.get("verses") or VERSES:
            try:
                out.append(verse(ar, tr, str(ref)))
            except (ValueError, KeyError, IndexError):
                log.warning("prayer.verses: no such verse %r", ref)
        return out

    async def _quran(self, edition: str) -> dict[str, Any]:
        """A whole edition as {"name", "surahs": [{en, ar}], "ayahs": {"s:a": text}},
        downloaded once (about 2 MB) and then read from disk."""
        path = DATA_DIR / "prayer" / f"quran-{edition}.json"
        if path.exists():
            return json.loads(path.read_text())
        r = await self.http.get(QURAN_API.format(edition=edition), timeout=60)
        r.raise_for_status()
        data = r.json()["data"]
        out = {
            "name": data["edition"]["englishName"],
            "surahs": [{"en": s["englishName"], "ar": s["name"]} for s in data["surahs"]],
            "ayahs": {
                f"{s['number']}:{a['numberInSurah']}": a["text"].lstrip("\ufeff").strip()
                for s in data["surahs"]
                for a in s["ayahs"]
            },
        }
        if len(out["ayahs"]) != 6236:
            raise ValueError(f"{edition}: expected 6236 verses, got {len(out['ayahs'])}")
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, json.dumps(out, ensure_ascii=False))
        return out
