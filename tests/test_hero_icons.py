"""Hero scan: match the ability icons, never the scenery behind them."""
import zlib

import cv2
import numpy as np
import pytest

from clipper.detect import HeroDetector

REG = (0.7, 0.86, 0.97, 0.98)
HEROES = ["Ana", "Zenyatta", "Torbjörn", "Mei"]


def _glyph(seed, w, h):
    rng = np.random.default_rng(seed)
    small = (rng.random((6, 7)) > 0.5).astype(np.uint8) * 255
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST) > 127


def bar(hero, bg=0, cooldown=()):
    """A fake 518x130 ability bar: two white tiles with dark glyphs, a white weapon, busy scenery."""
    rng = np.random.default_rng(1000 + bg)
    img = cv2.resize((rng.random((5, 16)) * 150 + 20).astype(np.uint8), (518, 130), interpolation=cv2.INTER_CUBIC)
    seed = zlib.crc32(hero.encode())
    for i, x in enumerate((177, 255)):
        img[0:44, x:x + 64] = 60 if i in cooldown else 235
        img[0:36, x + 12:x + 52][_glyph(seed + i, 40, 36)] = 90 if i in cooldown else 30
    img[14:50, 345:405][_glyph(seed + 9, 60, 36)] = 245
    return img


@pytest.fixture
def det(tmp_path):
    d = HeroDetector(tmp_path, REG)
    for i, h in enumerate(HEROES):
        d.learn(h, bar(h, bg=i))
    return d


@pytest.mark.parametrize("hero", HEROES)
def test_background_does_not_matter(det, hero):
    for bg in range(20, 30):
        assert det.identify(bar(hero, bg))[0] == hero


def test_works_with_one_ability_on_cooldown(det):
    assert det.identify(bar("Zenyatta", 40, cooldown=(0,)))[0] == "Zenyatta"


def test_other_resolutions(det):
    big = cv2.resize(bar("Mei", 41), (691, 173), interpolation=cv2.INTER_CUBIC)    # 1440p
    small = cv2.resize(bar("Mei", 42), (346, 86), interpolation=cv2.INTER_AREA)    # 720p clip
    assert det.identify(big)[0] == "Mei" and det.identify(small)[0] == "Mei"


def test_never_guesses(det):
    assert det.identify(bar("Someone else", 43))[0] is None
    assert det.identify(np.full((130, 518), 128, np.uint8))[0] is None


def test_bad_snapshot_is_refused_and_keeps_the_old_one(det):
    with pytest.raises(ValueError):
        det.learn("Ana", np.full((130, 518), 40, np.uint8))
    assert det.identify(bar("Ana", 44))[0] == "Ana"


def shifted(hero, bg):
    """What a perk does: a new ability appears and the others move one place to the left."""
    img = bar(hero, bg)
    out = bar("Extra slot", bg)
    out[0:44, 99:163], out[0:44, 177:241] = img[0:44, 177:241], img[0:44, 255:319]
    out[14:50, 345:405] = img[14:50, 345:405]
    return out


@pytest.mark.parametrize("hero", HEROES)
def test_a_perk_that_moves_the_icons(det, hero):
    assert det.identify(shifted(hero, 50))[0] == hero


def test_verdict_needs_agreement():
    v = HeroDetector.verdict
    assert v([("Mei", 1)] * 3) is None and v([("Mei", 1)] * 4) == "Mei"
    assert v([("Mei", 2)] * 3 + [("Ana", 2)] * 3) is None and v([]) is None


def test_clip_never_gets_the_previous_hero(monkeypatch):
    import copy
    from clipper import engine
    from clipper.settings import DEFAULTS
    monkeypatch.setattr(engine, "load_calibration", dict)
    e = engine.Engine(copy.deepcopy(DEFAULTS))
    e._hero_seen = [(float(t), "Sigma", 2) for t in range(0, 10, 2)]
    e.auto_hero = "Sigma"
    assert e.hero_for_clip(8, 10) == "Sigma"
    assert e.hero_for_clip(60, 62) == "Unknown"  # so the recording itself gets checked
    e._hero_seen += [(t, "Hanzo", 1) for t in (54.0, 56.0, 58.0, 60.0)]
    assert e.hero_for_clip(60, 62) == "Hanzo"
    e.manual_hero = "Ana"
    assert e.hero_for_clip(60, 62) == "Ana"
