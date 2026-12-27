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
    monkeypatch.setattr(Z, "DATA_DIR", tmp_path)
    saved = []
    w = QWidget()
    w.s, w.bridge, w.runner, w._quitting, w.applied = copy.deepcopy(S.DEFAULTS), Bridge(), None, False, []
    w.name_guess = None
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
    wiz.win.bridge.event.emit("name_guess", {"img": np.full((15, 156), 120, np.uint8), "sure": False})
    wiz._obs_done(False, "OBS isn't answering. " * 12)
    wiz._taught("Ana", "ERROR " + "x y " * 80)
    for _ in range(4):
        hint = wiz.minimumSizeHint()
        assert hint.width() <= 760 and hint.height() <= 560, wiz.pages.currentIndex()
        wiz.pages.setCurrentIndex((wiz.pages.currentIndex() + 1) % 4)


def test_ticks_are_for_steps_you_did(wiz):
    wiz.next.click()
    assert wiz.pages.currentIndex() == 1 and wiz.steps.finished == {0}
    wiz.back.click()
    assert wiz.steps.at == 0
    wiz.skip.click()
    assert wiz.next.text() == "Finish" and wiz.skip.isHidden() and wiz.test.isDefault() and not wiz.next.isDefault()


def test_kills_show_as_they_happen(wiz):
    wiz.win.bridge.event.emit("kill", {})
    wiz.win.bridge.event.emit("kill", {})
    assert wiz.kill_count.text() == "2" and "works" in wiz.kill_status.text()


def test_picking_the_headshot_icon(wiz, tmp_path):
    wiz._open(wiz.HEADSHOTS)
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
    wiz._go(1)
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


def test_teaching_is_a_side_trip(wiz):
    for page in (wiz.HEROES, wiz.HEADSHOTS):
        for leave in (wiz.next, wiz.back):
            wiz._open(page)
            assert wiz.pages.currentIndex() == page and wiz.skip.isHidden()
            leave.click()
            assert wiz.pages.currentIndex() == 0 and wiz.steps.finished == set() and wiz.next.text() == "Next"
            assert not wiz.skip.isHidden()


def test_your_name_is_saved_only_when_you_say_so(wiz, tmp_path):
    from clipper.detect import imread
    calls, png = [], tmp_path / "player_name.png"
    wiz.win.runner = type("R", (), {"not_my_name": lambda _, p: calls.append(p), "find_name": lambda _: calls.append("find"),
                                    "set_snapshots": lambda _, on: None})()
    other, mine = np.full((15, 40), 90, np.uint8), np.tile(np.arange(60, 116, dtype=np.uint8), (15, 1))
    assert wiz.name_yes.isHidden() and wiz.name_new.isHidden()
    wiz.win.bridge.event.emit("name_guess", {"img": other, "sure": False})
    assert "your name?" in wiz.name_status.text() and not wiz.name_yes.isHidden() and not png.exists()
    wiz.name_no.click()
    assert calls[0] is other and wiz.name_yes.isHidden() and not png.exists()
    wiz.win.bridge.event.emit("name_guess", {"img": mine, "sure": False})
    wiz.name_yes.click()
    assert np.array_equal(imread(png, 0), mine) and not wiz.name_new.isHidden()
    before = png.read_bytes()
    wiz.win.bridge.event.emit("name_guess", {"img": other, "sure": True})  # it's known: no more questions
    assert wiz.name_yes.isHidden()
    wiz.name_new.click()
    wiz.win.bridge.event.emit("name_guess", {"img": other, "sure": False})
    assert calls[-1] == "find" and not wiz.name_yes.isHidden() and png.read_bytes() == before


def test_only_a_16_9_screen_has_the_ability_bar_in_place():
    assert all(Z.bar_fits(*s) for s in ((1280, 720), (1366, 768), (1920, 1080), (3840, 2160)))
    assert not any(Z.bar_fits(*s) for s in ((3440, 1440), (2560, 1080), (1920, 1200), (1280, 1024), (0, 0)))


def test_every_name_you_have_is_shown(wiz, tmp_path):
    from clipper import names
    pics = [np.tile(np.roll(np.arange(60, 60 + w, dtype=np.uint8), w // 3), (15, 1)) for w in (56, 32, 90)]
    assert wiz.names_box.isHidden()
    for p in pics:
        wiz._ask_name(p)
        wiz.name_yes.click()
    assert [b.text() for b in wiz.name_chips] == ["In use", "", ""] and not wiz.names_box.isHidden()
    assert wiz.minimumSizeHint().height() <= 560 and wiz.minimumSizeHint().width() <= 760
    second = names.known(tmp_path)[1]
    was = second.read_bytes()
    wiz._name_menu(wiz.name_chips[1], second, False)
    menu = next(m for m in wiz.findChildren(Z.Menu) if m.isVisible())
    assert [a.text() for a in menu.actions()] == ["I'm playing under this name", "Forget this name"]
    menu.actions()[0].trigger()
    assert (tmp_path / "player_name.png").read_bytes() == was and "3 names" in wiz.name_status.text()
    menu.close()
    for _ in pics:
        wiz._change_names(names.forget, tmp_path / "player_name.png")
    assert wiz.names_box.isHidden() and wiz.name_new.isHidden()
