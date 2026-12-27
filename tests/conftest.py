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
        if hasattr(m, "QAudioOutput"):
            monkeypatch.setattr(m, "QAudioOutput", Silent)
