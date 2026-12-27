"""What makes a clip good, what the coach saw in it, and what your answers change."""
import json
import random

import numpy as np
import pytest

from clipper import looks, score as X, settings as S
from clipper.coach import hud, play, scan
from clipper.maker import kills as maker_kills


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "DATA_DIR", tmp_path)
    return tmp_path


def look(*odds, kind="match", size=6, health=100, flick=0, head=False, died=None, ghosts=0, gap=3.0):
    """odds: (us, them) at each kill."""
    return {"v": 1, "kind": kind, "size": size, "ghosts": ghosts, "died": died, "kills": [
        {"t": 4 + gap * i, "head": head, "us": a, "them": b, "health": health, "flick": flick} for i, (a, b) in enumerate(odds)]}


def worth(l, hero="Cassidy", **kw):
    return X.value(X.features(hero, len(l["kills"]), 0, 6.0, look=l, **kw))


EVEN = look((6, 6), (6, 5), (6, 4))


def test_a_kill_more_counts_more_than_speed():
    fast = X.value(X.features("Cassidy", 2, 0, .5))
    slow = X.value(X.features("Cassidy", 3, 0, 9.0))
    assert slow > fast * 1.2   # the old score had it the other way round
    assert X.value(X.features("Cassidy", 4, 0, 9.0)) > slow


def test_outnumbered_is_worth_more_and_tidying_up_less():
    assert worth(look((3, 6), (3, 5), (3, 4))) > worth(EVEN) > worth(look((6, 3), (6, 2), (6, 1)))
    assert worth(look((3, 6), (3, 5))) > worth(look((6, 2), (6, 1))) * 1.8


def test_being_ahead_through_your_own_kills_is_no_head_start():
    f = X.features("Cassidy", 4, 0, 9, look=look((6, 6), (6, 5), (6, 4), (6, 3)))
    assert f["ahead"] == 0 and f["opener"] == 1
    assert X.features("Cassidy", 2, 0, 3, look=look((6, 3), (6, 2)))["ahead"] == 3


def test_health_flicks_and_ultimates():
    assert worth({**EVEN, "kills": [{**k, "health": 8} for k in EVEN["kills"]]}) > worth(EVEN)
    assert worth({**EVEN, "kills": [{**k, "flick": 35} for k in EVEN["kills"]]}) > worth(EVEN)
    assert worth(EVEN, ult_kills=3) < worth(EVEN) * .7
    assert worth({**EVEN, "died": 1.0}) < worth(EVEN)


def test_unknown_neither_helps_nor_hurts():
    blind = X.value(X.features("Cassidy", 3, 0, 6.0))
    assert worth(look((6, 1), (6, 1), (6, 1))) < blind < worth(look((3, 6), (3, 6), (3, 6)))
    unread = look((None, None), (None, None), (None, None), health=None)
    assert set(X.features("Cassidy", 3, 0, 6.0, look=unread)) == {"kills", "ult", "env", "heads", "fast", "flick", "died"}


def test_heroes_are_compared_with_their_own_kind():
    def b(hero, heads):
        return X.beats(hero, X.features(hero, 2, heads, 3.0))
    assert b("Widowmaker", 2) < b("Bastion", 2) and b("Reinhardt", 2) == b("Reinhardt", 0)
    assert X.headshot_share("Somebody New") == X.USUAL


def test_better_than_so_many_percent():
    rnd, got = random.Random(3), []
    for kills, secs, heads, l in X.model(.3, 600, rnd):
        got.append(X.beats("Cassidy", X.features("Cassidy", kills, heads, secs, 0, l)))
    assert .45 < sorted(got)[300] < .55 and all(0 <= g < 1 for g in got)
    six = X.features("Cassidy", 6, 6, 5, look=look(*[(3, 6)] * 6, head=True, gap=1, flick=30, health=5))
    assert .99 < X.beats("Cassidy", six) < 1


def test_reasons_in_words():
    good, bad = X.reasons("Widowmaker", 3, 0, 9, look=look((3, 6), (3, 5), (3, 4), health=9, flick=28, head=True))
    assert good == ["3 kills in 6.0 s", "3 against 6", "9% health", "3 headshots", "28° flick"] and not bad
    good, bad = X.reasons("Cassidy", 2, 0, 9, 1, look((6, 2), (6, 1), gap=6))
    assert good == ["2 kills in 6.0 s"] and bad == ["already 6 against 2", "1 with ultimate", "far apart"]
    assert "opened the fight" in X.reasons("Cassidy", 2, 0, 9, look=EVEN)[0]


# ---------------------------------------------------------------- your answers
def test_answers_move_the_weights_towards_you():
    speed = X.features("Cassidy", 2, 0, 1.0), X.features("Cassidy", 3, 0, 12.0)   # you like the fast one better
    assert X.value(speed[0]) < X.value(speed[1]) and X.learn([]) == X.WEIGHTS
    once, often = X.learn([speed]), X.learn([speed] * 12)
    assert X.WEIGHTS["fast"] < once["fast"] < often["fast"] and once["kills"] > often["kills"] > 0
    assert X.value(speed[0], often) > X.value(speed[1], often)
    assert X.agrees([speed], X.WEIGHTS) == 0 and X.agrees([speed], often) == 1


def test_answers_that_agree_change_little_and_nonsense_stays_in_bounds():
    ok = X.features("Cassidy", 5, 0, 8), X.features("Cassidy", 2, 0, 8)
    assert all(abs(X.learn([ok] * 20)[k] - X.WEIGHTS[k]) < .1 for k in X.FEATURES)
    wild = X.learn([(ok[1], ok[0])] * 300)
    assert all(np.isfinite(v) and abs(v - X.WEIGHTS[k]) <= 2.5 * max(.08, .5 * abs(X.WEIGHTS[k])) + 1e-9 for k, v in wild.items())


# ---------------------------------------------------------------- where it's kept
def meta(at="2026-12-01T20:00:00", kills=3, **kw):
    return {"captured_at": at, "hero": "Cassidy", "kills": kills, "headshots": 0, "combo_seconds": 6.0,
            "markers": [{"t_from_end": -9 + 3 * i, "hs": False} for i in range(kills)], **kw}


def test_what_the_coach_saw_changes_the_score_and_is_kept(home):
    before = looks.value(meta())
    assert looks.shared().add([{"captured_at": meta()["captured_at"], "look": look((3, 6), (3, 5), (3, 4))}])
    assert looks.value(meta()) > before * 1.2
    assert not looks.shared().add([{"captured_at": meta()["captured_at"], "look": look((3, 6), (3, 5), (3, 4))}])
    again = looks.Looks(home / "plays.json").read()
    assert again.looks == looks.shared().looks and again.weights == X.WEIGHTS


@pytest.mark.parametrize("text", ["{", "[]", '{"looks": 3, "weights": {"kills": "a"}}',
                                  '{"looks": {"a": {"kind": "match"}, "b": {"kind": "match", "size": 5, "kills": [{"t": "x"}]}}}'])
def test_a_damaged_file_is_no_problem(home, text):
    (home / "plays.json").write_text(text, "utf-8")
    assert looks.shared().looks == {} and looks.shared().weights == X.WEIGHTS and looks.value(meta()) > 0


def test_what_is_no_play_goes_to_the_end(home):
    looks.shared().add([{"captured_at": k, "look": l} for k, l in (
        ("range", look(*[(None, None)] * 6, kind="elsewhere", size=0)), ("again", look(*[(None, None)] * 3, kind="replay", size=0)),
        ("cam", look(ghosts=2)))])
    real = looks.value(meta("real", 2))
    assert all(looks.value(m) < real for m in (meta("range", 6), meta("cam", 2)))
    assert looks.value(meta("again")) < looks.value(meta("the play itself"))
    assert looks.value({}) < real and looks.value({"kills": "many"}) == 0


def test_a_montage_uses_the_same_score(home, tmp_path, monkeypatch):
    clip = tmp_path / "a.mp4"
    clip.with_suffix(".json").write_text(json.dumps({**meta(), "score": 99}), "utf-8")
    assert maker_kills.info(str(clip))["score"] == round(looks.value(meta()), 2)


# ---------------------------------------------------------------- what the coach looks at
def track(us=5, them=5, n=100, **kw):
    us, them = (x if isinstance(x, list) else [x] * n for x in (us, them))
    t = [i * .2 for i in range(n)]
    d = dict(t=t, us=us, them=them, hp=[200] * n, hp_max=[200] * n, ult=[0] * n, slots=[[]] * n, dead=[False] * n,
             ammo=[None] * n, scoped=[False] * n, replay=[False] * n)
    return scan.Track(**{**{k: v for k, v in d.items() if k in scan.Track.__dataclass_fields__}, **kw})


def test_the_numbers_at_each_kill():
    tr = track(them=[5] * 30 + [4] * 70, hp=[200] * 55 + [30] * 45)
    got = play.look(tr, [5.0, 12.0], [True, False], [{"kill": True, "t": 4.9, "kind": "clean", "size": 22.4}], 5, [13.0])
    a, b = got["kills"]
    assert (a["us"], a["them"], a["head"], a["flick"], a["health"]) == (5, 5, True, 22, 100)
    assert (b["them"], b["health"], b["flick"]) == (4, 15, 0) and got["died"] == 1.0 and got["kind"] == play.MATCH


def test_one_wrong_reading_of_your_health_is_ignored():
    hp = [200] * 100
    hp[25] = 2
    assert play.look(track(hp=hp), [5.0], [False], [], 5, [])["kills"][0]["health"] == 100


def test_the_kill_cam_the_range_and_a_replay_are_told_apart():
    dead = [60 <= i < 80 for i in range(100)]
    got = play.look(track(dead=dead), [5.0, 13.0, 13.6], [False] * 3, [], 5, [11.0])
    assert got["ghosts"] == 2 and [k["t"] for k in got["kills"]] == [5.0]
    assert play.kind_of(track(us=None, them=None), 0) == play.ELSEWHERE
    assert play.kind_of(track(us=None, them=None, hp=[None] * 100), 0) == play.UNREAD
    assert play.kind_of(track(us=None, them=None, replay=[True] * 50 + [False] * 50), 0) == play.REPLAY


def numbers(now: str, full: str, start=48, lost=()):
    """The health display with these numbers, in the shapes the reader knows."""
    img = np.zeros((1080, 1920, 3), np.uint8)
    sheet = hud.imread(hud.ASSETS / "taught" / "digits.png", hud.cv2.IMREAD_GRAYSCALE)
    y, x, _, _ = hud.HEALTH[0], hud.HEALTH[2], 0, 0

    def put(d, at, top, w, h):
        tile = hud.cv2.resize(sheet[:, d * hud.WIDE:(d + 1) * hud.WIDE], (w, h), interpolation=hud.cv2.INTER_AREA)
        img[y + top:y + top + h, x + at:x + at + w] = tile[..., None]
    for i, c in enumerate(now):
        if i not in lost:
            put(int(c), start + 16 * i, 9, 15, 21)
    for i, c in enumerate(full):
        put(int(c), start + 16 * len(now) + 15 + 14 * i, 10, 12, 16)
    return img


def test_health_with_a_digit_missing_is_not_read_as_a_low_one():
    assert hud._health(numbers("200", "200")) == (200, 200) and hud._health(numbers("35", "200")) == (35, 200)
    assert hud._health(numbers("200", "200", lost=(1, 2)))[0] is None  # not 2
    assert hud._health(numbers("200", "200", lost=(0,)))[0] is None    # not 0
    assert hud._health(numbers("245", "250", lost=(0,)))[0] is None    # not 45
    assert hud._health(numbers("90", "200", start=22)) == (90, 200)    # with one icon less in front
