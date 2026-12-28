"""CLUTCH.exe --check FOLDER: does this build work? Run by tools/build.ps1 before anything is installed.

Opens the whole app without showing it, with FOLDER as its only data and clip folder: no OBS, no hotkeys, no tray
icon, nothing registered with Windows. Writes check.txt (OK, or what's wrong) and a picture of every page to FOLDER.
"""
from __future__ import annotations

import ctypes
import importlib
import json
import subprocess
import sys
import time
import traceback
from pathlib import Path

NEEDED = ("cv2", "numpy", "mss", "keyboard", "winsound", "send2trash", "obsws_python", "imageio_ffmpeg",
          "googleapiclient.discovery", "googleapiclient.http", "google_auth_oauthlib.flow", "google.oauth2.credentials",
          "google.auth.transport.requests", "PIL.ImageFont", "clipper.maker.montage")


def main(folder: str) -> int:
    out = Path(folder).resolve()
    out.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    try:
        _check(out, problems)
    except Exception:  # noqa: BLE001
        problems.append(traceback.format_exc())
    (out / "check.txt").write_text("\n".join(problems) or "OK", encoding="utf-8")
    return 1 if problems else 0


def _check(out: Path, problems: list[str]) -> None:
    from . import settings as S
    data = out / "data"
    data.mkdir(exist_ok=True)
    # before anything else is imported: other modules read these once
    S.DATA_DIR, S.SETTINGS_PATH, S.CALIBRATION_PATH, S.TEMPLATES_DIR = (
        data, data / "settings.json", data / "calibration.json", data / "templates")
    S.SETTINGS_PATH.write_text(json.dumps({
        "general": {"setup_done": True, "start_watching_on_launch": False},
        "recorder": {"backend": "none", "review_dir": str(out / "Review"), "save_dir": str(out / "Saved")}}),
        encoding="utf-8")
    for name in NEEDED:
        try:
            importlib.import_module(name)
        except Exception as e:  # noqa: BLE001
            problems.append(f"{name} doesn't load: {e}")

    from googleapiclient.discovery_cache import get_static_doc
    if not get_static_doc("youtube", "v3"):
        problems.append("YouTube uploads don't work: Google's description of YouTube is missing")
    _check_montage(out, problems)
    from .voice import PROGRAM
    # it says hello before it's told to listen: the microphone stays closed
    said = subprocess.run([str(PROGRAM)], input="", capture_output=True, text=True, creationflags=0x08000000,
                          timeout=30).stdout.split() if PROGRAM.exists() else ["it is missing"]
    if said not in (["ready"], ["no-language"]):
        problems.append(f"Voice clips don't work: {' '.join(said) or 'no answer'}")

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFontInfo
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon

    from . import editing, gui
    from .detect import TAUGHT_HEADSHOT, TAUGHT_HEROES, HeroDetector, imread
    from .heroes import all_heroes
    unknown = {n for names in all_heroes().values() for n in names} - set(
        HeroDetector(data / "heroes", [0, 0, 1, 1], defaults=TAUGHT_HEROES).prints)
    if unknown or imread(TAUGHT_HEADSHOT) is None:
        problems.append(f"The pictures that come with CLUTCH are missing: {', '.join(sorted(unknown)) or 'headshot'}")
    clip = out / "Saved" / "Hanzo" / "check.mp4"
    clip.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([editing.ffmpeg_exe(), "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=3",
                    "-f", "lavfi", "-i", "sine=d=3", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(clip)],
                   check=True, creationflags=0x08000000, timeout=60)
    trimmed = editing.export_trim(clip, out / "trimmed.mp4", 0.5, 1.5)
    if abs(editing.probe(trimmed).duration - 1) > 0.2:
        problems.append("Trimming gave the wrong length")

    app = QApplication.instance() or QApplication(sys.argv[:1])
    QSystemTrayIcon.show = lambda self: None
    gui.T.Fonts.init()
    app.setFont(gui.T.Fonts.role("body"))
    gui.T.use_dark(app)
    app.setStyleSheet(gui.T.stylesheet())
    title = QFontInfo(gui.T.Fonts.role("title"))  # Windows can quietly draw it thin; offscreen drawing doesn't show that
    if title.weight() < 600:
        problems.append(f"Titles aren't bold: {title.family()} {title.styleName()} {title.weight()}")
    for name in ("start_runner", "register_hotkeys", "_sync_startup"):
        setattr(gui.MainWindow, name, lambda self: None)

    def wait(cond, secs=15) -> bool:
        end = time.monotonic() + secs
        while time.monotonic() < end:
            app.processEvents()
            if cond():
                return True
            time.sleep(0.01)
        return False

    w = gui.MainWindow()
    from PySide6.QtMultimedia import QMediaPlayer
    for player in w.findChildren(QMediaPlayer):  # someone may be wearing headphones
        player.audioOutput().setMuted(True)
    w.setAttribute(Qt.WA_DontShowOnScreen)  # laid out and drawn as usual, but never seen
    w.resize(1280, 800)
    w.show()
    for i, (title, _) in enumerate(w.PAGES):
        w._go(i)
        wait(lambda: False, 0.4)
        pic = w.grab()
        pic.save(str(out / f"{i}_{title.lower()}.png"))
        img = pic.toImage()
        colors = {img.pixel(x, y) for x in range(0, img.width(), 9) for y in range(0, img.height(), 9)}
        if len(colors) < 12:
            problems.append(f"The {title.title()} page is empty")

    w._go(w.page_at("library"))
    if not wait(lambda: len(w.store.saved_clips()) == 1):
        problems.append("The Library doesn't show the test clip")
    p = w.library.clip.player
    p.audio.setMuted(True)
    import shiboken6
    from . import audioout
    if shiboken6.createdByPython(p.audio):
        problems.append("The sound output is made in Python, so stopping a video can freeze the app "
                        f"(audioout.py: {audioout.problem})")
    p.load(clip, autoplay=True)
    if not wait(lambda: p.player.position() > 300 and p.video.videoSink().videoFrame().isValid()):
        problems.append(f"Video doesn't play: {p.player.errorString() or 'no picture'}")
    p.player.stop()
    from PySide6.QtWidgets import QMessageBox
    # no icon: with one, Windows chimes
    box, dark = QMessageBox(QMessageBox.NoIcon, "Check", "Check", parent=w), ctypes.c_int()
    box.setAttribute(Qt.WA_DontShowOnScreen)
    box.show()
    ctypes.windll.dwmapi.DwmGetWindowAttribute(int(box.winId()), 20, ctypes.byref(dark), 4)
    if sys.getwindowsversion().build >= 19041 and not dark.value:
        problems.append("Message boxes have a white title bar")
    box.grab().save(str(out / "message.png"))
    box.close()
    w._quitting = True
    w.close()
    app.processEvents()


def _check_montage(out: Path, problems: list[str]) -> None:
    """Start the montage maker the way the Montage page does. A test picture has no kills, and it should say so."""
    from . import editing
    from .montage_page import ENGINE, PYTHON
    from .settings import FROZEN
    clip = out / "nö kills.mp4"
    subprocess.run([editing.ffmpeg_exe(), "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=1",
                    str(clip)], check=True, creationflags=0x08000000, timeout=60)
    r = subprocess.run([str(PYTHON), *(["--montage"] if FROZEN else ["-u", str(ENGINE)]), "--song", str(clip),
                        "--clips", str(clip), "--name", "check", "--out", str(out / "Montages"), "--events",
                        "--no-tag"], capture_output=True, creationflags=0x08000000, timeout=60)
    if b"None of these clips has a kill" not in r.stdout:
        problems.append(f"The montage maker doesn't work: {(r.stdout + r.stderr).decode('utf-8', 'replace')[-600:]}")
