"""Calibrate detection from a screenshot of YOUR game (your resolution, HUD scale, colorblind setting...).

  python calibrate.py --delay 5          # 5 s to alt-tab into Overwatch, then it screenshots
  python calibrate.py --image shot.png   # use an existing screenshot / VOD frame
  python calibrate.py --steps headshot   # redo only some steps (elim,elimword,killfeed,headshot,hero)
  python calibrate.py --add-event "Team Wipe" --points 3 --force-clip   # extra thing to watch for

Best screenshot: right after you get a kill (ELIMINATED text visible) by headshot (icon in kill feed).
In each window: drag a box, press ENTER/SPACE to confirm, C to skip that step.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import cv2
import numpy as np

from .detect import safe_name
from .settings import TEMPLATES_DIR, load_calibration, save_calibration

STEPS = {
    "elim": ("1/5  Box the AREA where 'ELIMINATED <name>' notices appear (leave room for ~4 stacked lines)", "region"),
    "elimword": ("2/5  Box JUST the word 'ELIMINATED' (tight!)", "template"),
    "killfeed": ("3/5  Box the whole KILL FEED (top-right)", "region"),
    "headshot": ("4/5  Box JUST one HEADSHOT icon in the kill feed (tight!)  C = skip", "template"),
    "hero": ("5/5  Box your ABILITY BAR (bottom-right ability icons): used to recognise your hero", "region"),
}
REGION_KEY = {"elim": "elim", "killfeed": "killfeed", "hero": "hero"}
TEMPLATE_FILE = {"elimword": "eliminated.png", "headshot": "headshot.png"}


def screenshot(monitor: int) -> np.ndarray:
    import mss
    with mss.mss() as sct:
        mon = sct.monitors[min(monitor, len(sct.monitors) - 1)]
        return cv2.cvtColor(np.asarray(sct.grab(mon)), cv2.COLOR_BGRA2BGR)


def select(img: np.ndarray, prompt: str) -> tuple[int, int, int, int] | None:
    h, w = img.shape[:2]
    scale = min(1.0, 1600 / w, 900 / h)
    disp = cv2.resize(img, (int(w * scale), int(h * scale))) if scale < 1 else img.copy()
    cv2.rectangle(disp, (0, 0), (disp.shape[1], 34), (20, 14, 11), -1)
    cv2.putText(disp, prompt, (10, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (31, 154, 255), 2, cv2.LINE_AA)
    win = "CLUTCH calibration"
    cv2.namedWindow(win, cv2.WINDOW_AUTOSIZE)
    cv2.setWindowProperty(win, cv2.WND_PROP_TOPMOST, 1)
    x, y, bw, bh = cv2.selectROI(win, disp, showCrosshair=True, fromCenter=False)
    cv2.destroyWindow(win)
    if bw == 0 or bh == 0:
        return None
    return int(x / scale), int(y / scale), int(bw / scale), int(bh / scale)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="calibrate")
    ap.add_argument("--image", type=Path)
    ap.add_argument("--delay", type=float, default=5)
    ap.add_argument("--monitor", type=int, default=1)
    ap.add_argument("--steps", default="elim,elimword,killfeed,headshot,hero")
    ap.add_argument("--add-event")
    ap.add_argument("--points", type=float, default=0.0)
    ap.add_argument("--force-clip", action="store_true")
    a = ap.parse_args(argv)

    if a.image:
        img = cv2.imread(str(a.image))
        if img is None:
            print(f"Can't read {a.image}")
            return 1
    else:
        print(f"Switch to Overwatch now: screenshot in {a.delay:.0f}s…")
        time.sleep(a.delay)
        img = screenshot(a.monitor)
    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    cal = load_calibration()
    if cal.get("screen_height") and cal["screen_height"] != h:
        print(f"Note: previous calibration was {cal['screen_height']}p, this screenshot is {h}p.")
    cal["screen_width"], cal["screen_height"] = w, h
    cal.setdefault("regions", {})
    TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)

    if a.add_event:
        name = a.add_event
        r = select(img, f"Box the AREA where '{name}' appears")
        t = select(img, f"Box JUST the '{name}' graphic/text (tight)")
        if not (r and t):
            print("Cancelled.")
            return 1
        fn = f"bonus_{safe_name(name).replace(' ', '_').lower()}.png"
        x, y, bw, bh = t
        cv2.imwrite(str(TEMPLATES_DIR / fn), gray[y:y + bh, x:x + bw])
        x, y, bw, bh = r
        cal.setdefault("bonus", [])
        cal["bonus"] = [b for b in cal["bonus"] if b["name"] != name] + [{
            "name": name, "template": fn, "region": [x / w, y / h, (x + bw) / w, (y + bh) / h],
            "points": a.points, "force_clip": a.force_clip, "threshold": 0.75}]
        save_calibration(cal)
        print(f"Added event '{name}'.")
        return 0

    for step in [s.strip() for s in a.steps.split(",") if s.strip() in STEPS]:
        prompt, kind = STEPS[step]
        box = select(img, prompt)
        if not box:
            print(f"Skipped {step}")
            continue
        x, y, bw, bh = box
        if kind == "region":
            cal["regions"][REGION_KEY[step]] = [round(x / w, 4), round(y / h, 4),
                                                round((x + bw) / w, 4), round((y + bh) / h, 4)]
        else:
            cv2.imwrite(str(TEMPLATES_DIR / TEMPLATE_FILE[step]), gray[y:y + bh, x:x + bw])
        print(f"Saved {step}")
    save_calibration(cal)
    print("Calibration saved. Restart watching (the app does this automatically).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
