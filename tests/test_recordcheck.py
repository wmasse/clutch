"""The recording check must notice a dead picture, and stay quiet for loading screens and menus."""
import numpy as np

from clipper.recordcheck import BLACK, FROZEN, RecordCheck

rng = np.random.default_rng(1)
game = lambda: rng.integers(0, 255, (90, 160), np.uint8)  # noqa: E731
black = np.zeros((90, 160), np.uint8)
menu = game()


def run(pics, skip=0.0):
    c, out, total = RecordCheck(), [], 0
    for i, p in enumerate(pics):
        total += 900
        out.append(c.look(p, int(total * skip), total))
    return out


def test_good_and_short_pauses_are_fine():
    assert not any(run([game() for _ in range(20)]))
    assert not any(run([game(), black, black, black, game()] * 3))       # loading screens
    assert not any(run([menu] * 6 + [game()] + [menu] * 6))              # a minute in a menu
    assert not any(run([game() for _ in range(20)], skip=.015))


def test_dead_pictures_are_noticed():
    assert run([game()] + [black] * 4)[-1] == BLACK
    assert run([menu] * 7)[-1] == FROZEN
    assert "skipping" in run([game() for _ in range(6)], skip=.2)[-1]


def test_recovers_and_resets():
    c = RecordCheck()
    for _ in range(4):
        said = c.look(black, 0, 0)
    assert said == BLACK and c.look(game(), 0, 0) == ""
    for _ in range(3):
        c.look(black, 0, 0)
    c.reset()
    assert c.look(black, 0, 0) == ""
    assert c.look(None, 0, 0) == ""                                      # OBS couldn't give a picture


def test_obs_restart_does_not_look_like_lag():
    c = RecordCheck()
    c.look(game(), 5000, 100000)
    assert all(c.look(game(), 0, 900 * i) == "" for i in range(1, 9))


def test_only_a_moving_picture_counts_as_good():
    c = RecordCheck()
    seen = []
    for i, p in enumerate([game(), game(), menu, menu, black, game(), None]):
        c.look(p, 0, 900 * (i + 1))
        seen.append(c.good)
    assert seen == [False, True, True, False, False, True, False]
    c.reset()
    assert not c.good
