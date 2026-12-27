"""How long you had been watching the same place when you died.

Turning your aim moves everything in the picture together; walking somewhere else puts other things in it. So the last
picture before the first hit is laid over earlier ones, allowing for turning and zooming, and where enough of the
scenery still fits, you were still there. The display, your weapon and the rings of a scope never move and would fit
anything, so they're left out.
"""
from __future__ import annotations

from collections import deque
from functools import lru_cache

import cv2
import numpy as np

W, H = 960, 540
RATE = 2                # looks a second
BACK = 15.0             # seconds before the death
GAP = 2.6               # a glance elsewhere this long doesn't count as leaving
FITS, SHARE = 14, .3    # points of the scenery that have to fit, and their share of all that were found again


@lru_cache(maxsize=2)
def _mask(scoped: bool) -> np.ndarray:
    m = np.zeros((H, W), np.uint8)
    m[70:430, 60:900] = 255
    if scoped:
        for r in (120, 182, 242):  # the rings, and the power gauge in the middle
            cv2.circle(m, (W // 2, H // 2), r, 0, 16)
        cv2.rectangle(m, (395, 140), (565, 430), 0, -1)
    else:
        m[270:, 500:] = 0  # your weapon
    m[70:110, 640:] = 0  # the kill feed
    return m


@lru_cache(maxsize=1)
def _tools():
    return cv2.ORB_create(900, fastThreshold=8), cv2.BFMatcher(cv2.NORM_HAMMING)


def features(gray: np.ndarray, scoped: bool) -> tuple:
    """(places, what they look like) of the points that can be found again."""
    even = cv2.createCLAHE(3.0, (8, 5)).apply(gray)
    points, looks = _tools()[0].detectAndCompute(even, _mask(scoped))
    return np.float32([p.pt for p in points]), looks


def same(a, b) -> bool:
    """Do two pictures show the same scenery?"""
    (pa, da), (pb, db) = a, b
    if da is None or db is None or len(pa) < FITS or len(pb) < FITS:
        return False
    pairs = [m[0] for m in _tools()[1].knnMatch(da, db, 2) if len(m) == 2 and m[0].distance < .78 * m[1].distance]
    if len(pairs) < FITS:
        return False
    how, fit = cv2.estimateAffinePartial2D(pa[[m.queryIdx for m in pairs]], pb[[m.trainIdx for m in pairs]],
                                           method=cv2.RANSAC, ransacReprojThreshold=5)
    if how is None or not .3 <= float(np.hypot(how[0, 0], how[0, 1])) <= 3.4:
        return False
    n = int(fit.sum())
    return n >= FITS and n >= SHARE * len(pairs)


class Memory:
    """The last seconds while a video is read. Only when you die are they looked at more closely."""

    def __init__(self):
        self.last, self.scenes = deque(maxlen=int(BACK * RATE) + 4), []
        self.dead = False

    def look(self, img: np.ndarray, t: float, scoped: bool, dead: bool) -> None:
        if dead and not self.dead:
            self.scenes += [(at, features(g, s)) for at, g, s in self.last]
            self.last.clear()
        elif not dead and (not self.last or t - self.last[-1][0] >= 1 / RATE - .01):
            self.last.append((t, cv2.cvtColor(cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY),
                              scoped))
        self.dead = dead


def held(scenes: list, death: float, first_hit: float, moved: float = 0.0) -> float:
    """scenes: [(seconds, features)], oldest first. How long before the first hit you had been there.
    moved: when you last used something that takes you elsewhere."""
    seen = [(t, f) for t, f in scenes if max(moved, death - BACK - 1) <= t <= first_hit + .3]
    if not seen or first_hit - seen[-1][0] > 2:
        return 0.0
    end = seen[-1][0]
    last = [f for t, f in seen if t >= end - 1.1]
    since, known = end, []
    for t, f in reversed(seen):
        if since - t > GAP:
            break
        if any(f is x or same(f, x) for x in last):
            since = t
            known.append(f)
        elif any(same(f, x) for x in known):  # you'd turned further, but it still joins up
            since = t
    return round(end - since, 1)
