import copy
import json
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import rank_scale  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402
from clipper import rank as R, settings as S, theme as T  # noqa: E402
from clipper.rank_page import RankPage  # noqa: E402
from clipper.stats import Stats, combine  # noqa: E402

START = datetime(2026, 12, 1, 20)


def play(i=0, hero="Cassidy", kills=3, heads=0, secs=6.0, ult=0):
    return R.Play((START + timedelta(hours=i)).isoformat(), hero, kills, heads, secs, ult)


def test_harder_plays_score_higher():
    base = play().beats
    assert play(kills=4).beats > base and play(secs=2).beats > base and play(heads=1).beats > base
    assert play(ult=3).beats < base
    assert play(kills=6, heads=6, secs=3).sr <= R.HIGHEST and play(kills=2, secs=30).sr >= R.LOWEST


def test_heroes_are_compared_with_their_own_kind():
    assert play(hero="Widowmaker", heads=2).beats < play(hero="Bastion", heads=2).beats
    assert play(hero="Reinhardt", heads=2).beats == play(hero="Reinhardt").beats  # a hammer has no headshots
    assert R.headshot_share("Somebody New") == R.USUAL


def test_tiers_and_divisions():
    assert [R.name(sr) for sr in (1000, 1099, 1100, 1499, 1500, 2464, 4999, 5000)] == [
        "Bronze 5", "Bronze 5", "Bronze 4", "Bronze 1", "Silver 5", "Gold 1", "Champion 1", "Champion 1"]
    steps = [R.steps(sr) for sr in range(R.LOWEST, R.HIGHEST, 100)]
    assert steps == list(range(40))


def test_the_scale_is_whole():
    s = R.scale()
    assert set(s["bits"]) == {str(x) for x in R.SHARES} and R.SCALE.stat().st_size < 4096
    for row in (s["beats"], *s["bits"].values(), *zip(*s["ladder"])):
        assert list(row) == sorted(set(row))
    assert all(len(row) == len(s["beats"]) for row in s["bits"].values())


def test_an_average_player_is_gold_however_many_clips_they_keep():
    rnd = random.Random(5)
    for n in (5, 10, 30, 90):
        ranks = sorted(R.rank([play(i, "Cassidy", k, h, s) for i, (k, s, h) in
                               enumerate(rank_scale.plays(.3, n, rnd))]).sr for _ in range(200))
        assert R.tier(ranks[100])[0] == "Gold", (n, ranks[100])


def test_placements_the_newest_clips_and_an_ordinary_clip():
    assert R.rank([]).to_place == 5 and R.rank([play(i) for i in range(4)]).sr is None
    good = [play(i, kills=4, heads=2, secs=5) for i in range(30)]
    high = R.rank(good).sr
    assert high - R.rank([*good, play(40, secs=8)]).sr < 60          # one weak clip hardly hurts
    assert R.rank([*good, *(play(40 + i, secs=8) for i in range(30))]).sr < high - 500  # old ones stop counting


def test_one_great_play_lifts_a_weak_rank():
    weak = [play(i, secs=7.5) for i in range(6)]
    assert R.rank([*weak, play(9, kills=5, secs=4)]).sr > R.rank(weak).sr + 100


def test_one_play_clipped_twice_counts_once():
    a = play(1)
    b = R.Play((START + timedelta(hours=1, seconds=-20)).isoformat(), a.hero, 3, 0, 6.1)
    assert len(R.rank([a, b, play(2)]).plays) == 2


@pytest.mark.parametrize("meta", [{}, {"kills": 0, "captured_at": "x"}, {"kills": 1, "captured_at": "x"}, {"kills": 3},
                                  {"kills": "many", "captured_at": "x"}, {"kills": 3, "captured_at": "x", "combo_seconds": []}])
def test_clips_that_cant_be_ranked(meta):
    assert R.play_of(meta) is None


def test_plays_are_kept_restored_and_cleaned(tmp_path):
    s = Stats(tmp_path / "stats.json")
    s.play(None)
    assert not s.dirty
    s.play(play(1, "Unknown"))
    s.play(play(1, "Ana"))  # you corrected the hero
    s.flush()
    s.play(play(1, "Ana"))
    assert not s.dirty and Stats(s.path).plays() == [play(1, "Ana")]
    for i in range(Stats.PLAYS + 20):
        s.play(play(i))
    assert len(s.plays()) == Stats.PLAYS and min(p.at for p in s.plays()) == play(20).at
    both = combine({"plays": {"b": ["Ana", 3, 0, 1, 0]}}, {"plays": {"a": ["Ana", 3, 0, 1, 0], "b": ["Mei", 3, 0, 1, 0]}}, max)
    assert both["plays"]["b"][0] == "Ana" and "a" in both["plays"]
    s.path.write_text(json.dumps({"plays": {"a": ["Ana", 3, 0, 1, 0], "b": 4, "c": ["Ana", "x", 0, 1, 0]}}), encoding="utf-8")
    assert [p.at for p in Stats(s.path).plays()] == ["a"]


@pytest.fixture
def page(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(S, "DATA_DIR", tmp_path)
    T.Fonts.init()
    app.setStyleSheet(T.stylesheet())
    p = RankPage(SimpleNamespace(stats=Stats(tmp_path / "stats.json"), s=copy.deepcopy(S.DEFAULTS), read_plays=lambda: None))
    p.resize(900, 700)
    p.show()
    yield p
    p.close()


def words(p):
    return " ".join(w.text() for w in p.findChildren(QLabel) if w.isVisibleTo(p))


def test_page_before_and_after_placements(page):
    assert "Keep 5 more clips" in words(page) and "Clips your rank comes from" not in words(page)
    for i in range(4):
        page.win.stats.play(play(i))
    page.refresh()
    assert "Keep 1 more clip with" in words(page)
    for i in range(4, 9):
        page.win.stats.play(play(i, "Roadhog"))
    page.refresh()
    QApplication.sendPostedEvents(None, 52)  # the old rows really go
    r = R.rank(page.win.stats.plays())
    assert page.name.text() == R.name(r.sr) and len(r.counted) == 3
    assert page.lists["counted"][1].count() == 3 and page.lists["other"][1].count() == 6
    assert page.roles["Tank"][1].text() != "Not placed" and page.roles["Support"][2].text() == "0 of 5 clips"


@pytest.mark.parametrize("px", [34, 48, 112])
def test_the_number_is_in_the_middle_of_its_badge(px):
    import numpy as np
    from PySide6.QtGui import QFontDatabase, QImage
    from PySide6.QtWidgets import QApplication
    from clipper import rank_page, theme as T
    app = QApplication.instance() or QApplication([])  # noqa: F841
    QFontDatabase.addApplicationFont("C:/Windows/Fonts/bahnschrift.ttf")
    T.Fonts.init()
    for sr in [None] + [R.LOWEST + 100 * i for i in range(5)]:
        im = rank_page.Badge(px, sr).grab().toImage().convertToFormat(QImage.Format_RGB32)
        a = np.frombuffer(im.constBits(), np.uint8).reshape(im.height(), -1, 4)[..., :3].max(axis=2).astype(float)
        k = a.shape[0] // 4
        ink = np.clip(a[k:-k, k:-k] - 90, 0, None) > 25
        ys, xs = np.nonzero(ink)
        assert abs(xs.min() + xs.max() + 1 - ink.shape[1]) <= 3 and abs(ys.min() + ys.max() + 1 - ink.shape[0]) <= 3, sr
