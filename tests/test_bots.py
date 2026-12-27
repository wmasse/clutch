"""Plays against bots aren't clipped by themselves, and a player's name never passes for a bot's."""
import copy
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from clipper import bots, engine as E, settings as S
from clipper.combo import Kill
from clipper.detect import imread
from clipper.heroes import all_heroes
from test_names import Game
from test_ready_to_use import pc  # noqa: F401

REAL = imread(Path(__file__).with_name("bot_lines.png"), cv2.IMREAD_COLOR)
STANDARD_BOT, TRACER = REAL[:48], REAL[48:]  # from the Practice Range


def line(name: str, panel=(60, 35, 160)) -> np.ndarray:
    """A kill feed line with this victim, written in the game's letters."""
    img = np.full((48, 330, 3), panel, np.uint8)
    img[:, :60] = np.random.default_rng(1).integers(0, 255, (48, 60, 3))
    x, big = (330 - 44) * 4, cv2.resize(img, None, fx=4, fy=4)
    for ch in reversed(name):
        if ch in " .:":
            x -= 20 if ch == " " else 10
            continue
        a = bots._letters()[ch.translate(bots._SAME)]
        x -= a.shape[1] - 2 * bots.PAD + 5
        spot = big[60:60 + bots.TALL, x:x + a.shape[1]]
        spot[:] = np.maximum(spot, (spot + (245 - spot.astype(np.float32)) * a[..., None]).astype(np.uint8))
    return cv2.resize(big, (330, 48), interpolation=cv2.INTER_AREA)


@pytest.mark.parametrize("h", [720, 1080, 1440, 2160])
def test_reads_the_real_ones(h):
    for picture, name in ((STANDARD_BOT, "BOT"), (TRACER, "Tracer")):
        s = h / 1080
        assert bots.read(cv2.resize(picture, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)) == name


def test_every_hero_and_training_bot():
    for names in all_heroes().values():
        for n in names:
            assert bots.read(line(n.upper())) == n
    for n in ("STANDARD BOT", "HEAVY BOT", "SNIPER BOT", "FRIENDLY BOT"):
        assert bots.read(line(n)) == "BOT"
    assert bots.read(line("REAPER", panel=(200, 60, 40))) == "Reaper"  # another enemy colour


def test_players_are_players():
    for n in ("YOUNGBOT", "ROBOT", "BOTTLE", "GENJIMAIN", "XTRACER", "TRACERX", "BANANA", "MERCYME", "THEMEI", "ASHES",
              "WINST0N", "MOIRAA", "JUN0", "SIGMAMALE", "REAPR", "LIL", "I", "M", "KOKO"):
        assert bots.read(line(n)) == "", n
    noise = np.random.default_rng(0).integers(0, 255, (48, 330, 3)).astype(np.uint8)
    for odd in (noise, np.zeros((48, 330, 3), np.uint8), np.full((48, 330, 3), 255, np.uint8), noise[:, :30], noise[:5],
                noise[:0], None):
        assert bots.read(odd) == ""


@pytest.mark.parametrize("names, expect", [
    (["BOT"], True), (["BOT", "BOT", "Tracer"], True), (["Ana", "Mei", ""], True),
    (["Genji"], False), (["Genji", "Genji"], False),  # may be a player with that name
    (["", "", ""], False), (["BOT", ""], False), (["Genji", "", ""], False), ([], False)])
def test_when_a_play_is_against_bots(names, expect):
    assert bots.all_bots([Kill(i, bot=n) for i, n in enumerate(names)]) == expect


@pytest.fixture
def play(pc, monkeypatch):  # noqa: F811
    """Three quick kills; what the kill feed says about each victim is given."""
    from clipper import names
    from test_names import MAIN
    names.add(pc, MAIN)

    def run(who: str, skip=True, again=False):
        g = Game(monkeypatch)
        g.eng.skip_bots, clips = skip, []
        monkeypatch.setattr(bots, "read", lambda *a: who)
        tick = g.eng._tick
        monkeypatch.setattr(g.eng, "_tick", lambda t: clips.append(r) or r if (r := tick(t)) else None)
        feed = []
        for v in ("AAAA", "BBBBBBB", "CCCCCCCCCC"):
            feed.insert(0, ("MAINONE", v))
            g.show(*feed)
        g.show(*feed, secs=1, banner=False)
        g.t += 5
        g.show(secs=.3, banner=False)
        return g, clips
    return run


def test_bots_are_counted_but_not_clipped(play):
    g, clips = play("BOT")
    assert g.count("kill") == 3 and not clips and g.count("bots") == 1 and g.eng.stats["clips"] == 0
    g, clips = play("")
    assert g.count("kill") == 3 and [c.kills for c in clips] == [3] and not g.count("bots")
    g, clips = play("BOT", skip=False)
    assert [c.kills for c in clips] == [3] and not g.count("bots")


def test_a_clip_of_bots_says_so_and_never_counts_for_the_rank(play):
    from clipper import looks, rank as R
    _, (bot,) = play("BOT", skip=False)
    _, (real,) = play("")
    bot, real = ({**c.to_dict(), "captured_at": "2026-12-01T20:00:00", "hero": "Ashe"} for c in (bot, real))
    assert bot["bots"] and "bots" not in real
    assert R.play_of(bot) is None and R.play_of(real).kills == 3
    assert looks.value(bot) < .2 * looks.value(real)


def test_clip_now_remembers_that_it_was_bots(monkeypatch):
    now = E.time.monotonic()
    r = E.LiveRunner.__new__(E.LiveRunner)
    r.s, r._saves, r.engine = {"recorder": {"replay_buffer_seconds": 30}}, E.queue.Queue(), None
    r.clip_now()
    assert not r._saves.get().bots                                        # not watching yet
    for kills, expect in (([Kill(now - 5, bot="BOT")], True), ([Kill(now - 90, bot="BOT")], False),
                          ([Kill(now - 90, bot="BOT"), Kill(now - 5)], False), ([], False)):
        r.engine = SimpleNamespace(victims=kills)
        r.clip_now()
        assert r._saves.get().to_dict().get("bots", False) == expect


def test_the_switch_reaches_the_engine(pc):  # noqa: F811
    s = copy.deepcopy(S.DEFAULTS)
    assert E.Engine(s).skip_bots
    s["combo"]["skip_bots"] = False
    assert not E.Engine(s).skip_bots
    del s["combo"]["skip_bots"]
    assert E.Engine(s).skip_bots
