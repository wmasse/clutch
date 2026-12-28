"""Is the game showing a replay? The Play of the Game and the kill cam play kills back, with their kill feed, so what's
on screen then happened before. Both have a title at the top left: "Play of the Match" in white with a hero in orange, or
"Eliminated by" in orange with a hero in white on a black bar. Only colours count, so the words can be in any language."""
from __future__ import annotations

import cv2
import numpy as np

from .coach import hud

TITLE, BAR = "title", "title_bar"
OFTEN, HOLD = 0.2, 0.8     # seconds: how often to look, and how long a title still counts once it can't be read
AFTER_DEATH = 20.0         # a kill cam can start any moment, so then every frame is looked at
# How long a title has to be there. In 14,000 looks at real play (Dec 2026) something passed for a Play of the Game's title
# for 0.4 s at most; the real one stays 9 to 11 s, and comes 2 s before the first kill in it.
SURE = {"play of the game": 0.7, "kill cam": 0.1}
PLAY, KILL_CAM = "play of the game", "kill cam"


def _region(box: tuple) -> list[float]:
    y1, y2, x1, x2 = box
    return [x1 / hud.W, y1 / hud.H, x2 / hud.W, y2 / hud.H]


REGIONS = {TITLE: _region(hud.KILLER), BAR: _region(hud.BAR)}


def _sized(img: np.ndarray, box: tuple) -> np.ndarray:
    y1, y2, x1, x2 = box
    size = (x2 - x1, y2 - y1)
    return img if img.shape[1::-1] == size else cv2.resize(img, size, interpolation=cv2.INTER_AREA)


def read(title: np.ndarray, bar: np.ndarray) -> str:
    """PLAY, KILL_CAM or ''. Watching a teammate after the kill cam is neither: what you see then is real."""
    strip = _sized(title, hud.KILLER)
    if hud.play_title(strip):
        return PLAY
    return KILL_CAM if hud.titled(strip, _sized(bar, hud.BAR))[1] is not None else ""


class ReplayWatcher:
    def __init__(self):
        self._next = self._until = float("-inf")
        self._last, self._now = "", ""
        self.since = 0.0  # when the title that shows now came up

    def due(self, t: float, death_at: float) -> bool:
        return t >= self._next or t - death_at <= AFTER_DEATH

    def update(self, crops: dict, t: float) -> str:
        """What's on screen, from this frame's pictures if it has them."""
        if TITLE in crops and BAR in crops:
            self._next = t + OFTEN
            seen = read(crops[TITLE], crops[BAR])
            if seen != self._last:
                self._last, self.since = seen, t
            if seen and t - self.since >= SURE[seen] - .01:
                self._now, self._until = seen, t + HOLD
        if t > self._until:
            self._now = ""
        return self._now
