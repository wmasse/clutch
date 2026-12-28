"""No test makes a sound: neither Clutch's own beeps nor the tones in the test videos and songs."""
import sys

import pytest
from PySide6.QtMultimedia import QAudioOutput


class Silent(QAudioOutput):
    """Always really muted. It only says what Clutch asked for, so tests can look at that."""

    def __init__(self, *args):
        super().__init__(*args)
        self._asked = False
        super().setMuted(True)

    def setMuted(self, on: bool) -> None:
        if on != self._asked:
            self._asked = on
            self.mutedChanged.emit(on)

    def isMuted(self) -> bool:
        return self._asked


@pytest.fixture(autouse=True)
def no_sound(monkeypatch):
    if sys.platform == "win32":
        import winsound
        monkeypatch.setattr(winsound, "Beep", lambda *a: None)
    from clipper import montage_page, widgets
    for m in (montage_page, widgets):
        monkeypatch.setattr(m, "audio_output", Silent)  # if a module gets another name for it, this fails: good


@pytest.fixture(autouse=True)
def no_old_windows():
    """A window that a test is done with is deleted. Left alive, it's restyled along with every later one, and a long
    run gets slower with each test."""
    yield
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication
    if QApplication.instance() is None:
        return
    old = [w for w in QApplication.topLevelWidgets() if type(w).__name__ == "MainWindow" and not w.isVisible()]
    for w in old:
        w.deleteLater()
    if old:
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
