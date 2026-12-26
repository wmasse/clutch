"""The montage maker: kills + a song -> a finished, checked video. It runs in a process of its own (see montage_page.py).

It has to work on any PC, so nothing here may need more than CLUTCH brings along. The two AI tools in vendor/ are
optional: without them, or on a graphics card they can't use, OpenCV does their work (a little less sharp)."""
import os
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

# low priority, and no black console windows popping up over the game
QUIET = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent.parent))
RIFE = str(_ROOT / "vendor" / "rife" / "rife-ncnn-vulkan.exe")
ESRGAN = str(_ROOT / "vendor" / "realesrgan" / "realesrgan-ncnn-vulkan.exe")


def ffmpeg() -> str:
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def imread(path, flags=cv2.IMREAD_COLOR):
    """cv2.imread can't open a path like C:\\Users\\José."""
    try:
        data = np.fromfile(path, np.uint8)
    except OSError:
        return None
    return cv2.imdecode(data, flags) if data.size else None


def imwrite(path, im, params=()) -> None:
    ok, data = cv2.imencode(os.path.splitext(path)[1], im, list(params))
    if not ok:
        raise OSError(f"couldn't write {path}")
    data.tofile(path)


def wide(im):
    """The middle 16:9 part of a picture from an ultrawide or 16:10 screen."""
    h, w = im.shape[:2]
    if abs(w * 9 - h * 16) <= 16:
        return im
    if w * 9 > h * 16:
        n = h * 16 // 9 & ~1
        return im[:, (w - n) // 2:(w - n) // 2 + n].copy()
    n = w * 9 // 16 & ~1
    return im[(h - n) // 2:(h - n) // 2 + n].copy()
