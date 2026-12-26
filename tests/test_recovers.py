"""What goes wrong around a match: a screen that can't be read, and a recorder that isn't there."""
import copy
import time

import mss
import numpy as np
import pytest

from clipper import engine, recorder, settings, winutil
from clipper.combo import ClipRequest


class Rec:
    """A recorder that always works."""

    def __init__(self):
        self.saved, self.closed = [], 0

    def save(self, req, hero):
        self.saved.append(req)
        return settings.DATA_DIR / "clip.mp4"

    def close(self):
        self.closed += 1


class Screen:
    """Stands in for mss: fails while `broken`."""
    broken, opened, closed, looks = False, 0, 0, 0

    def __init__(self):
        Screen.opened += 1
        self.monitors = [{"left": 0, "top": 0, "width": 1920, "height": 1080}] * 2

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        self.close()

    def grab(self, box):
        Screen.looks += 1
        if Screen.broken:
            raise mss.exception.ScreenShotError("BitBlt failed")
        return np.zeros((box["height"], box["width"], 4), np.uint8)

    def close(self):
        Screen.closed += 1


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(engine, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(engine, "TEMPLATES_DIR", tmp_path / "data" / "templates")
    for k in ("opened", "closed", "looks", "broken"):
        setattr(Screen, k, 0)
    monkeypatch.setattr(mss, "mss", Screen)
    monkeypatch.setattr(engine.LiveRunner, "RETRY", 0.05, raising=False)
    monkeypatch.setattr(engine.LiveRunner, "SLOW", 0.1, raising=False)
    s = copy.deepcopy(settings.DEFAULTS)
    s["recorder"].update(review_dir=str(tmp_path / "Review"), save_dir=str(tmp_path / "Saved"), launch_obs=False)
    made = []

    class Live:
        def __init__(self):
            self.front, self.rec, self.make = "Overwatch.exe", Rec(), None
            self.events = []
            monkeypatch.setattr(winutil, "foreground_process_name", lambda: self.front)
            monkeypatch.setattr(recorder, "make_recorder", lambda cfg: self.make(cfg) if self.make else self.rec)
            self.r = engine.LiveRunner(s, lambda k, d: self.events.append((k, d)))
            made.append(self.r)

        def saw(self, kind):
            return [d for k, d in list(self.events) if k == kind]

        def start(self):
            self.r.start()
            until(lambda: self.saw("state") and self.r._saver)
            return self
    yield Live()
    Screen.broken = False
    for r in made:
        r.stop()
        r.finish_saves(5)


def until(what, seconds=6):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if what():
            return
        time.sleep(0.01)
    pytest.fail("it never happened")


def play(end, kills=3):
    return ClipRequest(start=end - 4, end=end, kills=kills, headshots=0, score=3.0)


# ------------------------------------------------------------------ the screen
def test_a_screen_that_cannot_be_read_for_a_moment(live, caplog):
    live.start()
    until(lambda: Screen.looks > 5)
    now = time.monotonic()
    for i in range(3):
        live.r.engine.combo.add_kill(now + i * 0.01)
    Screen.broken = True
    seen = Screen.looks
    until(lambda: Screen.looks > seen + 4)
    Screen.broken = False
    until(lambda: Screen.looks > seen + 40)
    assert live.r._thread.is_alive() and Screen.opened >= 2 and Screen.closed == Screen.opened - 1
    assert not live.saw("error") and not live.saw("screen")
    assert [d["state"] for d in live.saw("state")] == ["watching"]
    assert len([r for r in caplog.records if "look at the screen" in r.message]) == 1  # not at every try
    until(lambda: live.rec.saved, 12)
    assert live.rec.saved[0].kills == 3  # the play that was going on


def test_an_odd_frame_does_not_end_it(live, monkeypatch):
    real, n = engine.Engine.process, []

    def process(self, *a):
        n.append(1)
        if len(n) == 3:
            raise ValueError("odd")
        return real(self, *a)
    monkeypatch.setattr(engine.Engine, "process", process)
    live.start()
    until(lambda: len(n) > 8)
    assert not live.saw("error")


def test_leaving_the_game_shows_even_if_the_screen_stays_broken(live):
    Screen.broken = True
    live.start()
    until(lambda: Screen.opened > 3)
    live.front = "LockApp.exe"
    until(lambda: live.saw("state")[-1]["state"] == "waiting")
    assert not live.saw("error")
    live.front = "Overwatch.exe"
    Screen.broken = False
    until(lambda: live.saw("state")[-1]["state"] == "watching" and live.saw("scores"))


def test_a_screen_that_stays_broken_is_said_once(live, monkeypatch):
    monkeypatch.setattr(engine.LiveRunner, "BLIND", 0.3, raising=False)
    Screen.broken = True
    live.start()
    until(lambda: live.saw("screen"))
    seen = Screen.opened
    until(lambda: Screen.opened > seen + 3)  # it goes on trying
    assert [d["ok"] for d in live.saw("screen")] == [False] and "can't see the screen" in live.saw("screen")[0]["msg"]
    Screen.broken = False
    until(lambda: live.saw("scores"))
    assert live.saw("screen")[1:] == [{"ok": True}] and not live.saw("error")


# ------------------------------------------------------------------ the recorder
def unreachable(cfg):
    raise recorder.RecorderError("Can't reach OBS.")


def test_no_recorder_is_not_a_saved_clip(live):
    live.front, live.make = "explorer.exe", unreachable
    live.start()
    live.r._saves.put(play(time.monotonic()))
    until(lambda: live.saw("error") or live.saw("clip"))
    assert live.saw("error") == [{"msg": "Saving clip failed: Can't reach OBS."}] and not live.saw("clip")


def test_obs_opened_a_moment_ago_still_saves_it(live):
    live.front, live.make = "explorer.exe", unreachable
    live.start()
    tries = []

    def make(cfg):
        tries.append(cfg["auto_start_replay_buffer"])
        if len(tries) < 3:
            return unreachable(cfg)
        return live.rec
    live.make = make
    live.r._saves.put(play(time.monotonic()))
    until(lambda: live.saw("clip"))
    assert len(live.rec.saved) == 1 and not live.saw("error")
    assert not any(tries), "a replay buffer started just now holds nothing, so it must not look like a clip"
    done = []
    live.rec.prepare_audio = lambda: done.append(1)
    live.r._obs_health("")
    live.r._obs_health("")
    assert done == [1]  # set up afterwards, once
