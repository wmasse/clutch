"""Finds the headshot crosshair on a kill-feed line by its shape, whatever colour the game draws it in.

The usual way goes by a grey picture and by the mark being crimson. With other enemy colours or a colour-blind
filter that fails: the mark can be any colour, or as bright as what's behind it. So this also looks at the
brightest of the three colours, where every vivid colour stands out, and only wants the mark to be a colour at all.
"""
from __future__ import annotations

from functools import lru_cache

import cv2
import numpy as np

from .detect import TAUGHT_HEADSHOT, TAUGHT_HEADSHOT_H, imread

MARK = slice(5, 23)    # the crosshair's columns in the picture; the rest is the bar before it and the arrow after
LINE_H = 48            # a cut-out of KillFeed.whole_line at 1080p
FROM, TO = 15, 75      # where the mark can start, right of your name (720p), as in KillFeed.mark_slot
MIN_SCORE = 0.74       # 633 real lines, recoloured in many ways: about 95 of 100 marks, and nothing else even at 0.72
MIN_COLOUR = 30        # the arrow and the ability icons are white


@lru_cache(maxsize=1)
def _mark():
    img = imread(TAUGHT_HEADSHOT, cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None
    mark = img[:, MARK]
    return mark, mark > 66, mark < 30


def on_line(line_bgr: np.ndarray) -> bool:
    known = _mark()
    if known is None or line_bgr.shape[0] < 12:
        return False
    mark, ink, behind = known
    s = LINE_H / line_bgr.shape[0]
    k = TAUGHT_HEADSHOT_H / 720
    if abs(s - 1) > .02:
        line_bgr = cv2.resize(line_bgr, None, fx=s, fy=s, interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
    line = line_bgr[:, int(FROM * k) + MARK.start:round(TO * k) + MARK.stop + 1]
    h, w = mark.shape
    if line.shape[1] < w or line.shape[0] < h:
        return False
    for picture in (line.max(axis=2), cv2.cvtColor(line, cv2.COLOR_BGR2GRAY)):
        res = np.nan_to_num(cv2.matchTemplate(picture, mark, cv2.TM_CCOEFF_NORMED), posinf=0, neginf=0)
        _, score, _, (x, y) = cv2.minMaxLoc(res)
        if score >= MIN_SCORE:
            spot = line[y:y + h, x:x + w].astype(np.float32)
            colour = np.median(spot[ink], axis=0) - np.median(spot[behind], axis=0)
            if colour.max() - colour.min() >= MIN_COLOUR:
                return True
    return False
