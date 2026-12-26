"""The Setup window: steps, live kill check, headshot icon, OBS password. Nothing real is touched."""
import copy
import os
import sys
from pathlib import Path

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QObject, QPoint, Qt, Signal  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from clipper import settings as S, setup_wizard as Z, theme as T  # noqa: E402


class Bridge(QObject):
    event = Signal(str, dict)


@pytest.fixture
def wiz(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    T.Fonts.init()
    monkeypatch.setattr(S, "DATA_DIR", tmp_path)
    monkeypatch.setattr(S, "CALIBRATION_PATH", tmp_path / "calibration.json")
    monkeypatch.setattr(Z, "TEMPLATES_DIR", tmp_path / "templates")
    saved = []
    w = QWidget()
    w.s, w.bridge, w.runner, w._quitting, w.applied = copy.deepcopy(S.DEFAULTS), Bridge(), None, False, []
    w.apply_settings, w.locked = lambda: w.applied.append(1), False

    def save_raw(change):
        if w.locked:
            return False
        raw = copy.deepcopy(w.s)
        change(raw)
        saved.append(raw)
        return True
    w.save_raw = save_raw
    z = Z.SetupWizard(w)
    z.saved = saved
    z.show()
    app.processEvents()
    yield z
    z.close()
    w.deleteLater()


def test_fits_a_small_window_whatever_it_shows(wiz):
    big = np.full((1080, 1920, 3), 90, np.uint8)
    wiz.win.bridge.event.emit("kill", {})
    wiz.win.bridge.event.emit("kill_preview", {"img": big})
    wiz.win.bridge.event.emit("killfeed_snap", {"img": big, "screen_h": 1080})
    wiz._obs_done(False, "OBS isn't answering. " * 12)
    wiz._taught("Ana", "ERROR " + "x y " * 80)
    for _ in range(4):
        hint = wiz.minimumSizeHint()
        assert hint.width() <= 760 and hint.height() <= 560, wiz.pages.currentIndex()
        wiz.pages.setCurrentIndex((wiz.pages.currentIndex() + 1) % 4)


def test_ticks_are_for_steps_you_did(wiz):
    wiz.next.click()
    wiz.skip.click()
    assert wiz.pages.currentIndex() == 2 and wiz.steps.finished == {0}
    wiz.back.click()
    assert wiz.steps.at == 1
    wiz._go(2)
    assert wiz.next.text() == "Finish" and wiz.skip.isHidden() and wiz.test.isDefault() and not wiz.next.isDefault()


def test_kills_show_as_they_happen(wiz):
    wiz.win.bridge.event.emit("kill", {})
    wiz.win.bridge.event.emit("kill", {})
    assert wiz.kill_count.text() == "2" and "works" in wiz.kill_status.text()


def test_picking_the_headshot_icon(wiz, tmp_path):
    wiz._go(1)
    QApplication.processEvents()
    assert not wiz.hs_save.isEnabled()
    wiz.win.bridge.event.emit("killfeed_snap", {"img": np.full((200, 400, 3), 120, np.uint8), "screen_h": 1440})
    c = wiz.picker.rect().center()
    QTest.mousePress(wiz.picker, Qt.LeftButton, pos=c)
    QTest.mouseRelease(wiz.picker, Qt.LeftButton, pos=c + QPoint(30, 30))
    assert wiz.hs_save.isEnabled()
    wiz.hs_save.click()
    assert (tmp_path / "templates" / "headshot.png").exists() and S.load_calibration()["screen_height"] == 1440
    assert "Saved" in wiz.hs_status.text()


def test_a_failure_is_not_shown_in_green(wiz):
    wiz._taught("Ana", "ERROR no game")
    assert T.DANGER in wiz.teach_status.styleSheet()


def test_finish_saves_the_password_and_nothing_else_changes(wiz):
    wiz._go(3)
    wiz.obs_pw.setText("not-a-real-one")
    wiz.win.locked = True
    wiz.next.click()
    assert wiz.isVisible() and not wiz.saved and "Not saved yet" in wiz.obs_status.text()  # nothing you typed is lost
    assert wiz.obs_pw.text() == "not-a-real-one"
    wiz.win.locked = False
    wiz.next.click()
    want = copy.deepcopy(wiz.win.s)
    want["general"]["setup_done"], want["recorder"]["obs_password"] = True, "not-a-real-one"
    assert wiz.saved == [want] and wiz.win.applied and not wiz.isVisible()
