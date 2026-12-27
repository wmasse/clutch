"""Several accounts: which name you're playing under is noticed by itself."""
import copy

import cv2
import numpy as np
import pytest

from clipper import backup, engine as E, names, settings as S
from clipper.detect import imread
from clipper.namefind import killer_name
from test_ready_to_use import feed, files, pc  # noqa: F401


def picture(who: str) -> np.ndarray:
    img = feed((who, "BOT"))
    return next(n for y in range(20, 60) if (n := killer_name(img, y)) is not None)


MAIN, SMURF, THIRD = (picture(n) for n in ("MAINONE", "SMURF77", "GRANDPA"))


@pytest.fixture
def two(pc):  # noqa: F811
    names.add(pc, SMURF)
    names.add(pc, MAIN)
    return pc


class Game:
    """Feeds the engine a drawn kill feed, 15 frames a second."""

    def __init__(self, monkeypatch):
        self.said, self.t, self.banner = [], 1000.0, 0
        self.eng = E.Engine(copy.deepcopy(S.DEFAULTS), lambda kind, d: self.said.append((kind, d)))
        monkeypatch.setattr(self.eng.kills, "update", lambda *a: self.banner)

    def show(self, *lines, secs=1.6, banner=True):
        img = feed(*lines)
        for i in range(int(secs * 15)):
            self.banner = int(banner and i == 1)
            self.eng.process({"elim": np.zeros((9, 9, 3), np.uint8), "killfeed": img}, 1280, 720, self.t)
            self.t += 1 / 15

    def wait(self, secs):
        self.show(secs=0.2, banner=False)
        self.t += secs

    def count(self, kind="kill"):
        return sum(k == kind for k, _ in self.said)


def now(d):
    return imread(d / names.CURRENT, 0)


def test_the_first_kill_on_the_other_account_counts(two, monkeypatch):
    g = Game(monkeypatch)
    g.show(("MAINONE", "BOT"))
    assert g.count() == 1 and not g.count("account")
    g.wait(90)
    g.show(("SMURF77", "BOT"))
    assert g.count() == 2 and g.count("account") == 1 and np.array_equal(now(two), SMURF)
    g.wait(20)
    g.show(("SMURF77", "ENEMY"), ("MATE", "BOT"))
    assert g.count() == 3
    g.wait(90)
    g.show(("MAINONE", "BOT"))  # and back again
    assert g.count() == 4 and np.array_equal(now(two), MAIN) and len(names.known(two)) == 2
    assert np.array_equal(Game(monkeypatch).eng.feed.name, MAIN)  # also after a restart


def test_a_friend_on_your_other_account_isnt_you(two, monkeypatch):
    g = Game(monkeypatch)
    for _ in range(3):
        g.show(("MAINONE", "BOT"))
        g.wait(10)
        g.show(("SMURF77", "BOT"))  # you helped: there's a banner
        g.wait(30)
        g.show(("ENEMY", "MAINONE"), banner=False)
        g.wait(30)
    assert g.count() == 3 and not g.count("account")
    g.wait(90)
    g.show(("SMURF77", "BOT"), banner=False)  # without your banner it's nobody's business
    g.wait(10)
    g.show(("ENEMY", "SMURF77"))
    assert not g.count("account")


def test_an_unknown_account_is_found_but_you_are_asked(two, monkeypatch):
    g = Game(monkeypatch)
    g.show(("MAINONE", "BOT"))
    for _ in range(7):  # just a run of assists
        g.wait(10)
        g.show(("GRANDPA", "BOT"))
    assert g.eng.finder is None
    g.wait(300)
    for _ in range(8):
        g.wait(10)
        g.show(("GRANDPA", "BOT"))
    guesses = [d for k, d in g.said if k == "name_guess"]
    assert guesses[-1]["sure"] and g.count() == 1 and np.array_equal(now(two), MAIN)
    g.wait(10)
    g.show(("MAINONE", "BOT"))  # you were on your own account all along
    assert g.eng.finder is None and g.count("name_seen") == 1


def test_names_are_kept_changed_and_forgotten(pc):  # noqa: F811
    names.add(pc, MAIN)
    names.add(pc, MAIN)
    assert len(names.known(pc)) == 1
    names.add(pc, SMURF)
    names.add(pc, THIRD)
    assert len(names.known(pc)) == 3 and np.array_equal(now(pc), THIRD)
    main = next(p for p in names.known(pc) if np.array_equal(imread(p, 0), MAIN))
    names.use(pc, main)
    assert np.array_equal(now(pc), MAIN) and len(names.known(pc)) == 3
    names.forget(pc, pc / names.CURRENT)
    assert len(names.known(pc)) == 2 and not np.array_equal(now(pc), MAIN)
    assert not names.use(pc, main)  # forgotten meanwhile: nothing changes
    for _ in range(2):
        names.forget(pc, pc / names.CURRENT)
    assert names.known(pc) == [] and files(pc) == {}


def test_the_name_from_an_older_clutch_is_kept(pc):  # noqa: F811
    (pc / names.CURRENT).write_bytes(cv2.imencode(".png", MAIN)[1].tobytes())
    assert len(names.known(pc)) == 1
    names.add(pc, SMURF)
    assert len(names.known(pc)) == 2


def test_a_forgotten_name_is_not_switched_to(two, monkeypatch):
    g = Game(monkeypatch)
    names.forget(two, names.known(two)[1])  # in Setup, while the engine still has it
    g.show(("SMURF77", "BOT"))
    assert not g.count("account") and np.array_equal(now(two), MAIN)


def test_backups_have_every_name(two, monkeypatch):
    monkeypatch.setattr(backup.S, "DATA_DIR", two)
    got = [n for n, _ in backup._pictures() if n.startswith("names/")]
    assert len(got) == 2 and all(backup.PICTURE.fullmatch(n) for n in got)
