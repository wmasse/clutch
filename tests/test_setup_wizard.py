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
    assert wiz.next.text() == "Set up OBS" and wiz.next.isDefault() and wiz.skip.text() == "Do this later"
    assert wiz.hand.isHidden() and wiz.auto.isHidden()
    wiz.by_hand.click()
    assert wiz.next.text() == "Finish" and wiz.skip.isHidden() and wiz.test.isDefault() and not wiz.next.isDefault()


def settle(wiz, done):
    for _ in range(300):
        if done():
            return
        QTest.qWait(10)
    raise AssertionError("still waiting")


def test_one_button_sets_obs_up(wiz, monkeypatch):
    new = {"backend": "obs", "obs_host": "localhost", "obs_port": 4460, "obs_password": "made-up", "replay_buffer_seconds": 30}
    tries = []

    def set_up(cfg, say):
        tries.append(cfg)
        say("Opening OBS…")
        if len(tries) == 1:
            raise Z.obs_setup.NoOBS("OBS Studio isn't on this PC yet.")
        return new
    monkeypatch.setattr(Z.obs_setup, "set_up", set_up)
    wiz._go(1)
    wiz.next.click()
    assert not wiz.next.isEnabled() and wiz.skip.isHidden()
    settle(wiz, lambda: not wiz.obs_busy)
    assert "isn't on this PC" in wiz.obs_status.text() and not wiz.get_obs.isHidden() and wiz.next.text() == "Set up OBS"
    wiz.next.click()
    settle(wiz, lambda: not wiz.obs_busy)
    assert "ready" in wiz.obs_status.text() and wiz.next.text() == "Finish" and wiz.get_obs.isHidden() and not wiz.saved
    wiz.next.click()
    want = copy.deepcopy(wiz.win.s)
    want["general"]["setup_done"] = True
    want["recorder"].update(new)
    assert wiz.saved == [want] and not wiz.isVisible()


def test_obs_can_wait(wiz):
    wiz._go(1)
    wiz.skip.click()
    assert not wiz.isVisible() and wiz.saved[-1]["general"]["setup_done"] and wiz.saved[-1]["recorder"] == wiz.win.s["recorder"]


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
    wiz.by_hand.click()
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
                                    "search": None, "stop_finding": lambda _: None,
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


def test_another_account_is_found_after_you_closed_setup(wiz, tmp_path, monkeypatch):
    """Closing Setup to go and get the kill used to end the search, without a word (Dec 27)."""
    from clipper import engine as E, names
    from clipper.namefind import SAME, alike
    from test_names import MAIN, Game, picture
    monkeypatch.setattr(E, "DATA_DIR", tmp_path)
    names.add(tmp_path, MAIN)

    def play(*killers):  # what a new runner does, without a screen
        g = Game(monkeypatch)
        g.eng.emit = lambda kind, d: (g.said.append((kind, d)), wiz.win.bridge.event.emit(kind, d))
        r = E.LiveRunner(wiz.win.s, g.eng.emit)
        r.engine, r.search = g.eng, wiz.win.runner and wiz.win.runner.search
        if r.search:
            g.eng.find_name(r.search)
        wiz.win.runner = r
        for who in killers:
            g.show((who, "BOT"))
            g.wait(10)
        return [d["img"] for k, d in g.said if k == "name_guess"]

    assert play("SMURF77") == []                                 # nobody asked, and one kill proves nothing
    wiz.name_new.click()
    assert "close this window" in wiz.name_status.text() and not wiz.name_stop.isHidden()
    wiz._change_names(names.use, tmp_path / names.CURRENT)      # touching the list doesn't end it either
    assert wiz.name_new.isHidden() and not wiz.name_stop.isHidden()
    (found,) = play("MAINONE", "MATE", "MATE")[-1:]             # your known name isn't offered; you helped a friend twice
    assert alike(found, picture("MATE")) >= SAME
    wiz.name_no.click()
    assert wiz.name_yes.isHidden() and not wiz.name_stop.isHidden()
    (found,) = play("SMURF77")
    assert alike(found, picture("SMURF77")) >= SAME and not wiz.name_yes.isHidden()
    wiz.name_yes.click()
    assert wiz.win.runner.search is None and len(names.known(tmp_path)) == 2
    g = Game(monkeypatch)
    g.show(("SMURF77", "BOT"))
    assert g.count() == 1                                       # and your kills count
    wiz.name_new.click()
    wiz.name_stop.click()
    assert wiz.win.runner.search is None and not wiz.name_new.isHidden()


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
