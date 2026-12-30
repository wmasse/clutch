"""Goes through a recording once and writes down what your display showed, ten times a second."""
from __future__ import annotations

import os
import re
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, Optional

import cv2
import numpy as np

from . import hud, motion, place
from ..editing import ffmpeg_exe

RATE = 10                 # looks per second
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
IDLE = getattr(subprocess, "IDLE_PRIORITY_CLASS", 0)


GO = threading.Event()   # cleared while you play: the review waits between two pictures, and so does ffmpeg
GO.set()


class Stopped(Exception):
    """The caller asked to stop: you started playing, or closed CLUTCH."""


class CantRead(Exception):
    """This video can't be analysed; the message says why, in words for the user."""


@dataclass
class About:
    width: int
    height: int
    fps: float
    seconds: float


@dataclass
class Track:
    """What the display showed. All lists are as long as `t`; None where it couldn't be read."""
    t: list = field(default_factory=list)
    us: list = field(default_factory=list)
    them: list = field(default_factory=list)
    hp: list = field(default_factory=list)
    hp_max: list = field(default_factory=list)
    ult: list = field(default_factory=list)
    slots: list = field(default_factory=list)
    ammo: list = field(default_factory=list)
    scoped: list = field(default_factory=list)
    dead: list = field(default_factory=list)      # the kill cam or someone else's view shows
    replay: list = field(default_factory=list)    # it's the game's own replay: Play of the Game
    scenes: list = field(default_factory=list)    # [(t, features)] of the seconds before each death, see place.py
    overtime: list = field(default_factory=list)  # the word OVERTIME is on screen
    hits: list = field(default_factory=list)      # where you were being hit from: [degrees], 0 ahead, 90 right
    killers: list = field(default_factory=list)   # [(time, picture of the hero's name)]


def about(video: Path) -> About:
    r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(video)], stderr=subprocess.PIPE,
                       stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, timeout=60)
    text = r.stderr.decode("utf-8", "replace")
    line = next((ln for ln in text.splitlines() if "Video:" in ln), "")
    size, fps = re.search(r"\b(\d{3,5})x(\d{3,5})\b", line), re.search(r"([\d.]+) (?:fps|tbr)", line)
    if not size:
        raise CantRead("This video can't be opened.")
    d = re.search(r"Duration: (\d+):(\d+):([\d.]+)", text)
    secs = int(d[1]) * 3600 + int(d[2]) * 60 + float(d[3]) if d else 0.0
    return About(int(size[1]), int(size[2]), float(fps[1]) if fps else 60.0, secs)


def check(a: About) -> None:
    if abs(a.width / a.height - 16 / 9) > .02:
        raise CantRead("Only recordings in the usual wide shape (16:9) can be analysed for now.")
    if a.height < 720:
        raise CantRead("The picture is too small to read your display: record in 1080p, or 720p at least.")


# only runs when you're not in the game, and at the lowest priority; still not more than a third of the processor
THREADS = max(1, min(6, (os.cpu_count() or 4) // 3))


def frames(video: Path, size: tuple[int, int], rate: Optional[float] = None, start: float = 0.0,
           seconds: float = 0.0, gray: bool = False, threads: int = 0, chain: str = "") -> Iterator[np.ndarray]:
    """Consecutive pictures. ffmpeg runs with the lowest priority, so it only gets time nobody else wants.
    chain: ffmpeg filters to use instead of just making the picture this size."""
    w, h = size
    cmd = [ffmpeg_exe(), "-v", "error", "-threads", str(threads or THREADS)]
    cmd += ["-ss", f"{start:.3f}"] if start > 0 else []
    cmd += ["-i", str(video)] + (["-t", f"{seconds:.3f}"] if seconds else [])
    filters = ([f"fps={rate:g}"] if rate else []) + [chain or f"scale={w}:{h}:flags=area"]
    cmd += ["-an", "-sn", "-vf", ",".join(filters), "-f", "rawvideo", "-pix_fmt", "gray" if gray else "bgr24", "-"]
    n = w * h * (1 if gray else 3)
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                         creationflags=NO_WINDOW | IDLE, bufsize=0)
    try:
        while True:
            buf = bytearray(n)
            view, got = memoryview(buf), 0
            while got < n and (k := p.stdout.readinto(view[got:])):
                got += k
            if got < n:
                return
            GO.wait()
            yield np.frombuffer(buf, np.uint8).reshape((h, w) if gray else (h, w, 3))
    finally:
        p.kill()
        p.stdout.close()
        p.wait()


def look(img: np.ndarray, t: float, track: Track, full: bool, memory: place.Memory) -> None:
    dead, name = hud.deathcam(img)
    if name is not None and (not track.killers or t - track.killers[-1][0] > 2 or len(track.killers) % 2):
        # two pictures of each: the first can still be fading in
        track.killers.append((t, name))
    seen = hud.Look(t) if dead or not full else hud.read(img, t)
    track.t.append(t)
    track.us.append(seen.us)
    track.them.append(seen.them)
    track.hp.append(seen.hp if seen.playing else None)
    track.hp_max.append(seen.hp_max if seen.playing else None)
    track.ult.append(seen.ult if seen.playing else None)
    track.slots.append(seen.slots if seen.playing else None)
    track.dead.append(dead)
    track.replay.append(hud.replay(img))
    track.ammo.append(None if dead else hud.ammo(img))
    track.overtime.append(hud.overtime(img))
    track.hits.append([] if dead else hud.hits(img))
    track.scoped.append(not dead and motion.scoped(cv2.cvtColor(img[::3, ::3], cv2.COLOR_BGR2GRAY)))
    memory.look(img, t, track.scoped[-1], dead)


def scan(video: Path, info: About, progress: Callable[[float], None] = lambda p: None,
         stop: Callable[[], bool] = lambda: False, also: Optional[Callable] = None) -> Track:
    """also(frame, time) sees every picture too (for finding kills when CLUTCH didn't note them live)."""
    track, memory = Track(), place.Memory()
    track.scenes = memory.scenes
    for i, img in enumerate(frames(video, (hud.W, hud.H), RATE)):
        if stop():
            raise Stopped
        t = i / RATE
        look(img, t, track, i % 2 == 0, memory)
        if also:
            also(img, t)
        if i % 20 == 0 and info.seconds:
            progress(min(1.0, t / info.seconds))
    return track


# ---- making sense of single looks -----------------------------------------
def steady(times: list, values: list, hold: float, times_seen: int = 2) -> list:
    """The same list with values that showed up only once taken out, and short gaps filled with the last one."""
    seen = [(i, v) for i, v in enumerate(values) if v is not None]
    sure = {}
    for k, (i, v) in enumerate(seen):
        near = [w for j, w in seen[max(0, k - times_seen + 1):k + times_seen] if abs(times[j] - times[i]) <= 1.5]
        if near.count(v) >= times_seen:
            sure[i] = v
    out, last, at = [], None, -1e9
    for i, t in enumerate(times):
        if i in sure:
            last, at = sure[i], t
        out.append(last if t - at <= hold else None)
    return out
