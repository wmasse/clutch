"""Real ffmpeg runs on small generated clips (a few seconds each)."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from clipper import editing as E  # noqa: E402


def _make(path: Path, secs: int = 6, size: str = "1280x720", audio: bool = True) -> Path:
    cmd = [E.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=60",
           "-t", str(secs)]
    if audio:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", str(secs), "-c:a", "aac"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, check=True)
    return path


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    return _make(tmp_path_factory.mktemp("v") / "src.mp4")


def test_probe(clip):
    p = E.probe(clip)
    assert abs(p.duration - 6) < 0.2 and (p.width, p.height) == (1280, 720) and p.has_audio


def test_trim(clip, tmp_path):
    seen = []
    out = E.export_trim(clip, tmp_path / "t.mp4", 1.0, 3.5, seen.append)
    assert abs(E.probe(out).duration - 2.5) < 0.15
    assert seen and seen[-1] == 1.0
    assert clip.exists()  # the original is never touched


def test_discord_fits(clip, tmp_path):
    out = E.export_discord(clip, tmp_path / "d.mp4", target_mb=1)
    assert E.file_mb(out) <= 1.0


def test_vertical_modes(clip, tmp_path):
    for mode in ("crop", "fit"):
        p = E.probe(E.export_vertical(clip, tmp_path / f"{mode}.mp4", 0, 2, mode=mode))
        assert (p.width, p.height) == (1080, 1920)


def test_montage_mixed_sizes(clip, tmp_path):
    other = _make(tmp_path / "o.mp4", secs=3, size="1920x1080", audio=False)
    out = E.export_montage([clip, other], tmp_path / "m.mp4", height=720)
    p = E.probe(out)
    assert abs(p.duration - 9) < 0.3 and (p.width, p.height) == (1280, 720)


def test_unique_path(tmp_path):
    a = tmp_path / "x.mp4"
    a.write_bytes(b"")
    assert E.unique_path(a).name == "x (2).mp4"


def test_probe_knows_what_plays_everywhere(clip, tmp_path):
    p = E.probe(clip)
    assert (p.video_codec, p.pixels, p.audio_codec) == ("h264", "yuv420p", "aac") and E.plays_anywhere(clip, p)
    assert not E.plays_anywhere(clip.with_suffix(".mkv"), p)
    silent = _make(tmp_path / "s.mp4", secs=1, audio=False)
    assert E.plays_anywhere(silent, E.probe(silent))


def test_stopping_an_export_ends_ffmpeg(clip, tmp_path):
    out = tmp_path / "x.mp4"

    def stop(_f):
        raise E.Cancelled()
    with pytest.raises(E.Cancelled):
        E.export_vertical(clip, out, mode="fit", progress=stop)
    out.unlink(missing_ok=True)  # Windows would refuse if ffmpeg still had it open


# ---- instant trim: a flash and a tone that both begin at 5.0 s show exactly where the cut and the sound land
def _flash(path: Path, gop: int, tracks: int = 2) -> Path:
    cmd = [E.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=black:size=320x180:rate=60",
           "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000"]
    vol = ";".join(f"[1:a]volume='gte(t,5)':eval=frame[a{i}]" for i in range(tracks))
    cmd += ["-filter_complex", f"[0:v]drawbox=color=white:t=fill:enable='gte(t,5)'[v];{vol}", "-map", "[v]"]
    cmd += [a for i in range(tracks) for a in ("-map", f"[a{i}]")]
    subprocess.run([*cmd, "-t", "10", "-c:v", "libx264", "-preset", "fast", "-bf", "2", "-g", str(gop), "-sc_threshold",
                    "0", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)], check=True)
    return path


def _events(path: Path) -> tuple[float, float]:
    """(when it turns white, when the tone starts)"""
    r = subprocess.run([E.ffmpeg_exe(), "-hide_banner", "-i", str(path), "-vf", "blackdetect=d=0.01", "-af",
                        "silencedetect=n=-30dB:d=0.01", "-f", "null", "-"], capture_output=True, text=True).stderr
    import re
    return float(re.search(r"black_end:([\d.]+)", r)[1]), float(re.search(r"silence_end: ([\d.]+)", r)[1])


@pytest.mark.parametrize("start,sounds,all_tracks", [(3.5, None, False), (4.0, None, True), (3.99, [1], False),
                                                     (4.7, [0, 1], False), (0.0, None, True)])
def test_instant_trim_starts_where_it_says(tmp_path, start, sounds, all_tracks):
    src = _flash(tmp_path / "f.mp4", 120)  # a keyframe every 2 s
    early = E.lead_in(src, start)
    assert abs((start - early) % 2) < 0.002 or abs((start - early) % 2 - 2) < 0.002
    assert 0 <= early < 2
    out = tmp_path / "o.mp4"
    first = E.export_trim_instant(src, out, start, 7.0, None, sounds, all_tracks)
    assert abs(first - (start - early)) < 0.002
    p = E.probe(out)
    assert abs(p.duration - (7.0 - first)) < 0.15 and p.audio_streams == (2 if all_tracks else 1)
    white, tone = _events(out)
    assert abs(white - (5 - first)) < 0.07  # a few frames
    assert abs(tone - white) < 0.03         # sound in step (the source itself measures 0.013)


def test_the_graphics_card_is_tried_once_and_never_in_a_game(clip, tmp_path, monkeypatch):
    ran, real, playing = [], E.subprocess.run, [True]
    monkeypatch.setattr(E, "_card", None)
    monkeypatch.setattr(E, "_playing", lambda: playing[0])
    monkeypatch.setattr(E.subprocess, "run", lambda *a, **k: ran.append(a) or real(*a, **k))
    assert not E.use_card() and not ran  # not even tried out while you play
    playing[0] = False
    first = E.use_card()
    assert E.use_card() == first and len(ran) == 1
    playing[0] = True
    assert not E.use_card()


def test_exports_fall_back_to_the_processor(clip, tmp_path, monkeypatch):
    used, real = [], E._run
    monkeypatch.setattr(E, "_card", True)
    monkeypatch.setattr(E, "_playing", lambda: False)

    def run(args, total, progress):
        used.append("card" if "h264_nvenc" in args else "x264")
        if used[-1] == "card":
            raise E.EditError("no encoder left")
        real(args, total, progress)
    monkeypatch.setattr(E, "_run", run)
    out = E.export_trim(clip, tmp_path / "t.mp4", 1, 2)
    assert abs(E.probe(out).duration - 1) < 0.1 and used == ["card", "x264"]
    E.export_vertical(clip, tmp_path / "v.mp4", 1, 2)
    assert used == ["card", "x264", "x264"]  # not tried again

    def cancelled(args, total, progress):
        used.append("cancelled")
        raise E.Cancelled()
    monkeypatch.setattr(E, "_card", True)
    monkeypatch.setattr(E, "_run", cancelled)
    with pytest.raises(E.Cancelled):
        E.export_trim(clip, tmp_path / "c.mp4", 1, 2)
    assert used[3:] == ["cancelled"]  # cancelling isn't a reason to start over


def test_trim_on_the_graphics_card_is_exact(clip, tmp_path, monkeypatch):
    monkeypatch.setattr(E, "_playing", lambda: False)
    if not E.use_card():
        pytest.skip("this PC's graphics card can't encode")
    used, real = [], E._run
    monkeypatch.setattr(E, "_run", lambda args, *a: (used.append("h264_nvenc" in args), real(args, *a)))
    out = E.export_trim(clip, tmp_path / "t.mp4", 1.0, 3.5)
    p = E.probe(out)
    assert used == [True] and abs(p.duration - 2.5) < 0.1 and E.plays_anywhere(out, p)
    err = subprocess.run([E.ffmpeg_exe(), "-hide_banner", "-i", str(out), "-ss", "1", "-i", str(clip), "-lavfi",
                          "[0:v][1:v]ssim=shortest=1", "-f", "null", "-"], capture_output=True, text=True).stderr
    assert float(err.split("All:")[1].split()[0]) > 0.98  # the same pictures at the same times


def test_sounds_at_their_own_volume(tmp_path):
    src = tmp_path / "two.mp4"
    subprocess.run([E.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=300", "-f", "lavfi", "-i", "sine=frequency=3000", "-t", "2",
                    "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-c:a", "aac", str(src)], check=True)

    def level(path, hz):
        err = subprocess.run([E.ffmpeg_exe(), "-hide_banner", "-i", str(path), "-af",
                              f"bandpass=f={hz}:w=60,volumedetect", "-f", "null", "-"], capture_output=True, text=True)
        return float(err.stderr.split("mean_volume: ")[1].split()[0])
    even = E.export_trim(src, tmp_path / "even.mp4", 0, 2, sounds=[0, 1])
    half = E.export_trim(src, tmp_path / "half.mp4", 0, 2, sounds=[0, (1, 0.5)])
    alone = E.with_sound(src, tmp_path / "alone.mp4", [(1, 1.5)])
    assert abs(level(half, 300) - level(even, 300)) < 0.5
    assert abs(level(even, 3000) - level(half, 3000) - 6) < 0.7  # half as strong is 6 dB less
    assert abs(level(alone, 3000) - level(even, 3000) - 3.5) < 0.7


# ---- a damaged video: ffmpeg prints far more error text than a pipe holds
_NOISY = """
import sys, time
sys.stderr.write("".join(f"[h264] error while decoding MB {i}\\n" for i in range(20000)) + "the last line\\n")
sys.stderr.flush()
while True:
    print("out_time_us=1000000", flush=True)
    if "stay" not in sys.argv:
        break
    time.sleep(0.05)
sys.exit(3 if "fail" in sys.argv else 0)
"""


def _noisy(monkeypatch, tmp_path, how, progress=None):
    """_run() with a stand-in for ffmpeg that writes about 800 KB of errors. Returns what came out and the process."""
    import threading
    script, out, procs, real = tmp_path / "noisy.py", [], [], subprocess.Popen
    script.write_text(_NOISY, encoding="utf-8")

    def popen(cmd, **k):
        procs.append(real([sys.executable, str(script), how], **k))
        return procs[-1]
    monkeypatch.setattr(E.subprocess, "Popen", popen)

    def work():
        try:
            out.append(E._run([], 2, progress))
        except E.EditError as e:
            out.append(e)
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(15)
    stuck = t.is_alive()
    for p in procs:
        if stuck:
            p.kill()
    t.join(5)
    assert not stuck, "the export never came back"
    return out[0], procs[0]


def test_much_error_text_does_not_hang_the_export(monkeypatch, tmp_path):
    seen = []
    assert _noisy(monkeypatch, tmp_path, "ok", seen.append)[0] is None and seen == [0.5, 1.0]


def test_the_last_error_line_is_what_you_see(monkeypatch, tmp_path):
    err, _ = _noisy(monkeypatch, tmp_path, "fail")
    assert str(err) == "Video export failed: the last line"


def test_cancel_ends_ffmpeg_with_much_error_text(monkeypatch, tmp_path):
    def cancel(_f):
        raise E.Cancelled()
    err, p = _noisy(monkeypatch, tmp_path, "stay", cancel)
    assert isinstance(err, E.Cancelled) and p.poll() is not None
