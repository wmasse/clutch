"""Final blows: a banner only counts with a new kill-feed line that has your name on the left."""
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from clipper.killfeed import KillFeed  # noqa: E402

REGION = [0.68, 0.03, 1.0, 0.40]


def feed():
    return KillFeed(Path("missing.png"), REGION)


def play(k, frames):
    """frames: (t, slots, new banners). Returns the time of each final blow."""
    return [t for t, s, b in frames for _ in k.update(s, b, t)]


def steady(t0, t1, slots):
    return [(t0 + i / 15, slots, 0) for i in range(int((t1 - t0) * 15))]


def test_two_kills_count_twice():
    f = steady(0, 1, []) + [(1.0, [], 1)] + steady(1.1, 2, [0]) + [(2.0, [1], 1)] + steady(2.1, 5, [0, 1])
    assert len(play(feed(), f)) == 2


def test_assist_does_not_count():
    # banner shows, but the new line is a teammate's: yours (from before) just moves down
    f = [(0.0, [], 1)] + steady(0.1, 2, [0]) + [(2.0, [0], 1)] + steady(2.1, 5, [1])
    assert len(play(feed(), f)) == 1


def test_kill_cam_banner_does_not_count():
    assert play(feed(), steady(0, 1, []) + [(1.0, [], 1)] + steady(1.1, 4, [])) == []


def test_line_hidden_by_a_flash_is_not_new():
    f = [(0.0, [], 1)] + steady(0.1, 1, [0]) + steady(1, 1.8, []) + [(1.8, [0], 1)] + steady(1.9, 4, [0])
    assert len(play(feed(), f)) == 1


def test_kill_after_old_line_faded():
    f = [(0.0, [], 1)] + steady(0.1, 7.8, [0]) + steady(7.8, 8.3, []) + [(8.3, [], 1)] + steady(8.4, 10, [0])
    assert len(play(feed(), f)) == 2


def test_kill_right_as_an_old_line_fades():
    f = [(0.0, [], 1)] + steady(0.1, 1, [0]) + [(1.0, [1], 1)] + steady(1.1, 7.7, [0, 1])
    f += steady(7.7, 7.9, [0]) + steady(7.9, 8.1, [1]) + [(8.1, [1], 1)] + steady(8.2, 8.7, [0, 1]) + steady(8.7, 10, [0])
    assert len(play(feed(), f)) == 3


def test_lines_blurred_while_sliding():
    f = [(0.0, [], 1)] + steady(0.1, 2, [0]) + [(2.0, [1], 1)] + steady(2.1, 7.1, [0, 1])
    f += [(7.1, [], 1)] + steady(7.2, 7.4, [1, 2]) + steady(7.4, 9, [0, 1])
    assert len(play(feed(), f)) == 3


def test_headshot_mark_must_be_beside_your_name():
    k = feed()
    k.name, k._name_x = np.zeros((15, 56), np.uint8), {0: 138}
    assert k.mark_slot(138 + 56 + 40, 6, 720) == 0
    assert k.mark_slot(388, 6, 720) == -1 and k.mark_slot(234, 34, 720) == -1


def test_name_on_killer_side_only():
    for w, h in ((1280, 720), (1920, 1080)):
        s = h / 720
        img = np.full((h, w), 60, np.uint8)
        word = np.full((15, 56), 120, np.uint8)
        cv2.putText(word, "PLAYER", (2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.42, 250, 1)
        big = cv2.resize(word, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC)
        for x, y in ((1008, 26), (1194, 54), (1040, 82)):  # killer, victim, killer
            img[int(y * s):int(y * s) + big.shape[0], int(x * s):int(x * s) + big.shape[1]] = big
        k = feed()
        k.name = word
        crop = img[int(.03 * h):int(.40 * h), int(.68 * w):w]
        assert k.slots(crop, w, h) == [0, 2]