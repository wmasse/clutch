import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from clipper.combo import ComboTracker  # noqa: E402
from clipper.detect import RiseDetector  # noqa: E402

CFG = dict(min_kills=3, window_seconds=8.0, min_headshots=0, min_score=0.0, kill_points=1.0,
           headshot_bonus=0.75, post_roll_seconds=3.0, max_combo_seconds=30.0, cooldown_seconds=2.0,
           headshot_link_seconds=0.8)


def run(events, cfg=CFG, until=60.0, step=0.1):
    """events: list of (t, 'k'|'h')"""
    c = ComboTracker(cfg)
    ev = sorted(events)
    out, t, i = [], 0.0, 0
    while t <= until:
        while i < len(ev) and ev[i][0] <= t:
            (c.add_kill if ev[i][1] == "k" else c.mark_headshot)(ev[i][0])
            i += 1
        r = c.tick(t)
        if r:
            out.append(r)
        t = round(t + step, 3)
    return out


def test_triple_kill_clips_once():
    out = run([(1, "k"), (3, "k"), (5, "k")])
    assert len(out) == 1 and out[0].kills == 3 and out[0].label == "Triple"


def test_two_kills_not_enough():
    assert run([(1, "k"), (3, "k")]) == []


def test_kills_too_far_apart():
    assert run([(1, "k"), (6, "k"), (15, "k")]) == []


def test_combo_extends_with_more_kills():
    out = run([(1, "k"), (2, "k"), (3, "k"), (5, "k"), (7.5, "k")])
    assert len(out) == 1 and out[0].kills == 5 and out[0].label == "Penta"


def test_headshots_linked_and_required():
    cfg = {**CFG, "min_kills": 2, "min_headshots": 2}
    assert run([(1, "k"), (2, "k")], cfg) == []
    out = run([(1, "k"), (1.3, "h"), (2, "k"), (2.2, "h")], cfg)
    assert len(out) == 1 and out[0].headshots == 2


def test_headshot_far_from_kill_ignored():
    cfg = {**CFG, "min_kills": 2, "min_headshots": 1}
    assert run([(1, "k"), (2, "k"), (5, "h")], cfg) == []


def test_score_trigger():
    cfg = {**CFG, "min_kills": 99, "min_score": 3.5}
    out = run([(1, "k"), (1.1, "h"), (2, "k"), (2.1, "h")], cfg)
    assert len(out) == 1 and out[0].score == 3.5


def test_rise_detector_debounces_and_counts_stacked():
    r = RiseDetector(confirm_frames=2)
    seq = [0, 1, 1, 1, 2, 2, 0, 0, 3, 3]
    got = [r.update(x) for x in seq]
    assert sum(got) == 1 + 1 + 3
    r2 = RiseDetector(confirm_frames=2)
    assert sum(r2.update(x) for x in [0, 1, 0, 1, 0]) == 0  # flicker ignored


def test_save_gate_blocks_duplicates():
    from clipper.combo import ClipRequest, SaveGate
    g = SaveGate(manual_gap=8.0)
    auto = ClipRequest(start=100, end=104, kills=3, headshots=0, score=3)
    assert g.check(auto, 108) == ""
    g.mark_saved(108)
    manual = lambda t: ClipRequest(start=t, end=t, kills=0, headshots=0, score=0, manual=True)
    assert g.check(manual(110), 110)            # Alt+C 2 s after an auto clip: same footage
    assert g.check(manual(108.3), 108.3)        # held hotkey repeating
    assert g.check(manual(117), 117) == ""      # 9 s later: new footage, allowed
    late = ClipRequest(start=101, end=107, kills=2, headshots=0, score=2)
    assert g.check(late, 112)                   # all its kills were before the last save
    new = ClipRequest(start=109, end=115, kills=3, headshots=1, score=4)
    assert g.check(new, 119) == ""              # kills after the last save: a new clip


def test_assists_keep_the_headshot_rule():
    """With assists counted too, a play still needs the headshots you asked for."""
    def play(headshots, need):
        c = ComboTracker({**CFG, "count_assists": True, "min_headshots": need})
        out = []
        for i in range(200):
            t = i / 10
            if t in (1.0, 5.0):
                c.add_kill(t)
                c.add_elim(t)
                if headshots:
                    c.mark_headshot(t)
            if t == 3.0:
                c.add_elim(t)  # the assist
            if r := c.tick(t):
                out.append(r)
        return out
    assert play(headshots=False, need=2) == []
    assert len(play(headshots=True, need=2)) == 1
    assert len(play(headshots=False, need=0)) == 1


def test_a_long_play_is_saved_before_obs_forgets_its_start():
    from clipper.engine import longest_play
    s = {"combo": {"max_combo_seconds": 30.0}, "recorder": {"backend": "obs", "replay_buffer_seconds": 30}}
    assert longest_play(s) == 24.0
    out = run([(t, "k") for t in range(1, 40, 4)], {**CFG, "min_kills": 2, "post_roll_seconds": 5.0,
                                                    "max_combo_seconds": longest_play(s)})
    assert out[0].start == 1 and out[0].end - out[0].start <= 24 and len(out) == 2  # the rest is a clip of its own
    s["recorder"]["replay_buffer_seconds"] = 90
    assert longest_play(s) == 30.0
    s["recorder"] = {"backend": "hotkey", "replay_buffer_seconds": 30}
    assert longest_play(s) == 30.0
