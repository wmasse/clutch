import copy
import json
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402
from clipper import looks, rank as R, score, settings as S, theme as T  # noqa: E402
from clipper.rank_page import PlayRow, RankPage  # noqa: E402
from clipper.store import ClipItem  # noqa: E402
from clipper.stats import Stats, combine  # noqa: E402

START = datetime(2026, 12, 1, 20)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "DATA_DIR", tmp_path)


def saw(p, *odds, **kw):
    """The coach watched this play: (us, them) at each kill."""
    odds = odds or ((5, 5),) * p.kills
    look = {"v": 1, "kind": "match", "size": 5, "ghosts": 0, "died": None, "kills": [
        {"t": 2.0 * i, "head": False, "us": a, "them": b, "health": 100, "flick": 0} for i, (a, b) in enumerate(odds)], **kw}
    looks.shared().add([{"captured_at": p.at, "look": look}])
    return p


def play(i=0, hero="Cassidy", kills=3, heads=0, secs=6.0, ult=0):
    return R.Play((START + timedelta(hours=i)).isoformat(), hero, kills, heads, secs, ult)


def test_harder_plays_score_higher():
    base = play().beats
    assert play(kills=4).beats > base and play(secs=2).beats > base and play(heads=1).beats > base
    assert play(ult=3).beats < base
    assert play(kills=6, heads=6, secs=3).sr <= R.HIGHEST and play(kills=2, secs=30).sr >= R.LOWEST


def test_tiers_and_divisions():
    assert [R.name(sr) for sr in (1000, 1099, 1100, 1499, 1500, 2464, 4999, 5000)] == [
        "Bronze 5", "Bronze 5", "Bronze 4", "Bronze 1", "Silver 5", "Gold 1", "Champion 1", "Champion 1"]
    steps = [R.steps(sr) for sr in range(R.LOWEST, R.HIGHEST, 100)]
    assert steps == list(range(40))


def test_an_average_player_is_gold_however_many_clips_they_keep():
    rnd = random.Random(5)
    for n in (5, 10, 30, 90):
        ranks = sorted(R.rank([play(i, "Cassidy", k, h, s) for i, (k, s, h, _) in
                               enumerate(score.model(.3, n, rnd))]).sr for _ in range(200))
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


def test_what_does_not_count_is_left_out_and_says_why():
    ps = [play(i) for i in range(5)]
    saw(ps[0])
    saw(ps[1], (None, None), kind="elsewhere", size=0)
    again = R.Play((START + timedelta(hours=2, minutes=9)).isoformat(), "Cassidy", 3, 0, 6)
    saw(again, kind="replay", size=0)
    saw(ps[3], *(), kills=[], ghosts=3)
    r = R.rank([*ps, again])
    assert {p.at for p in r.plays} == {ps[0].at, ps[2].at, ps[4].at} and r.sr is None
    why = {p.at: w for p, w in r.left_out}
    assert "match" in why[ps[1].at] and "Play of the Match" in why[again.at] and "killer" in why[ps[3].at]


def test_bots_the_coach_found_in_a_clip_you_asked_for_do_not_count():
    ps = [play(i) for i in range(6)]
    saw(ps[2], bots=True)
    r = R.rank(ps)
    assert len(r.plays) == 5 and [(p.at, w) for p, w in r.left_out] == [(ps[2].at, "Against bots")]


def test_a_replay_counts_when_the_play_itself_was_missed():
    p = saw(play(1), kind="replay", size=0)
    assert R.rank([p, play(5)]).left_out == () and len(R.rank([p, play(5)]).plays) == 2


def test_a_display_whose_counter_is_never_found_loses_no_clips():
    ps = [saw(play(i), (None, None), kind="elsewhere", size=0) for i in range(5)]
    assert len(R.rank(ps).plays) == 5


def test_a_clip_you_asked_for_counts_once_the_coach_finds_kills_in_it():
    m = {"captured_at": play(1).at, "manual": True, "kills": 0, "hero": "Ana", "combo_seconds": 0}
    assert R.play_of(m) is None
    saw(play(1), (5, 5), (5, 4))
    assert (p := R.play_of(m)).kills == 2 and p.seconds == 2.0


def test_two_clips_to_compare_are_close_and_new():
    ps = [saw(play(1, kills=2), (3, 5), (3, 4)), saw(play(2, secs=2)), saw(play(3, kills=5)), play(4)]
    rnd = random.Random(1)
    a, b = R.pair(ps, [], rnd)
    asked = [[a.at, b.at]]
    while two := R.pair(ps, asked, rnd):
        assert {two[0].at, two[1].at} not in [set(x) for x in asked] and ps[3] not in two
        asked.append([p.at for p in two])
    assert len(asked) == 3 and R.pair([], []) is None


def test_answers_are_kept_restored_and_cleaned(tmp_path):
    s = Stats(tmp_path / "stats.json")
    s.answer(play(1), play(2, kills=4))
    s.answer(play(2, kills=4), play(1))   # you changed your mind
    s.flush()
    (row,) = Stats(s.path).answers()
    assert row[:2] == [play(2).at, play(1).at] and row[2]["kills"] > row[3]["kills"]
    assert combine({}, {"answers": [row]}, max)["answers"] == [row] == combine({"answers": [row]}, {"answers": [row]}, max)["answers"]
    s.path.write_text(json.dumps({"answers": [row, 3, ["a", "b", {}, {"kills": "x"}]]}), encoding="utf-8")
    s = Stats(s.path)
    assert s.answers() == [row]
    s.forget_answers()
    s.flush()
    assert Stats(s.path).answers() == []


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
    T.Fonts.init()
    app.setStyleSheet(T.stylesheet())
    clips = []
    win = SimpleNamespace(stats=Stats(tmp_path / "stats.json"), s=copy.deepcopy(S.DEFAULTS), read_plays=lambda: None, clips=clips,
                          saved_clips=lambda: clips, watched=[], opened=[], coach_state=lambda path: "")
    win.watch_clips, win.show_play = win.watched.extend, win.opened.append
    p = RankPage(win)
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


def fill(page, n=5):
    for i in range(n):
        page.win.stats.play(play(i, kills=2 + i % 3))
        page.win.clips.append(ClipItem(Path(f"C:/clips/{i}.mp4"), {"captured_at": play(i).at, "markers": []}))


def test_the_coach_is_asked_to_watch_what_it_hasnt(page):
    fill(page)
    saw(play(0, kills=2), (2, 5), (2, 4))
    page.refresh()
    assert page.watch.isVisibleTo(page) and "4 clips below" in words(page) and not page.teach.isVisibleTo(page)
    page.watch_btn.click()
    assert sorted(p.name for p in page.win.watched) == ["1.mp4", "2.mp4", "3.mp4", "4.mp4"]
    page.win.coach_state = lambda path: "waiting"
    page.refresh()
    assert "watching 4 clips" in words(page) and not page.watch_btn.isVisibleTo(page)
    page.win.coach_state = lambda path: "failed"
    page.refresh()
    assert not page.watch.isVisibleTo(page)


def test_a_row_says_why_and_opens_the_clip(page):
    fill(page)
    saw(play(0, kills=2), (2, 5), (2, 4))
    page.refresh()
    row = next(r for r in page.findChildren(PlayRow) if "2 against 5" in r.accessibleName())
    row.click()
    assert page.win.opened[0].at == play(0).at


def test_comparing_two_clips_teaches_the_score(page, monkeypatch):
    from clipper import rank_page
    monkeypatch.setattr(rank_page.Player, "load", lambda *a, **k: None)
    monkeypatch.setattr(rank_page, "confirm", lambda *a, **k: True)
    fill(page)
    for i in range(5):
        saw(play(i, kills=2 + i % 3), *[(5 - i, 5)] * (2 + i % 3))
    page.refresh()
    page.teach_btn.click()
    d = page.dialog
    two = d.two
    d.second.click()
    assert page.win.stats.answers()[0][:2] == [two[1].at, two[0].at] and "1 answer" in d.count.text()
    skipped = d.two
    d.skip.click()
    assert d.two is None or {p.at for p in d.two} != {p.at for p in skipped}
    while d.two:
        d.first.click()
    assert not d.first.isEnabled()
    d.accept()
    n = len(page.win.stats.answers())
    assert f"{n} answers so far" in words(page) and looks.shared().weights != score.WEIGHTS
    page.forget_btn.click()
    assert looks.shared().weights == score.WEIGHTS and not page.forget_btn.isVisibleTo(page)


def test_the_comparison_closes_when_you_go_back_to_the_game(page, monkeypatch):
    from clipper import rank_page
    monkeypatch.setattr(rank_page.Player, "load", lambda *a, **k: None)
    fill(page)
    for i in range(5):
        saw(play(i, kills=2 + i % 3))
    page.refresh()
    page.compare()
    page.unload()
    assert page.dialog is None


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
