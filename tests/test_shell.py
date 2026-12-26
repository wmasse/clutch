"""The main window around the pages: sidebar, keys, messages, and the warning for a full drive."""
import copy
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from clipper import gui, library, recordcheck, review_page, settings as S, stats, store, winutil  # noqa: E402

GB = 1024 ** 3


@pytest.fixture
def looked(monkeypatch):
    """Every look at the drive, without starting a thread."""
    calls = []
    monkeypatch.setattr(gui, "threading", SimpleNamespace(Thread=
                        lambda target=None, name="", **k: SimpleNamespace(start=lambda: calls.append(name))))
    return calls


@pytest.fixture
def win(tmp_path, monkeypatch, looked):
    app = QApplication.instance() or QApplication([])
    gui.T.Fonts.init()
    monkeypatch.setattr(S, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(S, "SETTINGS_PATH", tmp_path / "data" / "settings.json")
    monkeypatch.setattr(S, "CALIBRATION_PATH", tmp_path / "data" / "calibration.json")
    app.setStyleSheet(gui.T.stylesheet())
    monkeypatch.setattr(store, "THUMBS", tmp_path / "thumbs")
    monkeypatch.setattr(stats, "STATS_PATH", tmp_path / "stats.json")
    for m in (library, gui, review_page):
        monkeypatch.setattr(m, "DATA_DIR", tmp_path / "data", raising=False)
    monkeypatch.setattr(winutil, "foreground_process_name", lambda: "")
    monkeypatch.setattr(gui.QMessageBox, "warning", lambda *a: pytest.fail(str(a[2:])))
    s = copy.deepcopy(S.DEFAULTS)
    s["recorder"].update(review_dir=str(tmp_path / "Review"), save_dir=str(tmp_path / "Saved"), backend="none")
    s["general"]["setup_done"] = True
    monkeypatch.setattr(gui, "load_settings", lambda: s)
    monkeypatch.setattr(gui.MainWindow, "start_runner", lambda self: None)
    monkeypatch.setattr(gui.MainWindow, "register_hotkeys", lambda self: None)
    (tmp_path / "Review").mkdir()
    for n in "ab":
        (tmp_path / "Review" / f"{n}.mp4").write_bytes(b"x")
    monkeypatch.setattr(review_page.Player, "load", lambda self, *a, **k: None)
    w = gui.MainWindow()
    w.said = []
    w.toast.pop = lambda title, *a: w.said.append(title)  # offscreen, the real one takes the keyboard
    w.resize(1280, 800)
    w.show()
    app.setActiveWindow(w)
    app.processEvents()
    yield w
    w._quitting = True
    w.close()
    w.deleteLater()
    app.sendPostedEvents(None, QEvent.DeferredDelete)  # or every later test restyles this window too
    app.processEvents()


def press(win, key, mod=Qt.NoModifier):
    QTest.keyClick(QApplication.focusWidget() or win, key, mod)
    QApplication.processEvents()


def test_keys_change_page_and_mark_it(win):
    for i, key in enumerate((Qt.Key_1, Qt.Key_2, Qt.Key_3, Qt.Key_4, Qt.Key_5)):
        press(win, key, Qt.ControlModifier)
        assert win.pages.currentIndex() == i and win.nav_btns[i].isChecked()
        assert win.pages.currentWidget().isAncestorOf(QApplication.focusWidget())
    win._go(1)
    assert win.nav_btns[1].isChecked()


def test_undo_key_restores_a_clip_but_not_while_typing(win):
    before = {c.path for c in win.store.review_clips()}
    win.review.discard()
    assert len(win.store.review_clips()) == 1
    win.review.rename.setFocus()
    QTest.keyClicks(win.review.rename, "abc?")
    press(win, Qt.Key_Z, Qt.ControlModifier)
    assert len(win.store.review_clips()) == 1 and win.review.rename.text() != "abc?"
    win.review.list.setFocus()
    press(win, Qt.Key_Z, Qt.ControlModifier)
    assert {c.path for c in win.store.review_clips()} == before
    press(win, Qt.Key_Z, Qt.ControlModifier)
    assert win.said[-1] == "Nothing to undo"


def test_undo_brings_back_a_whole_batch(win, monkeypatch):
    before = {c.path for c in win.store.review_clips()}
    gone = [win.store.discard(c) for c in win.store.review_clips()]
    win.note_binned([*gone, None])
    win.note_binned(None)
    win.note_binned([])
    assert win.stats.total("deleted") == 2 and len(win._binned) == 1
    said, real = [], win.store.restore
    monkeypatch.setattr(gui.QMessageBox, "warning", lambda *a: said.append(a[2]))

    def second_is_in_use(item):
        if item is gone[1]:
            raise OSError("in use")
        return real(item)
    monkeypatch.setattr(win.store, "restore", second_is_in_use)
    assert win.undo_delete() in before and said == ["in use"] and win.stats.total("deleted") == 1
    monkeypatch.setattr(win.store, "restore", real)
    assert win.undo_delete() in before and win.undo_delete() is None  # the rest, once it's free
    assert {c.path for c in win.store.review_clips()} == before and win.stats.total("deleted") == 0


def test_search_key_from_another_page(win):
    win._go(3)
    press(win, Qt.Key_F, Qt.ControlModifier)
    assert win.pages.currentIndex() == 1 and QApplication.focusWidget() is win.library.grid.search
    win._go(4)
    press(win, Qt.Key_F, Qt.ControlModifier)
    assert QApplication.focusWidget() is win.settings_page.search


def test_shortcut_list_shows_your_own_keys(win):
    win.s["general"]["manual_clip_hotkey"] = "ctrl+f9"
    win.s["general"]["record_hotkey"] = ""
    win.keys_btn.click()
    d = win.findChild(gui.ShortcutsDialog)
    keys = [k.text() for k in d.findChildren(gui.KeyCap)]
    assert d.isVisible() and "Ctrl+F9" in keys and "" not in keys
    d.accept()


def test_narrow_and_low_windows(win):
    assert win.minimumSize().toTuple() == (960, 600)
    assert not win.compact and win.card.isVisible() and win.figures.isVisible()
    win.resize(1280, 640)
    QApplication.processEvents()
    assert win.card.isVisible() and not win.figures.isVisible()
    win.show_banner("C:\\" + "a very long folder name\\" * 15)
    win._show_space("D:", GB)
    win.resize(960, 600)
    QApplication.processEvents()
    assert win.size().toTuple() == (960, 600)
    assert win.compact and win.side.width() == gui.RAIL and win.rail_clip.isVisible() and not win.card.isVisible()
    win.set_montage_progress(41)
    assert win.nav_btns[2].text() == "MONTAGE   (41%)"
    win.set_montage_progress(None)
    assert win.nav_btns[2].text() == "MONTAGE"


def test_two_messages_in_the_smallest_window_leave_the_player_whole(win):
    win.resize(960, 600)
    win.show_banner("OBS isn't running.")
    win._show_space("D:", GB)
    QApplication.processEvents()
    p = win.review.player
    assert p.screen.geometry().bottom() < p.slider.y() and win.review.keep_btn.isVisible()
    assert win.size().toTuple() == (960, 600)


def test_review_says_when_a_drive_is_away(win, monkeypatch):
    monkeypatch.setattr(win.store, "review_clips", lambda: [])
    win.review.refresh()
    assert win.review.none.title.text() == "ALL CAUGHT UP"
    monkeypatch.setattr(win.store, "offline", lambda: "Drive D: isn't connected.")
    win.review.refresh()
    assert win.review.none.text.text() == "Drive D: isn't connected." and "CAUGHT" not in win.review.none.title.text()


def test_message_waits_while_full_screen(win):
    win.set_fullscreen(True)
    win.show_banner("OBS isn't running.")
    assert not win.banner.isVisible()
    win.set_fullscreen(False)
    assert win.banner.isVisible() and win.banner.text() == "OBS isn't running."
    win.banner.dismiss()
    assert not win.notices.isVisible()


def test_obs_message_goes_away_when_it_works_again(win):
    win.on_event("recorder", {"ok": False, "msg": "OBS isn't running."})
    assert win.banner.action.text() == "Test connection"
    tested = []
    win.settings_page._test_obs = lambda: tested.append(win.settings_page._section)
    win.banner.action.click()
    assert win.pages.currentIndex() == 4 and gui.FIELDS[tested[0]][0] == "Recording"
    win.on_event("recorder", {"ok": True})
    assert win.banner.isHidden()
    for msg in (recordcheck.BLACK, recordcheck.FROZEN):  # it does answer: testing it would say all is well
        win.on_event("recorder", {"ok": True})
        win.on_event("recorder", {"ok": False, "msg": msg})
        assert win.banner.text() == msg and win.banner.action.isHidden()


def test_full_drive_warning(win):
    win.on_event("space", {"drive": "D:", "free": 80 * GB})
    assert win.space.isHidden()
    win.on_event("space", {"drive": "D:", "free": 4 * GB})
    assert not win.space.isHidden() and "4.0 GB free on drive D." in win.space.text()
    win.space.close_btn.click()
    win.on_event("space", {"drive": "D:", "free": 3 * GB})
    assert win.space.isHidden()  # you know already
    win.on_event("space", {"drive": "D:", "free": GB})
    assert not win.space.isHidden()  # but this is much worse
    win.on_event("space", {"drive": "D:", "free": 80 * GB})
    assert win.space.isHidden()


def test_drive_is_never_looked_at_during_a_game(win, looked):
    assert looked.count("clutch-space") == 1  # when the window opened
    win._check_space()
    assert looked.count("clutch-space") == 1  # and not again right away
    win.on_event("state", {"state": "watching"})
    win._space_at = -1e9
    win._check_space()
    win._check_space(new_clip=True)
    assert looked.count("clutch-space") == 1
    win.on_event("state", {"state": "waiting"})
    assert looked.count("clutch-space") == 2


def test_free_space(tmp_path, monkeypatch):
    monkeypatch.setattr(gui.shutil, "disk_usage", lambda d: SimpleNamespace(free=7))
    assert gui.free_space([tmp_path / "not" / "made yet"])[1] == 7

    def gone(d):
        raise OSError
    monkeypatch.setattr(gui.shutil, "disk_usage", gone)
    assert gui.free_space([tmp_path]) is None


def test_recording_check_line(win):
    win.runner = SimpleNamespace(recording_ok_at=0.0, paused=False, engine=None, stop=lambda: None)
    win._show_check()
    assert win.check_lbl.isHidden()
    win.on_event("state", {"state": "watching"})
    win.runner.recording_ok_at = time.time()
    win._show_check()
    assert not win.check_lbl.text()  # nothing changes on screen while you play
    win.on_event("state", {"state": "waiting"})
    assert win.check_lbl.isVisible() and win.check_lbl.text().startswith("Recording fine at ")


def test_clip_while_paused_still_says_paused(win):
    win.on_event("state", {"state": "paused"})
    req = SimpleNamespace(kills=0, headshots=0, label="Manual")
    win.on_event("clip", {"req": req, "hero": "Ana", "path": ""})
    assert win.state_lbl.text() == "Paused" and win.rail_dot.state == "paused"
