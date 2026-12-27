"""Saving takes seconds. What ends meanwhile isn't in that clip, and nothing is saved twice because of the wait."""
import copy
import threading
import time
import queue
from types import SimpleNamespace

import pytest

from clipper import engine, recorder, settings
from clipper.combo import ClipRequest, SaveGate


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.time = SimpleNamespace(monotonic=lambda: self.now, time=lambda: self.now, sleep=self.sleep)

    def sleep(self, s):
        self.now += s


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(engine, "time", c.time)
    monkeypatch.setattr(recorder, "time", c.time)
    return c


@pytest.fixture
def saver(clock, tmp_path, monkeypatch):
    """run(first request, takes, during): the save worker, with a recorder that needs `takes` seconds for each clip.
    during(): what happens in the middle of the first save."""
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path / "data")
    s = copy.deepcopy(settings.DEFAULTS)
    s["recorder"].update(review_dir=str(tmp_path / "Review"), save_dir=str(tmp_path / "Saved"), backend="none")
    events = []
    r = engine.LiveRunner(s, lambda kind, d: events.append((kind, d)))
    monkeypatch.setattr(r.session, "sync", lambda: None)

    def run(first, takes, during):
        saved = []

        class Slow:
            def save(self, req, hero):
                saved.append(req)
                clock.sleep(takes / 2)
                if len(saved) == 1:
                    during()
                    r._saves.put(None)  # nothing more after this
                clock.sleep(takes / 2)
                return tmp_path / f"{len(saved)}.mp4"
        r.recorder = Slow()
        r._saves.put(first)
        r._save_worker()
        assert not [d for k, d in events if k == "error"]
        return saved
    run.runner = r
    return run


def play(end, kills=3):
    return ClipRequest(start=end - 4, end=end, kills=kills, headshots=0, score=3.0)


def test_play_that_ends_while_saving_is_saved_too(saver, clock):
    second = []

    def during():
        second.append(play(clock.now - 1))
        saver.runner._saves.put(second[0])
    first = play(clock.now - 3)
    assert saver(first, 6, during) == [first, second[0]]


def test_play_already_in_the_file_is_not_saved_again(saver, clock):
    clock.sleep(5)
    before = clock.now
    assert len(saver(ClipRequest(start=before, end=before, kills=0, headshots=0, score=0.0, manual=True), 6,
                     lambda: saver.runner._saves.put(play(before - 1)))) == 1


@pytest.mark.parametrize("takes", [0.4, 6, 14])
def test_clip_key_right_after_an_auto_clip(saver, clock, takes):
    pressed = clock.now + 1  # it waits until the first clip is done
    key = ClipRequest(start=pressed, end=pressed, kills=0, headshots=0, score=0.0, manual=True)
    assert len(saver(play(clock.now - 3), takes, lambda: saver.runner._saves.put(key))) == 1


def test_clip_key_for_something_after_the_last_clip(saver, clock):
    """What happened in those 3 seconds isn't in the clip before."""
    assert len(saver(play(clock.now - 3), 6, saver.runner.clip_now)) == 2


def test_gate_for_a_held_key():
    g = SaveGate()
    press = lambda t: g.check(ClipRequest(start=t, end=t, kills=0, headshots=0, score=0.0, manual=True), t)
    g.mark_saved(100)
    assert press(99) and press(101)  # asked before that save, and right after it
    assert not press(102.5)
    g.mark_saved(102.5)
    assert all(press(102.5 + i / 30) for i in range(1, 300))  # held for 10 s: one clip
    assert not press(114)  # let go, and pressed again


@pytest.mark.parametrize("takes", [0.4, 6, 14])
def test_held_key_saves_once(saver, clock, takes):
    now = clock.now

    def held():  # pressed again and again since the first one
        for i in range(1, 30):
            saver.runner._saves.put(ClipRequest(start=now + i / 30, end=now + i / 30, kills=0, headshots=0, score=0.0,
                                                manual=True))
    assert len(saver(ClipRequest(start=now, end=now, kills=0, headshots=0, score=0.0, manual=True), takes, held)) == 1


def test_the_moment_noted_is_right_before_obs_is_asked(clock, tmp_path, monkeypatch):
    """Looking whether the replay buffer runs may take a while too."""
    r = recorder.OBSRecorder.__new__(recorder.OBSRecorder)
    r.cfg, r.split_audio = {"review_dir": str(tmp_path), "filename": "{hero}"}, False
    asked, file = [], tmp_path / "replay.mp4"
    file.write_bytes(b"x")
    monkeypatch.setattr(r, "ensure_buffer", lambda: clock.sleep(3), raising=False)
    monkeypatch.setattr(r, "_last", lambda: str(file) if asked else "", raising=False)

    def req(what):
        assert what == "save_replay_buffer"
        asked.append(clock.now)
        clock.sleep(1)
    monkeypatch.setattr(r, "_req", req, raising=False)
    monkeypatch.setattr(r, "_frames", lambda: None)  # that is asked before the moment is noted
    monkeypatch.setattr(recorder, "_wait_until_stable", lambda p: clock.sleep(4))
    monkeypatch.setattr(recorder, "format_name", lambda *a: "clip")
    monkeypatch.setattr(recorder, "_about", lambda *a, **k: {})
    r.save(play(clock.now), "Mei")
    assert [r.asked_at] == asked == [1003.0]


# ---------------------------------------------------------------- quitting, with the real threads
@pytest.fixture
def running(tmp_path, monkeypatch):
    """A runner that watches (but sees nothing) and whose recorder waits for `go` before a clip is there."""
    from clipper import winutil
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(winutil, "foreground_process_name", lambda: "")
    s = copy.deepcopy(settings.DEFAULTS)
    s["recorder"].update(review_dir=str(tmp_path / "Review"), save_dir=str(tmp_path / "Saved"), backend="none")

    class Rec:
        go, saved, closed, begun = threading.Event(), [], [], threading.Event()

        def save(self, req, hero):
            self.begun.set()
            assert self.go.wait(10) and not self.closed, "the connection was closed under it"
            self.saved.append(req)
            return tmp_path / "clip.mp4"

        def close(self):
            self.closed.append(1)
    rec, events = Rec(), []
    monkeypatch.setattr(recorder, "make_recorder", lambda cfg: rec)
    r = engine.LiveRunner(s, lambda kind, d: events.append((kind, d)))
    r.start()
    for _ in range(500):
        if r._saver:
            break
        time.sleep(0.01)
    yield SimpleNamespace(r=r, rec=rec, events=events)
    rec.go.set()
    r.stop()
    assert r.finish_saves(5)


@pytest.mark.parametrize("stop_first", [False, True])
def test_quitting_waits_for_the_clip(running, stop_first):
    r, rec = running.r, running.rec
    r.clip_now()
    assert rec.begun.wait(5)
    r._saves.put(play(time.monotonic() + 1))  # another play is waiting its turn
    if stop_first:
        began = time.monotonic()
        r.stop()  # what saving settings does, on the UI thread: it doesn't wait for the clip
        assert time.monotonic() - began < 3
    assert not r.finish_saves(0.8) and not rec.closed
    rec.go.set()
    assert r.finish_saves(5) and len(rec.saved) == 2 and rec.closed == [1]
    assert r.finish_saves(0) and not [e for e in running.events if e[0] == "error"]


@pytest.mark.parametrize("kills, clips", [(3, 1), (1, 0)])
def test_quitting_in_the_middle_of_a_play(running, kills, clips):
    r, rec = running.r, running.rec
    rec.go.set()
    now = time.monotonic()
    for i in range(kills):
        r.engine.combo.add_kill(now - 0.1 * i)
    r.engine.combo.tick(now)
    assert r.finish_saves(5)
    assert [q.kills for q in rec.saved] == [3] * clips


def test_nothing_to_wait_for(tmp_path):
    s = copy.deepcopy(settings.DEFAULTS)
    assert engine.LiveRunner(s, lambda *a: None).finish_saves(0)
