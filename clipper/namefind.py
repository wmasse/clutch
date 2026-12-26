"""Finds a picture of your own name, so nobody has to cut one out.

When one of your kills shows its banner, the line that has just come in at the top of the kill feed is usually
yours. This cuts the killer's name out of that line and keeps count of which name comes back. It only makes a
suggestion: an assist puts a teammate's name there, so you're always asked before a name is used. Names are kept
in memory and nothing is written.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from .detect import frac_to_px
from .killfeed import KillFeed

ROW = 9            # the name is in the middle of its plate, which goes on this far above and below (720p)
TEXT_H = 15        # height of a name picture, like the ones KillFeed looks for
PAD = 3            # plate left of and right of the letters in the picture
GAP = 4            # letters are closer together than this; the badge some lines start with is further away
WIDTH = (10, 150)  # a name is this wide
SAME = 0.75        # two pictures of the same name are at least this alike


def _runs(on: np.ndarray, gap: int = 1) -> list[tuple[int, int]]:
    """(start, end) of each stretch of True; holes narrower than `gap` don't end one."""
    out: list[list[int]] = []
    for x in np.flatnonzero(on):
        if out and x - out[-1][1] < gap:
            out[-1][1] = int(x) + 1
        else:
            out.append([int(x), int(x) + 1])
    return [(a, b) for a, b in out]


def killer_name(feed_bgr: np.ndarray, y: int) -> np.ndarray | None:
    """The killer's name on the line whose middle is at y, in a 720p kill feed. None if it can't be read."""
    if y - ROW - 1 < 0 or y + ROW + 2 > feed_bgr.shape[0]:
        return None
    img = feed_bgr.astype(np.int16)
    above, below = img[y - ROW - 1:y - ROW + 1].mean(0), img[y + ROW:y + ROW + 2].mean(0)
    colour = (above + below) / 2
    vivid = colour.max(1) - colour.min(1) > 45
    even = np.abs(above - below).max(1) < 30           # portraits and scenery differ from top to bottom
    for a, b in _runs(vivid & even, 3):
        if b - a < WIDTH[0] + PAD:
            continue
        band = img[y - 6:y + 7, a:b].min(2)            # white letters: all three colours are high
        ink = band > colour[a:b].min(1) + 55
        words = [(s, e) for s, e in _runs(ink.any(0), GAP) if WIDTH[0] <= e - s <= WIDTH[1]]
        if not words:
            continue
        s, e = words[-1]                               # a badge comes before the name
        if s < 3 or b - a - e < 2:
            return None                                # cut off: something bright shows through the plate
        rows = np.flatnonzero(ink[:, s:e].sum(1) >= 2)
        if len(rows) < 6 or not 0.12 < ink[rows[0]:rows[-1] + 1, s:e].mean() < 0.75:
            return None
        mid = y - 6 + (rows[0] + rows[-1] + 1) // 2
        top, left, right = mid - TEXT_H // 2, a + s - PAD, a + e + PAD
        if top < 0 or left < 0 or top + TEXT_H > img.shape[0] or right > img.shape[1]:
            return None
        return cv2.cvtColor(feed_bgr[top:top + TEXT_H, left:right], cv2.COLOR_BGR2GRAY)
    return None


def alike(a: np.ndarray, b: np.ndarray) -> float:
    """How much two name pictures look the same (0-1), a pixel off either way."""
    if abs(a.shape[1] - b.shape[1]) > 2:
        return 0.0
    w = min(a.shape[1], b.shape[1])
    res = cv2.matchTemplate(cv2.copyMakeBorder(a, 1, 1, 1, 1, cv2.BORDER_REPLICATE), b[:, :w], cv2.TM_CCOEFF_NORMED)
    s = float(res.max())
    return s if np.isfinite(s) else 0.0


@dataclass
class _Name:
    pictures: list[np.ndarray] = field(default_factory=list)
    kills: int = 0
    refused: bool = False

    def best(self) -> np.ndarray:
        """The picture most like the others: not the one with an explosion behind it."""
        return max(self.pictures, key=lambda p: sum(alike(p, q) for q in self.pictures))


class NameFinder:
    WAIT, UNTIL = 0.35, 1.2   # seconds after a banner in which its line is read: it slides in first
    KEEP = 9                  # pictures per name
    NAMES = 24                # names remembered; the rarest goes
    SURE_KILLS, SURE_LEAD = 5, 2      # seen this often, and this many times the runner-up: ask outside Setup too

    def __init__(self, region):
        self.region = region
        self.names: list[_Name] = []
        self.kills = 0
        self._at: float | None = None
        self._read: list[np.ndarray] = []

    def update(self, feed_bgr: np.ndarray, screen_w: int, screen_h: int, banners: int, t: float) -> bool:
        """Give it every frame of the kill feed. True when it has learned something: see guess()."""
        done = False
        if self._at is not None and (banners or t > self._at + self.UNTIL):
            done = self._count()
        if banners:
            self._at, self._read = t, []
        elif self._at is not None and t >= self._at + self.WAIT and len(self._read) < 6:
            name = self._top(feed_bgr, screen_w, screen_h)
            if name is not None:
                self._read.append(name)
        return done

    def _top(self, feed: np.ndarray, w: int, h: int) -> np.ndarray | None:
        k = KillFeed.BASE_H / h
        if k != 1.0:
            feed = cv2.resize(feed, (max(1, round(feed.shape[1] * k)), max(1, round(feed.shape[0] * k))),
                              interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
        y0 = frac_to_px(self.region, w, h)[1] * k
        for slot in range(3):  # the newest line is on top, under the player count if there is one
            y = round(KillFeed.FIRST + KillFeed.PITCH * slot + 10 - y0)
            name = killer_name(feed, y)
            if name is not None:
                return name
        return None

    def _count(self) -> bool:
        read, self._at, self._read = self._read, None, []
        if len(read) < 2:
            return False
        name = max(read, key=lambda p: sum(alike(p, q) >= SAME for q in read))
        same = [p for p in read if alike(p, name) >= SAME]
        if len(same) < 2:
            return False
        self.kills += 1
        known = max(self.names, key=lambda n: alike(n.best(), name), default=None)
        if known is None or alike(known.best(), name) < SAME:
            if len(self.names) >= self.NAMES:
                self.names.remove(min(self.names, key=lambda n: (n.refused, n.kills)))
            known = _Name()
            self.names.append(known)
        known.kills += 1
        known.pictures = (known.pictures + same)[-self.KEEP:]
        return not known.refused

    def guess(self) -> tuple[np.ndarray, bool] | None:
        """(picture, sure) of the name seen most with your kills, or None."""
        left = [n for n in self.names if not n.refused]
        if not left:
            return None
        n = max(left, key=lambda n: n.kills)
        second = max((x.kills for x in left if x is not n), default=0)
        return n.best(), n.kills >= self.SURE_KILLS and n.kills >= self.SURE_LEAD * second

    def refuse(self, picture: np.ndarray) -> None:
        """You said this isn't your name."""
        for n in self.names:
            if alike(n.best(), picture) >= SAME:
                n.refused = True
