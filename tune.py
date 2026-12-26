"""Dry-run the detector on a recorded match to tune thresholds without playing.

  python tune.py match.mp4            # prints every kill / headshot / clip it would make
  python tune.py match.mp4 --scores   # also prints best match scores once per second
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent))
from clipper.engine import Engine  # noqa: E402
from clipper.settings import load_settings  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("video", type=Path)
    ap.add_argument("--scores", action="store_true")
    a = ap.parse_args()
    s = load_settings()

    def emit(kind, d):
        if kind in ("kill", "headshot", "bonus", "combo", "hero"):
            print(f"  {d.get('t', 0):8.2f}s  {kind.upper():9s} {d}")

    eng = Engine(s, emit)
    cap = cv2.VideoCapture(str(a.video))
    vfps = cap.get(cv2.CAP_PROP_FPS) or 60
    step = max(1, round(vfps / s["general"]["fps"]))
    i, next_score = 0, 0.0
    while True:
        ok = cap.grab()
        if not ok:
            break
        if i % step == 0:
            _, frame = cap.retrieve()
            t = i / vfps
            req = eng.process_full_frame(frame, t)
            if req:
                print(f"► CLIP {req.label}: {req.kills}K {req.headshots}HS, {req.start:.1f}s–{req.end:.1f}s")
            if a.scores and t >= next_score:
                print(f"  {t:8.2f}s  scores {eng.debug_scores()}")
                next_score = t + 1
        i += 1
    req = eng.tick_idle(i / vfps + 999)
    if req:
        print(f"► CLIP {req.label}: {req.kills}K {req.headshots}HS, {req.start:.1f}s–{req.end:.1f}s")
    print(f"Done. {eng.stats}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
