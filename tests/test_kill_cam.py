"""The kill cam shows your own last kills again, as your killer saw them: they are not new ones."""
import cv2
import numpy as np
import pytest
from pathlib import Path

from clipper.killfeed import KillFeed

BLUE, RED = (190, 150, 20), (70, 30, 190)   # BGR: your side and theirs
REGION = [0.6, 0.0, 0.4, 0.3]


def screen(*lines):
    """lines: (row, killer, victim, killer's colour), newest on top."""
    img = np.full((720, 1280, 3), 40, np.uint8)
    for row, killer, victim, color in lines:
        y = 26 + 28 * row
        cv2.rectangle(img, (930, y - 4), (1080, y + 16), color, -1)
        cv2.rectangle(img, (1110, y - 4), (1272, y + 16), RED if color == BLUE else BLUE, -1)
        cv2.putText(img, killer, (940, y + 11), cv2.FONT_HERSHEY_DUPLEX, .5, (255, 255, 255), 1, cv2.LINE_AA)
        w = cv2.getTextSize(victim, cv2.FONT_HERSHEY_DUPLEX, .5, 1)[0][0]
        cv2.putText(img, victim, (1262 - w, y + 11), cv2.FONT_HERSHEY_DUPLEX, .5, (255, 255, 255), 1, cv2.LINE_AA)
    return img


@pytest.fixture
def feed(tmp_path):
    img = cv2.cvtColor(screen((0, "NOSE", "BOTTLE", BLUE)), cv2.COLOR_BGR2GRAY)
    w = cv2.getTextSize("NOSE", cv2.FONT_HERSHEY_DUPLEX, .5, 1)[0][0]
    cv2.imwrite(str(tmp_path / "name.png"), img[24:41, 937:943 + w])
    return KillFeed(Path(tmp_path / "name.png"), REGION)


def play(feed, picture, start, seconds, banner=False):
    x, h = round(REGION[0] * 1280), round(REGION[3] * 720)
    crop, new = picture[:h, x:], []
    for i in range(round(seconds * 15)):
        t = start + i / 15
        slots = feed.slots(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), 1280, 720)
        new += feed.update(slots, int(banner and i == 1), t, crop, 720)
        feed.death(t)
    return len(new)


def test_your_kills_in_the_kill_cam_are_not_counted_again(feed):
    assert play(feed, screen(), 0, 1) == 0
    assert play(feed, screen((0, "NOSE", "BOTTLE", BLUE)), 1, 3, banner=True) == 1
    assert play(feed, screen((0, "BOTTLE", "NOSE", RED)), 10, 2) == 0         # you died
    assert play(feed, screen((0, "NOSE", "BOTTLE", RED)), 14, 3, banner=True) == 0  # what your killer saw


def test_a_real_kill_soon_after_you_died_counts(feed):
    play(feed, screen(), 0, 1)
    assert play(feed, screen((0, "NOSE", "BOTTLE", BLUE)), 1, 3, banner=True) == 1
    play(feed, screen((0, "BOTTLE", "NOSE", RED)), 10, 2)
    assert play(feed, screen((0, "NOSE", "KETTLE", BLUE)), 21, 3, banner=True) == 1


def test_the_other_team_can_be_any_colour(feed):
    global RED, BLUE
    old, (BLUE, RED) = (BLUE, RED), ((40, 170, 60), (180, 40, 160))
    try:
        play(feed, screen(), 0, 1)
        assert play(feed, screen((0, "NOSE", "BOTTLE", BLUE)), 1, 3, banner=True) == 1
        play(feed, screen((0, "BOTTLE", "NOSE", RED)), 10, 2)
        assert play(feed, screen((0, "NOSE", "BOTTLE", RED)), 14, 3, banner=True) == 0
    finally:
        BLUE, RED = old
