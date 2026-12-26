"""How flick-like was the camera movement just before a kill?

Reads recorded frames only: nothing here touches the mouse, the keyboard or the game.
Give `score_flick` small grayscale frames (any size, 16:9) from about 1 s before the kill to 0.15 s after it.
Turns are measured in screen widths, because that is what the picture shows (see `widths_to_degrees`).
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Optional, Sequence

import cv2
import numpy as np

W, H = 128, 72               # working size: 1 px is about 1.1 degrees at the screen centre
BEFORE, AFTER = 1.0, 0.15    # seconds around the kill to look at
SAME = 0.35                  # mean grey difference under this: the recorder repeated a frame
MIN_MATCH, MIN_LEAD = 0.45, 0.15  # correlation needed to line up two frames, and its lead over the next best place
SURE_MATCH = 0.60            # or a correlation this good on its own
MIN_OVERLAP = 0.30           # share of the usable picture that must still be in view after a turn
BANNER_LAG = 0.10            # the kill banner's skull shows about this long after the shot lands
MARKER_LAG = 0.41            # engine kill markers land about this long after it (measured on 19 kills, +-0.1 s)
MAX_GAP = 0.10               # an unmatched stretch longer than this cuts the movement in two

# (x1, y1, x2, y2) shares of the screen that don't move with the world
HUD = ((0.00, 0.00, 1.00, 0.13),   # objective bar, own warnings
       (0.70, 0.00, 1.00, 0.42),   # kill feed
       (0.00, 0.00, 0.24, 0.22),   # group / chat corner
       (0.36, 0.60, 0.64, 1.00),   # kill banners
       (0.00, 0.72, 1.00, 1.00),   # health, abilities, ultimate
       (0.56, 0.52, 1.00, 1.00),   # weapon model
       (0.47, 0.44, 0.53, 0.56))   # crosshair and hit marker


@dataclass
class Flick:
    score: float = 0.0        # 0-1
    speed: float = 0.0        # fastest turn, screen widths per second
    angle: float = 0.0        # size of the turn, screen widths
    stop: float = 0.0         # 0-1: how much of the speed was gone right after the turn
    duration: float = 0.0     # seconds the turn took
    before_kill: float = 0.0  # seconds from the end of the turn to the kill
    confidence: float = 0.0   # 0-1: how well the frames could be lined up
    why: str = ""             # what held the score down, or "" for a clean flick
    speeds: list = field(default_factory=list, repr=False)  # [(time, widths/s or None)] for tuning

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("speeds")
        return {k: round(v, 3) if isinstance(v, float) else v for k, v in d.items()}


def widths_to_degrees(widths: float, hfov: float = 103.0) -> float:
    """Rough camera angle for one frame-to-frame shift at the screen centre (103 = Overwatch's widest FOV)."""
    return math.degrees(math.atan(2 * widths * math.tan(math.radians(hfov / 2))))


def _hud_mask() -> np.ndarray:
    m = np.ones((H, W), np.float32)
    for x1, y1, x2, y2 in HUD:
        m[int(y1 * H):math.ceil(y2 * H), int(x1 * W):math.ceil(x2 * W)] = 0
    return m


_MASK = _hud_mask()
_FW, _FH = 2 * W, 2 * H


def _fft(a):
    return np.fft.rfft2(a, s=(_FH, _FW))


_FM = _fft(_MASK)


def _corr(fa, fb):
    """c[dy, dx] = sum of a[y + dy, x + dx] * b[y, x]"""
    return np.fft.irfft2(fa * np.conj(fb), s=(_FH, _FW))


_OVERLAP = _corr(_FM, _FM)
_ENOUGH = _OVERLAP >= MIN_OVERLAP * _MASK.sum()


def _prepare(gray: np.ndarray) -> np.ndarray:
    if gray.ndim == 3:
        gray = cv2.cvtColor(gray, cv2.COLOR_BGR2GRAY)
    if gray.shape != (H, W):
        gray = cv2.resize(gray, (W, H), interpolation=cv2.INTER_AREA)
    return gray.astype(np.float32)


def _spectra(g: np.ndarray):
    g = g - cv2.GaussianBlur(g, (0, 0), 6)           # flashes and exposure changes are smooth: drop them
    g = np.clip(g, -40, 40) * _MASK                  # one bright effect must not outvote the scenery
    return _fft(g), _fft(g * g)


def _shift(a, b) -> tuple[float, float, float, float]:
    """(dx, dy, correlation, margin) in working pixels: how far the scenery moved from a to b, HUD ignored."""
    (fa, fa2), (fb, fb2) = a, b
    n = np.maximum(_OVERLAP, 1.0)
    sa, sb = _corr(_FM, fa), _corr(fb, _FM)
    num = _corr(fb, fa) - sa * sb / n
    va, vb = _corr(_FM, fa2) - sa * sa / n, _corr(fb2, _FM) - sb * sb / n
    den = np.sqrt(np.maximum(va, 0) * np.maximum(vb, 0))
    ncc = np.where(_ENOUGH & (den > 25.0 * n * 0.05), num / np.maximum(den, 1e-6), -1.0)
    # with little overlap a chance match is likelier, so a big jump has to match a bit better
    ranked = ncc - 0.15 * (1 - _OVERLAP / _MASK.sum())
    y, x = np.unravel_index(int(ranked.argmax()), ranked.shape)
    best = float(ncc[y, x])

    def sub(lo, mid, hi):
        d = lo - 2 * mid + hi
        return float(np.clip(0.5 * (lo - hi) / d, -0.5, 0.5)) if d < -1e-6 and min(lo, hi) > -1 else 0.0

    # how much better than the next best place: repeated or bland scenery fits in many places
    near = ranked.copy()
    for oy in range(-5, 6):
        near[(y + oy) % _FH, np.arange(x - 7, x + 8) % _FW] = -1
    margin = best - float(ncc.ravel()[int(near.argmax())])

    dx = x + sub(ncc[y, x - 1], best, ncc[y, (x + 1) % _FW])
    dy = y + sub(ncc[y - 1, x], best, ncc[(y + 1) % _FH, x])
    return dx - _FW if dx > W else dx, dy - _FH if dy > H else dy, best, margin


def _ramp(x: float, zero: float, one: float) -> float:
    return float(np.clip((x - zero) / (one - zero), 0.0, 1.0))


def camera_motion(frames: Sequence[np.ndarray], fps: float) -> list[tuple[float, float, Optional[tuple], float]]:
    """[(start, end, (vx, vy) in widths/s or None if unmatched, correlation)], repeated frames merged."""
    out, prev, prev_t, prev_s = [], None, 0.0, None
    for i, f in enumerate(frames):
        g, t = _prepare(f), i / fps
        if prev is not None and float((np.abs(g - prev) * _MASK).sum() / _MASK.sum()) < SAME:
            continue  # a repeated frame: the next real one carries the whole movement and time
        s = _spectra(g)
        if prev is not None:
            dx, dy, c, margin = _shift(prev_s, s)
            dt = t - prev_t
            # vertical is in widths too, so both axes share one unit
            out.append((prev_t, t, (dx / W / dt, dy / W / dt) if c >= SURE_MATCH or (c >= MIN_MATCH and margin >= MIN_LEAD) else None, c))
        prev, prev_t, prev_s = g, t, s
    return out


def score_flick(frames: Sequence[np.ndarray], fps: float, kill_at: Optional[float] = None) -> Flick:
    """frames: consecutive grayscale frames. kill_at: seconds from the first frame to the kill
    (default: the last frame)."""
    if len(frames) < 4 or fps <= 0:
        return Flick(why="too few frames")
    kill = (len(frames) - 1) / fps if kill_at is None else kill_at
    steps = camera_motion(frames, fps)
    speeds = [(b, None if v is None else math.hypot(*v)) for _, b, v, _ in steps]
    good = [i for i, s in enumerate(steps) if s[2] is not None]
    if not good:
        return Flick(why="picture can't be followed", speeds=speeds)
    best = Flick(why="camera barely moved", speeds=speeds)
    tried: set[int] = set()
    for peak in sorted(good, key=lambda i: -speeds[i][1])[:6]:  # the few fastest moments
        if peak in tried:
            continue
        f, used = _around(steps, speeds, peak, kill)
        tried |= used
        if f.score > best.score or best.speed == 0:
            f.speeds = speeds
            best = f
    return best


def _around(steps, speeds, peak: int, kill: float) -> tuple[Flick, set]:
    """Grow the turn around its fastest step, then judge it."""
    top = speeds[peak][1]
    if top < 0.3:
        return Flick(speed=top, why="camera barely moved"), {peak}
    ux, uy = steps[peak][2][0] / top, steps[peak][2][1] / top

    def along(i):  # speed in the direction of the turn
        return steps[i][2][0] * ux + steps[i][2][1] * uy

    def grow(d):
        i, last, gap = peak + d, peak, 0.0
        while 0 <= i < len(steps):
            if steps[i][2] is None:
                gap += steps[i][1] - steps[i][0]
                if gap > MAX_GAP:
                    break
            elif along(i) < 0.3 * top:
                break
            else:
                last, gap = i, 0.0
            i += d
        return last

    lo, hi = grow(-1), grow(1)
    ids = range(lo, hi + 1)
    seen = [i for i in ids if steps[i][2] is not None]
    dt = [steps[i][1] - steps[i][0] for i in seen]
    angle = sum(along(i) * d for i, d in zip(seen, dt))
    start, end = steps[lo][0], steps[hi][1]
    duration = end - start

    # the stop: average speed over the 0.1 s after the turn
    after = [speeds[i][1] for i in range(hi + 1, len(steps)) if steps[i][0] < end + 0.1 and speeds[i][1] is not None]
    stop = max(0.0, 1.0 - float(np.mean(after)) / top) if after else 0.0
    conf = float(np.mean([steps[i][3] for i in seen])) * len(seen) / len(ids)
    gap = kill - end

    parts = {
        "slow turn": _ramp(top, 0.8, 3.5),
        "small turn": _ramp(angle, 0.04, 0.22),
        "no clean stop": _ramp(stop, 0.35, 0.8),
        "long turn, more of a spin": 1 - _ramp(duration, 0.28, 0.60),
        "not right before the kill": 1 - _ramp(gap, 0.25, 0.55),
        "turned after the kill": 1 - _ramp(-gap, 0.05, 0.14),
        "only one frame of movement": 1.0 if len(seen) > 1 else _ramp(conf, 0.55, 0.75),
        "picture hard to follow": _ramp(conf, 0.40, 0.65),
        "spun around": 1 - _ramp(angle, 1.3, 1.9),
    }
    score = float(np.prod(list(parts.values()))) ** 0.5  # one bad part still zeroes it; several fair ones don't
    worst = min(parts, key=parts.get)
    return Flick(score, top, angle, stop, duration, gap, conf, worst if parts[worst] < 0.7 else "", []), set(ids)


def _kill_time(counts: list, first: int, fps: float, marker: float) -> float:
    """Find the frame where a new kill banner shows up; the marker alone is only good to about 0.1 s.
    counts: banners visible in each frame from frame `first` on (empty = go by the marker)."""
    rises = [(first + i) / fps - BANNER_LAG for i in range(1, len(counts) - 1)
             if min(counts[i], counts[i + 1]) > max(counts[max(0, i - 3):i])]
    expected = marker - MARKER_LAG
    near = [t for t in rises if abs(t - expected) < 0.3]
    return min(near, key=lambda t: abs(t - expected)) if near else expected


def score_clip(video, marker_from_end: float, bars=None, before: float = BEFORE, after: float = AFTER) -> Flick:
    """Score one kill of a recorded clip. marker_from_end: the sidecar's t_from_end (negative seconds).
    bars: a detect.KillBarCounter, to time the kill from the banner itself (better, a little slower)."""
    cap = cv2.VideoCapture(str(video))
    try:
        fps, n = cap.get(cv2.CAP_PROP_FPS), int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if fps <= 0 or n <= 0:
            return Flick(why="clip can't be read")
        marker = n / fps + marker_from_end
        first = max(0, int((marker - MARKER_LAG - 0.3 - before) * fps))
        last = min(n, int((marker - MARKER_LAG + 0.45 + after) * fps) + 1)
        cap.set(cv2.CAP_PROP_POS_FRAMES, first)
        frames, counts = [], []
        skip = int(before * fps)  # banners are only looked for near the marker
        for _ in range(last - first):
            ok, img = cap.read()
            if not ok:
                break
            frames.append(_prepare(img))
            if bars is not None and len(frames) > skip:
                h, w = img.shape[:2]
                x1, y1, x2, y2 = bars.region
                counts.append(bars.count(img[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)], w, h))
        kill = _kill_time(counts, first + skip, fps, marker)
        a = max(0, round((kill - before) * fps) - first)
        b = round((kill + after) * fps) - first + 1
        return score_flick(frames[a:b], fps, kill - (first + a) / fps)
    finally:
        cap.release()
