"""Hero profiles inside the engine: extra clips for some heroes, never fewer or doubled ones."""
import copy

import pytest

from clipper.engine import Engine
from clipper.settings import DEFAULTS


def play(hero, kills, **profiles):
    """kills: [(second, headshot)]. Returns every clip the engine asks for."""
    s = copy.deepcopy(DEFAULTS)
    s["heroes"]["manual_hero"] = hero
    s["profiles"].update(profiles)
    e, out, todo = Engine(s, lambda *a: None), [], list(kills)
    for i in range(45 * 15):
        t = 100 + i / 15
        while todo and t >= 100 + todo[0][0]:
            k = e.combo.add_kill(t)
            e.extra.add_kill(k)
            k.headshot = todo.pop(0)[1]
        req = e._tick(t)
        if req:
            out.append((req.kills, req.headshots, bool(req.reason)))
    return out


@pytest.mark.parametrize("hero, kills, want", [
    ("Widowmaker", [(1, False), (6, True)], [(2, 1, True)]),
    ("Widowmaker", [(1, False), (6, False)], []),
    ("Widowmaker", [(1, True)], []),                                   # flicks are off
    ("Cassidy", [(1, True), (5, True)], [(2, 2, True)]),
    ("Genji", [(1, False), (2, False)], []),                           # off by default
    ("Unknown", [(1, True), (2, True)], []),
    ("Widowmaker", [(1, True), (3, True), (6, False)], [(3, 2, False)]),  # a triple is one clip, from the main rule
    ("Widowmaker", [(1, True), (6, False), (11, True), (16, False)], [(3, 2, True)]),  # saved before the first kill leaves the 30 s recording
])
def test_what_gets_clipped(hero, kills, want):
    assert play(hero, kills) == want


def test_switches():
    assert play("Widowmaker", [(1, True), (2, True)], sniper=False) == []
    assert play("Genji", [(1, False), (2, False)], burst=True) == [(2, 0, True)]
