"""The montage maker on a PC that isn't like the one it was made on: other names, screens and graphics cards."""
import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

from clipper import maker
from clipper.maker import beats, kills, montage

ROOT = Path(__file__).resolve().parent.parent


def ff(*a):
    subprocess.run([maker.ffmpeg(), "-y", "-v", "error", *map(str, a)], check=True)


def test_pictures_in_a_folder_with_accents(tmp_path):
    p = tmp_path / "José 한글.png"
    im = np.random.default_rng(1).integers(0, 255, (40, 60, 3), np.uint8)
    maker.imwrite(str(p), im)
    assert (maker.imread(str(p)) == im).all() and maker.imread(str(tmp_path / "none.png")) is None


@pytest.mark.parametrize("w, h", [(1920, 1080), (3440, 1440), (2560, 1600), (1280, 720), (1366, 768), (5120, 1440)])
def test_other_screens_are_cut_to_16_9(w, h):
    im = maker.wide(np.zeros((h, w, 3), np.uint8))
    assert abs(im.shape[1] / im.shape[0] - 16 / 9) < .01 and (im.shape[0] == h or im.shape[1] == w)


def test_song_name_is_read_without_ffprobe(tmp_path):
    s = tmp_path / "sóng.mp3"
    ff("-f", "lavfi", "-i", "sine", "-t", "1", "-metadata", "title=Über = Größe; #1", "-metadata", "artist=Björk", s)
    assert montage.song_tags(str(s)) == {"title": "Über = Größe; #1", "artist": "Björk"}


def _gap(tmp_path, monkeypatch, fps=60):
    """A clip whose picture moves 8 pixels to the right from one frame to the next, ready for prepare()."""
    rng = np.random.default_rng(2)
    big = cv2.GaussianBlur(rng.integers(0, 255, (1080, 2000, 3), np.uint8), (0, 0), 6)
    big = cv2.normalize(big, None, 0, 255, cv2.NORM_MINMAX)
    clip = tmp_path / "clip.mp4"
    v = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"mp4v"), fps, (1920, 1080))
    for i in range(6):
        v.write(big[:, 60 - 8 * i:1980 - 8 * i])
    v.release()
    d = dict(path=str(clip), fps=fps, n=6, store=str(tmp_path / "store"))
    monkeypatch.setitem(montage.G, "clips", {"a": d})
    return d


@pytest.mark.parametrize("tool", ["missing", "fails"])
def test_slow_motion_without_the_ai_tool(tmp_path, monkeypatch, tool):
    _gap(tmp_path, monkeypatch)
    # a program that stops with an error, like the tool does without a graphics card it can use
    monkeypatch.setattr(montage, "RIFE", str(tmp_path / "no.exe") if tool == "missing" else maker.ffmpeg())
    montage.prepare({"a": {2, 3}}, {"a": {2}}, str(tmp_path / "work"), True)
    a, m, b = (maker.imread(montage.path("a", i, q)).astype(float) for i, q in ((2, 0), (2, 2), (3, 0)))
    away = lambda x, y: np.abs(x - y)[100:-100, 100:-100].mean()
    half = np.roll(a, 4, 1)  # moved half as far
    assert away(m, half) < 3 and away(m, half) < .5 * away(m, a) and away(m, half) < .5 * away(m, b)


def test_small_clips_without_the_ai_tool(tmp_path, monkeypatch):
    clip = tmp_path / "small.mp4"
    ff("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=60:d=0.2", clip)
    monkeypatch.setitem(montage.G, "clips", {"a": dict(path=str(clip), fps=60, n=12, store=str(tmp_path / "store"))})
    monkeypatch.setattr(montage, "ESR", str(tmp_path / "no.exe"))
    montage.prepare({"a": {1, 5}}, {}, str(tmp_path / "work"), True)
    assert maker.imread(montage.path("a", 5)).shape == (1080, 1920, 3)


def test_a_tool_that_hangs_is_given_up_on(tmp_path, monkeypatch):
    monkeypatch.setattr(montage, "STUCK", 1)
    with pytest.raises(RuntimeError, match="too slow"):
        montage.tool(sys.executable, "-c", "import time; time.sleep(60)", watch=(str(tmp_path), 5, "x", 0, 1))


def test_workers_fit_the_pc(monkeypatch):
    monkeypatch.setattr(montage.os, "cpu_count", lambda: 4)
    assert 1 <= montage.able(8) <= 2


def _clicks(seconds=60, bpm=100):
    """A steady beat, with a much louder second half: the drop is at 30 s."""
    sr, x = beats.SR, np.zeros((seconds * beats.SR, 2), np.float32)
    q = np.arange(int(.12 * sr)) / sr
    kick = (np.sin(2 * np.pi * 60 * q) * np.exp(-q * 30)).astype(np.float32)[:, None]
    for i in range(int(seconds * bpm / 60)):
        a = int(i * 60 / bpm * sr)
        k = kick[:len(x) - a]
        x[a:a + len(k)] += k * (.9 if a >= 30 * sr else .3)
    return x


def test_the_song_starts_where_you_say():
    x = _clicks()
    auto, *_ = beats.grid(x, None, 8, 20)
    assert 20 < auto[0] < 30  # just before the drop
    for t in (0, 7.4, 41.1):
        bt, *_ = beats.grid(x, None, 8, 20, t)
        assert abs(bt[0] - t) < .65 and len(bt) == 21  # on the nearest beat
    with pytest.raises(SystemExit, match="Start earlier"):
        beats.grid(x, None, 8, 20, 55)


def test_a_part_you_chose_is_not_muffled(tmp_path, monkeypatch):
    monkeypatch.setattr(montage, "G", dict(BT=np.arange(21) * .5, HITS=[], BIG=[], S=[], clips={}))
    hiss = np.random.default_rng(1).normal(0, .2, (10 * beats.SR, 2)).astype(np.float32)
    loud = []
    for muffle in (True, False):
        w = tmp_path / f"{muffle}.wav"
        montage.soundtrack(hiss, 10 * montage.FPS, str(w), muffle)
        loud.append(beats.decode(w)[:beats.SR].std())
    assert loud[1] > 2 * loud[0]


def _checked(tmp_path, monkeypatch, kills, video=None):
    v = tmp_path / "m.mp4"
    ff("-f", "lavfi", "-i", "testsrc2=s=320x180:r=60:d=12", "-f", "lavfi", "-i", "sine=d=12", "-c:v", "libx264", "-preset", "ultrafast", v)
    bt = np.arange(kills + 10) * (11 / (kills + 10))
    monkeypatch.setattr(montage, "G", dict(BT=bt, HITS=[i + 1 for i in range(kills)], FINAL=kills, BIG=[], S=[], clips={}))
    return montage.check(str(video or v), 720, str(tmp_path / "check.jpg"))


@pytest.mark.parametrize("kills_", [5, 39, 120])
def test_a_montage_with_many_kills_is_checked(tmp_path, monkeypatch, kills_):
    lines, _ = _checked(tmp_path, monkeypatch, kills_)
    assert "ok   frames in the file: 720" in lines and (tmp_path / "check.jpg").stat().st_size > 1000


def test_a_video_that_cannot_be_read_does_not_crash(tmp_path, monkeypatch):
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"x" * 1000)
    _, bad = _checked(tmp_path, monkeypatch, 5, broken)
    assert bad == ["reading the finished video"]


def test_nothing_points_at_one_pc():
    for p in [*Path(maker.__file__).parent.glob("*.py"), ROOT / "clipper" / "montage_page.py", ROOT / "make_montage.py"]:
        s = p.read_text(encoding="utf-8")
        assert "claude-media-tools" not in s and ".venvs" not in s, p.name


def test_it_starts_and_says_what_is_wrong(tmp_path):
    """The real program, the way the Montage page starts it."""
    clip = tmp_path / "é.mp4"
    ff("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=60:d=2", clip)
    r = subprocess.run([sys.executable, "-u", str(ROOT / "make_montage.py"), "--song", str(clip), "--clips", str(clip),
                        "--out", str(tmp_path / "out"), "--name", "t", "--events", "--no-tag"], capture_output=True)
    last = [json.loads(x[2:]) for x in r.stdout.decode("utf-8").splitlines() if x.startswith("@@")][-1]
    assert last == {"error": "None of these clips has a kill the engine can find."}
