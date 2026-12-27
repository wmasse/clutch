"""Tells kills on bots from kills on players, by the victim's name in the kill feed.

Training bots have a name with a space in it, like STANDARD BOT, which no player can have. AI heroes go by their
hero's name, like TRACER. A player can call themselves that too, so one such name alone never decides anything:
see all_bots. The names are read letter by letter with the game's own letters (assets/taught/feed_letters.png).
Measured on the names of 55 real players: every bot scored 0.97 or better, and no player's name over 0.60.
Only reads the names an English game uses. Anything it can't read is a player.
"""
from __future__ import annotations

from functools import lru_cache

import cv2
import numpy as np

from .detect import ASSETS, imread
from .heroes import all_heroes

LINE_H = 48                     # a cut-out of KillFeed.whole_line at 1080p
ROWS, EDGE, WIDE = slice(13, 35), 40, 170  # where the victim's name is in it, from the right edge of the screen
UP = 4                          # letters are compared at this many times the size
TILE, TALL, PAD = 80, 52, 3     # a letter's place in the picture, its height, and the dark columns beside it
LETTERS = "ABCDEFGHIJKLMNOPRSTUVWXYZ0123467"
MEAN, LOWEST = 0.85, 0.65       # how well all the letters fit, and the worst one
LOOKS, SURE = 8, 2              # frames looked at per line, and how many have to agree
TRAINING = " BOT"
_SAME = str.maketrans("QÚÖ", "OUO")


@lru_cache(maxsize=1)
def _letters() -> dict[str, np.ndarray]:
    img = imread(ASSETS / "taught" / "feed_letters.png", cv2.IMREAD_GRAYSCALE)
    if img is None:
        return {}
    out = {}
    for i, ch in enumerate(LETTERS):  # the row under each letter is white for as wide as it is
        tile = img[:, i * TILE:(i + 1) * TILE]
        out[ch] = tile[:TALL, :int((tile[TALL] > 127).sum())].astype(np.float32) / 255
    return out


def _ink(line_bgr: np.ndarray) -> np.ndarray | None:
    """The victim's name, light on dark whatever colour the line is, UP times as large."""
    if line_bgr is None or line_bgr.shape[0] < 12:
        return None
    s = LINE_H / line_bgr.shape[0]
    if abs(s - 1) > .02:
        line_bgr = cv2.resize(line_bgr, None, fx=s, fy=s, interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
    part = line_bgr[ROWS, -(WIDE + EDGE):-EDGE]
    if part.shape[0] < ROWS.stop - ROWS.start or part.shape[1] < 40:
        return None
    white = part.min(axis=2).astype(np.float32)
    dark = float(np.median(white[:3]))
    light = max(float(np.percentile(white[:, -90:], 98)) - dark, 30)
    return cv2.resize(np.clip((white - dark) / light, -.2, 1.2), None, fx=UP, fy=UP, interpolation=cv2.INTER_CUBIC)


def _spells(ink: np.ndarray, right: int, text: str) -> float:
    """How well the end of the name reads as `text`, 0 if it doesn't. A letter right before it makes it another name."""
    letters, at, near, far, top, scores = _letters(), right, -3, 3, None, []
    for ch in reversed(text.translate(_SAME)):
        if ch == " ":
            near, far = near + 10, far + 16
            continue
        if ch in ".:":
            near, far = near + 6, far + 14
            continue
        letter = letters.get(ch)
        if letter is None:
            return 0.0
        w = letter.shape[1]
        x0, y0 = at - far + PAD - w, 0 if top is None else max(0, top - 3)
        spot = ink[y0:None if top is None else top + TALL + 3, max(0, x0):at - near + PAD]
        if x0 < 0 or spot.shape[0] < TALL or spot.shape[1] < w:
            return 0.0
        _, score, _, (x, y) = cv2.minMaxLoc(np.nan_to_num(cv2.matchTemplate(spot, letter, cv2.TM_CCOEFF_NORMED)))
        if score < LOWEST:
            return 0.0
        scores.append(score)
        top = y0 + y if top is None else top
        at, near, far = x0 + x + PAD, 0, 14
    if text.startswith(" "):  # a word before it, further away than one letter is from the next
        gap = ink[top + 4:top + 48, max(0, at - 16):max(0, at - PAD)]
    else:
        gap = ink[top + 4:top + 48, max(0, at - 14):max(0, at - PAD)]
    mean = float(np.mean(scores))
    return mean if mean >= MEAN and ((gap > .5).sum(axis=0) < 6).all() else 0.0


def read(line_bgr: np.ndarray, extra: dict | None = None) -> str:
    """The bot this line's victim is: "BOT" for a training bot, the hero's name for an AI hero, or ""."""
    ink = _ink(line_bgr)
    if ink is None:
        return ""
    inked = np.flatnonzero((ink[16:72] > .5).sum(axis=0) >= 4)  # the bar of a T is that thin
    if not len(inked) or inked[-1] < 30:
        return ""
    right = int(inked[-1]) + 1
    if _spells(ink, right, TRAINING):
        return TRAINING.strip()
    fits = {name: _spells(ink, right, name.upper()) for names in all_heroes(extra).values() for name in names}
    best = max(fits, key=fits.get)
    return best if fits[best] else ""


def check(line, line_bgr: np.ndarray, extra: dict | None = None) -> str:
    """Call for each frame of one of your new lines. The bot's name once, when enough frames agree on it."""
    if line.bot_looks >= LOOKS:
        return ""
    line.bot_looks += 1
    name = read(line_bgr, extra)
    if not name:
        return ""
    line.bot_reads.append(name)
    if line.bot_reads.count(name) < SURE:
        return ""
    line.bot_looks = LOOKS
    return name


def all_bots(kills) -> bool:
    """Is this a play against bots? Most of its kills have to be, and one of them a training bot or two of them
    different heroes: a player who calls themselves GENJI must never cost you a clip."""
    names = [k.bot for k in kills if k.bot]
    return len(names) * 2 > len(kills) and (TRAINING.strip() in names or len(set(names)) >= 2)
