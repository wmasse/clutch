"""What goes wrong around a match: a screen that can't be read, and a recorder that isn't there."""
import copy
import threading
import time

import mss
import numpy as np
import pytest

from clipper import detect, engine, recorder, settings, winutil
from clipper.combo import ClipRequest
from clipper.recorder import read_sidecar, write_sidecar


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


def test_stopped_while_still_connecting(live):
    """Nothing stays behind: no thread that waits for clips, no open connection."""
    inside, go = threading.Event(), threading.Event()
    live.rec.prepare_audio = lambda: (inside.set(), go.wait(5))
    live.r.start()
    assert inside.wait(5)
    threading.Timer(0.3, go.set).start()
    live.r.stop()
    assert live.r.finish_saves(6)
    until(lambda: live.rec.closed == 1)
    until(lambda: not [t for t in threading.enumerate() if t.name.startswith("clipper-") and t.is_alive()])


def test_connection_problems_do_not_fill_the_log(caplog):
    pytest.importorskip("obsws_python")
    r = recorder.OBSRecorder.__new__(recorder.OBSRecorder)
    r.cfg = {"obs_host": "127.0.0.1", "obs_port": 9, "obs_password": ""}  # nobody answers there
    with pytest.raises(recorder.RecorderError):
        r._connect()
    assert not caplog.records


# ------------------------------------------------------------------ naming the hero afterwards
@pytest.fixture
def unknown(live, monkeypatch):
    """Two clips without a hero in Review; scans wait for `go`, and you're on the desktop."""
    from pathlib import Path
    review = Path(live.r.s["recorder"]["review_dir"])
    review.mkdir()
    for n in "ab":
        (review / f"{n}.mp4").write_bytes(b"video")
        write_sidecar(review / f"{n}.mp4", {"hero": "Unknown", "kills": 3})
    live.review, live.front, live.scans, live.go = review, "explorer.exe", [], threading.Event()

    def identify(self, video, samples=14, stop=None):
        live.scans.append(video.name)
        while not live.go.wait(0.01):
            if stop():
                raise detect.Interrupted()
        return "Mei"
    monkeypatch.setattr(detect.HeroDetector, "identify_clip", identify)
    monkeypatch.setattr(engine.LiveRunner, "SCAN_WAIT", 0.02, raising=False)
    real = engine.Engine.__init__

    def init(self, *a, **k):
        real(self, *a, **k)
        self.hero_det.prints = {"Mei": []}
    monkeypatch.setattr(engine.Engine, "__init__", init)
    return live


def test_a_scan_does_not_hold_up_the_next_clip(unknown):
    unknown.start()
    until(lambda: unknown.scans)
    unknown.r._saves.put(play(time.monotonic()))
    until(lambda: unknown.saw("clip"), 2)
    unknown.go.set()
    until(lambda: len(unknown.saw("relabeled")) == 2)
    assert read_sidecar(unknown.review / "a.mp4") == {"hero": "Mei", "kills": 3, "hero_scanned": engine.HERO_SCAN}
    assert unknown.saw("relabeled")[0]["clips"][0]["hero"] == "Mei"


def test_no_scan_while_you_play(unknown):
    unknown.front = "Overwatch.exe"
    unknown.start()
    time.sleep(0.4)
    assert not unknown.scans
    unknown.front = "explorer.exe"
    until(lambda: unknown.scans)
    unknown.front = "Overwatch.exe"  # back into the game in the middle of it
    time.sleep(0.2)
    unknown.go.set()
    seen = len(unknown.scans)
    time.sleep(0.3)
    assert len(unknown.scans) == seen and not unknown.saw("relabeled")
    unknown.front = "explorer.exe"
    until(lambda: len(unknown.saw("relabeled")) == 2)


def test_clip_moved_or_named_while_it_is_scanned(unknown):
    a, b = unknown.review / "a.mp4", unknown.review / "b.mp4"
    unknown.start()
    until(lambda: unknown.scans)
    kept = unknown.review.parent / "Saved" / "Unknown"
    kept.mkdir(parents=True)
    first, other = (a, b) if unknown.scans == ["a.mp4"] else (b, a)
    first.rename(kept / first.name)  # you kept it...
    first.with_suffix(".json").rename(kept / first.with_suffix(".json").name)
    write_sidecar(other, {"hero": "Ana", "kills": 3})  # ...and said who the other one is
    unknown.go.set()
    until(lambda: not unknown.r._scan.is_set() and unknown.scans)
    time.sleep(0.2)
    assert not first.with_suffix(".json").exists()
    assert read_sidecar(other)["hero"] == "Ana" and read_sidecar(kept / first.name)["hero"] == "Unknown"
    assert not unknown.saw("relabeled")


def test_details_are_never_written_for_a_clip_that_is_gone(tmp_path):
    clip = tmp_path / "gone.mp4"
    assert not engine._name_clip(clip, "Mei") and not list(tmp_path.iterdir())
