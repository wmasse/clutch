"""Things that run beside the game must stay small."""
import os
import subprocess
import sys

import cv2
import numpy as np

from clipper import winutil
from test_hero_icons import bar, det  # noqa: F401  (det is a fixture)


def test_hero_from_a_recording(det, tmp_path, monkeypatch):  # noqa: F811
    x0, y0, x1, y1 = det.region
    frame = np.full((1080, 1920, 3), 90, np.uint8)
    icons = bar("Ana", 40)
    y, x = round(y0 * 1080), round(x0 * 1920)
    h, w = round(y1 * 1080) - y, round(x1 * 1920) - x
    frame[y:y + h, x:x + w] = cv2.resize(icons, (w, h))[..., None]
    clip = tmp_path / "clip é.mp4"
    out = cv2.VideoWriter(str(tmp_path / "c.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), 30, (1920, 1080))
    for _ in range(60):
        out.write(frame)
    out.release()
    (tmp_path / "c.mp4").rename(clip)
    slow = det._search_clip
    monkeypatch.setattr(det, "_search_clip", lambda *a: None)
    assert det.identify_clip(clip) == "Ana"
    assert slow(clip, 14) == "Ana"
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video")
    assert det.identify_clip(bad) is None


def test_process_list_agrees_with_reality():
    me = os.path.basename(sys.executable)
    assert winutil.process_running(me.upper())
    assert not winutil.process_running("no-such-program-here.exe")


def test_maths_threads_limit_is_not_passed_on():
    """The montage maker, started from CLUTCH, may use its threads."""
    code = "import os, app; print(os.environ.get('OPENBLAS_NUM_THREADS'))"
    env = {k: v for k, v in os.environ.items() if k != "OPENBLAS_NUM_THREADS"}
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    r = subprocess.run([sys.executable, "-c", code], cwd=root, env=env, capture_output=True, text=True)
    assert r.stdout.strip() == "None", r.stderr
