"""Tells a destroyed turret or D.Va mech from a dead player: the kill feed draws those lines smaller.

A player's line is 23 pixels tall at 720p, a turret's or mech's 15. That shows best at the two bright bars
where the killer's and the victim's halves end, because no background is that colour on both sides.
Measured on 55 real lines: the 4 small ones were small in nearly every frame, and no player's line ever was.
The bars are cyan and red unless the player chose other colours: then any two short bars will do (see _any_colour).
"""
from __future__ import annotations

import cv2
import numpy as np

HALF = 16             # rows above and below the middle of your name (720p)
_MID = slice(10, 23)  # both kinds of line cover these rows of the cut-out,
_TOP, _BOTTOM = slice(6, 8), slice(25, 27)  # and only a player's reaches these


def _ends(bar: np.ndarray) -> tuple[float, float] | None:
    """How much of a player's line height the bar fills at its top and bottom. None: no bar in sight."""
    xs = bar[_MID].mean(axis=0) >= .85
    return (float(bar[_TOP][:, xs].mean()), float(bar[_BOTTOM][:, xs].mean())) if xs.any() else None


def _any_colour(line: np.ndarray) -> bool:
    """Two short bars in different colours, theirs a little to the right of yours, whatever the colours are. On 633
    real lines it finds two thirds of the small ones, in any colours, and never takes a player's line for one."""
    px = line.astype(np.float32)
    bar = np.median(px[_MID], axis=0)
    same = np.abs(px - bar).max(axis=2) < 55
    solid = ((bar.max(axis=1) - bar.min(axis=1) >= 60) & (bar.max(axis=1) >= 150) & (same[_MID].mean(axis=0) >= .85))
    top, bottom = same[_TOP].mean(axis=0), same[_BOTTOM].mean(axis=0)
    runs: list[list[int]] = []
    for x in np.flatnonzero(solid):
        if runs and x - runs[-1][-1] <= 1 and np.abs(bar[x] - bar[runs[-1][0]]).max() < 70:
            runs[-1].append(x)
        else:
            runs.append([x])
    runs = [r for r in runs if len(r) <= 5]
    ends = [(top[r].mean(), bottom[r].mean()) for r in runs]
    if sum(min(e) > .7 for e in ends) >= 2:  # a player's line has two tall ones
        return False
    short = [(r[0], bar[r].mean(axis=0)) for r, e in zip(runs, ends) if max(e) < .3]
    return any(10 < b - a < 75 and np.abs(yours - theirs).max() > 70 for a, yours in short for b, theirs in short)


def is_small(line_bgr: np.ndarray) -> bool:
    """`line_bgr`: the line right of your name, HALF rows (720p) up and down from the name's middle."""
    if line_bgr.shape[0] < 2 * HALF or line_bgr.shape[1] < 30:
        return False
    s = 2 * HALF / line_bgr.shape[0]
    if s != 1:
        line_bgr = cv2.resize(line_bgr, (max(1, round(line_bgr.shape[1] * s)), 2 * HALF), interpolation=cv2.INTER_AREA)
    h, sat, v = cv2.split(cv2.cvtColor(line_bgr, cv2.COLOR_BGR2HSV))
    theirs = _ends(((h >= 168) | (h <= 4)) & (sat >= 150) & (v >= 175))
    yours = _ends((h >= 84) & (h <= 95) & (sat >= 120) & (v >= 190))
    if theirs is None or yours is None:
        return _any_colour(line_bgr)
    # Sky behind a small line can look like your bar going on, so yours only has to end on one side. In front of
    # something solid red the line can't be judged and counts as before: a lost kill is worse than a turret.
    return max(theirs) < .2 and min(yours) <= .4
