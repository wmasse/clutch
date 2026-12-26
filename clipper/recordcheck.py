"""Is OBS really recording the game? Looks at a tiny picture of what OBS sees, and at its dropped frames.

Runs every 15 s while you play. One black or still picture proves nothing (loading screens are dark, menus
stand still), so it only speaks up when that lasts.
"""
from __future__ import annotations

from typing import Optional

import numpy as np

BLACK_CHECKS = 4      # 45 s of black
FROZEN_CHECKS = 7     # 90 s without the smallest change
LAG_CHECKS = 4        # a minute of dropping frames
LAG_SHARE = 0.05

BLACK = ("OBS is recording a black picture, so your clips would be black. In OBS, check that the Overwatch "
         "source shows the game.")
FROZEN = "OBS's picture is frozen, so your clips would be a still image. Restart OBS to fix it."


class RecordCheck:
    def __init__(self):
        self.reset()

    def reset(self) -> None:
        """You left the game: whatever comes next is a fresh start."""
        self._before: Optional[np.ndarray] = None
        self._black = self._still = self._lag = 0
        self._frames: Optional[tuple[int, int]] = None
        self.good = False  # the last look saw a real picture that had moved, and no dropped frames to speak of

    def look(self, gray: Optional[np.ndarray], skipped: int, total: int) -> str:
        """'' if all is well, else what's wrong."""
        share, moved = 0.0, False
        if self._frames and total > self._frames[1] and skipped >= self._frames[0]:
            share = (skipped - self._frames[0]) / (total - self._frames[1])
        self._frames = (skipped, total)
        self._lag = self._lag + 1 if share >= LAG_SHARE else 0
        if gray is not None:
            small = gray.astype(np.int16)
            black = small.mean() < 6 and small.std() < 3
            still = self._before is not None and self._before.shape == small.shape and not (
                np.abs(small - self._before) > 2).any()
            self._black = self._black + 1 if black else 0
            self._still = self._still + 1 if still and not black else 0
            moved = self._before is not None and not still and not black
            self._before = small
        self.good = moved and not self._lag
        if self._black >= BLACK_CHECKS:
            return BLACK
        if self._still >= FROZEN_CHECKS - 1:
            return FROZEN
        if self._lag >= LAG_CHECKS:
            return ("OBS can't keep up and is skipping frames, so clips will stutter. Lower the game's graphics "
                    "or close other programs.")
        return ""
