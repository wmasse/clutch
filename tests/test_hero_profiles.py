import random
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from clipper import flick, hero_profiles as hp  # noqa: E402
from clipper.combo import ComboTracker, Kill  # noqa: E402
from clipper.heroes import ROSTER  # noqa: E402

COMBO = dict(min_kills=3, window_seconds=8.0, min_headshots=0, min_score=0.0, kill_points=1.0, headshot_bonus=0.75,
             post_roll_seconds=5.0, max_combo_seconds=30.0, cooldown_seconds=2.0, headshot_link_seconds=0.8)
S = {"combo": COMBO}


def ks(*kills):
    return [Kill(abs(t), headshot=t < 0) for t in kills]  # negative = headshot


# ---- profiles -----------------------------------------------------------
def test_every_hero_has_a_profile_and_unknown_ones_get_the_global_rule():
    for hero in [h for names in ROSTER.values() for h in names] + ["Hudson"]:
        assert hp._key(hero) in hp.HERO_PROFILE, hero
    for hero in ("Unknown", "", "Brand New Hero"):
        assert hp.profile_for(hero).key == "standard"
        assert hp.should_clip(hero, ks(1, -2), [None, 1.0], S) is None
        assert hp.should_clip(hero, ks(1, 2, 3), None, S) == "3 kills in 8 s"
    assert hp.profile_for("Soldier 76") is hp.profile_for("Soldier: 76")
    assert hp.profile_for("Lucio").key == "support"


def test_widowmaker_flicks_and_doubles():
    w = "Widowmaker"
    assert hp.should_clip(w, ks(-5), [0.8], S) == "Flick headshot"
    assert hp.should_clip(w, ks(-5), [0.2], S) is None
    assert hp.should_clip(w, ks(-5), None, S) is None       # not measured: no clip
    assert hp.should_clip(w, ks(5), [0.9], S) is None       # a flicked body shot
    assert hp.should_clip(w, ks(-5, 11), None, S) == "2 kills in 8 s, 1 by headshot"
    assert hp.should_clip(w, ks(5, 11), None, S) is None
    assert hp.flick_candidates(w, ks(5, -11), S) == ks(-11)
    assert hp.flick_candidates("Reinhardt", ks(-5), S) == []


def test_overrides_and_bad_settings():
    off = {**S, "profiles": {"enabled": False}}
    assert hp.should_clip("Widowmaker", ks(-5), [1.0], off) is None
    other = {**S, "profiles": {"heroes": {"widowmaker": "standard"}, "tweaks": {"precision": {"flick_min": 0.9}}}}
    assert hp.profile_for("Widowmaker", other).key == "standard"
    assert hp.profile_for("Cassidy", other).flick_min == 0.9
    for junk in (None, 3, {"heroes": 5, "tweaks": {"sniper": 1}}, {"heroes": {"Widowmaker": ["x"]}}):
        assert hp.profile_for("Widowmaker", {**S, "profiles": junk}).key == "sniper"


def play(kills, hero, settings=S):
    """Run both trackers as engine.py would: (global clips, profile hits)."""
    c, w = ComboTracker(settings["combo"]), hp.ProfileWatcher(settings)
    todo, clips, hits, t = sorted(kills, key=lambda k: k[0]), [], [], 0.0
    while t < (todo[-1][0] if todo else 0) + 45:
        while todo and todo[0][0] <= t:
            _, hs = todo.pop(0)
            k = c.add_kill(t)
            k.headshot = hs
            w.add_kill(k)
        r = c.tick(t)
        h = w.tick(t, hero, c.in_combo or r is not None)
        clips += [r] if r else []
        hits += [h] if h else []
        t = round(t + 0.1, 3)
    return clips, hits


def test_profiles_never_change_global_clips_or_save_the_same_play_twice():
    rng = random.Random(1)
    for _ in range(400):
        t, kills = 0.0, []
        for _ in range(rng.randint(1, 14)):
            t += rng.choice((0.3, 1.5, 4, 7, 9, 20)) * rng.uniform(0.6, 1.4)
            kills.append((round(t, 1), rng.random() < 0.4))
        hero = rng.choice(("Widowmaker", "Genji", "Sigma", "Mercy", "Cassidy", "Unknown"))
        clips, hits = play(kills, hero)
        alone, _ = play(kills, "Unknown")
        assert [(c.start, c.end, c.kills) for c in clips] == [(c.start, c.end, c.kills) for c in alone]
        assert hero != "Unknown" or not hits
        saved = [t for c in clips for t, _ in c.marks]
        extra = [k.t for h in hits for k in h.kills]
        assert len(extra) == len(set(extra))
        assert not set(extra) & set(saved)
        assert all(h.end - h.start < 21 for h in hits)


def test_double_is_held_until_it_cannot_become_a_triple():
    clips, hits = play([(1, True), (3, False)], "Widowmaker")
    assert not clips and [h.reason for h in hits] == ["2 kills in 8 s, 1 by headshot"]
    assert hits[0].trim() == (-4.0, 6.0)
    clips, hits = play([(1, True), (3, False), (9.5, False), (10.5, False)], "Widowmaker")
    assert len(clips) == 1 and not hits


def test_lone_headshot_asks_for_a_flick_check_only_on_flick_heroes():
    _, hits = play([(1, True)], "Widowmaker")
    assert len(hits) == 1 and hits[0].reason == "" and len(hits[0].to_check) == 1
    assert play([(1, True)], "Roadhog")[1] == []
    assert [h.reason for h in play([(1, False), (6, False), (12, False)], "Sigma")[1]] == ["3 kills in 12 s"]


# ---- flick --------------------------------------------------------------
FPS = 60
_rng = np.random.default_rng(5)


def _world():
    import cv2
    img = np.zeros((400, 2600), np.float32)
    for size in (6, 20, 60):
        img += cv2.resize(_rng.random((400 // size + 1, 2600 // size + 1), np.float32), (2600, 400))
    return img / img.max() * 230


WORLD = _world()


def film(path, hud=True, cut_at=None):
    """Frames of a camera whose x position (screen widths) follows `path`."""
    out = []
    for i, x in enumerate(path):
        x0 = int(round((x + 1) * 256))
        f = WORLD[100:244, x0:x0 + 256].copy()
        if cut_at is not None and i >= cut_at:
            f = WORLD[200:344, x0 + 900:x0 + 1156][::-1].copy()
        if hud:
            f[110:, :90] = 220    # health
            f[80:, 150:] = 60     # weapon
            f[:16] = 128
        out.append((f + _rng.normal(0, 2, f.shape)).clip(0, 255).astype(np.uint8))
    return out


def turn(size, seconds, still_after=0.12, still_before=0.8):
    n = max(1, round(seconds * FPS))
    s = np.linspace(0, 1, n + 1)
    return np.concatenate([np.zeros(int(still_before * FPS)), size * (3 * s**2 - 2 * s**3),
                           np.full(int(still_after * FPS), size)])


def score(path, **kw):
    return flick.score_flick(film(path, **kw), FPS)


def test_clean_flick_scores_high_and_is_measured_right():
    f = score(turn(0.5, 0.12))
    assert f.score > 0.7 and abs(f.angle - 0.5) < 0.08 and f.stop > 0.9 and 4 < f.speed < 8


def test_things_that_are_not_flicks():
    assert score(turn(0, 0.1)).score < 0.05
    assert score(turn(0.3, 0.6)).score < 0.2                           # slow, steady aim
    assert score(turn(3.0, 0.9)).score < 0.1                           # spin
    assert score(np.linspace(0, 3.5, 60)).score < 0.1                  # still turning when the kill lands
    assert score(turn(0.5, 0.12, still_after=0.8)).score < 0.1         # flick long before the kill
    assert score(turn(0, 0.1), cut_at=45).score < 0.1                  # scene cut


def test_repeated_frames_do_not_change_the_answer():
    frames = film(turn(0.5, 0.12))
    doubled = [frames[i - i % 2] for i in range(len(frames))]
    a, b = flick.score_flick(frames, FPS), flick.score_flick(doubled, FPS)
    assert b.score > 0.6 and abs(a.angle - b.angle) < 0.08


def test_too_little_to_go_on():
    assert flick.score_flick([], 60).score == 0
    assert flick.score_flick([np.zeros((72, 128), np.uint8)] * 30, 60).score == 0
    assert flick.score_clip("missing.mp4", -5).score == 0
    assert abs(flick.widths_to_degrees(0.5) - 51.5) < 0.1
