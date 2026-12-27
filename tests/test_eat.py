"""An ultimate you ate (D.Va's matrix, Sigma's grasp, Orisa's spin) has a small feed line of its own and makes a clip.

The lines are drawn here from what was measured on 26 December 2026, in 1080p pixels, NOT from the numbers in eat.py:
the owner's recordings (a mech destroyed with an ability; a player's line) and one video of today's game for the eaten
ultimate itself. So if eat.py looked for the wrong size, these tests would fail.
"""
import copy
import json
from collections import deque
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from clipper import eat, sessions, store
from clipper.cards import make_card
from clipper.combo import SaveGate
from clipper.detect import frac_to_px
from clipper.engine import Engine
from clipper.killfeed import KillFeed
from clipper.library import matcher
from clipper.rank import play_of
from clipper.review_page import badges
from clipper.settings import DEFAULTS, _merge
from clipper.settings_page import FIELDS

# measured, 1080p pixels
SMALL, PLAYER = 25, 35          # height of a small line and of a player's
BAR = 5
ROOM = {"icon": 60, "": 27}     # between the two bars, with an ability icon and without
ICON = (26, 20)                 # the ability's, 8 after your bar
ULT = 22                        # the eaten ultimate's, round, its middle 24 after their bar begins
FIGURE = (9, 13)                # a turret's or mech's figure, in the same place
DISC = 36                       # an ultimate that killed: a white disc between the bars
NAME_AT = 47                    # their name, from where their bar begins

CYAN, RED = ((140, 130, 30), (240, 240, 20)), ((70, 30, 160), (60, 20, 235))
GREEN, PURPLE = ((40, 130, 40), (60, 235, 70)), ((130, 40, 110), (235, 60, 200))
WORD = np.full((15, 56), 120, np.uint8)
cv2.putText(WORD, "PLAYER", (2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.42, 250, 1)
WHITE = (250, 250, 250)


def draw(img, slot, what="eat", x=1420, colours=(CYAN, RED), name=True, ult=ULT):
    """One feed line on a 1080p picture. what: eat, wide (an older look), mech, shot (a mech, with an ability),
    disc (a mech, with an ultimate), tall (a mech with a figure as tall as the line), kill, hit (a kill with an ability).
    name False: somebody else's."""
    (mine, my_bar), (theirs, their_bar) = colours
    h, mid = PLAYER if what in ("kill", "hit") else SMALL, round((28 * slot + 26 + 7.5) * 1.5)
    y0, y1 = mid - h // 2, mid - h // 2 + h
    room = ROOM["" if what in ("mech", "kill", "tall") else "icon"]
    end = x + 84 + 8 + 45                          # your name, your portrait, your bar
    b = end + BAR + room
    img[y0:y1, x - 9:end] = mine
    noise = np.random.default_rng(3).integers(20, 200, (5, 9, 3), np.uint8)
    img[y0 + 3:y1 - 3, end - 44:end - 2] = cv2.resize(noise, (42, h - 6), interpolation=cv2.INTER_CUBIC)
    img[y0:y1, end:end + BAR] = my_bar
    img[y0 + 1:y1 - 1, end + BAR + 2:b - 2] = (img[y0 + 1:y1 - 1, end + BAR + 2:b - 2] * .45).astype(np.uint8)
    img[y0:y1, b:b + BAR] = their_bar
    img[y0:y1, b + BAR:1875] = theirs
    cv2.putText(img, "SOMEONE", (b + (NAME_AT if h == SMALL else 70), mid + 7), cv2.FONT_HERSHEY_SIMPLEX, .62, WHITE, 2)
    cv2.polylines(img, [np.array([(b - 17, mid - 7), (b - 10, mid), (b - 17, mid + 7)])], False, WHITE, 3)
    if what == "disc":
        cv2.circle(img, (end + BAR + 21, mid), DISC // 2, WHITE, -1, cv2.LINE_AA)
        cv2.circle(img, (end + BAR + 21, mid), DISC // 2 - 5, (40, 40, 40), -1, cv2.LINE_AA)
    elif room == ROOM["icon"]:                     # a hexagon with lines through it
        x0, (w, t) = end + BAR + 8, ICON
        pts = np.array([(x0, mid), (x0 + w // 4, mid - t // 2), (x0 + 3 * w // 4, mid - t // 2), (x0 + w, mid),
                        (x0 + 3 * w // 4, mid + t // 2), (x0 + w // 4, mid + t // 2)])
        cv2.polylines(img, [pts], True, WHITE, 2, cv2.LINE_AA)
        cv2.line(img, (x0, mid), (x0 + w, mid), WHITE, 2)
    if what in ("eat", "wide"):
        half = (ult * 35 // 44 if what == "wide" else ult // 2, ult // 2)
        cv2.ellipse(img, (b + 24, mid), half, 0, 0, 360, WHITE, -1, cv2.LINE_AA)
        cv2.circle(img, (b + 24, mid), ult // 5, theirs, -1, cv2.LINE_AA)
    elif h == SMALL:
        fw, fh = (13, 20) if what == "tall" else FIGURE
        img[y0 + 3:y1 - 3, b + BAR + 3:b + 40] = tuple(c // 2 for c in theirs)
        cv2.ellipse(img, (b + 23, mid), (fw // 2, fh // 2), 0, 0, 360, WHITE, -1)
    else:
        img[y0 + 3:y1 - 3, b + BAR + 2:b + 62] = cv2.resize(noise, (55, h - 6), interpolation=cv2.INTER_CUBIC)
    if name:
        big = cv2.resize(WORD, None, fx=1.5, fy=1.5, interpolation=cv2.INTER_CUBIC)
        img[mid - 11:mid + 11, x:x + 84] = big[:22, :84, None]
    return img


def engine(hero="Sigma", heard=None, **profiles):
    s = copy.deepcopy(DEFAULTS)
    s["heroes"]["manual_hero"] = hero
    s["profiles"].update(profiles)
    e = Engine(s, (lambda k, d: heard.append(k)) if heard is not None else None)
    e.feed = KillFeed(Path("missing.png"), e.regions["killfeed"])
    e.feed.name, e.feed._shifted, e.finder = WORD, [], None
    for w in (e.eat, e.env):
        if w:
            w.samples = None
    return e


def background(kind, i=0):
    """Only as much of the screen as the kill feed needs: the rest costs time and is never looked at."""
    if kind == "sky":
        return np.full((440, 1920, 3), (240, 200, 90), np.uint8)
    if kind == "busy":
        rng = np.random.default_rng(5)
        img = cv2.resize(rng.integers(0, 255, (11, 48, 3), np.uint8), (1920, 440), interpolation=cv2.INTER_CUBIC)
        return np.roll(img, 9 * i, axis=1)
    return np.full((440, 1920, 3), (40, 35, 30), np.uint8)


def look(e, img, t, scale=1.0):
    """One frame of a 1080p game, or of one that many times larger."""
    w, h = round(1920 * scale), round(1080 * scale)
    x0, y0, x1, y1 = frac_to_px(e.regions["killfeed"], 1920, 1080)
    a0, b0, a1, b1 = frac_to_px(e.regions["killfeed"], w, h)
    feed = cv2.resize(img[y0:y1, x0:x1], (a1 - a0, b1 - b0), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    a0, b0, a1, b1 = frac_to_px(e.regions["elim"], w, h)
    return e.process({"elim": np.zeros((b1 - b0, a1 - a0, 3), np.uint8), "killfeed": feed}, w, h, t)


def play(events, e=None, scale=1.0, scene="dark", until=22.0, fps=10, **how):
    """events: (second, what, changes to draw). The lines stay 7.4 s, newest on top. Returns (engine, clips)."""
    e, out = e or engine(), []
    for i in range(int(until * fps)):
        t, img = i / fps, background(scene, i)
        for slot, (_, what, more) in enumerate(sorted((v for v in events if v[0] <= t < v[0] + 7.4), key=lambda v: -v[0])):
            draw(img, slot, what, **{**how, **more})
        if req := look(e, img, 100 + t, scale):
            out.append(req)
    if req := e.finish(100 + until):
        out.append(req)
    return e, out


@pytest.mark.parametrize("scale", [2 / 3, 1, 4 / 3, 2])  # 720p, 1080p, 1440p, 4K
@pytest.mark.parametrize("scene", ["dark", "sky", "busy"])
def test_an_eaten_ultimate_is_one_clip_and_no_kill(scale, scene):
    heard = []
    e, got = play([(1.0, "eat", {})], engine(heard=heard), scale, scene, until=12)
    assert [(r.label, r.kills, len(r.eats)) for r in got] == [("UltEat", 0, 1)]
    assert e.stats["kills"] == 0 and e.life_kills == 0 and not {"kill", "headshot", "ult_kill", "death"} & set(heard)
    assert 101 <= got[0].start == got[0].end < 102.7
    d = json.loads(json.dumps(got[0].to_dict()))
    assert d["ult_eats"] == 1 and d["reason"] == "Ate an ultimate" and badges(d) == ["Ate an ultimate"]
    assert play_of({**d, "kills": 2, "captured_at": "2026-12-26T20:00:00"}) is None  # not a play for your rank


@pytest.mark.parametrize("colours", [(CYAN, RED), (GREEN, PURPLE), (RED, CYAN), (PURPLE, GREEN)])
def test_any_colours_and_the_older_look(colours):
    for what in ("eat", "wide"):
        assert [r.label for r in play([(1.0, what, {})], until=12, colours=colours)[1]] == ["UltEat"]


@pytest.mark.parametrize("what", ["mech", "shot", "disc", "tall"])
@pytest.mark.parametrize("scale", [2 / 3, 1, 4 / 3])
def test_turrets_and_mechs_are_not_eaten(what, scale):
    e, got = play([(1.0, what, {})], scale=scale, until=12)
    assert got == [] and e.stats["kills"] == 0


@pytest.mark.parametrize("what", ["kill", "hit"])
def test_a_kill_is_still_only_a_kill(what):
    e, got = play([(1.0, what, {})], until=12)
    assert got == [] and e.stats["kills"] == 1


def test_portraits_are_not_bars():
    """A real line (Dec 26) between the two names: stripes in its portraits once passed for the bars of a small line."""
    real = cv2.imread(str(Path(__file__).with_name("kill_line_portraits.png")))
    for k in (2 / 3, 1, 4 / 3, 2):
        assert eat.measure(cv2.resize(real, None, fx=k, fy=k)) == (0, 0)


def test_only_your_own_and_only_heroes_who_can():
    assert play([(1.0, "eat", {"name": False})], until=12)[1] == []            # a teammate ate it
    img = draw(background("dark"), 0, "eat", name=False)                       # yours was eaten: your name on the right
    img[50 - 11:50 + 11, 1780:1864] = cv2.resize(WORD, (84, 22))[..., None]
    e = engine()
    assert not any(look(e, img, 100 + i / 10) for i in range(120)) and not e.extra.eats
    assert play([(1.0, "eat", {})], engine("Cassidy"), until=12)[1] == []
    assert play([(1.0, "eat", {})], engine(eat=False), until=12)[1] == []
    for hero in ("D.Va", "Orisa", "Unknown"):
        assert len(play([(1.0, "eat", {})], engine(hero), until=12)[1]) == 1


def test_sizes_around_the_measured_one():
    """Real is 22. It still works from 19 to 24, and a mech's figure (9 to 15) stays well outside that."""
    found = [n for n in (9, 13, 15, 16, 19, 22, 24) if play([(1.0, "eat", {"ult": n})], until=10.5)[1]]
    assert found == [19, 22, 24]


def test_a_line_that_was_there_already_is_old_news():
    assert play([(0.0, "eat", {})], until=12)[1] == []


def test_the_same_line_again_is_not_another_one():
    """The feed is hidden for 3 s (the hero list, a flash), then the line is back."""
    e, n = engine(), 0
    for i in range(80):
        img = background("dark")
        if i >= 10 and not 20 <= i < 50:
            draw(img, 0, "eat")
        look(e, img, 100 + i / 10)
        n = max(n, len(e.extra.eats))
    assert n == 1


def test_two_eaten_in_one_fight_are_one_clip():
    _, got = play([(1.0, "eat", {}), (3.0, "eat", {"x": 1330})])
    assert [(r.label, len(r.eats)) for r in got] == [("UltEat", 2)]


def test_one_clip_with_a_multikill_which_stays_as_it_was():
    kills = [(2.0, "kill", {"x": 1330}), (3.5, "kill", {"x": 1360}), (5.0, "kill", {"x": 1400})]
    alone = play(kills)[1]
    assert [(r.label, r.kills) for r in alone] == [("Triple", 3)]
    for when in (1.0, 2.8, 6.5):
        e, got = play([*kills, (when, "eat", {"x": 1450})])
        assert [(r.label, r.kills, len(r.eats)) for r in got] == [("Triple", 3, 1)]
        assert got[0].duration == pytest.approx(alone[0].duration, abs=.15) and e.stats["kills"] == 3
        assert badges(got[0].to_dict()) == ["Ate an ultimate"]


def test_an_eat_does_not_break_up_a_slow_triple():
    """Two kills, one eaten, and the third kill 7 s after the first: still a triple."""
    _, got = play([(1.0, "kill", {"x": 1330}), (2.0, "eat", {"x": 1450}), (3.0, "kill", {"x": 1360}),
                   (8.0, "kill", {"x": 1400})])
    assert [(r.label, r.kills, len(r.eats)) for r in got] == [("Triple", 3, 1)]


def test_with_one_kill():
    _, got = play([(1.0, "eat", {}), (3.0, "kill", {"x": 1330})])
    assert [(r.label, r.kills, len(r.marks), len(r.eats)) for r in got] == [("UltEat", 1, 1, 1)]


def test_a_clip_you_saved_yourself_has_it_already():
    _, (req,) = play([(1.0, "eat", {})], until=12)
    gate = SaveGate()
    assert gate.check(req, 110) == ""
    gate.mark_saved(105)
    assert gate.check(req, 110)
    req.eats.append(106)
    assert gate.check(req, 110) == ""


def test_samples_are_kept_and_never_stop_the_watcher(tmp_path):
    w = eat.EatWatcher(tmp_path / "s")
    e = engine()
    e.eat = w
    play([(1.0, "eat", {}), (4.0, "shot", {"x": 1330})], e, until=9)
    assert sorted(p.name.split("_")[2] for p in (tmp_path / "s").iterdir()) == ["eat", "near"]
    (tmp_path / "file").write_text("x")
    bad = eat.EatWatcher(tmp_path / "file")
    bad._keep(np.zeros((48, 200, 3), np.uint8), (22, 22), True)
    for shape in ((0, 0, 3), (3, 400, 3), (48, 20, 3), (48, 400, 3)):
        for fill in (0, 255):
            assert eat.measure(np.full(shape, fill, np.uint8)) == (0, 0)


# ---- whole recordings
def test_a_recording_remembers_it():
    kill = SimpleNamespace(headshot=False, env=False, ult=False)
    log = sessions.SessionLog.__new__(sessions.SessionLog)
    log._new, log._kills, log.live = deque(), [], None
    log.eat(105.0), log.kill(120.0, kill, "Sigma")
    log.live = {"started": 1000.0, "seconds": 300, "heroes": [{"t": 0, "hero": "Sigma"}], "kills": [], "deaths": [], "clips": []}
    log._place(100.0, False)
    d = sessions._details({**log.live, "kills": [{"t": 20.0, "hero": "Sigma"}]}, Path("r.mp4"), 0.0, 300.0)
    assert d["eats"] == [5.0] and d["ult_eats"] == 1 and d["kills"] == 1
    r = store.ClipItem(Path("r.mp4"), d)
    s = copy.deepcopy(DEFAULTS)
    (m,) = sessions.best_moments(r, s)
    assert (m.label, m.kills, m.hero) == ("UltEat", 0, "Sigma") and m.start < 5 < m.end
    assert sessions.moment_between(r, 0, 10).req.eats == [5.0]
    s["profiles"]["eat"] = False
    assert sessions.best_moments(r, s) == []
    old = store.ClipItem(Path("o.mp4"), {k: v for k, v in d.items() if "eat" not in k})
    assert sessions.best_moments(old, copy.deepcopy(DEFAULTS)) == []


def test_words():
    assert store.ClipItem(Path("a.mp4"), {"label": "UltEat"}).title == "ATE AN ULTIMATE"
    assert badges({"ult_eats": 2, "env_kills": 1}) == ["Environmental kill", "Ate 2 ultimates"]
    it = store.ClipItem(Path("a.mp4"), {"label": "UltEat", "ult_eats": 1, "captured_at": "2026-12-26T20:00:00"})
    assert make_card(it, it.when).words() == ["ate ultimate"]
    assert matcher("ate")(it, it.when) and matcher("ultimate")(it, it.when)
    plain = store.ClipItem(Path("b.mp4"), {"label": "Triple", "kills": 3})  # a clip from before this
    assert make_card(plain, None).words() == ["3 kills"] and not matcher("ate")(plain, it.when)


def test_settings_from_before_have_it_on():
    assert _merge(DEFAULTS, {"profiles": {"env": False}})["profiles"]["eat"] is True
    assert ("profiles", "eat") in {row[:2] for section in FIELDS for row in section[2]}
