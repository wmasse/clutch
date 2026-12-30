"""How long the clips are that you save yourself: the setting, the room for it in OBS, and the file that comes out."""
import copy
import subprocess
from types import SimpleNamespace as NS

import pytest

from clipper import editing as E, engine, recorder as R, settings as S, settings_page as P
from clipper.combo import ClipRequest, SaveGate


# ---------------------------------------------------------------- the setting
@pytest.mark.parametrize("text, seconds", [
    ("45", 45), (" 45 s ", 45), ("45sec", 45), ("1:30", 90), ("0:07", 7), ("2 min", 120), ("1.5 min", 90), ("1,5 min", 90),
    ("1m30s", 90), ("1 minute 30 seconds", 90), ("5:00", 300), ("abc", None), ("", None), ("1:75", None), ("-20", None),
    ("1e3", None), ("30 h", None), ("٣٠", None)])
def test_reading_a_length(text, seconds):
    assert P.read_length(text) == seconds


def test_words_for_a_length_can_be_read_again():
    for n in range(S.MANUAL_MIN, S.MANUAL_MAX + 1):
        assert P.read_length(P.length_words(n)) == P.read_length(P.length_words(n, True)) == n


@pytest.mark.parametrize("stored, used", [(0, 0), (15, 15), (60, 60), (47.4, 47), (2, 5), (9999, 300), (-3, 0), ("30", 0),
                                          (None, 0), (True, 0), (float("nan"), 0), (float("inf"), 300), ([], 0)])
def test_whatever_the_file_says(stored, used):
    assert S.manual_seconds({"manual_clip_seconds": stored}) == used


def test_a_file_without_it_and_other_recorders_keep_everything():
    assert S.manual_seconds({}) == 0 == S.manual_seconds(S.DEFAULTS["recorder"])
    assert S.manual_seconds({"manual_clip_seconds": 15, "backend": "hotkey"}) == 0


# ---------------------------------------------------------------- asking for one
def test_the_request_says_how_much():
    r = engine.LiveRunner.__new__(engine.LiveRunner)
    r.engine, r._saves = None, engine.queue.Queue()
    r.s = {"recorder": {"replay_buffer_seconds": 30}}
    r.clip_now()
    r.s["recorder"]["manual_clip_seconds"] = 60
    r.clip_now()
    assert [r._saves.get().seconds for _ in range(2)] == [0, 60]


def test_a_short_clip_does_not_stand_in_for_a_longer_one():
    def ask(start, end, manual=False, seconds=0):
        return ClipRequest(start, end, 0 if manual else 3, 0, 0, manual=manual, seconds=seconds)
    g = SaveGate()
    g.mark_saved(100, 15)
    assert not g.check(ask(80, 99), 103)    # its first kill is from before that clip
    assert g.check(ask(90, 99), 103)        # all of it is in there
    g = SaveGate()
    g.mark_saved(100, 30)                   # an automatic clip
    assert g.check(ask(101, 101, True, 15), 101) and not g.check(ask(105, 105, True, 60), 105)
    g = SaveGate()
    g.mark_saved(100, 30)
    assert not g.check(ask(101, 101, True, 60), 101)
    g.mark_saved(101, 60)
    assert g.check(ask(101.1, 101.1, True, 60), 101.1)  # the key is still down


# ---------------------------------------------------------------- room for it in OBS
class OBS:
    def __init__(self, mode="Simple", seconds="30", size="1024", recording=False):
        self.section = "AdvOut" if mode == "Advanced" else "SimpleOutput"
        self.p = {("Output", "Mode"): mode, (self.section, "RecRBTime"): seconds, (self.section, "RecRBSize"): size}
        self.rec, self.live, self.runs_with, self.sets = recording, True, seconds, 0

    def get_record_status(self): return NS(output_active=self.rec)
    def get_stream_status(self): return NS(output_active=False)
    def get_replay_buffer_status(self): return NS(output_active=self.live)
    def stop_replay_buffer(self): self.live = False
    def start_replay_buffer(self): self.live, self.runs_with = True, self.p[self.section, "RecRBTime"]
    def get_profile_parameter(self, s, k): return NS(parameter_value=self.p.get((s, k)))
    def set_profile_parameter(self, s, k, v): self.p[s, k] = v; self.sets += 1


@pytest.fixture
def rec(monkeypatch):
    monkeypatch.setattr(R.time, "sleep", lambda s: None)

    def make(obs, seconds=0, **cfg):
        r = R.OBSRecorder.__new__(R.OBSRecorder)
        r.cfg, r.cl = {"replay_buffer_seconds": 30, "manual_clip_seconds": seconds, **cfg}, obs
        return r
    return make


@pytest.mark.parametrize("mode", ["Simple", "Advanced"])
def test_obs_remembers_more_and_goes_back(rec, mode):
    o = OBS(mode)
    r = rec(o, 60)
    assert r.prepare_length() and o.runs_with == "70" and r.usual == 30
    sets = o.sets
    r = rec(o, 60)
    assert r.prepare_length() and r.usual == 30 and o.sets == sets  # the next start changes nothing
    r = rec(o, 300)
    assert r.prepare_length() and o.runs_with == "310" and r.usual == 30 and int(o.p[o.section, "RecRBSize"]) >= 3100
    r = rec(o, 0)
    assert r.prepare_length() and o.runs_with == "30" and r.usual == 0


@pytest.mark.parametrize("seconds, has", [(0, "30"), (0, ""), (15, "30"), (20, "30"), (60, "120")])
def test_obs_is_left_alone_when_there_is_room(rec, seconds, has):
    o = OBS(seconds=has)
    r = rec(o, seconds)
    assert r.prepare_length() and not o.sets and r.usual == 0


def test_a_length_you_set_in_obs_afterwards_is_yours(rec):
    o = OBS()
    rec(o, 60).prepare_length()
    o.p["SimpleOutput", "RecRBTime"] = "90"
    r = rec(o, 0)
    assert r.prepare_length() and r.usual == 0 and o.p["SimpleOutput", "RecRBTime"] == "90"


def test_a_recording_is_never_interrupted(rec):
    o = OBS(recording=True)
    r = rec(o, 60)
    assert not r.prepare_length() and not o.sets and r.usual == 0
    o.rec = False
    assert r.prepare_length() and o.runs_with == "70"
    o.rec, r = True, rec(o, 0)  # back to normal, but not yet: until then automatic clips are still cut
    assert not r.prepare_length() and r.usual == 30


def test_setup_does_not_take_the_longer_one_for_yours(rec, monkeypatch):
    monkeypatch.setattr(R.OBSRecorder, "_reload_profile", lambda self: None)
    o = OBS()
    o.p.update({("SimpleOutput", "RecRB"): "true", ("SimpleOutput", "RecQuality"): "Small"})
    rec(o, 60).prepare_length()
    assert rec(o, 60).replay_ready() == 30 and o.p["SimpleOutput", "RecRBTime"] == "70"


# ---------------------------------------------------------------- the file
@pytest.fixture(scope="module")
def replay(tmp_path_factory):
    """40 s like OBS makes them: a whole picture every 250 frames, five sound tracks."""
    p = tmp_path_factory.mktemp("replay") / "Replay.mp4"
    subprocess.run([E.ffmpeg_exe(), "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=192x108:r=60:d=40",
                    "-f", "lavfi", "-i", "sine=d=40", "-map", "0", *["-map", "1"] * 5, "-c:v", "libx264", "-preset",
                    "ultrafast", "-bf", "2", "-g", "250", "-keyint_min", "250", "-sc_threshold", "0", "-pix_fmt",
                    "yuv420p", "-c:a", "aac", str(p)], check=True)
    return p


@pytest.fixture
def save(replay, tmp_path, monkeypatch):
    """save(request, usual, suffix) -> (length of the clip, its details, what's left in OBS's folder)"""
    def run(req, usual=0, suffix=".mp4", source=replay):
        folder = tmp_path / "obs"
        folder.mkdir(exist_ok=True)
        file = folder / f"Replay{suffix}"
        subprocess.run([E.ffmpeg_exe(), "-y", "-v", "error", "-i", str(source), "-map", "0", "-c", "copy", str(file)],
                       check=True)
        r = R.OBSRecorder.__new__(R.OBSRecorder)
        r.cfg, r.usual, r.split_audio = {"review_dir": str(tmp_path / "Review"), "filename": "{label}"}, usual, True
        asked = []
        monkeypatch.setattr(r, "ensure_buffer", lambda: False, raising=False)
        monkeypatch.setattr(r, "_last", lambda: str(file) if asked else "", raising=False)
        monkeypatch.setattr(r, "_req", lambda *a: asked.append(a), raising=False)
        monkeypatch.setattr(r, "_frames", lambda: None, raising=False)
        monkeypatch.setattr(R, "_wait_until_stable", lambda p: True)
        clip = r.save(req, "Mei")
        meta = S.read_json(clip.with_suffix(".json"))
        info = E.probe(clip)
        assert abs(meta["duration"] - info.duration) < 0.1 and info.audio_streams == 5
        assert meta["audio_tracks"] == R.AUDIO_TRACKS and info.video_codec == "h264"
        return info.duration, meta, clip, [p.name for p in folder.iterdir()]
    return run


def mine(seconds, ago=0.0):
    now = R.time.monotonic() - ago
    return ClipRequest(now, now, 0, 0, 0, manual=True, seconds=seconds)


@pytest.mark.parametrize("seconds, suffix, off", [(5, ".mp4", .1), (15, ".mp4", .1), (30, ".mp4", .1), (37, ".mp4", .1),
                                                  (15, ".mkv", 4.3)])
def test_the_clip_is_as_long_as_you_chose(save, seconds, suffix, off):
    length, meta, clip, left = save(mine(seconds), suffix=suffix)
    assert seconds - .1 <= length <= seconds + off and not left and meta["manual"]


@pytest.mark.parametrize("seconds", [60, 300])
def test_with_less_than_that_you_get_what_there_is(save, seconds):
    assert abs(save(mine(seconds))[0] - 40) < .1


def test_whole_replay_is_the_file_as_obs_made_it(save, monkeypatch):
    monkeypatch.setattr(E, "keep_part", lambda *a, **k: pytest.fail("cut"))
    assert abs(save(mine(0))[0] - 40) < .1


def test_a_clip_that_had_to_wait_ends_when_you_asked(save, monkeypatch):
    cuts, real = [], E.keep_part
    monkeypatch.setattr(E, "keep_part", lambda s, d, a, b, exact: (cuts.append((a, b)), real(s, d, a, b, exact))[1])
    assert abs(save(mine(15, ago=6))[0] - 15) < .1
    assert cuts[0] == pytest.approx((19, 34), abs=.2)


def test_automatic_clips_stay_as_long_as_they_were(save):
    now = R.time.monotonic()
    play = ClipRequest(now - 9, now - 3, 3, 0, 3, marks=[(now - 35, False), (now - 9, True), (now - 5, False)])
    length, meta, clip, left = save(play, usual=30)
    assert 25.7 <= length <= 30.1 and not left  # OBS's own 30 s replays begin on a whole picture too
    assert [round(m["t_from_end"]) for m in meta["markers"]] == [-9, -5]
    assert E.shown_frames(clip, 10 ** 6, 60) == pytest.approx(length * 60, abs=3)
    import cv2
    assert cv2.VideoCapture(str(clip)).get(7) == pytest.approx(length * 60, abs=3)  # no hidden pictures: kills are counted


def test_what_cannot_be_cut_is_kept_whole(save, monkeypatch):
    def broken(src, dst, *a, **k):
        dst.write_bytes(b"half")
        raise E.EditError("no")
    monkeypatch.setattr(E, "keep_part", broken)
    length, _, _, left = save(mine(15))
    assert abs(length - 40) < .1 and not left


def test_the_clip_can_be_used_everywhere_else(save, tmp_path):
    import cv2
    clip = save(mine(16))[2]
    cap = cv2.VideoCapture(str(clip))
    n = E.shown_frames(clip, int(cap.get(7)), 60)
    assert cap.get(7) > n and abs(n - 960) <= 3
    cap.set(1, n - 4)
    assert cap.read()[0]
    cap.release()
    E.export_trim_instant(clip, tmp_path / "a.mp4", 6, 11)
    assert 4.9 <= E.probe(tmp_path / "a.mp4").duration - E.lead_in(clip, 6) <= 5.2
    with pytest.raises(E.EditError):
        E.lead_in(clip, .3)  # it could only begin with what was cut off


# ---------------------------------------------------------------- when CLUTCH does it
@pytest.fixture
def runner(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "DATA_DIR", tmp_path / "data")
    s = copy.deepcopy(S.DEFAULTS)
    s["recorder"]["launch_obs"] = False
    said = []
    r = engine.LiveRunner(s, lambda kind, d: said.append((kind, d.get("msg", ""))))
    monkeypatch.setattr(r.session, "sync", lambda: None)
    monkeypatch.setattr(r, "_look_at_recording", lambda: "")
    monkeypatch.setattr(r._stop, "wait", lambda t=None: False)
    r.said = said
    return r


def test_it_waits_for_a_recording_to_end(runner):
    answers = [False, False, True]
    runner.recorder = NS(prepare_length=lambda: answers.pop(0))
    runner._prepare_recorder()
    assert runner._length_waits
    for left in (1, 0, 0):  # every 15 s, until it could be done
        assert runner._obs_health("") == "" and len(answers) == left
    assert not runner._length_waits and not [m for k, m in runner.said if k == "warn"]


def test_it_says_so_when_obs_refuses(runner):
    def refuse():
        raise R.RecorderError("OBS said no")
    runner.recorder = NS(prepare_length=refuse)
    runner._prepare_recorder()
    assert [m for k, m in runner.said if k == "warn" and "OBS said no" in m] and not runner._length_waits
