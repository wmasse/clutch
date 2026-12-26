"""Tells your final blows apart from assists and other players' kills.

Overwatch's kill feed (top right) lists the player who landed the final blow on the left of each line.
A kill counts when a banner appears under the crosshair and a new line with your name on the left
appears at about the same time. Assists and kill cams show a banner but no such line.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from .detect import frac_to_px, imread


@dataclass
class Line:
    slot: int
    born: float
    seen: float
    final_blow: bool = False      # paired with a banner
    kill: object = field(default=None, repr=False)


class KillFeed:
    BASE_H = 720               # the name picture is taken from 720p frames
    FIRST, PITCH = 26, 28      # y of the name in the top line, and the distance between lines (720p)
    MIN_SCORE = 0.70
    VICTIM_EDGE = 45           # a name ending this close to the right edge (720p) is the victim's
    LIFE = 7.0                 # a line fades out 7.4-7.7 s after it appears
    LOST = 1.5                 # remember a line this long when something bright hides it
    PAIR = 1.5                 # a banner and its feed line appear within this many seconds

    def __init__(self, name_png: Path, region):
        self.region = region
        self.name = imread(name_png, cv2.IMREAD_GRAYSCALE) if Path(name_png).exists() else None
        self.lines: list[Line] = []
        self._name_x: dict[int, int] = {}  # where your name starts on each line (720p)
        self._cand: dict[int, int] = {}
        self._banners: list[float] = []
        self.unmatched = 0        # banners in a row without one of your lines

    @property
    def ready(self) -> bool:
        return self.name is not None

    def slots(self, feed_gray: np.ndarray, screen_w: int, screen_h: int) -> list[int]:
        """Which feed lines (0 = newest, on top) have your name on the killer's side."""
        k = self.BASE_H / screen_h
        x0, y0, _, _ = frac_to_px(self.region, screen_w, screen_h)
        img = feed_gray
        if k != 1.0:
            img = cv2.resize(img, (max(1, round(img.shape[1] * k)), max(1, round(img.shape[0] * k))),
                             interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
        th, tw = self.name.shape
        if img.shape[0] < th or img.shape[1] < tw:
            return []
        limit = screen_w * k - x0 * k - self.VICTIM_EDGE - tw
        res = cv2.matchTemplate(img, self.name, cv2.TM_CCOEFF_NORMED)
        res[~np.isfinite(res)] = 0.0
        out = {}
        for _ in range(8):
            _, score, _, (x, y) = cv2.minMaxLoc(res)
            if score < self.MIN_SCORE:
                break
            res[max(0, y - 9):y + 10, max(0, x - 40):x + 41] = 0.0
            row = (y + y0 * k - self.FIRST) / self.PITCH
            if x <= limit and row > -0.4 and abs(row - round(row)) < 0.3:
                out.setdefault(max(0, round(row)), x)
        self._name_x = out
        return sorted(out)

    def _fit(self, slots: list[int], shift: int, t: float) -> float:
        """How well the known lines explain what's visible if they all moved down by `shift`.
        New lines push the others down together. A line due to fade counts less, and an unknown
        line below a known one is unlikely because new lines arrive on top."""
        known = {ln.slot + shift: (1.0 if t - ln.born < self.LIFE else 0.5) for ln in self.lines}
        hit = [s for s in slots if s in known]
        return sum(known[s] for s in hit) - 0.4 * sum(1 for s in slots if hit and s not in known and s > min(hit))

    def update(self, slots: list[int], banners: int, t: float) -> list[Line]:
        """Feed it this frame's lines and new banners; returns the lines that are new final blows."""
        self._cand = {s: self._cand.get(s, 0) + 1 for s in slots}
        self.lines = [ln for ln in self.lines
                      if t - ln.seen <= (self.LOST if t - ln.born < self.LIFE else 0.3)]
        shift = max(range(4), key=lambda k: (self._fit(slots, k, t), -k))
        here = {ln.slot + shift: ln for ln in self.lines} if self._fit(slots, shift, t) > 0 else {}
        for s, ln in here.items():
            ln.slot = s
            if s in slots:
                ln.seen = t
        for s in slots:
            if s not in here and self._cand[s] >= 2:  # seen twice: a real new line
                self.lines.append(Line(s, t, t))
        self._banners = [b for b in self._banners if t - b <= self.PAIR] + [t] * banners
        self.unmatched += banners
        new = []
        for ln in self.lines:
            if not ln.final_blow and self._banners and t - ln.born <= self.PAIR:
                self._banners.pop(0)
                ln.final_blow = True
                self.unmatched = 0
                new.append(ln)
        return new

    @staticmethod
    def red_share(patch_bgr: np.ndarray) -> float:
        """How much of the patch is crimson: the headshot crosshair is, a normal kill's arrow isn't."""
        if patch_bgr.size == 0:
            return 0.0
        h, s, v = cv2.split(cv2.cvtColor(patch_bgr, cv2.COLOR_BGR2HSV))
        return float((((h >= 165) | (h <= 5)) & (s >= 120) & (v >= 90)).mean())

    def mark_slot(self, x: float, y: float, screen_h: int) -> int:
        """The line a headshot mark belongs to, or -1 if it isn't just right of your name and portrait."""
        slot = self.slot_at(y, screen_h)
        if slot not in self._name_x:
            return -1
        gap = x * self.BASE_H / screen_h - self._name_x[slot] - self.name.shape[1]
        return slot if 15 <= gap <= 75 else -1

    def slot_at(self, y: float, screen_h: int) -> int:
        """Feed line at this y (screen pixels, inside the region image)."""
        k = self.BASE_H / screen_h
        return round((y * k + self.region[1] * self.BASE_H - self.FIRST) / self.PITCH)