"""Another player's name that only partly looks like yours isn't yours: NOSE is not the HOST in GHOST."""
import cv2
import numpy as np
import pytest

from clipper import bots
from clipper.killfeed import KillFeed

REGION = [0.68, 0.03, 1.0, 0.40]
X0, Y0, X1, Y1 = 870, 21, 1280, 288  # REGION at 720p


def write(img, text, x, row, badge=False):
    """`text` in the game's letters on its panel; x is where it starts. Returns where it ends (720p)."""
    y = KillFeed.FIRST + KillFeed.PITCH * row - Y0
    sizes = [np.zeros((bots.TALL, 26), np.float32) if c == " " else bots._letters()[c] for c in text]
    s = 720 / 1080 / bots.UP
    ink = np.zeros((bots.TALL, sum(a.shape[1] - 2 * bots.PAD + 5 for a in sizes) + 40), np.float32)
    at = 10
    for a in sizes:
        spot = ink[:, at:at + a.shape[1]]
        spot[:] = np.maximum(spot, a)
        at += a.shape[1] - 2 * bots.PAD + 5
    ink = cv2.resize(ink, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    end = x + round((at - 5) * s)
    img[y - 3:y + 18, x - 6:end + 5] = (60, 35, 160)
    if badge:  # the multi-kill skull before a name
        img[y - 2:y + 14, x - 20:x - 5] = 235
    area = img[y + 2:y + 2 + ink.shape[0], x - 2:x - 2 + ink.shape[1]].astype(np.float32)
    img[y + 2:y + 2 + ink.shape[0], x - 2:x - 2 + ink.shape[1]] = area + (245 - area) * ink[:, :area.shape[1], None]
    return end


def screen(*lines):
    img = np.full((Y1 - Y0, X1 - X0, 3), (70, 60, 50), np.uint8)
    for row, (text, x, badge) in enumerate(lines):
        write(img, text, x, row, badge)
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


@pytest.fixture
def nose(tmp_path):
    img = np.zeros((Y1 - Y0, X1 - X0, 3), np.uint8)
    end = write(img, "NOSE", 100, 0)
    y = KillFeed.FIRST - Y0
    cv2.imwrite(str(tmp_path / "me.png"), cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)[y:y + 15, 96:end + 3])
    return KillFeed(tmp_path / "me.png", REGION)


def test_your_own_name_is_found(nose):
    for x in (60, 101, 150):
        assert nose.slots(screen(("NOSE", x, False)), 1280, 720) == [0]
    assert nose.slots(screen(("GHOST", 90, False), ("NOSE", 100, True)), 1280, 720) == [1]  # with the skull


@pytest.mark.parametrize("name", ["GHOST", "BIGGHOST", "PRIMNOSE", "XNOSE", "NOSEX", "NOSEMARY", "NOSES", "GHOSTS"])
def test_part_of_another_name_is_not_you(nose, name):
    assert nose.slots(screen((name, 100, False)), 1280, 720) == []


def test_a_name_that_only_looks_like_yours_needs_the_banner(nose):
    """HOST on its own: read far less clearly than NOSE ever is."""
    def play(score, banner):
        nose.lines, nose._last_t, nose._banners, n = [], None, [], 0
        for i in range(60):
            here = i >= 20
            nose._name_x, nose._name_y, nose._name_score = ({0: 100}, {0: 12}, {0: score}) if here else ({}, {}, {})
            n += len(nose.update([0] if here else [], int(banner and i == 21), i / 15))
        return n
    assert play(.73, False) == 0
    assert play(.9, False) == 1
    assert play(.73, True) == 1


@pytest.mark.parametrize("name", ["STANDARD BOT", "TANK BOT", "SNIPER BOT"])
def test_a_bot_that_falls_is_not_you(nose, name):
    """BOT looked enough like NOSE to count as a death, each time a training bot fell."""
    def last(text):  # ends where the feed ends, as every victim's name does
        img = np.full((Y1 - Y0, X1 - X0, 3), (70, 60, 50), np.uint8)
        end = write(img.copy(), text, 100, 0)
        write(img, text, 100 + 390 - end, 0)
        return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    nose.slots(last(name), 1280, 720)
    assert not nose._died
    nose.slots(last("NOSE"), 1280, 720)
    assert nose._died
