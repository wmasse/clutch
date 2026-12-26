"""Harder kill-feed cases: lines fading, hidden, or moving while others come in, stalls, respawning."""
import random
from pathlib import Path

import pytest

from clipper.killfeed import KillFeed

DT = 1 / 15


def feed():
    return KillFeed(Path("missing.png"), [0.68, 0.03, 1.0, 0.40])


def play(rows, until, hidden=(), stalled=(), low=(), noise=None):
    """rows: (time, name x, None for someone else's line). Each is up for 7.4 s, your name 0.2 s after the line.
    hidden: nothing can be read. stalled: no checks at all. low: the list sits three lines lower.
    Returns how many final blows were counted."""
    k, n, t = feed(), 0, 0.0

    def inside(spans):
        return any(a <= t < b for a, b in spans)
    while t < until:
        t += DT
        if inside(stalled):
            continue
        up = sorted((r for r in rows if r[0] <= t < r[0] + 7.4), key=lambda r: -r[0])
        off = 4 if inside(low) else 1
        k._name_x = {i + off: r[1] + (noise.choice((0, 0, 0, 1, -1)) if noise else 0) for i, r in enumerate(up)
                     if r[1] is not None and t - r[0] > 0.2 and not inside(hidden)}
        n += len(k.update(sorted(k._name_x), sum(1 for r in rows if r[1] and t - DT < r[0] + .1 <= t), t))
    return n


def test_line_read_again_just_before_it_fades():
    # Sigma, Dec 22, with a hitch: the first kill was counted again
    assert play([(10.0, 128), (14.4, 165), (16.6, 162)], 26, stalled=[(16.76, 17.34)]) == 3


@pytest.mark.parametrize("gap", [7.42, 7.5, 7.6, 7.7])
def test_same_length_name_right_after_the_old_line_fades(gap):
    assert play([(2.0, 140), (2.0 + gap, 140)], 18) == 2
    assert play([(2.0, 140), (2.0 + gap, 141), (2.0 + 2 * gap, 139)], 26) == 3


def test_a_name_that_never_leaves_is_not_a_kill_every_eight_seconds():
    k, n = feed(), 0
    for i in range(60 * 15):
        k._name_x = {2: 140} if i > 15 else {}
        n += len(k.update(sorted(k._name_x), 0, i * DT))
    assert n == 1


def test_respawning_moves_the_whole_list():
    # Hanzo clip: while you wait to respawn, the feed sits three lines lower, and jumps back up afterwards
    rows = [(3.0, 150), (4.0, None), (4.5, 120)]
    assert play(rows, 13, low=[(2.0, 6.0)]) == 2          # a kill made after dying, still up when you're back
    assert play(rows, 13, low=[(6.0, 20.0)]) == 2         # and the other way round


def test_hidden_line_and_new_one_with_nearly_the_same_place():
    k, n, t = feed(), 0, 0.0
    #        until, what can be read (line: where your name starts)
    for end, seen in ((2, {}), (4.5, {2: 146}), (5.2, {1: 145}), (5.35, {}), (8, {5: 146, 2: 128, 3: 145})):
        while t < end:
            k._name_x = dict(seen)
            n += len(k.update(sorted(seen), 0, t))
            t += DT
    assert n == 3


def test_one_death_hidden_for_a_while_is_one_death():
    k, n = feed(), 0
    for i in range(30 * 15):
        t = i * DT
        mine = 2 <= t < 9.4 and not 4 <= t < 6.5 or 20 <= t < 27.4
        k._died = k._died + 1 if mine else 0
        n += k.death(t)
    assert n == 2


def test_random_fights_with_everything_going_wrong():
    wrong = own = 0
    for seed in range(120):
        r = random.Random(seed)
        names, rows, t = [r.randrange(80, 200) for _ in range(3)], [], 1.0  # few names: many alike
        for _ in range(r.randint(3, 7)):
            t += r.choice([.1, .4, 1, 2, 7.3, 7.5, 7.7])
            rows.append((t, r.choice(names) if r.random() < .6 else None))
        back = r.uniform(3, t + 5)
        got = play(rows, t + 9, hidden=[(a, a + r.uniform(.2, 1)) for a in (r.uniform(2, t + 6),)],
                   low=[(back - 5, back)], noise=r)
        mine = sum(1 for q in rows if q[1] is not None)
        own, wrong = own + mine, wrong + abs(got - mine)
    assert own > 300 and wrong <= 3, (wrong, own)
