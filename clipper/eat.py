"""Spots an ultimate you ate: D.Va's Defense Matrix, Sigma's Kinetic Grasp, Orisa's spin.

The kill feed gives it a small line, as tall as a turret's: your name, the icon of the ability that ate it, the
arrow, and then the ultimate's own icon with its owner's name. A turret or a mech has a small line too, but only a
little figure in that place, where the ultimate's icon is nearly as tall as the line. That difference is what counts,
so it needs no picture for each hero or each ultimate, and it works in any colours.

Sizes are 1080p pixels, measured on 26 December 2026:
  - in the owner's recordings: a small line 23-24 tall (a player's 35), the figures 9-15 tall, 27 between the two
    bright bars without an ability icon and 60 with one
  - in videos of others: D.Va's line in today's game, line 24-26, her icon 26 x 20, 61 between the bars, the ultimate's
    icon 22 x 22; and in one from about 2024, the ultimate's icon 35 x 22
Not seen: Sigma's and Orisa's lines as today's game draws them. Hits and close calls are kept as pictures for that.
"""
from __future__ import annotations

import time
from pathlib import Path

import cv2
import numpy as np

from . import ultkill

LINE_H = 48                       # KillFeed.whole_line at 1080p; the line's middle is row 24
MID = slice(15, 33)               # rows every line covers,
ABOVE, BELOW = slice(7, 10), slice(38, 41)  # and rows only a player's line reaches
VIVID = .5                        # how much colour a bar has: skin and hair in portraits have less
GAP = (46, 80)                    # between your bright bar and theirs: room for an ability icon and the arrow
ARROW = 20                        # the arrow's part of that, next to their bar
SLOT = 36                         # the picture after their bar, before the name
ICON_H, ICON_W = (18, 25), 15     # the ultimate's icon. The figures of turrets and mechs are 9-15 tall
ABILITY = 12                      # the ability's icon is at least this wide and tall
SHARE = .6                        # and in most of the frames that could be read
FRAMES = 4                        # seen this many times on one line
KEEP = 40
AGAIN = 8.0                       # one line stays about 7.5 s, so the same line sooner than this isn't another ultimate
EATERS = {"D.Va", "Sigma", "Orisa", "Unknown"}  # who can. Others may destroy a turret with an ability


def _size(white: np.ndarray) -> tuple[int, int]:
    """Height and width of what's white in here. Single specks don't count."""
    rows, cols = np.flatnonzero(white.sum(axis=1) >= 2), np.flatnonzero(white.sum(axis=0) >= 2)
    return (int(rows[-1] - rows[0] + 1), int(cols[-1] - cols[0] + 1)) if len(rows) and len(cols) else (0, 0)


def _white(part: np.ndarray, least: float = 165) -> np.ndarray:
    low = part.min(axis=2)
    return (low >= least) & (part.max(axis=2) - low <= 60)


def _differ(a: np.ndarray, b: np.ndarray) -> bool:
    """Two colours, not one and a darker shade of it."""
    return bool(np.abs(a / a.max() - b / b.max()).max() > .3)


def _bars(px: np.ndarray) -> list[tuple[int, int, np.ndarray]]:
    """The bright bars where the halves of a small line end: (first column, last column, colour). None on a player's
    line, whose bars are taller: a stripe in a portrait or a letter could pass for one there."""
    bar = np.median(px[MID], axis=0)
    same = np.abs(px - bar).max(axis=2) < 55
    light = bar.max(axis=1)
    solid = (np.ptp(bar, axis=1) >= VIVID * light) & (light >= 150) & (same[MID].mean(axis=0) >= .85)
    above, below = same[ABOVE].mean(axis=0), same[BELOW].mean(axis=0)
    runs: list[list[int]] = []
    for x in np.flatnonzero(solid):  # the half beside a bar has its colour, only darker
        if (runs and x - runs[-1][-1] == 1 and np.abs(bar[x] - bar[runs[-1][0]]).max() < 70
                and .85 < light[x] / light[runs[-1]].max() < 1.18):
            runs[-1].append(x)
        else:
            runs.append([x])
    runs = [r for r in runs if 2 <= len(r) <= 9]
    tall = [bar[r].mean(axis=0) for r in runs if min(above[r].mean(), below[r].mean()) > .7]
    if any(_differ(tall[0], t) for t in tall[1:]):  # in one colour it's the sky, seen between the parts of the line
        return []
    return [(r[0], r[-1], bar[r].mean(axis=0)) for r in runs if ((above[r] < .4) & (below[r] < .4)).mean() > .6]


def measure(line_bgr: np.ndarray) -> tuple[int, int]:
    """Height and width of the picture on the other side of a small line that has an ability icon; (0, 0) for any
    other line. `line_bgr`: the line right of your name, as KillFeed.whole_line cuts it out."""
    if line_bgr.shape[0] < 24 or line_bgr.shape[1] < 60:
        return 0, 0
    s = LINE_H / line_bgr.shape[0]
    if s != 1:
        line_bgr = cv2.resize(line_bgr, (max(1, round(line_bgr.shape[1] * s)), LINE_H),
                              interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
    px = line_bgr.astype(np.float32)
    bars, best = _bars(px), (0, 0)
    for (_, a, yours), (b, end, theirs) in zip(bars, bars[1:]):
        if not GAP[0] <= b - a <= GAP[1] or not _differ(yours, theirs):
            continue
        slot = _white(px[11:37, end + 1:end + 1 + SLOT])
        between = px[11:37, a + 3:b - ARROW]
        if slot.shape[1] < SLOT or slot.mean() > .8:  # cut off, or a white flash
            continue
        if min(_size(_white(between, max(165.0, float(np.median(between.min(axis=2))) + 35)))) < ABILITY:
            continue
        if ultkill.has_disc(line_bgr[4:43, a + 1:end + 1 + SLOT + 20]):  # something shot down with an ultimate
            continue
        best = max(best, _size(slot))
    return best


def is_eat(size: tuple[int, int]) -> bool:
    return ICON_H[0] <= size[0] <= ICON_H[1] and size[1] >= ICON_W


class EatWatcher:
    def __init__(self, samples: Path | None = None):
        self.samples = samples    # folder for pictures of hits and close calls
        self._last: tuple[float, int] | None = None  # when you last ate one, and where your name was on that line

    def check(self, line, line_bgr: np.ndarray, t: float, fresh: bool = True) -> bool:
        """Call for each frame of one of your new lines. True once, when it says you ate an ultimate.
        fresh: the line came in while CLUTCH was watching."""
        if line.eaten:
            return False
        size = measure(line_bgr)
        if size == (0, 0):
            return False
        line.eat_looks += 1
        line.eat_hits += is_eat(size)
        if line.eat_looks == FRAMES:  # any small line with an ability icon: rare, and the ones to learn from
            self._keep(line_bgr, size, is_eat(size))
        if line.eat_hits < FRAMES or line.eat_hits < SHARE * line.eat_looks:
            return False
        line.eaten = True
        again = self._last and t - self._last[0] < AGAIN and abs(line.x - self._last[1]) <= 3
        if fresh and not again:
            self._last = t, line.x
        return bool(fresh and not again)

    def _keep(self, img: np.ndarray, size: tuple[int, int], hit: bool) -> None:
        if self.samples is None:
            return
        try:
            self.samples.mkdir(parents=True, exist_ok=True)
            if len(list(self.samples.glob("*.png"))) < KEEP:
                ok, data = cv2.imencode(".png", img)
                if ok:
                    name = f"{time.strftime('%Y-%m-%d_%H-%M-%S')}_{'eat' if hit else 'near'}_{size[0]}x{size[1]}.png"
                    (self.samples / name).write_bytes(data.tobytes())
        except OSError:
            pass
