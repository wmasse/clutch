"""The Play of the Game and kill cams play kills back. They must not be clipped again. All pictures are drawn."""
import numpy as np

from clipper import replayed as R
from clipper.coach import hud
from clipper.combo import ComboTracker
from clipper.settings import DEFAULTS
from test_names import Game, pc, two  # noqa: F401  (two: your name is known)

ORANGE, WHITE, GREY = (20, 130, 235), (240, 240, 240), (90, 90, 90)


def title(first, then, bar=0):
    """Text is drawn as stripes: only how much of which colour there is counts."""
    y1, y2, x1, x2 = hud.KILLER
    strip = np.full((y2 - y1, x2 - x1, 3), GREY, np.uint8)
    strip[8:-8, 5:170:6] = first
    strip[8:-8, 200:370:6] = then
    y1, y2, x1, x2 = hud.BAR
    return {R.TITLE: strip, R.BAR: np.full((y2 - y1, x2 - x1, 3), bar, np.uint8)}


PLAY = title(WHITE, ORANGE, bar=150)  # its bar is see-through
KILL_CAM = title(ORANGE, WHITE)
NOTHING = title(GREY, GREY, bar=150)


def test_tells_the_two_apart():
    assert R.read(*PLAY.values()) == R.PLAY and R.read(*KILL_CAM.values()) == R.KILL_CAM and R.read(*NOTHING.values()) == ""
    assert R.read(*title(ORANGE, WHITE, bar=150).values()) == ""  # orange and white in the world, no bar


def test_any_screen_size():
    import cv2
    big = {k: cv2.resize(v, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST) for k, v in PLAY.items()}
    assert R.read(*big.values()) == R.PLAY


def test_a_flash_is_not_a_play_of_the_game():
    w = R.ReplayWatcher()
    assert [w.update(PLAY, 10 + i * .2) for i in range(3)] == ["", "", ""]
    assert w.update(NOTHING, 10.6) == "" and w.update(PLAY, 10.8) == ""
    seen = [w.update(PLAY, 11 + i * .2) for i in range(5)]
    assert seen[-1] == R.PLAY and abs(w.since - 10.8) < .01
    assert w.update({}, 12.4) == R.PLAY and w.update(NOTHING, 13) == ""


def test_looks_at_every_frame_only_after_a_death():
    w = R.ReplayWatcher()
    w.update(NOTHING, 100)
    assert not w.due(100.1, float("-inf")) and w.due(100.2, float("-inf")) and w.due(100.1, 95)


class Match(Game):
    def show(self, *lines, title=NOTHING, secs=1.6, banner=True):
        from test_names import feed
        img = feed(*lines)
        for i in range(int(secs * 15)):
            self.banner = int(banner and i == 1)
            self.eng.process({"elim": np.zeros((9, 9, 3), np.uint8), "killfeed": img, **title}, 1280, 720, self.t)
            self.t += 1 / 15


def test_your_kills_count_and_the_play_of_the_game_does_not(two, monkeypatch):  # noqa: F811
    g = Match(monkeypatch)
    g.show(("MAINONE", "ENEMY"))
    assert g.count() == 1
    g.wait(60)
    g.show(title=PLAY, secs=2, banner=False)
    for _ in range(4):
        g.show(("MAINONE", "ENEMY"), title=PLAY)
        g.show(title=PLAY, secs=.4, banner=False)
    assert g.count() == 1 and not g.eng.combo.in_combo
    g.wait(20)
    g.show(("MAINONE", "ENEMY"))  # the next match
    assert g.count() == 2


def test_a_clip_ends_where_the_replay_starts():
    c = ComboTracker(DEFAULTS["combo"])
    for t in (10, 11, 12):
        c.add_kill(t)
    assert c.tick(12.1) is None
    c.over = True
    req = c.tick(12.6)
    assert req and req.kills == 3


def test_a_kill_counted_while_the_title_came_up_is_taken_back():
    c = ComboTracker(DEFAULTS["combo"])
    c.add_kill(10)
    c.add_kill(14)
    c.forget(13)
    assert [k.t for k in c.recent] == [10]
