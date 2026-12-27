"""Other enemy colours and colour-blind filters: kills, headshots, turrets and exact kill frames still work."""
import cv2
import numpy as np
import pytest

from clipper import devicekill, headshot
from clipper.detect import TAUGHT_HEADSHOT, KillBarCounter, crop
from clipper.maker import kills

W, H = 1920, 1080
REGION = [0.36, 0.50, 0.64, 0.88]
# BGR as they show on a banner. The game's exact colours aren't published, so this goes round the whole circle.
COLOURS = {"red": (66, 35, 196), "orange": (20, 110, 200), "yellow": (20, 190, 205), "lime": (20, 205, 130),
           "green": (60, 190, 30), "cyan": (205, 190, 20), "azure": (205, 120, 20), "blue": (200, 60, 40),
           "purple": (200, 40, 120), "magenta": (190, 30, 200), "pale yellow": (120, 195, 205),
           "pale blue": (205, 170, 120)}


def screen(colour, bars=1):
    img = np.random.default_rng(0).integers(30, 90, (H, W, 3), dtype=np.uint8)
    skull = cv2.resize(KillBarCounter().skull, None, fx=1.5, fy=1.5, interpolation=cv2.INTER_CUBIC)
    white = np.clip((skull.astype(np.float32) - 85) / 150, 0, 1)[..., None]
    for i in range(bars):
        x, y = W // 2 - 110, 760 + 33 * i
        cv2.rectangle(img, (x, y), (x + 220, y + 30), colour, -1)
        cv2.putText(img, "SOMEBODY", (x + 45, y + 20), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1)
        spot = img[y + 1:y + 1 + skull.shape[0], x + 6:x + 6 + skull.shape[1]]
        spot[:] = (spot * (1 - white) + 255 * white).astype(np.uint8)
    return crop(img, REGION)


@pytest.mark.parametrize("name", COLOURS)
def test_banners_count_in_any_colour(name):
    k = KillBarCounter()
    seen = [k.count(screen(COLOURS[name]), W, H) for _ in range(15)]  # a banner is up for 40 frames
    assert seen[-1] == 1 and seen.index(1) <= 4
    assert k.count(screen(COLOURS[name], 3), W, H) == 3 and k.count(screen(COLOURS[name], 0), W, H) == 0
    assert k.other == (name != "red")


def test_red_players_keep_the_strict_rule():
    k = KillBarCounter()
    for _ in range(40):
        assert k.count(screen(COLOURS["red"]), W, H) == 1
    # a banner with something bright behind it for a moment doesn't change anything
    assert [k.count(screen(COLOURS["cyan"]), W, H) for _ in range(4)] == [0] * 4 and not k.other


def test_changing_the_colour_in_the_middle_of_an_evening():
    k = KillBarCounter()
    for _ in range(200):
        k.count(screen(COLOURS["red"]), W, H)
    seen = [k.count(screen(COLOURS["yellow"]), W, H) for _ in range(40)]
    assert seen[-1] == 1
    for _ in range(100):
        assert k.count(screen(COLOURS["red"]), W, H) == 1


def feed_line(mark=None, yours=(240, 240, 20), theirs=(60, 20, 235), tall=23, size=48):
    """A kill-feed line right of your name, drawn at 1080p: portrait, bar, mark, arrow, bar, victim."""
    img = np.full((48, 330, 3), (60, 45, 40), np.uint8)
    y0 = 24 - round(tall * .75)
    y1 = y0 + round(tall * 1.5)
    img[y0:y1, :60] = np.array(yours) // 2
    img[y0:y1, 60:64] = yours
    if mark is not None:
        a = np.clip((cv2.imread(str(TAUGHT_HEADSHOT), 0)[:, 5:23].astype(np.float32) - 23) / 67, 0, 1)[..., None]
        spot = img[11:36, 67:85]
        spot[:] = (spot * (1 - a) + np.array(mark) * a).astype(np.uint8)
    cv2.polylines(img, [np.array([(91, 17), (98, 24), (91, 31)])], False, (240, 240, 240), 3)
    img[y0:y1, 112:116] = theirs
    img[y0:y1, 116:300] = np.array(theirs) // 2 + 20
    cv2.putText(img, "VICTIM", (170, 31), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
    return cv2.resize(img, None, fx=size / 48, fy=size / 48, interpolation=cv2.INTER_AREA)


@pytest.mark.parametrize("name", COLOURS)
def test_headshot_mark_in_any_colour(name):
    for size in (48, 64):
        assert headshot.on_line(feed_line(COLOURS[name], size=size))
    assert not headshot.on_line(feed_line())
    assert not headshot.on_line(feed_line((255, 255, 255)))  # an ability's icon is white
    assert not headshot.on_line(np.zeros((48, 10, 3), np.uint8))


@pytest.mark.parametrize("yours,theirs", [((240, 240, 20), (60, 20, 235)), ((240, 80, 30), (20, 230, 240)),
                                          ((40, 230, 60), (230, 40, 240)), ((20, 230, 240), (240, 110, 30))])
def test_turret_lines_in_any_colours(yours, theirs):
    assert devicekill.is_small(feed_line(yours=yours, theirs=theirs, tall=15))
    assert not devicekill.is_small(feed_line(yours=yours, theirs=theirs, tall=23))


@pytest.mark.parametrize("colour", [(60, 40, 235), (30, 230, 240), (240, 160, 20), (230, 40, 230)])
def test_exact_kill_frames_in_any_colour(tmp_path, monkeypatch, colour):
    at, n = (40, 100), 150
    share = np.zeros(n)
    for f in at:
        share[f - 1:f + 7] = kills.SHAPE

    class Video:
        def __init__(self, _path): self.i = -1
        def grab(self): self.i += 1; return self.i < n
        def release(self): pass

        def retrieve(self):
            img = np.full((720, 1280, 3), 50, np.uint8)
            img[326:326 + round(68 * share[self.i]), 606:674] = colour
            return True, img

    monkeypatch.setattr(kills.cv2, "VideoCapture", Video)
    d = dict(path="x", fps=30, n=n, w=1280, h=720, marks=[])
    assert [f for f, _, exact in kills.find_kills(d) if exact] == list(at)
    d["marks"] = [(f / 30 + kills.LAG, False) for f in at]
    assert kills.find_kills(d) == [(f, False, True) for f in at]
