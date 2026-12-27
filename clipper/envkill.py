"""Spots environmental kills: the falling-figure icon on one of your own kill-feed lines.

The game shows that icon when someone you knocked, pulled or stunned dies to the map, and lists you as the
killer. So it proves both that it was environmental and that it was yours, whichever hero you play.
"""
from __future__ import annotations

import time
from pathlib import Path

import cv2
import numpy as np

# the icon's outline: head, body, the gap under the arm, and the exclamation mark
SHAPES = [
    [(34, 134), (46, 131), (56, 125), (63, 115), (65, 102), (63, 90), (56, 80), (46, 73), (34, 71), (21, 73),
     (11, 80), (4, 90), (2, 102), (4, 115), (11, 125), (21, 131)],
    [(0, 213), (16, 159), (115, 103), (116, 92), (120, 76), (126, 67), (134, 63), (143, 64), (146, 68), (147,
     72), (133, 124), (108, 138), (169, 170), (221, 140), (269, 154), (283, 143), (283, 174), (272, 184), (260,
     184), (217, 172), (140, 216), (124, 216), (45, 175), (36, 205), (56, 239), (29, 258)],
    [(102, 55), (74, 55), (74, 83), (102, 83)],
    [(100, 46), (82, 46), (77, 0), (100, 0)],
    [(153, 144), (168, 157), (183, 150), (185, 137), (245, 103), (245, 88), (222, 65), (222, 83), (161, 119)],
]
LINE_H = 48                          # cut-outs are compared at this height (1080p; killfeed.HALF up and down)
SIZES = (34, 36, 38)                 # icon heights to try. It's 36 pixels at 1080p, as tall as the line itself
# Three real ones (Dec 26) reach 0.93-0.97. The rest of 20 recordings, looked at once a second: highest 0.61.
MIN_SCORE = 0.80
FRAMES = 3                           # seen this many times on one line
NEAR = 0.68                          # close calls are kept as pictures, to check against the real game
KEEP = 40


def _icons() -> list[np.ndarray]:
    big = np.zeros((258 * 2, 284 * 2), np.uint8)
    for s in SHAPES:
        cv2.fillPoly(big, [np.array(s, np.int32) * 2], 255)
    out = []
    for h in SIZES:
        icon = cv2.resize(big, (round(h * big.shape[1] / big.shape[0]), h), interpolation=cv2.INTER_AREA)
        out.append(cv2.copyMakeBorder(icon, 2, 2, 2, 2, cv2.BORDER_CONSTANT))
    return out


class EnvKillWatcher:
    def __init__(self, samples: Path | None = None):
        self.icons = _icons()
        self.samples = samples       # folder for pictures of hits and close calls

    def score(self, line_bgr: np.ndarray) -> float:
        """0-1: how clearly the icon is on this piece of a kill-feed line."""
        if line_bgr.shape[0] < 12 or line_bgr.shape[1] < 12:
            return 0.0
        s = LINE_H / line_bgr.shape[0]
        white = cv2.resize(line_bgr, None, fx=s, fy=s, interpolation=cv2.INTER_LINEAR).min(axis=2)
        best = 0.0
        for icon in self.icons:
            if white.shape[1] >= icon.shape[1]:
                res = cv2.matchTemplate(white, icon, cv2.TM_CCOEFF_NORMED)
                res[~np.isfinite(res)] = 0.0
                best = max(best, float(res.max()))
        return best

    def check(self, line, line_bgr: np.ndarray) -> bool:
        """Call for each frame of one of your new lines. True once, when it's an environmental kill."""
        score = self.score(line_bgr)
        if score >= NEAR and not line.env_pictured:
            line.env_pictured = True
            self._keep(line_bgr, score)
        if score < MIN_SCORE:
            return False
        line.env_hits += 1
        return line.env_hits == FRAMES

    def _keep(self, img: np.ndarray, score: float) -> None:
        if self.samples is None:
            return
        try:
            self.samples.mkdir(parents=True, exist_ok=True)
            if len(list(self.samples.glob("*.png"))) < KEEP:
                ok, data = cv2.imencode(".png", img)
                if ok:
                    (self.samples / f"{time.strftime('%Y-%m-%d_%H-%M-%S')}_{score:.2f}.png").write_bytes(data.tobytes())
        except OSError:
            pass
