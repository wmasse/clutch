"""Kills that used to be missed or counted twice, and what must still not count."""
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from clipper.combo import ComboTracker  # noqa: E402
from clipper.killfeed import KillFeed  # noqa: E402

CFG = dict(min_kills=3, window_seconds=8.0, min_headshots=0, min_score=0.0, kill_points=1.0,
           headshot_bonus=0.75, post_roll_seconds=5.0, max_combo_seconds=30.0, cooldown_seconds=2.0)
DT = 1 / 15


def play(rows, banners=(), until=20.0, see=lambda t, r: True, dt=DT):
    """rows: (time, name x or None for someone else's line). Newest on top, each up for 7.4 s.
    Returns when each final blow was counted."""
    k, out, t = KillFeed(Path("missing.png"), [0.68, 0.03, 1.0, 0.40]), [], 0.0
    while t < until:
        up = sorted((r for r in rows if r[0] <= t < r[0] + 7.4), key=lambda r: -r[0])
        k._name_x = {i + 1: r[1] for i, r in enumerate(up) if r[1] is not None and see(t, r)}
        n = sum(1 for b in banners if t - dt < b <= t)
        out += [t] * len(k.update(sorted(k._name_x), n, t))
        t += dt
    return out


def test_dragon_triple_all_at_once():
    kills = [(3.0, 140), (3.01, 171), (3.02, 155)]
    assert len(play(kills, [3.1, 3.1, 3.1])) == 3
    assert len(play(kills)) == 3                     # the banners were hidden


def test_five_kills_mixed_with_teammates():
    rows = [(3.0, 140), (3.1, None), (3.2, 171), (3.25, None), (3.3, 155), (4.5, 120), (4.6, None), (6.0, 180)]
    assert len(play(rows, [r[0] + .1 for r in rows])) == 5
    assert len(play(rows)) == 5


def test_new_kill_in_the_place_of_a_fading_line():
    rows = [(1.0, 138), (8.45, 169)]                 # the second comes in 0.05 s after the first is gone
    assert len(play(rows, [1.1, 8.55])) == 2


def test_line_found_again_after_others_came_in_is_not_new():
    rows = [(1.0, 150), (3.5, None), (4.0, None)]
    assert len(play(rows, [1.1, 3.6, 4.1, 5.3], see=lambda t, r: not 3.0 < t < 5.2)) == 1


def test_assists_and_old_lines_do_not_count():
    assert play([(1.0, None), (2.0, None), (3.0, None)], [1.1, 2.1, 3.1]) == []
    assert play([(-3.0, 150), (-1.0, 170)]) == []    # already up when CLUTCH starts looking


@pytest.mark.parametrize("dt", [1 / 15, 1 / 8, 1 / 5])
def test_random_fights(dt):
    for seed in range(150):
        r = random.Random(seed)
        rows, t = [], 1.0
        for _ in range(r.randint(3, 9)):
            t += r.choice([0.02, 0.1, 0.4, 1.0, 2.0, 5.0])
            rows.append((t, r.randrange(80, 200, 9) if r.random() < .6 else None))
        gone = {(row, int(r.uniform(0, 30) / dt)) for row in rows for _ in range(12)}  # hidden now and then
        got = len(play(rows, [q[0] + .1 for q in rows], until=t + 9, dt=dt,
                       see=lambda t, row: (row, int(t / dt)) not in gone and t - row[0] > 0.1))
        assert got == sum(1 for q in rows if q[1] is not None), (seed, rows)


def test_faint_match_elsewhere_does_not_move_a_clear_line():
    # Sigma, Dec 24: scenery that faintly looked like the name made one kill count twice
    import cv2
    import numpy as np
    from clipper.killfeed import Line
    k = KillFeed(Path("missing.png"), [0.68, 0.03, 1.0, 0.40])
    word = np.full((15, 56), 120, np.uint8)
    cv2.putText(word, "PLAYER", (2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.42, 250, 1)
    k.name = word
    noise = np.random.default_rng(3).normal(0, 1, word.shape)
    faint = np.clip(120 + (word.astype(float) - 120) * .5 + noise * 24, 0, 255).astype(np.uint8)
    score = cv2.matchTemplate(faint, word, cv2.TM_CCOEFF_NORMED).max()
    assert k.KNOWN_SCORE < score < k.MIN_SCORE
    img = np.full((266, 410), 60, np.uint8)
    img[54 - 21:69 - 21, 114:170], img[82 - 21:97 - 21, 114:170] = word, faint
    k.lines = [Line(1, 0.0, 0.0, x=114)]
    assert k.slots(img, 1280, 720) == [1]
    img[54 - 21:69 - 21, 114:170] = 60               # not readable where it was: now it may have moved
    assert k.slots(img, 1280, 720) == [2]


def run(kills, assists=()):
    c, out = ComboTracker(CFG), []
    ev = sorted([(t, 1) for t in kills] + [(t, 0) for t in assists])
    for i in range(500):
        t = i / 10
        while ev and ev[0][0] <= t:
            when, mine = ev.pop(0)
            c.add_elim(when)
            if mine:
                c.add_kill(when)
        r = c.tick(t)
        if r:
            out.append(r.kills)
    return out


def test_slow_triple_the_game_calls_a_triple():
    assert run([1, 5.4, 9.8]) == [3]                 # 8.8 s, but one unbroken streak
    assert run([1, 9.8], [5.4]) == []                # only two of your own
    assert run([1, 7, 13]) == []                     # the game dropped the streak each time


def test_combo_keeps_the_first_kill_of_the_streak():
    assert run([1, 6.7, 9.6, 11.2], [3.9]) == [4]    # Bastion, Dec 25: was saved as 3 kills


def test_late_banner_is_not_a_second_elimination():
    import copy
    import numpy as np
    from clipper.engine import Engine
    from clipper.killfeed import Line
    from clipper.settings import DEFAULTS
    s = copy.deepcopy(DEFAULTS)
    e = Engine(s, lambda *a: None)
    e.feed.name = np.zeros((15, 56), np.uint8)
    e.hs = e.env = None
    e.feed.slots = lambda *a: []
    e.bars.count = lambda *a: 0
    todo = {}
    e.kills.update = lambda n, t: todo.get(round(t, 1), (0, []))[0]
    e.feed.update = lambda sl, n, t, *a: todo.get(round(t, 1), (0, []))[1]
    crops = {"elim": np.zeros((9, 9, 3), np.uint8), "killfeed": np.zeros((9, 9, 3), np.uint8)}

    def total(events):
        todo.clear()
        todo.update(events)
        e.combo.streak_elims, e._owed = 0, []
        for i in range(10, 40):
            e.process(crops, 1920, 1080, i / 10)
        return e.combo.streak_elims
    line = lambda seen: [Line(0, 0, 0, banner=seen)]  # noqa: E731
    assert total({1.0: (0, line(False)), 1.4: (1, [])}) == 1      # line first, its banner later
    assert total({1.0: (1, []), 1.2: (0, line(True))}) == 1       # banner first
    assert total({1.0: (0, line(False)), 1.4: (1, []), 2.0: (1, [])}) == 2  # then an assist


def test_assists_can_count():
    def play_(on, kills, assists):
        c, out = ComboTracker({**CFG, "count_assists": on}), []
        ev = sorted([(t, 1) for t in kills] + [(t, 0) for t in assists])
        for i in range(400):
            while ev and ev[0][0] <= i / 10:
                when, mine = ev.pop(0)
                c.add_elim(when)
                if mine:
                    c.add_kill(when)
            r = c.tick(i / 10)
            if r:
                out.append((r.kills, r.reason))
        return out
    mixed = "Multi-kill with assists"
    assert play_(False, [1, 3], [2]) == []
    assert play_(True, [1, 3], [2]) == [(2, mixed)]
    assert play_(True, [1], [2, 3, 4]) == []                      # one kill of your own is not enough
    assert play_(True, [1, 3], []) == []
    assert play_(True, [1, 3, 6], [2]) == [(3, "")]               # it became a real triple
