"""How your aim moves on its way to a shot: one clean movement, one that goes too far and comes back, or one that
stops short and needs a second.

Before each shot the turning of your view is measured frame by frame (motion.py). Of the movements that led
to the shot the largest is the flick; what comes after it, until you fire, is the correction. A correction back the way you came means the
flick went too far, one further along means it stopped short. The place you fired at stands in for the target:
nothing here can see where the enemy was, so single shots say little and only the pattern over many counts.

A movement begins above START degrees a second and ends below STOP, after the method of Boudaoud, Spjut and Kim
(2022, arXiv 2203.12050). Their limits (8 and 4) are for exact mouse data; these fit 60 pictures a second.
"""
from __future__ import annotations

import math
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np

from . import hud, motion, scan as S
from .match import OPENING

BEFORE = .75              # seconds looked at before a shot
LEAST = .23               # and at least this much of it has to be followed without a break
NEAR = .2                 # the shot is looked for this close to where the first pass saw it
REST = .2                 # still for longer than this: what comes next is a new movement, not a correction
AMMO_BAND = 1280, 944, 640, 48  # x, y, width, height: the part of a 1080p picture with the magazine in it
START, STOP = 20.0, 9.0   # degrees a second
SHORTEST = .04            # seconds a movement has to last
SMALL = 2.0               # degrees: a smaller flick is only holding your aim
OFF = .45                 # degrees a correction has to have at least, and
OFF_SHARE = .07           # this share of the flick
MOST = 160                # shots measured in one video, spread over it

CLEAN, OVER, UNDER, HOLD, UNCLEAR = "clean", "over", "under", "hold", "unclear"


@dataclass
class Shot:
    t: float
    kind: str = UNCLEAR
    scoped: bool = False
    size: float = 0.0       # degrees of the flick
    off: float = 0.0        # degrees past the place you fired at (+) or short of it (-)
    top: float = 0.0        # fastest turn, degrees a second
    settle: float = 0.0     # seconds from the end of the flick to the shot
    fixes: int = 0          # movements after the flick
    side: float = 0.0       # share of the flick that was sideways, 0-1
    kill: bool = False
    hero: str = ""

    def to_dict(self) -> dict:
        return {k: round(v, 2) if isinstance(v, float) else v for k, v in asdict(self).items()}


def chosen(shots: list, kills: list[float] = ()) -> list[tuple[float, bool]]:
    """The shots worth measuring: scoped ones, and the first after a pause. In a burst there's no aiming in between."""
    out, last = [], -1e9
    for t, used, scoped in shots:
        if scoped and used >= 2 or t - last >= OPENING:
            out.append((t, scoped))
        last = t
    if len(out) > MOST:
        near = [s for s in out if any(-.2 <= k - s[0] <= .8 for k in kills)]
        rest = [s for s in out if s not in near]
        room = max(0, MOST - len(near))
        out = sorted(near + [rest[int(i * len(rest) / room)] for i in range(room)] if room else near[:MOST])
    return out


def _smooth(v: np.ndarray) -> np.ndarray:
    k = np.array([.25, .5, .25])
    p = np.pad(v, ((1, 1), (0, 0)), mode="edge")
    return np.stack([np.convolve(p[:, i], k, "valid") for i in (0, 1)], 1)


def judge(steps: list, fire: float) -> Shot:
    """steps: motion.Step for the time before the shot."""
    s = Shot(round(fire, 2))
    steps = [x for x in steps if x is not None and x.end <= fire + 1e-6]
    if len(steps) < 8:
        return s
    # back from the shot to where the picture was last lost: looking into the scope, a flash, a wall right in front
    first, lost = len(steps), 0
    for i in range(len(steps) - 1, -1, -1):
        lost = lost + 1 if steps[i].yaw is None else 0
        if lost > 2:
            break
        if not lost:
            first = i
    steps = steps[first:]
    if not steps or fire - steps[0].start < LEAST or fire - steps[-1].end > .04:
        return s
    if sum(x.yaw is None for x in steps) > .35 * len(steps):
        return s
    t = np.array([x.end for x in steps])
    dt = np.array([x.end - x.start for x in steps])
    good = np.array([x.yaw is not None for x in steps])
    v = np.array([(x.yaw / d, x.pitch / d) if x.yaw is not None else (0, 0) for x, d in zip(steps, dt)], float)
    for i in (0, 1):
        v[~good, i] = np.interp(t[~good], t[good], v[good, i])
    raw, v = v, _smooth(v)
    speed = np.hypot(*v.T)
    moves, i, n = [], 0, len(t)
    while i < n:
        if speed[i] < START:
            i += 1
            continue
        a = i
        while a > 0 and speed[a - 1] >= STOP and (not moves or a - 1 > moves[-1][1]):
            a -= 1
        way, b = v[i] / speed[i], i
        while b + 1 < n and speed[b + 1] >= STOP and float(v[b + 1] @ way) > -.2 * speed[b + 1]:
            b += 1
            way = v[a:b + 1].sum(0)
            way = way / max(1e-6, math.hypot(*way))
        if t[b] - t[a] + dt[a] >= SHORTEST:
            moves.append((a, b))
        i = b + 1
    span = lambda a, b: (raw[a:b + 1] * dt[a:b + 1, None]).sum(0)  # noqa: E731
    sizes = [math.hypot(*span(a, b)) for a, b in moves]
    if not moves or max(sizes) < SMALL:
        s.kind = HOLD
        return s
    # what led to this shot: the movements that follow each other without a rest, up to the shot
    first = len(moves) - 1
    if fire - float(t[moves[first][1]]) > REST:
        s.kind = HOLD
        return s
    while first and float(t[moves[first][0]] - dt[moves[first][0]] - t[moves[first - 1][1]]) <= REST:
        first -= 1
    moves, sizes = moves[first:], sizes[first:]
    if max(sizes) < SMALL:
        s.kind = HOLD
        return s
    k = int(np.argmax(sizes))
    a, b = moves[k]
    flick = span(a, b)
    s.size = sizes[k]
    way = flick / s.size
    s.top = float(speed[a:b + 1].max())
    s.settle = max(0.0, fire - float(t[b]))
    s.fixes = len(moves) - 1 - k
    s.side = abs(float(way[0]))
    if b == n - 1 and speed[b] > 60:
        s.kind = CLEAN  # fired within the movement: nothing to correct
        return s
    # only corrections count, not the slow drift of following someone
    later = sum((span(x, y) for x, y in moves[k + 1:]), np.zeros(2))
    s.off = -float(later @ way)
    limit = max(OFF, OFF_SHARE * s.size)
    s.kind = OVER if s.off > limit else UNDER if s.off < -limit else CLEAN
    return s


def measure(video: Path, shots: list[tuple[float, bool]], fps: float, kills: list[float] = (),
            hero_at: Callable[[float], str] = lambda t: "", fov: float = motion.FOV,
            progress: Callable[[float], None] = lambda p: None, stop: Callable[[], bool] = lambda: False) -> list[Shot]:
    """Shots close together are read in one go."""
    runs: list[list] = []
    for t, scoped in shots:
        a, b = max(0.0, t - NEAR - BEFORE - .05), t + NEAR + .03
        if runs and a <= runs[-1][1] + .6 and b - runs[-1][0] < 12:
            runs[-1][1] = b
            runs[-1][2].append((t, scoped))
        else:
            runs.append([a, b, [(t, scoped)]])
    out: list[Shot] = []

    def one(run):
        S.GO.wait()
        if stop():
            raise S.Stopped
        return _follow(video, run[0], run[1] - run[0], fps, fov, max(1, S.THREADS // 2))

    pool = ThreadPoolExecutor(2)
    for n, ((_, _, some), (steps, shown)) in enumerate(zip(runs, pool.map(one, runs))):
        for t, scoped in some:
            fire = fired(shown, t)
            s = Shot(round(t, 2))
            if fire:  # what came before the last shot was for that one
                since = max(fire - BEFORE, before(shown, fire))
                s = judge([x for x in steps if x.start >= since - .02], fire)
            s.scoped, s.hero = scoped, hero_at(t)
            s.kill = any(-.25 <= k - t <= .7 for k in kills)
            out.append(s)
        progress((n + 1) / len(runs))
    pool.shutdown()
    return out


def fired(shown: list[tuple[float, int]], about: float) -> Optional[float]:
    """The last picture before the magazine went down, near a time that was only read 10 times a second. The new
    number, the flash and the empty charge of a sniper rifle all come with the very next one."""
    best, last = None, None
    for t, n in shown:
        if last is not None and n < last[1] and abs(t - about) <= NEAR and t - last[0] < .1:
            if best is None or abs(t - about - .05) < abs(best[1] - about - .05):  # the first pass is a bit early
                best = last[0], t
        last = t, n
    return best[0] if best else None


def before(shown: list[tuple[float, int]], fire: float) -> float:
    """When the shot before this one was fired, as far as these pictures go back."""
    return max((t for (_, a), (t, b) in zip(shown, shown[1:]) if b < a and t <= fire - .03), default=-1e9)


def _follow(video: Path, start: float, seconds: float, fps: float, fov: float, threads: int = 0) -> tuple[list, list]:
    """(frame-to-frame turns, [(time, shots left in the magazine)]). Looking into or out of a scope changes the picture's size: not followed then."""
    x, y, w, h = AMMO_BAND
    band = (hud.AMMO[0] - y, hud.AMMO[1] - y, hud.AMMO[2] - x, hud.AMMO[3] - x)
    chain = (f"scale={hud.W}:{hud.H},split[a][b];[a]scale={motion.W}:{motion.H}:flags=area[a];"
             f"[b]crop={w}:{h}:{x}:{y}[b];[a][b]vstack")
    grays, shown = [], []
    for i, img in enumerate(S.frames(video, (motion.W, motion.H + h), start=start, seconds=seconds, threads=threads,
                                     chain=chain)):
        grays.append(cv2.cvtColor(img[:motion.H], cv2.COLOR_BGR2GRAY))
        n = hud.ammo_in(img[motion.H:][band[0]:band[1], band[2]:band[3]])
        if n is not None:
            shown.append((start + i / fps, n))
    lens = [motion.scoped(g) for g in grays]
    for i in range(1, len(lens) - 1):
        if lens[i - 1] == lens[i + 1] != lens[i]:
            lens[i] = lens[i - 1]
    before, after = round(.05 * fps), round(.05 * fps)
    lost = [any(lens[j] != lens[j - 1] for j in range(max(1, i - after), min(len(lens), i + before + 1)))
            for i in range(len(lens))]
    follow, steps = motion.Follower(fov), []
    for i, gray in enumerate(grays):
        S.GO.wait()
        t = start + i / fps
        if lost[i] or i == 0 or lost[i - 1]:
            follow.reset(motion.SCOPED_FOV if lens[i] else fov, lens[i])
            if i:
                steps.append(motion.Step(t - 1 / fps, t, None, None, 0.0))
        if not lost[i] and (step := follow.feed(gray, t)):
            steps.append(step)
    return steps, shown


# ---- what many shots say together -----------------------------------------
def _middle(v: list[float]) -> Optional[float]:
    return round(float(np.median(v)), 2) if v else None


def spread(hits: int, n: int) -> tuple[float, float]:
    """95 % range of a share (Wilson)."""
    if not n:
        return 0.0, 1.0
    z, p = 1.96, hits / n
    mid, half = p + z * z / 2 / n, z * math.sqrt(p * (1 - p) / n + z * z / 4 / n / n)
    return (mid - half) / (1 + z * z / n), (mid + half) / (1 + z * z / n)


def summary(shots: list[dict]) -> dict:
    """Numbers over many shots (as dicts). Flicks only: holding your aim still says nothing about sensitivity."""
    flicks = [s for s in shots if s["kind"] in (CLEAN, OVER, UNDER)]
    n = len(flicks)
    kinds = Counter(s["kind"] for s in flicks)
    out = {"shots": len(shots), "flicks": n, "held": sum(s["kind"] == HOLD for s in shots),
           "over": kinds[OVER], "under": kinds[UNDER], "clean": kinds[CLEAN]}
    if not n:
        return out
    fixed = [s for s in flicks if s["kind"] != CLEAN]
    out.update(size=_middle([s["size"] for s in flicks]), top=_middle([s["top"] for s in flicks]),
               settle=_middle([s["settle"] for s in flicks]),
               settle_clean=_middle([s["settle"] for s in flicks if s["kind"] == CLEAN]),
               settle_fixed=_middle([s["settle"] for s in fixed]),
               over_by=_middle([s["off"] / s["size"] for s in flicks if s["kind"] == OVER]),
               under_by=_middle([-s["off"] / s["size"] for s in flicks if s["kind"] == UNDER]),
               fixes=round(float(np.mean([s["fixes"] for s in flicks])), 2))
    return out
