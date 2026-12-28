"""Reads your own display from a recorded frame: health, ultimate, abilities, and how many are alive on each team.

Only used on recordings, never on the running game: none of this is shown to you while you play. The one exception is
the title of a replay (replayed.py), so the clipper doesn't take it for new kills.
Places are 1080p pixels, measured on the owner's recordings of December 2026. Other sizes of the same shape (16:9)
are scaled to that first. A value that can't be read is None, never a guess.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from typing import Optional

import cv2
import numpy as np

from ..detect import ASSETS, imread

W, H = 1920, 1080
TALL, WIDE = 32, 24                    # a digit, once cut out
US, THEM = (30, 63, 1768, 1798), (30, 63, 1856, 1888)  # y1, y2, x1, x2
VS = (34, 60, 1802, 1824)
HEALTH = (883, 924, 200, 372)
CELLS = (915, 965, 192, 446)           # the bar under the numbers
ULT = (906, 959, 928, 992)
RING = (884, 980, 912, 1008)
AMMO = (950, 987, 1752, 1804)          # the left one of the two numbers
KILLER = (40, 82, 36, 480)             # "Eliminated by ..." in the kill cam's upper bar
OVERTIME = (34, 75, 900, 1028)
BAR = (112, 142, 1230, 1500)
SLOTS = (908, 982, 1405, 1612)
SURE, CLOSE = .78, .04                 # how well a digit has to fit, and its lead over the next best


@dataclass
class Look:
    t: float = 0.0
    playing: bool = False              # your own health is on screen: you're alive and in the game
    us: Optional[int] = None           # alive on your team and theirs
    them: Optional[int] = None
    hp: Optional[int] = None
    hp_max: Optional[int] = None
    ult: Optional[int] = None          # percent; 100 = ready
    slots: list = field(default_factory=list)  # [(x, 0 = ready or the seconds left)], left to right


@lru_cache(maxsize=1)
def _digits() -> dict[str, np.ndarray]:
    img = imread(ASSETS / "taught" / "digits.png", cv2.IMREAD_GRAYSCALE).astype(np.float32) / 255
    tiles = [img[:, i * WIDE:(i + 1) * WIDE].ravel() for i in range(30)]
    norm = [(t - t.mean()) / np.linalg.norm(t - t.mean()) for t in tiles]
    return {"upright": np.stack(norm[:10]), "italic": np.stack(norm[10:20]), "small": np.stack(norm[20:])}


def _fit(glyph: np.ndarray, font: str) -> tuple[Optional[int], float]:
    """(digit, how well it fits), None when it could be another one just as well."""
    g = glyph.ravel() - glyph.mean()
    n = float(np.linalg.norm(g))
    if n < 1e-3:
        return None, 0.0
    fit = _digits()[font] @ (g / n)
    first, second = np.argsort(fit)[::-1][:2]
    return (int(first) if fit[first] >= SURE and fit[first] - fit[second] >= CLOSE else None), float(fit[first])


def _digit(glyph: np.ndarray, font: str) -> Optional[int]:
    return _fit(glyph, font)[0]


def _glyphs(light: np.ndarray, tall: tuple[int, int], strength: float = 45) -> list[tuple]:
    """[(x, y, w, h, picture)] of what's written in here, left to right. light: how bright each point is."""
    light = cv2.resize(light.astype(np.float32), None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    lo, hi = np.percentile(light, 35), np.percentile(light, 99)
    if hi - lo < strength:
        return []
    ink = np.clip((light - lo) / (hi - lo), 0, 1)
    n, label, stats, _ = cv2.connectedComponentsWithStats((ink > .5).astype(np.uint8), connectivity=8)
    out = []
    for i in range(1, n):
        x, y, w, h, area = (int(v) for v in stats[i])
        if not (2 * tall[0] <= h <= 2 * tall[1] and 5 <= w <= h and area > .15 * w * h):
            continue
        if x == 0 or x + w == ink.shape[1]:
            continue
        g = ink[y:y + h, x:x + w] * (cv2.dilate((label[y:y + h, x:x + w] == i).astype(np.uint8), np.ones((3, 3))) > 0)
        g = np.pad(g, ((0, 0), (0, max(0, round(h * WIDE / TALL) - w))))
        out.append((x / 2, y / 2, w / 2, h / 2, cv2.resize(g, (WIDE, TALL), interpolation=cv2.INTER_AREA)))
    return sorted(out, key=lambda g: g[0])


def _number(glyphs: list, font: str) -> Optional[int]:
    digits = [_digit(g[4], font) for g in glyphs]
    return int("".join(map(str, digits))) if digits and None not in digits and len(digits) <= 4 else None


def _cut(img: np.ndarray, box: tuple) -> np.ndarray:
    y1, y2, x1, x2 = box
    return img[y1:y2, x1:x2]


def _alive(part: np.ndarray, mine: bool) -> Optional[int]:
    """One digit in the team's colour, read in whichever way it stands out best from what's behind the panel."""
    f = part.astype(np.float32)
    b, g, r = f[..., 0], f[..., 1], f[..., 2]
    ways = (g, np.minimum(g, b) - r) if mine else (r, r - g)
    best = (None, 0.0)
    for light in (*ways, f.max(axis=2)):
        found = [x for x in _glyphs(light, (11.5, 17), 30) if x[2] >= 3.5]
        if len(found) == 1:
            n, fit = _fit(found[0][4], "small")
            if n is not None and n <= 6 and fit > best[1]:
                best = (n, fit)
    return best[0]


STARTS = ((17, 28), (43, 54))   # where the first digit of your health can be, with one icon before it and with two
NEXT = (12, 26)                 # from its last digit to the other number


def _health(img: np.ndarray) -> tuple[Optional[int], Optional[int]]:
    """(health, most you can have). The numbers are read from the right: icons stand to the left of them. A digit that
    runs into something bright behind it goes missing, and 200 would be read as 2: so the first and the last digit
    must be where they belong."""
    g = _glyphs(_cut(img, HEALTH).min(axis=2), (15, 26), 60)
    small = [x for x in g if x[3] < 18.6]
    big = [x for x in g if x[3] >= 18.6 and (not small or x[0] < small[-1][0])]
    small = [x for x in small if not big or x[0] > big[-1][0]]
    now, last = "", None
    for x in reversed(big):
        d = _digit(x[4], "upright")
        if last is not None and last - (x[0] + x[2]) > 12:  # beside a 1 there's more room
            break
        if d is None:
            if x[2] >= 5 and now:
                return None, None  # there is one more digit, but which?
            break
        now, last = f"{d}{now}", x[0]
    full = _number(small, "upright")
    if not now or len(now) > 4 or len(now) > 1 and now[0] == "0" or not any(a <= last <= b for a, b in STARTS):
        return None, None
    if now == "0" and not small:  # you died: the display is fading
        return 0, None
    if not small or not NEXT[0] <= small[0][0] - (big[-1][0] + big[-1][2]) <= NEXT[1]:
        return None, None
    if full is not None and (full < 100 or int(now) > full):
        return None, None
    return int(now), full


def _ult(img: np.ndarray) -> Optional[int]:
    ring = cv2.cvtColor(_cut(img, RING), cv2.COLOR_BGR2HSV)
    glow = ((ring[..., 0] >= 88) & (ring[..., 0] <= 112) & (ring[..., 1] >= 110) & (ring[..., 2] >= 170)).mean()
    white = (_cut(img, ULT).min(axis=2) >= 225).mean()
    if glow >= .30 and white >= .22:   # the blue disc with your ultimate's picture on white
        return 100
    n = _number(_glyphs(_cut(img, ULT).min(axis=2), (30, 40), 50), "italic")
    return n if n is not None and n < 100 else None


def ammo(img: np.ndarray) -> Optional[int]:
    """Shots left in the magazine. None for weapons without one, too."""
    return ammo_in(_cut(img, AMMO))


def ammo_in(part: np.ndarray) -> Optional[int]:
    found, digits, last = _glyphs(part.min(axis=2), (14, 22), 40), "", None
    for x in reversed(found):
        d = _digit(x[4], "upright")
        if last is not None and last - (x[0] + x[2]) > 7:
            break
        if d is None:
            return None
        digits, last = f"{d}{digits}", x[0]
    return int(digits) if 0 < len(digits) <= 3 else None


def deathcam(img: np.ndarray) -> tuple[bool, Optional[np.ndarray]]:
    """(you're dead and watching someone else, the strip that says who eliminated you if it shows)"""
    return titled(_cut(img, KILLER), _cut(img, BAR))


def titled(strip: np.ndarray, bar: np.ndarray) -> tuple[bool, Optional[np.ndarray]]:
    """The same from the pictures of KILLER and BAR."""
    if np.percentile(bar.max(axis=2), 90) > 60:  # the black bar on top is missing
        return False, None
    b, g, r = (strip[..., i].astype(np.int16) for i in range(3))
    orange = (r >= 170) & (r - b >= 110) & (g >= 60) & (g <= 175) & (r - g >= 60)
    white = strip.min(axis=2) >= 200
    first, rest = orange[:, :182].mean(), orange[:, 192:380].mean()
    if first < .02 and white[:, :175].mean() >= .05 and rest >= .03:  # "Play of the Game", then a hero in orange
        return True, None
    if not .08 <= first <= .5 or white[:, :175].mean() > .03:
        return False, None
    if rest < .02 and white[:, 186:380].mean() >= .05:  # "Eliminated by" in orange, then a hero in white
        return True, strip[:, 184:].copy()
    return rest >= .06, None  # "You are now death spectating"


def replay(img: np.ndarray) -> bool:
    """Is this the Play of the Game? Its title is white with a hero in orange; the kill cam has it the other way."""
    return play_title(_cut(img, KILLER))


def play_title(strip: np.ndarray) -> bool:
    b, g, r = (strip[..., i].astype(np.int16) for i in range(3))
    orange = (r >= 170) & (r - b >= 110) & (g >= 60) & (g <= 175) & (r - g >= 60)
    return bool(orange[:, :182].mean() < .02 and (strip.min(axis=2) >= 200)[:, :175].mean() >= .05
                and orange[:, 192:380].mean() >= .03)


def _slots(img: np.ndarray) -> list[tuple[int, int]]:
    part = _cut(img, SLOTS)
    low = part.min(axis=2)
    out = []
    n, _, stats, _ = cv2.connectedComponentsWithStats((low >= 215).astype(np.uint8), connectivity=8)
    for i in range(1, n):
        x, y, w, h, area = (int(v) for v in stats[i])
        if 48 <= w <= 74 and 50 <= h <= 76 and area >= .45 * w * h:  # a white tile: ready
            out.append((SLOTS[2] + x + w // 2, 0))
    waiting = [g for g in _glyphs(low, (28, 37), 60)]
    while waiting:
        g = waiting.pop(0)
        both = [g]
        if waiting and waiting[0][0] - (g[0] + g[2]) < 6:
            both.append(waiting.pop(0))
        secs = _number(both, "italic")
        x = int(SLOTS[2] + (both[0][0] + both[-1][0] + both[-1][2]) / 2)
        if secs and all(abs(x - o[0]) > 30 for o in out):
            out.append((x, secs))
    return sorted(out)


def fit(img: np.ndarray) -> np.ndarray:
    return img if img.shape[:2] == (H, W) else cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA
                                                         if img.shape[0] > H else cv2.INTER_CUBIC)


def read(img: np.ndarray, t: float = 0.0) -> Look:
    """What a whole frame shows. The scoreboard or a menu on top of it leaves everything None."""
    img = fit(img)
    look = Look(t, us=_alive(_cut(img, US), True), them=_alive(_cut(img, THEM), False))
    look.hp, look.hp_max = _health(img)
    look.ult = _ult(img)
    look.slots = _slots(img)
    look.playing = look.hp is not None and (look.hp_max is not None or look.ult is not None)
    return look


# ---- where hits come from ---------------------------------------------------
HIT_IN, HIT_PAST = (82, 119), (126, 139)  # a red wedge around the crosshair: radii inside it, and past its rim
HIT_LEAST = 9                   # degrees wide
HIT_RED = 34                    # how much redder than right outside its rim


@lru_cache(maxsize=1)
def _rings() -> tuple:
    """Where to look in the picture, for each degree: 0 is ahead of you (up), 90 to your right."""
    a = np.radians(np.arange(360))[None, :]

    def ring(lo: int, hi: int):
        r = np.arange(lo, hi, 3)[:, None]
        return (H // 2 + np.round(-r * np.cos(a)).astype(int), W // 2 + np.round(r * np.sin(a)).astype(int))
    return ring(*HIT_IN), ring(*HIT_PAST)


def hits(img: np.ndarray) -> list[int]:
    """The directions you're being hit from, in degrees, from the red wedges the game draws around your crosshair."""
    inside, outside = _rings()

    def red(at):
        p = img[at].astype(np.int16)
        return p[..., 2] - np.maximum(p[..., 0], p[..., 1])
    a, b = red(inside), red(outside)
    base = np.median(b, axis=0)
    rim = np.median(a[-3:], axis=0) - np.median(b[:3], axis=0)  # it ends sharply
    on = (a - base[None, :] >= HIT_RED).mean(axis=0) >= .7
    on &= (np.median(a, axis=0) >= HIT_RED - 4) & (rim >= HIT_RED)
    if not on.any() or on.all():
        return []
    # close gaps of a few degrees: a wedge is drawn in strips
    wide = np.concatenate([on, on, on]).astype(np.uint8)[None, :]
    wide = cv2.morphologyEx(wide, cv2.MORPH_CLOSE, np.ones((1, 7), np.uint8))[0, 360 - 180:720 + 180]
    out, start = [], None
    for i, v in enumerate([*wide, 0]):
        if v and start is None:
            start = i
        elif not v and start is not None:
            mid = (start + i - 1) / 2 + 180
            if i - start >= HIT_LEAST and 360 <= mid < 720:
                # a wide one is several next to each other
                n = max(1, round((i - start) / 75))
                out += [int(start + 180 + (i - start) * (k + .5) / n) % 360 for k in range(n)]
            start = None
    return sorted(out)


@lru_cache(maxsize=1)
def _overtime() -> np.ndarray:
    return imread(ASSETS / "taught" / "overtime.png", cv2.IMREAD_GRAYSCALE)


def overtime(img: np.ndarray) -> bool:
    """The word OVERTIME is up at the top. The letters let the picture behind them through, so their shape decides."""
    here = img[OVERTIME[0]:OVERTIME[1], OVERTIME[2]:OVERTIME[3]].min(axis=2)
    if here.max() < 120:
        return False
    return float(cv2.matchTemplate(here, _overtime(), cv2.TM_CCOEFF_NORMED).max()) >= .7
