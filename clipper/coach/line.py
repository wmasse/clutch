"""The videos waiting for a review. One at a time, in a program of its own at the lowest priority, and never while
Overwatch is in front: going back to the game pauses the one being made, and it goes on from there afterwards."""
from __future__ import annotations

import json
import logging
import shutil
import sys
import tempfile
import time
from collections import deque
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

from ..settings import FROZEN

log = logging.getLogger("clutch.coach")
APP = Path(__file__).resolve().parents[2] / "app.py"
SETTLE = 20.0      # seconds a new clip is left alone: you may be about to keep, trim or delete it


class Line(QObject):
    changed = Signal()
    done = Signal(str, str)      # video, key of its review
    failed = Signal(str, str)    # video, why

    def __init__(self, settings, parent=None):
        """settings: a function that gives the settings in use now."""
        super().__init__(parent)
        self._settings = settings
        self.jobs: deque[tuple[str, float]] = deque()   # video, not before
        self.now = ""            # the one being made
        self.stage, self.pct = "", 0.0
        self.held = False        # waiting for you to leave the game
        self._gaming = False     # the window said so: until it says otherwise there's nothing to look at
        self.paused = False      # the one being made waits where it is
        self._proc: Optional[QProcess] = None
        self._buf, self._said, self._err = b"", {}, deque(maxlen=30)
        self._tmp = ""
        self._timer = QTimer(self, interval=2000, timeout=self._look)

    # ---- from outside
    def add(self, video: Path | str, first: bool = False, wait: float = 0.0) -> bool:
        v = str(video)
        if v == self.now:
            return False
        had = any(j == v for j, _ in self.jobs)
        if had and not first:
            return False
        self.jobs = deque(j for j in self.jobs if j[0] != v)
        (self.jobs.appendleft if first else self.jobs.append)((v, time.monotonic() + wait))
        self.changed.emit()
        if self._gaming:
            self.held = True
        else:
            self._timer.start()
            QTimer.singleShot(0, self, self._look)
        return True

    def set_gaming(self, on: bool) -> None:
        self._gaming = on
        if on:
            self._timer.stop()
            self._hold()
        elif self.left:
            self._timer.start()
            QTimer.singleShot(0, self, self._look)

    def drop(self, video: Path | str = "") -> None:
        """Take one out, or all."""
        v = str(video) if video else ""
        self.jobs = deque(j for j in self.jobs if v and j[0] != v)
        if self.now and (not v or v == self.now):
            self._stop()
        self.changed.emit()

    def shutdown(self) -> None:
        self._timer.stop()
        self.jobs.clear()
        self._stop()

    @property
    def left(self) -> int:
        return len(self.jobs) + bool(self.now)

    def state(self, video: Path | str) -> str:
        v = str(video)
        return "making" if v == self.now else "waiting" if any(j == v for j, _ in self.jobs) else ""

    # ---- the work
    def playing(self) -> bool:
        from ..winutil import foreground_process_name
        return foreground_process_name().lower() in {p.lower() for p in self._settings()["general"]["process_names"]}

    def _hold(self) -> None:
        """You're playing: the one being made waits where it is, and no other is begun."""
        if self.held and self.paused == bool(self.now):
            return
        self.held = True
        self._pause(bool(self.now))
        self.changed.emit()

    def _pause(self, on: bool) -> None:
        if self._proc and on != self.paused:
            self._proc.write(b"w" if on else b"g")  # see work.listen
        self.paused = on

    def _look(self) -> None:
        if not self.left or self._gaming:
            self._timer.stop()
            return
        if self.playing():
            self._hold()
            return
        if self.held:
            self.held = False
            self._pause(False)
            self.changed.emit()
        if self.now:
            return
        job = next((j for j in self.jobs if j[1] <= time.monotonic()), None)
        if job:
            self.jobs.remove(job)
            self._start(job[0])

    def _start(self, video: str) -> None:
        from ..montage_page import _environment, _start_low
        if not Path(video).exists():  # you deleted or moved it meanwhile
            self.changed.emit()
            QTimer.singleShot(0, self, self._look)
            return
        self.now, self.stage, self.pct = video, "Starting", 0.0
        self._buf, self._said = b"", {}
        self._err.clear()
        env = _environment()
        self._tmp = tempfile.mkdtemp(prefix="clutch-coach-")
        env.insert("TEMP", self._tmp)
        env.insert("TMP", self._tmp)
        env.insert("OPENBLAS_NUM_THREADS", "1")
        p = self._proc = QProcess(self)
        p.setProcessEnvironment(env)
        p.setWorkingDirectory(str(Path(sys.executable).parent if FROZEN else APP.parent))
        p.readyReadStandardOutput.connect(self._read)
        p.readyReadStandardError.connect(self._read_err)
        p.finished.connect(self._finished)
        p.errorOccurred.connect(lambda e: e == QProcess.ProcessError.FailedToStart and self._finished(1))
        _start_low(p, sys.executable, ([] if FROZEN else ["-u", str(APP)]) + ["--coach", video])
        self.changed.emit()

    def _read(self) -> None:
        if not self._proc:
            return
        self._buf += bytes(self._proc.readAllStandardOutput())
        *lines, self._buf = self._buf.split(b"\n")
        for ln in lines:
            if not ln.startswith(b"@@"):
                continue
            try:
                d = json.loads(ln[2:])
            except ValueError:
                continue
            if "stage" in d:
                self.stage, self.pct = d["stage"], float(d.get("pct", 0))
                self.changed.emit()
            else:
                self._said = d

    def _read_err(self) -> None:
        if self._proc:
            self._err.extend(bytes(self._proc.readAllStandardError()).decode("utf-8", "replace").splitlines())

    def _finished(self, *_a) -> None:
        if not self._proc:
            return
        self._read()
        video, said = self.now, self._said
        self._clear()
        if said.get("done"):
            self.done.emit(video, said["done"])
        else:
            log.warning("review of %s: %s\n%s", Path(video).name, said.get("error"), "\n".join(self._err))
            self.failed.emit(video, said.get("error") or "The review stopped before it was done.")
        self.changed.emit()
        self._look()

    def _stop(self) -> None:
        p = self._proc
        if p:
            for s in (p.finished, p.errorOccurred, p.readyReadStandardOutput, p.readyReadStandardError):
                s.disconnect()
            p.kill()
            p.waitForFinished(3000)
        self._clear()

    def _clear(self) -> None:
        if self._proc:
            self._proc.deleteLater()
        self._proc, self.now, self.stage, self.pct, self.paused = None, "", "", 0.0, False
        if self._tmp:
            shutil.rmtree(self._tmp, ignore_errors=True)
            self._tmp = ""
