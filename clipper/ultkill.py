"""Spots kills made with your ultimate: the kill feed shows a white disc with a glow left of the arrow.

One frame proves nothing (glare can look like a disc), so it counts the share of a line's first frames.
"""
from __future__ import annotations

import cv2
import numpy as np

ROW_H = 26            # a feed line's height at 720p, where the disc is 24 pixels wide
FRAMES = 10           # frames looked at per line
SHARE = 0.6           # of them must show the disc. Nine clips: ultimates 97-100 %, everything else at most 12 %
BRIGHT, DROP = 150, 25

_y, _x = np.mgrid[-16:17, -16:17]
_r, _part = np.hypot(_y, _x), ((np.arctan2(_y, _x) + np.pi) / (2 * np.pi) * 8 // 1 % 8)


def _kernel(mask: np.ndarray) -> np.ndarray:
    k = mask.astype(np.float32)
    return k / k.sum()


_RING = [_kernel((_r >= 9) & (_r <= 11) & (_part == s)) for s in range(8)]  # white all the way round
_SIDES = _kernel((_r >= 13.5) & (_r <= 15.5) & (np.abs(_y) <= 7))            # and darker left and right of it


def has_disc(line_bgr: np.ndarray) -> bool:
    if line_bgr.shape[0] < 12 or line_bgr.shape[1] < 24:
        return False
    s = ROW_H / line_bgr.shape[0]
    if abs(s - 1) > .02:
        line_bgr = cv2.resize(line_bgr, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    white = line_bgr.min(axis=2).astype(np.float32)
    ring = np.min([cv2.filter2D(white, -1, k, borderType=cv2.BORDER_REPLICATE) for k in _RING], axis=0)
    sides = cv2.filter2D(white, -1, _SIDES, borderType=cv2.BORDER_REPLICATE)
    c = white.shape[0] // 2
    return bool(((ring > BRIGHT) & (ring - sides > DROP))[c - 3:c + 4].any())


def check(line, line_bgr: np.ndarray) -> bool:
    """Call for each frame of one of your new lines. True once, when it was an ultimate kill."""
    if line.ult_looks >= FRAMES:
        return False
    line.ult_looks += 1
    line.ult_hits += has_disc(line_bgr)
    return line.ult_looks == FRAMES and line.ult_hits >= SHARE * FRAMES
