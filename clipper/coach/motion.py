"""How far you turned between two recorded frames, in degrees.

A turn moves the whole picture in one way only, so points in the scenery are followed from one frame to the next and
one turn is fitted to them. What doesn't move with the world (your display, weapon and crosshair) is left out.
Reads recordings only.
"""
from __future__ import annotations

import math
from functools import lru_cache
from typing import NamedTuple, Optional

import cv2
import numpy as np

from ..detect import ASSETS, imread
from ..flick import HUD, SAME, _prepare, _shift, _spectra, _MASK

W, H = 640, 360
FOV = 103.0            # across the screen: the game's widest, and what nearly everyone plays with
SCOPED_FOV = 51.0      # through Widowmaker's and Ana's scope
POINTS = 160
# the display around a scope: no weapon in the way
SCOPE_HUD = ((0, 0, 1, .15), (.70, 0, 1, .36), (0, .36, .13, .44), (0, .78, .26, 1), (.72, .78, 1, 1), (.43, .55, .57, 1))
LEAST = 10             # points that have to agree on the turn
OFF = 1.3              # and how close, in pixels here


class Step(NamedTuple):
    start: float
    end: float
    yaw: Optional[float]     # degrees to the right, None when the picture couldn't be followed
    pitch: Optional[float]   # degrees up
    sure: float              # share of the points that agree


def focal(fov: float = FOV) -> float:
    return W / 2 / math.tan(math.radians(fov / 2))


def _mask() -> np.ndarray:
    m = np.full((H, W), 255, np.uint8)
    for x1, y1, x2, y2 in HUD:
        m[int(y1 * H):math.ceil(y2 * H), int(x1 * W):math.ceil(x2 * W)] = 0
    return m


@lru_cache(maxsize=1)
def _scope() -> tuple[np.ndarray, np.ndarray]:
    """(the scope's own lines, where to look for points). The lines were found as what stays the same in 44 frames
    of the owner's recordings: ring, scale, power gauge. They're taken out of the picture, or they'd pull towards
    "didn't move"."""
    lines = (imread(ASSETS / "taught" / "scope_lines.png", cv2.IMREAD_GRAYSCALE).astype(np.float32) - 128) / 8
    thick = cv2.dilate((np.abs(lines) >= .5).astype(np.uint8), np.ones((7, 7), np.uint8))
    free = np.where(thick > 0, 0, 255).astype(np.uint8)
    for x1, y1, x2, y2 in SCOPE_HUD:
        free[int(y1 * H):math.ceil(y2 * H), int(x1 * W):math.ceil(x2 * W)] = 0
    return lines, free


_POINTS_FROM = _mask()
LENS = (slice(round(.14 * H), round(.79 * H)), slice(round(.25 * W), round(.75 * W)))


def _lens_shift(a: np.ndarray, b: np.ndarray) -> Optional[np.ndarray]:
    """A first guess through a scope: where the middle part of the last picture went."""
    a, b = (cv2.resize(x[LENS], None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA).astype(np.float32) for x in (a, b))
    a, b = (x - cv2.GaussianBlur(x, (0, 0), 6) for x in (a, b))
    h, w = a.shape
    y, x = h // 4, w // 4
    fit = cv2.matchTemplate(b, a[y:h - y, x:w - x], cv2.TM_CCOEFF_NORMED)
    _, best, _, at = cv2.minMaxLoc(fit)
    return np.array([at[0] - x, at[1] - y], np.float32) * 2 if best >= .4 else None


def _turn(a: np.ndarray, b: np.ndarray, f: float) -> tuple[np.ndarray, np.ndarray]:
    """The turn that takes rays a to rays b, for small angles: each pair of points gives two equations."""
    (x, y), (u, v) = a.T, b.T
    x, y, u, v = x / f, y / f, u / f, v / f
    # yaw right moves the scenery left by (1 + x^2), pitch up moves it down by (1 + y^2)
    mx, my = (x + u) / 2, (y + v) / 2
    m = np.concatenate([np.stack([-(1 + mx * mx), mx * my], 1), np.stack([-mx * my, 1 + my * my], 1)])
    d = np.concatenate([u - x, v - y])
    return m, d


def _fit(a: np.ndarray, b: np.ndarray, f: float) -> tuple[Optional[np.ndarray], float]:
    m, d = _turn(a, b, f)
    n = len(a)
    ok = np.ones(n, bool)
    # start from the middle value of all points' own turns, so a passing enemy can't pull it over
    est = np.array([np.median(d[:n] / m[:n, 0]), np.median(d[n:] / m[n:, 1])])
    for limit in (3 * OFF, 2 * OFF, OFF, OFF):
        off = (d - m @ est).reshape(2, n) * f
        ok = np.hypot(*off) < limit
        if ok.sum() < LEAST:
            return None, float(ok.mean())
        two = np.concatenate([ok, ok])
        est = np.linalg.lstsq(m[two], d[two], rcond=None)[0]
    return np.degrees(est), float(ok.mean())


@lru_cache(maxsize=1)
def _pattern() -> tuple:
    """Where the scope's lines are (all of them, only the power gauge), and how they look there, centred."""
    lines, clear = _scope()[0], np.abs(_scope()[0]) > 1.5
    for x1, y1, x2, y2 in SCOPE_HUD[:5]:
        clear[int(y1 * H):math.ceil(y2 * H), int(x1 * W):math.ceil(x2 * W)] = False
    clear[:, :150] = clear[:, 490:] = clear[round(.79 * H):] = False
    gauge = clear.copy()
    gauge[:, :275] = gauge[:, 365:] = gauge[:round(.55 * H)] = False
    out = []
    for where in (clear, gauge):
        v = lines[where] - lines[where].mean()
        out.append((where, v / np.linalg.norm(v)))
    return tuple(out)


def _detail(gray: np.ndarray) -> np.ndarray:
    x = gray.astype(np.float32)
    return np.clip(x - cv2.GaussianBlur(x, (0, 0), 3), -12, 12)


def scoped(gray: np.ndarray) -> bool:
    """Looking through Widowmaker's scope? Its lines fade in for half a second after the picture has grown, so
    the faintest trace counts: they fit to 0.05-0.9 through the scope and to 0.02 at most without it."""
    if gray.shape != (H, W):
        gray = cv2.resize(gray, (W, H), interpolation=cv2.INTER_AREA)
    x = _detail(gray)
    fits = []
    for where, look in _pattern():
        v = x[where]
        v = v - v.mean()
        fits.append(float(v @ look) / (float(np.linalg.norm(v)) + 1e-6))
    return fits[0] >= .04 and fits[1] >= .12 or fits[0] >= .25


def _without_lines(gray: np.ndarray) -> np.ndarray:
    """The picture without the scope's lines, as strongly as they show right now."""
    where = _pattern()[0][0]
    v, lines = _detail(gray)[where], _scope()[0]
    k = float(v @ lines[where]) / float(lines[where] @ lines[where])
    return np.clip(gray - min(max(k, 0.0), 1.5) * lines, 0, 255).astype(np.uint8)


class Follower:
    """Feed it consecutive frames; it gives the turn since the last one that was new."""

    def __init__(self, fov: float = FOV):
        self.f, self.lens = focal(fov), False
        self._was: Optional[tuple] = None  # (time, picture, small, spectra)

    def reset(self, fov: Optional[float] = None, lens: bool = False) -> None:
        self._was, self.lens = None, lens
        if fov:
            self.f = focal(fov)

    def feed(self, frame: np.ndarray, t: float) -> Optional[Step]:
        """None for the first frame, and for one the recorder only repeated."""
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
        if gray.shape != (H, W):
            gray = cv2.resize(gray, (W, H), interpolation=cv2.INTER_AREA)
        if self.lens:
            gray = _without_lines(gray)
        small = _prepare(gray)
        was = self._was
        if was is None:
            self._was = (t, gray, small, _spectra(small))
            return None
        if float((np.abs(small - was[2]) * _MASK).sum() / _MASK.sum()) < SAME:
            if t - was[0] < .1:
                return None  # repeated, or perfectly still: the next different frame tells
            self._was = (t, gray, small, was[3])
            return Step(was[0], t, 0.0, 0.0, 1.0)
        spec = _spectra(small)
        self._was = (t, gray, small, spec)
        if self.lens:
            guess = _lens_shift(was[1], gray)
        else:
            dx, dy, fit, margin = _shift(was[3], spec)
            good = fit >= .6 or fit >= .45 and margin >= .15
            guess = np.array([dx, dy], np.float32) * (W / 128) if good else None
        guess = np.zeros(2, np.float32) if guess is None else guess
        pts = cv2.goodFeaturesToTrack(was[1], POINTS, .01, 6 if self.lens else 9,
                                      mask=_scope()[1] if self.lens else _POINTS_FROM)
        if pts is None or len(pts) < LEAST:
            return Step(was[0], t, None, None, 0.0)
        win = dict(winSize=(17, 17), maxLevel=2,
                   criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 20, .02))
        to, ok, _ = cv2.calcOpticalFlowPyrLK(was[1], gray, pts, (pts + guess).astype(np.float32),
                                             flags=cv2.OPTFLOW_USE_INITIAL_FLOW, **win)
        back, ok2, _ = cv2.calcOpticalFlowPyrLK(gray, was[1], to, pts.copy(),
                                                flags=cv2.OPTFLOW_USE_INITIAL_FLOW, **win)
        a, b, c = pts.reshape(-1, 2), to.reshape(-1, 2), back.reshape(-1, 2)
        keep = (ok.ravel() == 1) & (ok2.ravel() == 1) & (np.hypot(*(a - c).T) < .6)
        if keep.sum() < LEAST:
            return Step(was[0], t, None, None, 0.0)
        centre = np.array([W / 2, H / 2], np.float32)
        est, agree = _fit(a[keep] - centre, b[keep] - centre, self.f)
        if est is None or agree < .35:
            return Step(was[0], t, None, None, agree)
        return Step(was[0], t, float(est[0]), float(est[1]), agree)
