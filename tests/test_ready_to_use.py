"""CLUTCH works before you teach it anything: the pictures that come with it, and finding your name."""
import copy
import shutil
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from clipper import bots, engine as E, settings as S  # noqa: E402
from clipper.detect import (ASSETS, TAUGHT_HEADSHOT, TAUGHT_HEROES, HeroDetector, ascii_name, default_heroes,  # noqa: E402
                            imread, imwrite)
from clipper.heroes import all_heroes  # noqa: E402
from clipper.killfeed import KillFeed  # noqa: E402
from clipper.namefind import NameFinder, alike, killer_name  # noqa: E402
from test_hero_icons import bar  # noqa: E402

ROSTER = {n for names in all_heroes().values() for n in names}
FEED = S.DEFAULTS["detection"]["regions"]["killfeed"]
WHOLE = (0, 0, 1, 1)


def files(folder: Path) -> dict:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """A PC with an empty data folder."""
    monkeypatch.setattr(E, "DATA_DIR", tmp_path)
    monkeypatch.setattr(E, "TEMPLATES_DIR", tmp_path / "templates")
    monkeypatch.setattr(S, "CALIBRATION_PATH", tmp_path / "calibration.json")
    return tmp_path


# ---------------------------------------------------------------- the pictures that come with CLUTCH
def test_a_new_user_has_every_hero(pc):
    d = E.Engine(copy.deepcopy(S.DEFAULTS)).hero_det
    assert set(d.prints) == ROSTER and not d.unusable
    for hero, p in default_heroes().items():
        assert d.identify(imread(p, 0))[0] == hero
    assert files(pc) == {}  # looking writes nothing


def test_your_own_picture_wins_and_a_deleted_one_falls_back(tmp_path):
    d = HeroDetector(tmp_path, WHOLE, defaults=TAUGHT_HEROES)
    theirs = imread(default_heroes()["Lúcio"], 0)
    mine = bar("Lúcio", bg=1)
    path = d.learn("Lúcio", mine)
    assert d.identify(mine)[0] == "Lúcio" and d.identify(theirs)[0] != "Lúcio"
    assert set(d.prints) == ROSTER
    path.unlink()
    d.reload()
    assert d.identify(theirs)[0] == "Lúcio" and d.identify(mine)[0] != "Lúcio"


def test_a_picture_that_cant_be_used_falls_back(tmp_path):
    (tmp_path / "Ana.png").write_bytes(b"half")
    imwrite(tmp_path / "Mei.png", np.full((130, 518), 80, np.uint8))  # no icons in it
    imwrite(tmp_path / "Somebody New.png", np.full((130, 518), 80, np.uint8))
    d = HeroDetector(tmp_path, WHOLE, defaults=TAUGHT_HEROES)
    assert {"Ana", "Mei"} <= set(d.prints) and d.unusable == ["Somebody New"]


def test_what_you_taught_is_used_as_it_was_and_not_touched(pc):
    """Everything taught: exactly the same detector as without the pictures that come with CLUTCH."""
    for i, h in enumerate(sorted(ROSTER)):
        HeroDetector(pc / "heroes", WHOLE).learn(h, bar(h, i))
    (pc / "templates").mkdir()
    shutil.copy(ASSETS / "kill_skull.png", pc / "templates" / "headshot.png")
    S.save_calibration({"screen_height": 1440})
    imwrite(pc / "player_name.png", np.tile(np.arange(56, dtype=np.uint8), (15, 1)))
    before = files(pc)
    eng, old = E.Engine(copy.deepcopy(S.DEFAULTS)), HeroDetector(pc / "heroes", WHOLE)
    assert list(eng.hero_det.prints) == list(old.prints)
    for h in ROSTER:
        assert all(np.array_equal(a[3], b[3]) for a, b in zip(eng.hero_det.prints[h], old.prints[h]))
    assert np.array_equal(eng.hs.base_tpl, imread(pc / "templates" / "headshot.png", 0)) and eng.hs.base_height == 1440
    assert eng.finder is None and files(pc) == before


def test_headshots_wait_for_your_name(pc):
    S.save_calibration({"screen_height": 1440})  # the size of your own pictures, not of ours
    assert E.Engine(copy.deepcopy(S.DEFAULTS)).hs is None
    imwrite(pc / "player_name.png", np.tile(np.arange(56, dtype=np.uint8), (15, 1)))
    hs = E.Engine(copy.deepcopy(S.DEFAULTS)).hs
    assert np.array_equal(hs.base_tpl, imread(TAUGHT_HEADSHOT, 0)) and hs.base_height == 1080


def test_nothing_personal_comes_with_clutch():
    """Only the known files: no name, no kill feed, no settings, and no notes inside a picture."""
    want = {"clutch.ico", "clutch.png", "kill_skull.png", "whatsnew.json", "taught/headshot.png",
            "taught/feed_letters.png", "taught/digits.png", "taught/scope_lines.png", "taught/overtime.png",
            *(f"taught/heroes/{ascii_name(n)}.png" for n in ROSTER)}
    assert {p.relative_to(ASSETS).as_posix() for p in ASSETS.rglob("*") if p.is_file()} - {"CLUTCH-voice.exe"} == want
    for p in (ASSETS / "taught").rglob("*.png"):
        data, at, kinds = p.read_bytes(), 8, set()
        while at < len(data):
            n = int.from_bytes(data[at:at + 4], "big")
            kinds.add(data[at + 4:at + 8])
            at += 12 + n
        assert kinds <= {b"IHDR", b"IDAT", b"IEND"}, p.name
        h, w = imread(p, 0).shape
        if p.name == "feed_letters.png":  # the alphabet, one letter to a tile and no name
            assert (h, w) == (bots.TALL + 1, bots.TILE * len(bots.LETTERS))
            continue
        if p.name in ("digits.png", "scope_lines.png", "overtime.png"):  # the numbers 0 to 9, the sniper scope's own lines, a word
            assert (h, w) == {"digits.png": (32, 30 * 24), "scope_lines.png": (360, 640), "overtime.png": (33, 116)}[p.name]
            if p.name == "scope_lines.png":  # where the party, the chat and the kill feed show names: plain grey
                img = imread(p, 0)
                assert all((img[t:b, l:r] == 132).all() for l, t, r, b in
                           ((0, 125, 75, 160), (0, 200, 140, 232), (0, 20, 80, 60), (440, 0, 640, 54)))
            continue
        assert (h, w) == (130, 518) if p.parent.name == "heroes" else h <= 32 and w <= 32  # too small for a name


# ---------------------------------------------------------------- your name
def feed(*lines, h=720, counter=True) -> np.ndarray:
    """The kill feed with these (killer, victim) lines, newest first, drawn for a 720p screen."""
    rng = np.random.default_rng(3)
    x0, y0, x1, y1 = (int(a * b) for a, b in zip(FEED, (1280, 720, 1280, 720)))
    img = np.full((720, 1280, 3), (70, 80, 90), np.uint8)
    img[::7] = (60, 60, 75)
    font = (cv2.FONT_HERSHEY_SIMPLEX, 0.42)
    for i, (killer, victim) in enumerate(lines):
        y, x = 36 + 28 * (i + counter), 1260
        for who, colour in ((victim, (60, 40, 170)), (killer, (160, 160, 20))):
            w = cv2.getTextSize(who, *font, 1)[0][0] + 14
            if who == victim:
                img[y - 11:y + 11, x - w:x] = colour
                cv2.putText(img, who, (x - w + 7, y + 4), *font, (250, 250, 250), 1, cv2.LINE_AA)
                x -= w + 34
                img[y - 11:y + 11, x:x + 34] = rng.integers(0, 255, (22, 34, 3))
                x -= 30
            else:
                x -= 34
                img[y - 11:y + 11, x:x + 34] = rng.integers(0, 255, (22, 34, 3))
                img[y - 11:y + 11, x - w:x] = colour
                cv2.putText(img, who, (x - w + 7, y + 4), *font, (250, 250, 250), 1, cv2.LINE_AA)
    if h != 720:
        img = cv2.resize(img, (h * 16 // 9, h), interpolation=cv2.INTER_CUBIC)
    H, W = img.shape[:2]
    return img[int(FEED[1] * H):int(FEED[3] * H), int(FEED[0] * W):int(FEED[2] * W)]


def kill(f: NameFinder, t: float, *lines, h=720) -> None:
    for i in range(20):
        f.update(feed(*lines, h=h), h * 16 // 9, h, i == 0, t + i / 15)


@pytest.mark.parametrize("h", [720, 1080, 1440, 2160])
def test_one_kill_gives_a_name_that_the_kill_feed_then_finds(tmp_path, h):
    f = NameFinder(FEED)
    kill(f, 10, ("PLAYER1", "BOT"), h=h)
    picture, sure = f.guess()
    assert not sure and picture.shape[0] == 15
    imwrite(tmp_path / "n.png", picture)
    k = KillFeed(tmp_path / "n.png", FEED)
    seen = feed(("TEAMMATE", "HIM"), ("PLAYER1", "SOMEONE"), ("OTHER", "PLAYER1"), h=h)
    assert k.slots(cv2.cvtColor(seen, cv2.COLOR_BGR2GRAY), h * 16 // 9, h) == [2]


def test_assists_dont_make_a_teammate_you():
    f, t = NameFinder(FEED), 0
    for who in ("PLAYER1", "MATE", "PLAYER1", "OTHERMATE", "PLAYER1", "PLAYER1", "MATE"):
        kill(f, t := t + 10, (who, "VICTIM"))
        assert not f.guess()[1]
    kill(f, t + 10, ("PLAYER1", "VICTIM"))
    mine, sure = f.guess()
    assert sure and [n.kills for n in f.names] == [5, 2, 1]
    f.refuse(mine)
    other, sure = f.guess()
    assert not sure and alike(other, mine) < 0.5


def test_no_name_in_scenery():
    rng = np.random.default_rng(1)
    for i in range(40):
        img = cv2.GaussianBlur(rng.integers(0, 255, (266, 410, 3), dtype=np.uint8), (0, 0), 1 + i % 9)
        assert killer_name(img, 43) is None
    f = NameFinder(FEED)
    for i in range(20):
        f.update(np.full((266, 410, 3), 90, np.uint8), 1280, 720, i == 0, i / 15)
    assert f.guess() is None


def test_the_engine_tells_the_window(pc, monkeypatch):
    said = []
    eng = E.Engine(copy.deepcopy(S.DEFAULTS), lambda kind, d: said.append((kind, d)))
    up = iter([0, 1, 1] + [0] * 60)
    monkeypatch.setattr(eng.bars, "count", lambda *a: next(up))
    for i in range(40):
        assert "killfeed" in eng.wanted_regions(i / 15)
        eng.process({"elim": np.zeros((9, 9, 3), np.uint8), "killfeed": feed(("PLAYER1", "BOT"))}, 1280, 720, i / 15)
    (d,) = [d for kind, d in said if kind == "name_guess"]
    assert not d["sure"] and d["img"].shape[0] == 15 and files(pc) == {}
