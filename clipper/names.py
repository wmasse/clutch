"""The names of all your accounts, and which of them you're playing on now.

player_name.png is the name in use. names/ has every name you've confirmed, that one too. When your kill banner shows
while the name in use hasn't been in the kill feed for a while, the other names are looked for there. The one that's
found becomes the name in use, in time for that same kill to count.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from .detect import imread, whole_png
from .killfeed import KillFeed
from .namefind import SAME, alike
from .settings import write_bytes

CURRENT, FOLDER = "player_name.png", "names"


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        return b""


def known(data: Path) -> list[Path]:
    """Every name you've confirmed, the one in use first."""
    now = _read(data / CURRENT)
    rest = [p for p in sorted((data / FOLDER).glob("*.png")) if whole_png(p) and _read(p) != now]
    return ([data / CURRENT] if now else []) + rest


def _keep(data: Path, picture: bytes) -> None:
    path = data / FOLDER / f"{hashlib.sha256(picture).hexdigest()[:12]}.png"
    if _read(path) != picture:
        write_bytes(path, picture)


def add(data: Path, img: np.ndarray) -> None:
    """You confirmed this name: it's the one in use now. The others are kept. OSError if it can't be saved."""
    ok, png = cv2.imencode(".png", img)
    if not ok:
        raise OSError("the picture couldn't be made")
    now = _read(data / CURRENT)
    if now:
        _keep(data, now)
    _keep(data, png.tobytes())
    write_bytes(data / CURRENT, png.tobytes())
    for p in known(data)[1:]:  # an older picture of the same name
        old = imread(p, cv2.IMREAD_GRAYSCALE)
        if old is not None and alike(old, img) >= SAME:
            p.unlink(missing_ok=True)


def use(data: Path, path: Path) -> bool:
    """Make a known name the one in use. False if it isn't there any more. OSError if it can't be saved."""
    new, now = _read(path), _read(data / CURRENT)
    if not new:
        return False
    if now:
        _keep(data, now)
    _keep(data, new)
    write_bytes(data / CURRENT, new)
    return True


def forget(data: Path, path: Path) -> None:
    """Drop a name. If it was the one in use, the next one takes its place. OSError if it can't be done."""
    gone = _read(path)
    for p in (data / FOLDER).glob("*.png"):
        if _read(p) == gone:
            p.unlink(missing_ok=True)
    if _read(data / CURRENT) == gone:
        rest = known(data)[1:]
        if rest:
            write_bytes(data / CURRENT, _read(rest[0]))
        else:
            (data / CURRENT).unlink(missing_ok=True)


class Accounts:
    """Notices in the kill feed that you're playing on another account."""
    QUIET = 60.0      # the name in use has to be out of the feed this long: someone else may be playing on the other
    LOOKS = 3         # frames in a row the other name has to be there
    SURE = 0.78       # and this clearly: stricter than for a name that's already in use

    def __init__(self, data: Path, region):
        self.seen = float("-inf")     # when the name in use was last in the feed, as the killer or the victim
        self._banner = float("-inf")
        self._others: list[tuple[Path, KillFeed]] = []
        self._looks: dict[Path, int] = {}
        for p in known(data)[1:]:
            k = KillFeed(p, region)
            k.MIN_SCORE = self.SURE
            if k.ready:
                self._others.append((p, k))

    def look(self, feed: KillFeed, gray: np.ndarray, w: int, h: int, banners: int, t: float
             ) -> Optional[tuple[Path, KillFeed]]:
        """Every frame, after feed.slots(). The other name you turn out to be playing under, or None."""
        if banners:
            self._banner = t
        if feed.in_sight:
            self.seen = t
        if not self._others or t - self._banner > KillFeed.PAIR or t - self.seen < self.QUIET:
            self._looks.clear()
            return None
        for path, other in self._others:
            self._looks[path] = self._looks.get(path, 0) + 1 if other.slots(gray, w, h) else 0
        best = max(self._others, key=lambda o: self._looks[o[0]])
        return best if self._looks[best[0]] >= self.LOOKS else None

    def reload(self, data: Path, region, t: float) -> None:
        """Another name is in use now: from here on the previous one is one of the others."""
        self.__init__(data, region)
        self.seen = t
