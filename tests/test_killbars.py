"""Kill-banner detection on synthetic frames that mimic the in-game look:
crimson banners (skull, white name, darker score box) stacked under the crosshair,
an orange "DOUBLE KILL" badge above them, and a dark, busy background."""
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from clipper.detect import KillBarCounter, KillTracker, crop  # noqa: E402

W, H = 1920, 1080
REGION = [0.36, 0.50, 0.64, 0.88]
CRIMSON = (66, 35, 196)        # BGR of the banner red
SCORE_BOX = (50, 25, 150)      # darker red behind "100"
ORANGE = (30, 110, 240)        # DOUBLE KILL badge


def frame(n_bars: int, badge: bool = False, noise: bool = True) -> np.ndarray:
    rng = np.random.default_rng(0)
    img = (rng.integers(30, 90, (H, W, 3), dtype=np.uint8) if noise
           else np.full((H, W, 3), 50, np.uint8))
    cv2.circle(img, (W // 2, 930), 80, (200, 200, 60), 6)  # ult meter-ish ring
    x1, bw, bh, gap = W // 2 - 110, 220, 30, 3
    skull = cv2.resize(KillBarCounter().skull, None, fx=1.5, fy=1.5, interpolation=cv2.INTER_CUBIC)
    top = 760
    if badge:
        cv2.rectangle(img, (W // 2 - 60, top - 34), (W // 2 + 60, top - 8), ORANGE, -1)
        cv2.putText(img, "DOUBLE KILL", (W // 2 - 55, top - 14), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
    for i in range(n_bars):
        y = top + i * (bh + gap)
        cv2.rectangle(img, (x1, y), (x1 + bw, y + bh), CRIMSON, -1)
        cv2.rectangle(img, (x1 + bw - 34, y + 3), (x1 + bw - 4, y + bh - 3), SCORE_BOX, -1)
        cv2.putText(img, "STANDARD BOT", (x1 + 45, y + 20), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (255, 255, 255), 1)
        a = np.clip((skull.astype(np.float32) - 85) / 150, 0, 1)[..., None]  # white skull on crimson
        spot = img[y + 1:y + 1 + skull.shape[0], x1 + 6:x1 + 6 + skull.shape[1]]
        spot[:] = (spot * (1 - a) + 255 * a).astype(np.uint8)
    return img


def count(img):
    return KillBarCounter().count(crop(img, REGION), W, H)


def test_counts_stacked_banners():
    assert count(frame(0)) == 0
    assert count(frame(1)) == 1
    assert count(frame(2, badge=True)) == 2   # orange badge is not a kill
    assert count(frame(4, badge=True)) == 4


def test_scales_to_1440p():
    img = cv2.resize(frame(3), (2560, 1440), interpolation=cv2.INTER_LINEAR)
    assert KillBarCounter().count(crop(img, REGION), 2560, 1440) == 3


def test_ignores_thin_red_lines_and_offcenter_red():
    img = frame(0)
    cv2.line(img, (W // 2 - 200, 800), (W // 2 + 200, 800), CRIMSON, 2)   # thin outline: too short in height
    cv2.rectangle(img, (int(W * 0.37), 760), (int(W * 0.37) + 140, 780), CRIMSON, -1)  # off to the side
    assert count(img) == 0


def test_red_bot_under_the_crosshair_is_not_a_kill():
    img = frame(2, badge=True)
    cv2.rectangle(img, (W // 2 - 100, 850), (W // 2 + 100, 880), CRIMSON, -1)  # banner-sized red armour
    assert count(img) == 2


def test_banner_hidden_for_a_moment_counts_once():
    k, seen = KillTracker(2), [1] * 10 + [0] * 5 + [1] * 10
    assert sum(k.update(c, i / 15) for i, c in enumerate(seen)) == 1
