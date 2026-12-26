"""Ultimate kills and deaths, read from the kill feed. Also checked on nine real clips: 3 of 3 and 1 of 1."""
from pathlib import Path

import cv2
import numpy as np
import pytest

from clipper import stats, ultkill
from clipper.combo import ComboTracker
from clipper.killfeed import KillFeed, Line


def strip(disc: bool, h: int = 26):
    img = np.full((26, 260, 3), (60, 50, 40), np.uint8)
    cv2.putText(img, "NAME", (190, 18), cv2.FONT_HERSHEY_SIMPLEX, .5, (255, 255, 255), 2)
    if disc:
        cv2.circle(img, (110, 13), 12, (255, 255, 255), -1, cv2.LINE_AA)
        cv2.circle(img, (110, 13), 6, (40, 40, 40), -1)
    return cv2.resize(img, None, fx=h / 26, fy=h / 26)


@pytest.mark.parametrize("h", [26, 39])
def test_disc(h):
    assert ultkill.has_disc(strip(True, h)) and not ultkill.has_disc(strip(False, h))
    assert not ultkill.has_disc(np.full((h, 200, 3), 255, np.uint8))  # a white flash
    assert not ultkill.has_disc(np.zeros((3, 3, 3), np.uint8))


def test_needs_most_frames():
    def run(flags):
        ln = Line(0, 0, 0)
        return [ultkill.check(ln, strip(f)) for f in flags].count(True)
    assert run([True] * 15) == 1
    assert run([True] * 3 + [False] * 12) == 0


def test_death_counts_once_per_line():
    k = KillFeed(Path("missing.png"), [0.68, 0.03, 1.0, 0.40])
    word = np.full((15, 56), 120, np.uint8)
    cv2.putText(word, "PLAYER", (2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.42, 250, 1)
    k.name = word
    alive, dead = np.full((266, 410), 60, np.uint8), np.full((266, 410), 60, np.uint8)
    dead[26 - 21:41 - 21, 340:396] = word
    got, t = [], 0.0
    for img, secs in ((alive, 1), (dead, 7), (alive, 5), (dead, .1), (alive, 3), (dead, 7)):
        for _ in range(round(secs * 15)):
            assert k.slots(img, 1280, 720) == []  # never one of your own kills
            got.append(k.death(t))
            t += 1 / 15
    assert got.count(True) == 2


def test_clip_remembers_ultimate_kills():
    c = ComboTracker(dict(min_kills=2, window_seconds=8, min_headshots=0, min_score=0, kill_points=1,
                          headshot_bonus=1, post_roll_seconds=3, max_combo_seconds=30, cooldown_seconds=2))
    c.add_kill(1).ult = True
    c.add_kill(2)
    c.tick(2)
    assert c.tick(6).to_dict()["ult_kills"] == 1


def test_best_life(tmp_path):
    s = stats.Stats(tmp_path / "s.json")
    s.death("Ana", 4)
    s.death("Genji", 2)
    s.flush()
    s = stats.Stats(tmp_path / "s.json")
    assert s.total("deaths") == 2 and s.d["best_life"]["kills"] == 4 and s.d["best_life"]["hero"] == "Ana"
