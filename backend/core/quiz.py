"""MINDBLOX: a quiz game on the Teletext view (page 810), hosted by Pip, a little blocky robot.

An original game in Teletext's style: four answers on the coloured buttons (red, green, yellow,
cyan: the remote's, or a phone's /teletext?send=1), three lives, easy questions first and harder
ones as it goes. The page (backend/phone/teletext.html, pg810) runs the game; this gives it the
questions.

    GET /api/teletext/quiz    {"questions": [{id, q, a: [4 answers], right, level, cat}]}

The questions are a fixed bank, quiz_questions.json beside this file: one per line,
[level, category, question, right answer, wrong, wrong, wrong], level easy, medium or hard. Edit it
to add or change them (a question at most Q_MAX characters, an answer at most A_MAX, so each fits
the screen). The answers are shuffled here so the right one is on each button about as often.
"""

from __future__ import annotations

import json
import logging
import random
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import APIRouter

log = logging.getLogger(__name__)

BANK = Path(__file__).resolve().parent / "quiz_questions.json"
Q_MAX, A_MAX = 110, 26  # characters: a question fits three Teletext lines, an answer one
LEVELS = ("easy", "medium", "hard")

router = APIRouter(tags=["quiz"])


def _good(r: Any) -> bool:
    if not isinstance(r, list) or len(r) != 7 or r[0] not in LEVELS or not all(isinstance(x, str) and x.strip() for x in r):
        return False
    answers = [x.strip() for x in r[3:]]
    return len(r[2]) <= Q_MAX and all(len(a) <= A_MAX for a in answers) and len({a.lower() for a in answers}) == 4


@lru_cache(maxsize=1)
def _questions(mtime: float) -> list[dict[str, Any]]:
    rows = json.loads(BANK.read_text())
    good = [r for r in rows if _good(r)]
    if len(good) < len(rows):
        log.warning("quiz: %d of the bank's questions left out (too long, or answers not four different ones)", len(rows) - len(good))
    rng = random.Random(0)  # (the same every time: a screen's game matches the others')
    spots = [i % 4 for i in range(len(good))]  # the right answer as often on each button
    rng.shuffle(spots)
    out = []
    for i, (level, cat, q, right, *wrong) in enumerate(good):
        a = [w.strip() for w in wrong]
        rng.shuffle(a)
        a.insert(spots[i], right.strip())
        out.append({"id": i, "q": q.strip(), "a": a, "right": spots[i], "level": level, "cat": cat.strip()})
    return out


@router.get("/api/teletext/quiz")
def get_quiz():
    return {"questions": _questions(BANK.stat().st_mtime)}
