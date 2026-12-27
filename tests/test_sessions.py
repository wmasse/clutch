"""Full recordings: your plays land at the right place in them, whatever OBS or CLUTCH does meanwhile."""
import copy
import json
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from clipper import editing, engine, sessions, settings, store, winutil
from clipper import recorder as R
from clipper.combo import ClipRequest, Kill

T0 = 1000.0


class FakeOBS:
    """Answers like OBS WebSocket 5: durations in ms, and the duration stands still while paused."""

    def __init__(self, clock, folder):
        self.clock, self.folder = clock, folder
        self.active = self.paused = self.dead = False
        self.done, self.since, self.file = 0.0, 0.0, None

    def seconds(self):
        return self.done + (0 if self.paused else self.clock.t - self.since)

    def begin(self, name="rec.mkv"):
        self.active, self.paused, self.done, self.since = True, False, 0.0, self.clock.t
        self.file = self.folder / name
        self.file.write_bytes(b"x")
        self.clock.made[self.file] = self.clock.wall()

    def pause(self):
        self.done, self.paused = self.seconds(), True

    def resume(self):
        self.paused, self.since = False, self.clock.t

    def end(self):
        self.active = False

    def get_record_status(self):
        if self.dead:
            raise ConnectionError("closed")
        return NS(output_active=self.active, output_paused=self.paused,
                  output_duration=int(self.seconds() * 1000) if self.active else 0)

    def get_record_directory(self):
        return NS(record_directory=str(self.folder))

    def start_record(self):
        self.begin()

    def stop_record(self):
        self.end()
        return NS(output_path=str(self.file).replace("\\", "/"))

    def disconnect(self):
        pass


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """A made-up clock, OBS and folders."""
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(store, "THUMBS", tmp_path / "thumbs")
    clock = NS(t=T0, made={}, wall=lambda: 1.7e9 + clock.t)
    fake = NS(monotonic=lambda: clock.t, time=lambda: clock.wall(), time_ns=time.time_ns,
              sleep=lambda s: setattr(clock, "t", clock.t + s))
    monkeypatch.setattr(sessions, "time", fake)
    monkeypatch.setattr(R, "time", fake)
    monkeypatch.setattr(sessions, "_made", lambda p: clock.made.get(Path(p), 0.0))
    monkeypatch.setattr(R, "_wait_until_stable", lambda *_a: True)
    lengths = {}
    monkeypatch.setattr(sessions, "_length", lambda p: lengths.get(p.name, 0.0))
    folder = tmp_path / "obs"
    folder.mkdir()
    obs = FakeOBS(clock, folder)

    class Rec(R.OBSRecorder):
        def __init__(self):
            self.cfg, self.cl = {}, obs

        def _connect(self):
            if obs.dead:
                raise R.RecorderError("Can't reach OBS.")
            self.cl = obs

    p = NS(clock=clock, obs=obs, rec=Rec(), folder=folder, lengths=lengths, events=[], tmp=tmp_path)
    p.log = lambda: sessions.SessionLog(lambda: p.rec, lambda k, d: p.events.append((k, d)))
    return p


def settled(pc, n=1):
    for _ in range(200):
        if sum(k == "recording" for k, _ in pc.events) >= n:
            return sessions.list_recordings()
        time.sleep(0.02)
    raise AssertionError("no details were written")


def at(pc, t):
    pc.clock.t = T0 + t


def shoot(pc, log, t, hs=False, hero="Ashe", **kw):
    at(pc, t)
    log.kill(pc.clock.t, Kill(pc.clock.t, hs, **kw), hero)
    log.sync()


def test_marks_follow_obs_clock_through_a_pause(pc):
    log = pc.log()
    log.hero(pc.clock.t, "Ashe")
    pc.rec.toggle_record()
    log.started()
    shoot(pc, log, 10)
    at(pc, 20), pc.obs.pause()
    shoot(pc, log, 25)  # not in the recording
    at(pc, 50), pc.obs.resume()
    shoot(pc, log, 60, hs=True)
    at(pc, 64), log.clip(pc.clock.t, 30)
    at(pc, 65), log.death(pc.clock.t), log.hero(pc.clock.t, "Mei"), log.sync()
    at(pc, 70), log.sync()
    log.stopped(pc.rec.toggle_record()[1])
    [r] = settled(pc)
    m = r.meta
    assert [(x["t"], x["hs"]) for x in m["markers"]] == [(10, False), (30, True)]
    assert [x["t_from_end"] for x in m["markers"]] == [-30, -10] and m["duration"] == 40
    assert m["clips"] == [[4, 34]] and m["deaths"] == [35] and m["heroes"] == [{"t": 0, "hero": "Ashe"}, {"t": 35, "hero": "Mei"}]
    assert (m["kills"], m["headshots"], r.hero, r.path.name) == (2, 1, "Ashe", "rec.mkv")
    assert not list((pc.tmp / "data/recordings").glob("wait-*")) and not (pc.tmp / "data/recordings/live.json").exists()


def test_headshot_known_a_moment_after_the_kill(pc):
    log = pc.log()
    pc.obs.begin(), log.sync(), at(pc, 5)
    k = Kill(pc.clock.t)
    log.kill(pc.clock.t, k, "Ashe"), log.sync()
    k.headshot = k.ult = True
    at(pc, 9), log.sync(), pc.obs.end(), log.sync()
    [r] = settled(pc)
    assert r.meta["markers"][0]["hs"] and r.meta["ult_kills"] == 1


def test_bots_in_a_recording_are_still_bots_in_its_clips(pc):
    log = pc.log()
    pc.obs.begin(), log.sync()
    for t in (5, 7, 9):
        shoot(pc, log, t, bot="BOT")
    for t in (105, 107, 109):
        shoot(pc, log, t)
    at(pc, 160), log.sync(), pc.obs.end(), log.sync()
    [r] = settled(pc)
    a, b = sorted(sessions.best_moments(r, cfg()), key=lambda m: m.start)
    assert a.req.to_dict()["bots"] and "bots" not in b.req.to_dict()
    assert sessions.moment_between(r, 0, 20).req.bots and not sessions.moment_between(r, 100, 120).req.bots


def test_started_in_obs_and_found_late(pc):
    log = pc.log()
    log.hero(T0, "Mei")
    log.sync()
    at(pc, 100), log.kill(pc.clock.t, Kill(pc.clock.t), "Mei")  # before the recording
    at(pc, 110), pc.obs.begin()
    at(pc, 113), log.kill(pc.clock.t, Kill(pc.clock.t), "Mei")
    at(pc, 120), log.sync()
    at(pc, 130), pc.obs.end(), log.sync()
    [r] = settled(pc)
    assert [m["t"] for m in r.meta["markers"]] == [3] and r.meta["heroes"] == [{"t": 0, "hero": "Mei"}]


def test_a_recording_of_something_else_is_left_alone(pc):
    log = pc.log()
    log.hero(T0, "Mei")
    pc.obs.begin(), log.sync(), at(pc, 30), log.sync(), pc.obs.end(), log.sync()
    time.sleep(0.1)
    assert not list(pc.folder.glob("*.json")) and sessions.list_recordings() == []


def test_stopping_takes_obs_a_moment(pc):
    log = pc.log()
    pc.rec.toggle_record(), log.started()
    shoot(pc, log, 5)
    path = pc.rec.toggle_record()[1]
    log.stopped(path)
    pc.obs.active = True  # still writing the end of the file
    at(pc, 6), log.sync()
    assert log.live is None
    pc.obs.active = False
    at(pc, 7), log.sync()
    assert len(settled(pc)) == 1


def test_stop_and_start_again_in_obs_between_two_looks(pc):
    log = pc.log()
    pc.obs.begin("a.mkv"), log.sync()
    shoot(pc, log, 2)
    at(pc, 3), log.kill(pc.clock.t, Kill(pc.clock.t), "Ashe")
    at(pc, 4), pc.obs.end(), at(pc, 5), pc.obs.begin("b.mkv")
    shoot(pc, log, 16)
    at(pc, 20), pc.obs.end(), log.sync()
    got = {r.path.name: [m["t"] for m in r.meta["markers"]] for r in settled(pc, 2)}
    assert got == {"a.mkv": [2, 3], "b.mkv": [11]}


@pytest.mark.parametrize("still", [True, False])
def test_clutch_closed_halfway(pc, still):
    log = pc.log()
    pc.rec.toggle_record(), log.started()
    shoot(pc, log, 10)
    if not still:
        at(pc, 40), pc.obs.end()
        pc.lengths["rec.mkv"] = 40.0
    at(pc, 60)
    log = pc.log()  # CLUTCH opened again
    log.sync()
    if still:
        shoot(pc, log, 70)
        at(pc, 80), log.sync(), pc.obs.end(), log.sync()
    [r] = settled(pc)
    assert [m["t"] for m in r.meta["markers"]] == ([10, 70] if still else [10])
    assert r.meta["duration"] == (80 if still else 40)


def test_obs_closed_halfway(pc):
    log = pc.log()
    pc.rec.toggle_record(), log.started()
    shoot(pc, log, 10)
    pc.obs.dead = True
    shoot(pc, log, 14)  # OBS doesn't answer any more
    log.lost(), log.lost()
    [r] = settled(pc)
    assert [m["t"] for m in r.meta["markers"]] == [10, 14]


def test_runner_finishes_it_when_obs_is_gone(pc, monkeypatch):
    s = copy.deepcopy(settings.DEFAULTS)
    s["recorder"]["launch_obs"] = False
    lr = engine.LiveRunner(s, lambda k, d: pc.events.append((k, d)))
    lr.recorder = pc.rec
    pc.obs.begin(), lr.session.sync()
    shoot(pc, lr.session, 10)
    pc.obs.dead = True
    monkeypatch.setattr(winutil, "process_running", lambda _n: False)
    lr._obs_health("")
    assert len(settled(pc)) == 1


def test_key_pressed_in_the_runner(pc):
    lr = engine.LiveRunner(copy.deepcopy(settings.DEFAULTS), lambda k, d: pc.events.append((k, d)))
    lr.recorder = pc.rec
    lr.toggle_record()
    for _ in range(100):
        if lr.session.live and lr.session.live["ours"]:
            break
        time.sleep(0.02)
    shoot(pc, lr.session, 8)
    lr.toggle_record()
    settled(pc)
    assert [d["on"] for k, d in pc.events if k == "record"] == [True, False]


def test_remuxed_moved_folder_and_missing_file(pc):
    log = pc.log()
    pc.obs.begin(), log.sync(), shoot(pc, log, 5), pc.obs.end(), log.sync()
    settled(pc)
    (pc.folder / "rec.mkv").rename(pc.folder / "rec.mp4")  # OBS remuxed it and you deleted the mkv
    new = pc.tmp / "other"
    new.mkdir()
    pc.obs.folder = new
    at(pc, 100), pc.obs.begin("two.mp4"), log.sync(), shoot(pc, log, 105), pc.obs.end(), log.sync()
    assert [r.path.name for r in settled(pc, 2)] == ["two.mp4", "rec.mp4"]
    (new / "two.mp4").unlink()
    assert [r.path.name for r in sessions.list_recordings()] == ["rec.mp4"]


def test_file_turns_up_later(pc):
    log = pc.log()
    pc.obs.begin(), log.sync(), shoot(pc, log, 5), at(pc, 8), pc.obs.end()
    gone = pc.obs.file.rename(pc.tmp / "away.mkv")  # an unplugged drive
    log.sync()
    time.sleep(0.2)
    assert sessions.list_recordings() == [] and list((pc.tmp / "data/recordings").glob("wait-*"))
    gone.rename(pc.obs.file)
    assert len(sessions.list_recordings()) == 1


def test_split_into_parts(pc):
    log = pc.log()
    pc.obs.begin("1.mkv"), log.sync()
    for t in (50, 130, 250):
        shoot(pc, log, t)
    for n, (made, length) in enumerate([(0, 100), (100, 100), (200, 60)], 1):
        p = pc.folder / f"{n}.mkv"
        p.write_bytes(b"x")
        pc.clock.made[p] = 1.7e9 + T0 + made
        os.utime(p, (1.7e9 + T0 + made + length,) * 2)
        pc.lengths[p.name] = float(length)
    replay = pc.folder / "Replay 1.mkv"
    replay.write_bytes(b"x")
    pc.clock.made[replay] = 1.7e9 + T0 + 100
    pc.obs.file = pc.folder / "3.mkv"
    at(pc, 260), log.sync()
    log.stopped(pc.rec.toggle_record()[1])
    got = {r.path.name: [m["t"] for m in r.meta["markers"]] for r in settled(pc, 3)}
    assert got == {"1.mkv": [50], "2.mkv": [30], "3.mkv": [50]}


def test_someone_elses_details_are_not_replaced(pc):
    log = pc.log()
    pc.obs.begin(), log.sync(), shoot(pc, log, 5)
    (pc.folder / "rec.json").write_text('{"mine": 1}')
    pc.obs.end(), log.sync()
    time.sleep(0.2)
    assert json.loads((pc.folder / "rec.json").read_text()) == {"mine": 1}


def test_a_full_disk_never_reaches_the_detection(pc, monkeypatch):
    log = pc.log()

    def full(*_a):
        raise OSError("disk full")
    monkeypatch.setattr(sessions, "_write", full)
    pc.obs.begin(), log.sync(), shoot(pc, log, 5), pc.obs.end(), log.sync(), log.lost()


def test_notes_in_use_are_not_started_over(pc, monkeypatch):
    log = pc.log()
    pc.obs.begin(), log.sync(), shoot(pc, log, 5)
    log, real = pc.log(), R.read_json

    def locked(p):
        raise PermissionError(13, "in use")
    monkeypatch.setattr(R, "read_json", locked)
    at(pc, 10), log.sync()
    monkeypatch.setattr(R, "read_json", real)
    shoot(pc, log, 20), pc.obs.end(), log.sync()
    assert [m["t"] for m in settled(pc)[0].meta["markers"]] == [5, 20]


# ---- moments --------------------------------------------------------------
def rec(marks, path="r.mp4", duration=4 * 3600.0):
    return store.ClipItem(Path(path), {"kind": "recording", "hero": "Mei", "duration": duration,
                                       "captured_at": "2026-12-20T20:00:00",
                                       "markers": [{"t": t, "hs": hs, "hero": h, **x} for t, hs, h, x in marks]})


def cfg():
    return copy.deepcopy(settings.DEFAULTS)


def test_best_moments_use_the_clip_rules():
    r = rec([(3, 0, "Mei", {}), (5, 0, "Mei", {}), (7, 1, "Mei", {}),                      # triple
             (500, 0, "Mei", {}),                                                          # nothing
             (900, 0, "Mei", {"env": True}),                                               # environmental
             (5000, 1, "Ashe", {}), (5004, 0, "Ashe", {}),                                 # sniper rule
             (14000, 0, "Mei", {}), (14002, 0, "Mei", {}), (14004, 0, "Mei", {}), (14007, 0, "Mei", {})])
    t = time.perf_counter()
    got = sessions.best_moments(r, cfg())
    assert time.perf_counter() - t < 1
    assert [(m.label, m.kills, m.hero) for m in got] == [
        ("Quad", 4, "Mei"), ("Triple", 3, "Mei"), ("Double", 2, "Ashe"), ("EnvKill", 1, "Mei")]
    assert (got[1].start, got[1].end) == (0, 11) and got[1].headshots == 1
    assert len(sessions.best_moments(r, cfg(), limit=2)) == 2 and sessions.best_moments(rec([]), cfg()) == []
    s = cfg()
    s["combo"]["min_kills"] = 4
    assert sessions.best_moments(r, s)[1].label == "Double"


def test_moments_that_are_clips_already():
    r = rec([(t, 0, "Mei", {}) for t in (100, 102, 104, 300, 302, 304)])
    r.meta["clips"] = [[77.5, 107.5]]
    a, b = sorted(sessions.best_moments(r, cfg()), key=lambda m: m.start)
    assert sessions.already_clip(r, a) and not sessions.already_clip(r, b)


def test_long_match_is_quick():
    r = rec([(i * 11.0, i % 4 == 0, "Mei", {}) for i in range(400)])
    t = time.perf_counter()
    sessions.best_moments(r, cfg())
    assert time.perf_counter() - t < 1.5


def make(path, *codec, size="320x180", seconds=40):
    subprocess.run([editing.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"testsrc=s={size}:r=30:d={seconds}", "-f", "lavfi", "-i", f"sine=d={seconds}",
                    *["-map", "0:v"], *["-map", "1:a"] * 5, "-c:v", "libx264", "-preset", "ultrafast", "-g", "60",
                    "-c:a", "aac", *codec, str(path)], check=True)
    return path


@pytest.fixture
def cut_cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path / "data")
    s = cfg()
    s["recorder"].update(review_dir=str(tmp_path / "Review"), save_dir=str(tmp_path / "Saved"))
    return s


MARKS = [(20.5, 0, "Mei", {}), (22, 1, "Mei", {}), (24, 0, "Mei", {})]


def test_cut_makes_a_normal_review_clip(tmp_path, cut_cfg):
    video = make(tmp_path / "r.mkv")
    before = video.read_bytes()
    r = rec(MARKS, video, 40.0)
    [m] = sessions.best_moments(r, cut_cfg)
    out = sessions.cut_moment(r, m, cut_cfg)
    [clip] = store.ClipStore(cut_cfg).review_clips()
    assert clip.path == out and clip.title == "TRIPLE KILL" and clip.hero == "Mei" and video.read_bytes() == before
    length = editing.probe(out).duration
    assert abs(clip.meta["duration"] - length) < 0.02 and clip.meta["audio_tracks"] == R.AUDIO_TRACKS
    start = clip.meta["from_recording"]["start"]
    assert 0 <= m.start - start <= 2.1
    for mark, (t, hs, *_) in zip(clip.meta["markers"], MARKS):
        assert abs(start + length + mark["t_from_end"] - t) < 0.05 and mark["hs"] == bool(hs)
    assert not (Path(cut_cfg["recorder"]["review_dir"]) / ".making").exists()


def test_cut_from_a_recording_obs_never_finished(tmp_path, cut_cfg):
    whole = make(tmp_path / "whole.mkv")
    video = tmp_path / "r.mkv"
    video.write_bytes(whole.read_bytes()[:int(whole.stat().st_size * .8)])
    r = rec(MARKS, video, 40.0)
    out = sessions.cut_moment(r, sessions.moment_between(r, 18, 26), cut_cfg)
    meta = R.read_sidecar(out)
    assert meta["kills"] == 3 and abs(meta["duration"] - 8) < 2.2


def test_cut_says_when_it_cannot(tmp_path, cut_cfg):
    bad = tmp_path / "r.mp4"
    bad.write_bytes(b"not a video")
    m = sessions.moment_between(rec(MARKS, bad), 18, 26)
    with pytest.raises(editing.EditError):
        sessions.cut_moment(rec(MARKS, bad), m, cut_cfg)
    with pytest.raises(editing.EditError, match="isn't there"):
        sessions.cut_moment(rec(MARKS, tmp_path / "gone.mp4"), m, cut_cfg)
    assert not list(Path(cut_cfg["recorder"]["review_dir"]).iterdir())


def test_cutter_waits_for_the_game_and_gives_way(monkeypatch, cut_cfg):
    front, events, tries = ["Overwatch.exe"], [], []

    def cut(r, m, s, step):
        tries.append(m.start)
        if len(tries) == 1:
            front[0] = "Overwatch.exe"  # you go back to the game halfway
        step(0.5)
        if m.start == 2:
            raise editing.EditError("no")
        return Path("new.mp4")
    monkeypatch.setattr(winutil, "foreground_process_name", lambda: front[0])
    monkeypatch.setattr(sessions, "cut_moment", cut)
    monkeypatch.setattr(sessions.Cutter, "WAIT", 0.02)
    held = []
    c = sessions.Cutter(cut_cfg, lambda k, d: events.append((k, d["path"], d["error"])) if k == "cut"
                        else held.append((d["moment"].start, d["held"])))
    r = rec(MARKS)
    assert c.add(r, sessions.moment_between(r, 1, 9)) and not c.add(r, sessions.moment_between(r, 1, 9))
    assert c.add(r, sessions.moment_between(r, 2, 9))

    def wait(cond):
        for _ in range(200):
            if cond():
                return True
            time.sleep(0.02)
    time.sleep(0.1)
    assert not tries and c.waiting == 2
    front[0] = "explorer.exe"
    assert wait(lambda: tries and front[0] == "Overwatch.exe")
    time.sleep(0.1)
    assert tries == [1] and not events
    front[0] = "explorer.exe"
    assert wait(lambda: len(events) == 2)
    assert events == [("cut", "new.mp4", ""), ("cut", "", "no")] and c.waiting == 0
    assert held == [(1, True), (1, False), (1, True), (1, False), (2, False)] and r.meta["clips"] == [[1, 9]]
    front[0] = "Overwatch.exe"
    c.add(r, sessions.moment_between(r, 1, 9)), c.cancel()
    assert wait(lambda: not c._busy) and c.waiting == 0


# ---- clips ----------------------------------------------------------------
def save_clip(tmp_path, monkeypatch):
    src = make(tmp_path / "Replay.mkv", seconds=3)
    o = R.OBSRecorder.__new__(R.OBSRecorder)
    o.cfg = {"review_dir": str(tmp_path / "Review"), "filename": "{date}_{time}_{label}"}
    monkeypatch.setattr(o, "ensure_buffer", lambda: False)
    monkeypatch.setattr(o, "_req", lambda *_a: None)
    last = iter([None, str(src)])
    monkeypatch.setattr(o, "_last", lambda: next(last))
    return o.save(ClipRequest(0, 0, 0, 0, 0.0, manual=True), "Mei")


def test_saved_clip_knows_its_length(tmp_path, monkeypatch):
    out = save_clip(tmp_path, monkeypatch)
    meta = R.read_sidecar(out)
    assert abs(meta["duration"] - 3) < 0.1 and "audio_tracks" not in meta


def no_room(*_a, **_k):
    raise OSError(28, "No space left on device")


def test_clip_is_saved_even_without_room_for_its_details(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "write_json", no_room)
    out = save_clip(tmp_path, monkeypatch)
    assert out.exists() and out.parent.name == "Review" and R.read_sidecar(out) == {}


def test_clip_that_cannot_be_moved_stays_and_says_where(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "move_file", no_room)
    with pytest.raises(R.RecorderError, match="safe in .*Replay.mkv"):
        save_clip(tmp_path, monkeypatch)
    assert (tmp_path / "Replay.mkv").exists()


def test_details_in_use_or_damaged_are_never_lost(tmp_path, monkeypatch):
    video, side = tmp_path / "a.mp4", tmp_path / "a.json"
    side.write_text('{"kills": 3, "montages": ["M"]}')
    R.write_sidecar(video, {"kills": 4})
    assert R.read_sidecar(video) == {"kills": 4, "montages": ["M"]}
    with monkeypatch.context() as m:
        m.setattr(R, "read_json", lambda _p: (_ for _ in ()).throw(PermissionError(13, "in use")))
        m.setattr(R.time, "sleep", lambda _s: None)
        for write in (lambda: R.write_sidecar(video, {}), lambda: R.set_montages(video, [])):
            with pytest.raises(OSError):
                write()
    assert R.read_sidecar(video)["kills"] == 4
    side.write_text('{"kills": 3')
    R.set_montages(video, ["N"])
    assert R.read_sidecar(video) == {"montages": ["N"]}
    assert (tmp_path / "a.broken.json").read_text() == '{"kills": 3'
