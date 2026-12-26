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
