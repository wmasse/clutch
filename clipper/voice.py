"""Say "Clutch, clip that" (or "Metal, clip that"): the same as pressing Alt+C.

A small program, tools/voice/Voice.cs, does the listening with Windows' own speech recognizer, on this PC. It knows these
phrases and no other words, keeps and sends nothing, and only ever answers "clip". Here is decided when it may listen:
with the setting on, CLUTCH not paused, and Overwatch open (in front or not). Otherwise the microphone is closed.
"""
from __future__ import annotations

import logging
import subprocess
import threading
from pathlib import Path
from typing import Callable, Optional

from .detect import ASSETS

log = logging.getLogger("clutch.voice")
PROGRAM = ASSETS / "CLUTCH-voice.exe"
LOOK = 1.0          # seconds between looks whether it may listen
TROUBLE = {
    "no-language": "Voice clips need Windows' English speech recognition: Windows Settings > Time & language > Speech.",
    "no-microphone": "Voice clips can't use your microphone. See if one is chosen in Windows' sound settings, and if "
                     "Windows Settings > Privacy > Microphone lets desktop apps use it.",
    "missing": "Voice clips don't work here: CLUTCH-voice.exe is missing.",
    "error": "Voice clips stopped working. Turn them off and on again in Settings > Shortcuts to try once more."}


class Voice:
    """may(): may it listen right now? heard(): you said it. trouble(words): why it can't, said once. It tries again
    the next time it may listen, and says so again after retry(). All three are called from threads of this class."""

    def __init__(self, may: Callable[[], bool], heard: Callable[[], None], trouble: Callable[[str], None],
                 program: Path | None = None):
        self.may, self.heard, self.trouble = may, heard, trouble
        self.program = program or PROGRAM
        self.on = False              # it was told to listen
        self.failed = self.told = False
        self._p: Optional[subprocess.Popen] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if not self._thread:
            self._thread = threading.Thread(target=self._run, name="clipper-voice", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """Closes the microphone and the program. Safe to call twice, and before start()."""
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(3)
        self._end()

    def retry(self) -> None:
        """The setting was switched: what went wrong before may be solved."""
        self.failed = self.told = False

    def _run(self) -> None:
        while not self._stop.wait(LOOK):
            try:
                may = bool(self.may())
                if not may:
                    self.failed = False  # the headset may be plugged in by the next game
                self._tell(may and not self.failed)
            except Exception:  # noqa: BLE001 - it's an extra: clips by themselves go on without it
                log.exception("voice clips")
                self._fail("error")

    def _tell(self, on: bool) -> None:
        if on == self.on:
            return
        if on and not self._p:
            if not self.program.exists():
                return self._fail("missing")
            self._p = subprocess.Popen([str(self.program)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, text=True, bufsize=1,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            threading.Thread(target=self._listen, args=(self._p,), name="clipper-voice-answers", daemon=True).start()
        self.on = on
        if self._p:
            try:
                self._p.stdin.write("on\n" if on else "off\n")
                self._p.stdin.flush()
            except OSError:  # it ended: _listen says why
                pass

    def _listen(self, p: subprocess.Popen) -> None:
        said = ""
        for line in p.stdout:
            word = line.split()[0] if line.split() else ""
            if word == "clip" and self.on:
                log.info("clip asked for by voice")
                self.heard()
            elif word in TROUBLE:
                said = word
                log.warning("voice clips: %s", line.strip())
                self._fail(word)
        if p is self._p and not self._stop.is_set() and not said:
            log.warning("CLUTCH-voice.exe ended by itself (%s)", p.wait())
            self._fail("error")

    def _fail(self, why: str) -> None:
        self.failed = True
        if not self.told:
            self.told = True
            self.trouble(TROUBLE[why])
        self._end()

    def _end(self) -> None:
        p, self._p, self.on = self._p, None, False
        if p:
            for shut in (p.stdin.close, p.kill):  # closing its input ends it; kill, because an update replaces its file
                try:
                    shut()
                except OSError:
                    pass
            try:
                p.wait(3)
            except subprocess.TimeoutExpired:
                log.warning("CLUTCH-voice.exe is still there")
