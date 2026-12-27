"""Which deaths were by the same hero. The kill cam writes the hero's name in the same letters each time, so equal
pictures mean the same hero; the picture itself is what the review shows."""
from __future__ import annotations

import cv2
import numpy as np

SAME = .80


def tidy(picture: np.ndarray) -> np.ndarray:
    """Only the letters: white on black, cut to where they end (a badge follows the name)."""
    low = picture.min(axis=2)
    ink = np.where(low >= 150, low, 0).astype(np.uint8)
    cols = np.flatnonzero((ink > 0).sum(axis=0) >= 3)
    if not len(cols):
        return ink[:, :1]
    start = end = int(cols[0])
    for c in cols:
        if c - end > 14:     # wider than the space between two words
            break
        end = int(c)
    return ink[:, start:end + 1]


def alike(a: np.ndarray, b: np.ndarray) -> bool:
    a, b = tidy(a), tidy(b)
    if abs(a.shape[1] - b.shape[1]) > 8 or min(a.shape[1], b.shape[1]) < 20:
        return False
    w = min(a.shape[1], b.shape[1]) - 6
    return float(cv2.matchTemplate(a, b[4:-4, 3:3 + w], cv2.TM_CCOEFF_NORMED).max()) >= SAME


def group(pictures: list) -> list[int]:
    """A number for each picture, the same for the same hero."""
    firsts: list = []
    out = []
    for p in pictures:
        n = next((i for i, q in enumerate(firsts) if alike(p, q)), None)
        if n is None:
            n = len(firsts)
            firsts.append(p)
        out.append(n)
    return out
