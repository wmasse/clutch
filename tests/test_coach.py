"""What the coach reads, works out and says. Pictures and movements are made here; nothing is from a real game."""
import json

import numpy as np
import pytest

from clipper.coach import advice, aim, habits, hud, match, place, reads, reports, sens


def death(t, **kw):
    return {**match.Death(t, us=5, them=5).__dict__, **kw}


def fight(start, **kw):
    return {**match.Fight(start, start + 20).__dict__, **kw}


def game(**kw):
    """Ten minutes with a few habits in it."""
    m = match.Match(600.0, 5, 540.0).to_dict()
    m["read"] = {"alive": .8, "health": .8, "ult": .9}
    m["deaths"] = [death(100.0, us=3, them=5, stayed=7.0, alive_for=60, order=3, fight=0),
                   death(200.0, us=2, them=4, stayed=9.0, alive_for=60, order=4, fight=1),
                   death(300.0, us=3, them=5, stayed=5.0, alive_for=60, order=3, fight=2),
                   death(420.0, first=True, alive_for=60, order=1, fight=3)]
    m["fights"] = [fight(85, lost=3, won_=1, first="us", result="lost", you_died=True),
                   fight(180, lost=4, won_=1, first="us", result="lost", you_died=True),
                   fight(285, lost=3, won_=0, first="us", result="lost", you_died=True),
                   fight(415, lost=2, won_=4, first="us", result="won", kills=2, you_died=True),
                   fight(500, lost=1, won_=4, first="them", you_first=True, result="won", kills=3)]
    m["kills"] = [425.0, 430.0, 501.0, 504.0, 507.0]
    m["ults"] = [{**match.Ult(300.0, 500.0).__dict__, "kills": 3, "held": 90.0, "fights": 1, "ahead": 0}]
    m["lines"] = [(0, 5, 5), (88, 4, 5), (92, 3, 5), (120, 5, 5), (500, 5, 3), (510, 5, 1), (520, 5, 5)]
    m.update(kw)
    return m


# ---------------------------------------------------------------- advice
WIDOW = lambda t: "Widowmaker"  # noqa: E731


def test_the_most_costly_habit_comes_first_with_its_moments():
    work, good = advice.pick(advice.findings(game()))
    assert work[0].key == "lost" and [x[0] for x in work[0].moments] == [100, 200, 300]
    assert [x[2] for x in work[0].moments] == [93, 191, 295]            # the decision, not the death
    assert len(work) <= 3 and good and all(f.good for f in good)
    assert "4 deaths in 9 minutes alive" in advice.verdict(game(), work, good)


def test_once_is_shown_as_a_moment_and_not_as_a_habit():
    m = game(deaths=[death(100.0, stayed=9.0, us=2, them=5)], fights=[], ults=[])
    f, = [f for f in advice.findings(m) if not f.good]
    assert f.title == "Stayed in a lost fight" and "isn't a habit" in f.seen


def test_dying_with_the_ultimate_ready_is_not_a_mistake():
    m = game(deaths=[death(t, ult=100) for t in (100.0, 200.0, 300.0)], fights=[], ults=[])
    assert not [f for f in advice.findings(m) if not f.good]


def test_nothing_is_said_about_a_game_without_deaths_or_fights():
    m = game(deaths=[], fights=[], ults=[], kills=[])
    work, good = advice.pick(advice.findings(m))
    assert not work and "Nothing stands out" in advice.verdict(m, work, good) and advice.calls(m) == []
    assert advice.figures(m)["fights"] == 0


def keys(d, hero="Widowmaker"):
    return [r.key for r in reads.of_death(d, hero)]


def test_a_way_out_only_counts_when_there_was_time_to_use_it():
    ready = dict(waits=[(1495, 0)], opened=170.0)
    assert keys(death(100.0, warned=4.8, **ready))[0] == "unused"
    assert "unused" not in keys(death(100.0, warned=.4, **ready))       # nobody gets away in that time
    assert "unused" not in keys(death(100.0, warned=4.8, **ready), "Ana")
    assert "unused" not in keys(death(100.0, warned=4.8, waits=[], opened=170.0))   # couldn't be read
    r = reads.of_death(death(100.0, warned=4.8, **ready), "Widowmaker")[0]
    assert r.fix_at == pytest.approx(95.2) and "from behind you" in r.seen


def test_a_way_out_that_was_used_before():
    d = dict(waits=[(1495, 6)], spent=[(1495, 4.0)])
    assert "before this attack began" in reads.of_death(death(100.0, warned=.5, **d), "Widowmaker")[0].seen
    assert "earlier attack" in reads.of_death(death(100.0, warned=.5, fled=True, **d), "Widowmaker")[0].seen
    assert "stayed close" in reads.of_death(death(100.0, warned=5.0, **d), "Widowmaker")[0].seen


def test_a_trade_is_fine_unless_the_fight_was_won():
    assert keys(death(100.0, traded=True, held=9.0)) == [] == keys(death(100.0, since_kill=2.0, held=9.0))
    assert keys(death(100.0, us=5, them=2, ahead_for=6.0, since_kill=2.0)) == ["won"]
    note, = advice.calls(game(deaths=[death(100.0, traded=True)]))
    assert note["good"] and "Nothing to fix" in note["do"]


def test_in_overtime_nobody_is_told_to_leave():
    d = dict(us=2, them=4, stayed=8.0, warned=5.0, waits=[(1495, 0)], low_for=6.0, low_shots=2, alive_for=9.0)
    assert {"lost", "unused", "low", "trickle"} <= set(keys(death(100.0, **d)))
    assert keys(death(100.0, overtime=True, **d)) == []
    note, = advice.calls(game(deaths=[death(100.0, overtime=True, **d)]), WIDOW)
    assert note["good"] and "Staying was right" in note["seen"]


def test_what_the_position_reads_need():
    assert keys(death(100.0, held=9.0, held_shots=4, burst=True)) == ["line"] and keys(death(100.0, held=3.0)) == []
    assert keys(death(100.0, opened=92.0)) == ["side"] and keys(death(100.0, opened=20.0)) == []
    assert keys(death(100.0, crossfire=3)) == ["cross"] and keys(death(100.0, crossfire=2)) == []
    assert keys(death(100.0, first=True)) == ["alone"]
    assert keys(death(100.0, pause=2.4, escaped_at=24)) == ["low"]


def test_the_same_deaths_are_not_told_twice():
    d = [death(t, stayed=8.0, us=2, them=5, low_for=8.0, low_shots=1) for t in (100.0, 200.0, 300.0)]
    work, _ = advice.pick(advice.findings(game(deaths=d, fights=[], ults=[])))
    assert len(work) == 1


def test_an_ultimate_kept_through_fights_you_won_is_no_mistake():
    u = [{**match.Ult(80.0, 500.0).__dict__, "held": 300.0, "fights": 3}]
    won = [fight(t, lost=1, won_=4, result="won", ult_ready=True) for t in (100, 200, 300)]
    assert not any(f.key == "kept" for f in advice.findings(game(ults=u, fights=won)))
    lost = [{**f, "result": "lost"} for f in won]
    assert any(f.key == "kept" for f in advice.findings(game(ults=u, fights=lost)))


def test_what_you_did_with_your_pick_and_with_infra_sight():
    first = [fight(100, first="them", you_first=True)]
    m = game(deaths=[], fights=first, kills=[100.0], ults=[], shots=[(112.0, 1, True)], lines=[],
             read={"ammo": .9, "alive": .8, "health": .8})
    assert [r.key for r in reads.of_play(m, WIDOW)] == ["idle"]
    assert reads.of_play({**m, "shots": [(103.0, 1, True), (108.0, 1, True), (113.0, 1, True)]}, WIDOW) == []
    assert reads.of_play({**m, "read": {"ammo": .1}}, WIDOW) == []       # shots couldn't be read
    u = [{**match.Ult(80.0, 200.0).__dict__, "ahead": 0}]
    m = {**m, "fights": [], "ults": u, "shots": [(209.0, 1, True)]}
    assert [r.key for r in reads.of_play(m, WIDOW)] == ["sight"] and reads.of_play(m, lambda t: "Hanzo") == []


def test_every_read_has_its_advice():
    import inspect
    import re
    made = set(re.findall(r'Read\("(\w+)"', inspect.getsource(reads)))
    assert made == set(advice.SAY)
    assert set(advice.ABOUT_DEATHS) == set(re.findall(r'Read\("(\w+)"', inspect.getsource(reads.of_death)))
    assert all(s.why and s.do and s.drill and s.lead for s in advice.SAY.values())


def test_what_could_not_be_read_is_left_out():
    m = game(read={"alive": .1, "health": .05})
    f = advice.figures(m)
    assert f["fights"] is None and f["first_deaths"] is None and f["deaths"] == 4
    assert "only be read for a small part" in advice.verdict(m, [], [])


def test_a_clip_is_told_as_one_play():
    m = game(deaths=[death(20.0, us=2, them=4, stayed=6.0)], kills=[10.0, 12.0, 15.5])
    a = [{"t": 9.8, "kind": "over", "off": 2.4, "size": 14, "kill": False},
         {"t": 11.8, "kind": "clean", "off": 0, "size": 20, "kill": True}]
    got = [f.key for f in advice.clip_notes(m, a)]
    assert got[0] == "c_lost" and {"c_over", "c_kills", "c_flick"} <= set(got)
    assert advice.clip_verdict(m, a) == "3 final blows, 1 death, 1 of 2 flicks in one clean movement."


# ---------------------------------------------------------------- the place you were in
def scenery(seed, dx=0, dy=0, scale=1.0):
    r = np.random.default_rng(seed)
    big = np.full((1400, 2000), 90, np.uint8)
    for _ in range(900):
        x, y, w, h = r.integers(0, 1900), r.integers(0, 1300), r.integers(8, 70), r.integers(8, 70)
        big[y:y + h, x:x + w] = r.integers(20, 240)
    import cv2
    m = np.float32([[scale, 0, -400 + dx], [0, scale, -400 + dy]])
    return cv2.warpAffine(big, m, (place.W, place.H))


@pytest.mark.parametrize("scoped", [False, True])
def test_turning_and_zooming_is_the_same_place_and_walking_off_is_not(scoped):
    f = lambda *a, **k: place.features(scenery(*a, **k), scoped)  # noqa: E731
    here = f(1)
    assert place.same(here, f(1, dx=90, dy=-30)) and place.same(here, f(1, scale=1.2))
    assert not place.same(here, f(2)) and not place.same(here, place.features(np.zeros((place.H, place.W), np.uint8), scoped))


def test_how_long_you_had_been_there():
    a, b = place.features(scenery(1), False), place.features(scenery(2), False)
    there = [(90 + i / 2, b) for i in range(8)] + [(94 + i / 2, a) for i in range(12)]
    assert place.held(there, 100.0, 99.6) == 5.5
    glance = [(t, b if 96 <= t <= 97 else f) for t, f in there]
    assert place.held(glance, 100.0, 99.6) == 5.5                       # a look elsewhere isn't leaving
    assert place.held([], 100.0, 99.6) == 0 and place.held(there, 130.0, 129.6) == 0


def test_the_word_overtime_is_read_through_any_background():
    img = np.random.default_rng(3).integers(20, 70, (1080, 1920, 3), np.uint8)
    assert not hud.overtime(img)
    word = hud._overtime()
    y, x = hud.OVERTIME[0] + 4, hud.OVERTIME[2] + 6
    part = img[y:y + word.shape[0], x:x + word.shape[1]]
    part[:] = np.maximum(part, word[:, :, None])
    assert hud.overtime(img)


# ---------------------------------------------------------------- patterns across games
def reviewed(n, deaths, kind="recording", hero="Widowmaker", **kw):
    return {"key": f"{n:016x}", "kind": kind, "hero": hero, "heroes": [], "practice": False, "seconds": 600.0,
            "captured_at": f"2026-12-{n + 1:02d}T20:00:00", "match": game(deaths=deaths, fights=[], ults=[], **kw)}


def stale(t):
    return death(t, held=9.0, held_shots=3, burst=True)


def test_a_pattern_needs_more_than_one_game():
    one = habits.habits([reviewed(1, [stale(t) for t in (100.0, 200.0, 300.0, 400.0)])])
    assert one["matches"] == 1 and not one["items"] and one["need"].startswith("2 more full matches")
    three = habits.habits([reviewed(n, [stale(100.0), stale(200.0), death(300.0)]) for n in (1, 2, 3)])
    line = three["items"][0]
    assert three["need"] == "" and line["key"] == "line" and line["position"]
    assert (line["count"], line["of"]) == (6, 9) and len(line["trend"]) == 3 and line["moments"][0][0] == f"{3:016x}"


def test_out_of_position_is_the_thread_through_different_deaths():
    d = [stale(100.0), death(200.0, opened=170.0), death(300.0, crossfire=3), death(400.0)]
    got = habits.habits([reviewed(n, d) for n in (1, 2, 3)])["items"]
    assert got[0]["key"] == "place" and "9 of your 12 deaths" in got[0]["seen"] and got[0]["position"]


def test_the_first_look_is_about_one_hero_and_not_called_often():
    widow = [stale(100.0), death(200.0, opened=170.0), death(300.0, crossfire=3), death(400.0)]
    tank = [death(t) for t in (100.0, 200.0, 300.0, 400.0)]
    place = lambda games, hero="": next((i for i in habits.habits(games, hero)["items"] if i["key"] == "place"), None)  # noqa: E731
    two = [reviewed(1, widow), reviewed(2, widow)]
    got = place(two)
    assert got["title"] == "On Widowmaker, position cost you most so far" and (got["count"], got["of"]) == (6, 8)
    assert "6 of your 8 deaths on Widowmaker" in got["seen"] and got["trend"] == [] and place(two, "Widowmaker") == got
    clip = {**reviewed(5, widow, kind="clip"), "captured_at": "2026-12-20T20:00:00"}
    mixed = place([reviewed(1, widow), clip, reviewed(2, tank, hero="Roadhog")])
    assert (mixed["count"], mixed["of"]) == (6, 8) and "Widowmaker" in mixed["title"]   # not of all twelve
    assert place([reviewed(1, tank, hero="Roadhog"), reviewed(2, tank, hero="Roadhog")]) is None
    assert place([*two, reviewed(3, widow)])["title"] == "You're often out of position"


def test_getting_better_is_only_said_when_it_is_clear():
    bad, fine = [stale(100.0), stale(200.0), stale(300.0), death(400.0)], [death(t) for t in (100.0, 200.0, 300.0)]
    got = habits.habits([reviewed(n, bad if n <= 4 else fine) for n in range(1, 8)])["items"]
    assert next(i for i in got if i["key"] == "line")["change"].startswith("Getting better: 0%")
    got = habits.habits([reviewed(n, bad) for n in range(1, 8)])["items"]
    assert next(i for i in got if i["key"] == "line")["change"] == ""


def test_patterns_of_one_hero_and_without_practice():
    d = [stale(100.0), stale(200.0)]
    games = [reviewed(n, d) for n in (1, 2, 3)] + [reviewed(n, d, hero="Ana") for n in (4, 5)]
    assert habits.habits(games, "Ana")["matches"] == 2 and habits.habits(games)["matches"] == 5
    assert habits.habits([{**g, "practice": True} for g in games])["matches"] == 0 == habits.habits([])["clips"]


def test_a_clip_of_a_reviewed_match_is_not_counted_again():
    clip = {**reviewed(3, [stale(10.0)], kind="clip"), "captured_at": "2026-12-04T20:05:00", "key": "c" * 16}
    alone = {**clip, "captured_at": "2026-12-05T20:05:00"}
    assert habits.habits([reviewed(3, []), clip])["clips"] == 0 and habits.habits([reviewed(3, []), alone])["clips"] == 1


def test_the_same_enemy_across_games_is_found_by_the_picture():
    def name(seed):
        img = np.zeros((42, 260, 3), np.uint8)
        r = np.random.default_rng(seed)
        for x in range(10, 170, 12):
            y = int(r.integers(4, 20))
            img[y:y + 18, x:x + int(r.integers(5, 10))] = 255
        return img
    d = [death(100.0, killer=0), death(200.0, killer=0), death(300.0, killer=1)]
    games = [reviewed(n, d) for n in (1, 2, 3)]
    got = habits.habits(games, picture=lambda k, n: name(5) if n == 0 else name(int(k, 16) + 50))["items"]
    again = next(i for i in got if i["key"] == "again")
    assert again["count"] == 6 and again["of"] == 9 and again["picture"][1] == 0
    assert not any(i["key"] == "again" for i in habits.habits(games, picture=lambda k, n: None)["items"])


# ---------------------------------------------------------------- sensitivity
def flicks(over, under, clean, videos=6, size=(5.0, 15.0), slow=.2):
    kinds = [aim.OVER] * over + [aim.UNDER] * under + [aim.CLEAN] * clean
    return [{"kind": k, "size": size[i % len(size)], "off": 1.0, "top": 300.0, "settle": .1 if k == aim.CLEAN else slow,
             "fixes": 0, "video": str(i % videos), "scoped": False} for i, k in enumerate(kinds)]


def test_centimetres_for_a_full_turn():
    assert sens.cm360(800, 5) == 34.6 and sens.cm360(0, 5) is None
    assert sens.sens_for(800, 34.6) == pytest.approx(5, abs=.02)
    assert sens.one_to_one() == 37.89      # Widowmaker's well-known number


def test_no_advice_from_a_few_shots_or_one_evening():
    assert sens.advise(flicks(40, 5, 40), 800, 8)["say"] == "wait"
    assert sens.advise(flicks(200, 20, 100, videos=1), 800, 8)["say"] == "wait"


def test_lower_only_when_everything_points_there():
    bad = flicks(110, 25, 115)
    a = sens.advise(bad, 1600, 6)
    assert a["say"] == "lower" and a["new"] == 5.4
    assert sens.advise(bad, 800, 4)["say"] == "slow down"                         # already 43 cm
    assert sens.advise(flicks(110, 25, 115, slow=.1), 1600, 6)["say"] == "keep"   # it costs nothing
    assert sens.advise(flicks(60, 10, 60), 1600, 6)["say"] == "keep"              # not sure enough yet
    big = flicks(110, 25, 115, size=(30.0, 40.0))
    assert sens.advise(big + flicks(0, 20, 20), 1600, 6)["say"] == "slow down"    # only the long ones
    assert sens.advise(bad)["say"] == "lower" and sens.advise(bad)["new"] is None  # settings not filled in


def test_balanced_or_short_of_it_means_keep_it():
    assert sens.advise(flicks(50, 55, 150), 1600, 6)["say"] == "keep"
    assert sens.advise(flicks(20, 120, 150), 1600, 6)["say"] == "keep"
    assert sens.advise(flicks(20, 120, 100, size=(30.0, 40.0)), 800, 2.5)["say"] == "higher"


def test_before_and_after_a_change():
    assert sens.compare(flicks(10, 10, 30), flicks(10, 10, 200)) is None
    assert "too close to call" in sens.compare(flicks(50, 50, 100), flicks(48, 50, 102))
    assert "suits you" in sens.compare(flicks(80, 40, 80), flicks(30, 30, 140))
    assert "going back" in sens.compare(flicks(30, 30, 140), flicks(80, 40, 80))


# ---------------------------------------------------------------- aim from movement
def steps(moves, fps=60):
    from clipper.coach.motion import Step
    return [Step(i / fps, (i + 1) / fps, m, 0.0, 1.0) for i, m in enumerate(moves)]


def judged(moves):
    s = steps([0.0] * 12 + moves)
    return aim.judge(s, s[-1].end)


def test_past_short_and_clean_flicks():
    go = [1.0, 2.0, 3.0, 3.0, 2.0, 1.0]
    assert judged([*go, 0.0, 0.0]).kind == aim.CLEAN
    assert judged([*go, 0.0, -1.0, -1.0, -.6, 0.0, 0.0]).kind == aim.OVER
    assert judged([*go, 0.0, 0.0, 0.0, 0.0, 1.0, 1.4, 1.0, 0.0, 0.0]).kind == aim.UNDER
    assert judged([.05, -.05, .04] * 5).kind == aim.HOLD


# ---------------------------------------------------------------- the files
@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(reports, "DATA_DIR", tmp_path)
    return tmp_path


def test_a_review_follows_its_video_when_it_moves(home):
    a = home / "a.mp4"
    a.write_bytes(b"1" * 300000)
    k = reports.key(a)
    reports.save({"key": k, "captured_at": "2026-12-01T10:00:00"})
    b = a.rename(home / "b.mp4")
    assert reports.load(reports.key(b))["key"] == k
    (reports.folder() / "0123456789abcdef.json").write_text("{broken")
    assert [r["key"] for r in reports.every()] == [k]
    reports.forget(k)
    assert b.exists() and not reports.every() and reports.load("../settings") == {}


def test_changing_sensitivity_starts_a_new_count(home):
    reports.set_sens(800, 5, 40, "2026-12-01T10:00:00")
    reports.set_sens(800, 5, 40, "2026-12-02T10:00:00")
    assert len(reports.sens_history()) == 1
    reports.set_sens(800, 4.5, 40, "2026-12-03T10:00:00")
    reports.set_sens(800, 4.4, 40, "2026-12-03T10:01:00")   # still typing
    h = reports.sens_history()
    assert [x["sens"] for x in h] == [5, 4.4]
    assert reports.era("2026-11-01T00:00:00", h) == 0 and reports.era("2026-12-04T00:00:00", h) == 1
    reports.set_sens(800, 5, 40, "2026-12-03T10:02:00")     # put back at once: nothing changed
    assert [x["sens"] for x in reports.sens_history()] == [5]


def test_the_same_shot_in_a_clip_and_the_recording_counts_once(home):
    def r(key, kind, at, secs, times, **kw):
        return {"key": key, "kind": kind, "captured_at": at, "seconds": secs, "aim": [{"t": t, "hero": "Ana"} for t in times], **kw}
    rec = r("r", "recording", "2026-12-01T20:00:00", 600, [100, 200])
    inside = r("c", "clip", "2026-12-01T20:03:30", 30, [20])
    alone = r("d", "clip", "2026-12-01T21:00:00", 30, [5, 20])
    overlaps = r("e", "clip", "2026-12-01T21:00:10", 30, [10, 25])
    range_ = r("p", "clip", "2026-12-01T22:00:00", 30, [5], practice=True)
    got = reports.shots([rec, inside, alone, overlaps, range_])
    assert [s["video"] for s in got] == ["r", "r", "d", "d", "e"]
    assert reports.shots([rec], "Ashe") == []


def test_your_usual_needs_three_games():
    g = [{"key": str(i), "kind": "recording", "figures": {"alive": 500, "kills10": i, "deaths10": 5}} for i in range(4)]
    assert reports.usual(g[:2]) == {} and reports.usual(g, but="0")["kills10"] == 2


# ---------------------------------------------------------------- reading the display
def test_an_empty_picture_reads_as_nothing():
    from clipper.coach import hud
    look = hud.read(np.zeros((1080, 1920, 3), np.uint8), 1.0)
    assert not look.playing and look.hp is None and look.ult is None


def test_a_picture_that_moves_is_measured():
    from clipper.coach.motion import Follower
    rng = np.random.default_rng(1)
    import cv2
    world = cv2.GaussianBlur(rng.integers(0, 255, (1080, 1920), np.uint8), (0, 0), 6)
    world = cv2.normalize(world, None, 0, 255, cv2.NORM_MINMAX)
    lens = 320 / np.tan(np.radians(51.5))
    see = np.array([[lens, 0, 320], [0, lens, 180], [0, 0, 1]])
    far = np.array([[lens, 0, 960], [0, lens, 540], [0, 0, 1]])
    f, got = Follower(103), []
    for i, deg in enumerate((0.0, 1.5, 3.0, 2.0)):   # a camera that turns, not a picture that slides
        a = np.radians(deg)
        turn = np.array([[np.cos(a), 0, np.sin(a)], [0, 1, 0], [-np.sin(a), 0, np.cos(a)]])
        img = cv2.warpPerspective(world, see @ turn.T @ np.linalg.inv(far), (640, 360))
        if s := f.feed(img, i / 60):
            got.append(s.yaw)
    assert np.allclose(np.abs(got), [1.5, 1.5, 1.0], atol=.05) and got[0] * got[2] < 0


def test_wrong_kinds_of_video_are_refused():
    from clipper.coach import scan
    ok = scan.About(1920, 1080, 60.0, 30.0)
    scan.check(ok)
    for bad in (scan.About(640, 360, 60.0, 30.0), scan.About(1080, 1920, 60.0, 30.0)):
        with pytest.raises(scan.CantRead):
            scan.check(bad)


def test_the_program_says_why_it_cant(tmp_path, capsys):
    from clipper.coach import work
    p = tmp_path / "x.mp4"
    p.write_bytes(b"nothing")
    assert work.main([str(p)]) in (1, 2)
    last = [json.loads(ln[2:]) for ln in capsys.readouterr().out.splitlines() if ln.startswith("@@")][-1]
    assert last["error"]


# ---------------------------------------------------------------- what happened
def track(seconds, **at):
    """A made-up game at 10 looks a second: 5 against 5, healthy, unless `at` says otherwise from some time on."""
    from clipper.coach.scan import Track
    tr, now = Track(), {"us": 5, "them": 5, "hp": 200, "hp_max": 200, "ult": 10, "dead": False, "scoped": False}
    for i in range(int(seconds * 10)):
        t = i / 10
        for k, changes in at.items():
            now[k] = next((v for when, v in reversed(changes) if t >= when), now[k])
        tr.t.append(t)
        for k, v in now.items():
            getattr(tr, k).append(None if k in ("hp", "hp_max") and now["dead"] else v)
        tr.slots.append([(1495, 0)])
        tr.ammo.append(30)
    return tr


def test_a_death_after_the_fight_was_lost():
    tr = track(60, us=[(20, 4), (22, 3), (30, 2), (50, 5)], hp=[(29.5, 0), (42, 200)])
    m = match.build(tr, 60.0, [], [])
    assert len(m.deaths) == 1 and m.size == 5
    d = m.deaths[0]
    assert d.t == pytest.approx(29.4, abs=.3) and not d.first and d.order == 3 and d.stayed == pytest.approx(7.5, abs=1)
    assert m.fights[0].first == "us" and m.fights[0].result == "lost" and m.fights[0].you_died


def test_health_read_wrong_for_a_moment_is_no_death():
    assert not match.build(track(40, hp=[(20, 0), (20.4, 180)]), 40.0, [], []).deaths
    assert not match.build(track(40, dead=[(20, True), (20.3, False)]), 40.0, [], []).deaths


def test_a_noted_death_counts_only_if_your_health_agrees():
    assert not match.build(track(40), 40.0, [], [20.0]).deaths
    gone = track(40, hp=[(20, None), (31, 200)])
    assert [d.t for d in match.build(gone, 40.0, [], [20.0]).deaths] == [20.0]


def test_an_ultimate_from_ready_to_used():
    tr = track(60, ult=[(10, 100), (40, 0)], them=[(41, 4), (43, 3), (44, 2), (55, 5)])
    m = match.build(tr, 60.0, [41.0, 43.0], [])
    u = m.ults[0]
    assert (u.ready, u.kills, u.ahead) == (10.0, 2, 0) and u.used == pytest.approx(40, abs=.3) and m.fights[0].result == "won"


def test_a_shot_is_found_to_the_picture_and_starts_after_the_last_one():
    shown = [(i / 60, 20 if i < 30 else 17 if i < 60 else 16) for i in range(90)]
    assert aim.fired(shown, .55) == shown[29][0] and aim.fired(shown, 1.0) == shown[59][0]
    assert aim.fired(shown, 3.0) is None
    assert aim.before(shown, shown[59][0]) == shown[30][0] and aim.before(shown, shown[29][0]) < 0


def test_an_earlier_look_around_is_no_flick():
    assert judged([*[2.0] * 6, *[0.0] * 16]).kind == aim.HOLD
