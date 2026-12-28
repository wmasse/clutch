"""The main window around the pages: sidebar, keys, messages, and the warning for a full drive."""
import copy
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from PySide6.QtCore import QEvent, Qt, QUrl  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from clipper import gui, library, recordcheck, review_page, settings as S, stats, store, winutil  # noqa: E402

GB = 1024 ** 3
START_RUNNER = gui.MainWindow.start_runner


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
    w._quitting, w.runner = True, None  # its threads belong to the test
    w.close()
    w.deleteLater()
    app.sendPostedEvents(None, QEvent.DeferredDelete)  # or every later test restyles this window too
    app.processEvents()


def press(win, key, mod=Qt.NoModifier):
    QTest.keyClick(QApplication.focusWidget() or win, key, mod)
    QApplication.processEvents()


def test_keys_change_page_and_mark_it(win):
    names = ("review", "library", "matches", "coach", "montage", "stats", "rank", "settings")
    down = sorted(win.nav_btns, key=lambda b: b.y())
    assert [b.text().split()[0].lower() for b in down] == list(names)
    for name, b, key in zip(names, down, (Qt.Key_1, Qt.Key_2, Qt.Key_3, Qt.Key_4, Qt.Key_5, Qt.Key_6, Qt.Key_7,
                                           Qt.Key_8)):
        press(win, key, Qt.ControlModifier)
        i = win.page_at(name)
        assert b is win.nav_btns[i] and win.pages.currentIndex() == i and win.nav_btns[i].isChecked()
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


def test_shortcut_list_keeps_clip_keys_apart_from_matches(win):
    def has(page):
        return {s.key().toString() for s in page.findChildren(gui.QShortcut)}
    win.review.list.setFocus()
    press(win, Qt.Key_Question)
    d = win.findChild(gui.ShortcutsDialog)
    assert d.isVisible()
    words = [w.text() for w in d.findChildren(gui.QLabel)]
    assert "Only for clips" in words and "Save the trim, in the Library" in words
    clip, match = {k for k, _ in d.CLIP}, has(win.matches)
    assert clip <= has(win.library.clip) and not clip & match
    both = {k for k, _ in d.WATCH if len(k) == 1 or k in ("Space", "Home")}
    assert both <= match and both <= has(win.review) and both <= has(win.library.clip)
    QTest.keyClick(d, Qt.Key_Question)
    assert not d.isVisible()


@pytest.fixture
def runners(win, monkeypatch):
    """The real start of the watcher, with one that does nothing."""
    made = []

    class Runner:
        engine = search = None

        def __init__(self, s, emit):
            self.paused, self.running = False, False
            made.append(self)

        def start(self):
            self.running, self.began_paused = True, self.paused

        def stop(self):
            self.running = False
    monkeypatch.setattr(gui, "LiveRunner", Runner)
    monkeypatch.setattr(gui.MainWindow, "start_runner", START_RUNNER)
    return made


def click(b):
    QTest.mouseClick(b, Qt.LeftButton)
    QApplication.processEvents()


@pytest.mark.parametrize("on_launch", [True, False])
def test_saving_a_setting_leaves_pause_as_it_was(win, runners, on_launch):
    win.s["general"].update(start_watching_on_launch=on_launch, sound_on_clip=False)
    win.start_runner()
    assert runners[-1].began_paused is not on_launch
    page = win.settings_page
    press(win, Qt.Key_6, Qt.ControlModifier)

    def save():
        box = page.widgets[("combo", "min_kills")][1]
        box.setValue(box.value() + 1)
        QApplication.processEvents()
        n = len(runners)
        click(page.save_btn)
        assert len(runners) == n + 1 and not runners[-2].running and runners[-1].running
    for paused in (on_launch, not on_launch):  # the other way round than at launch, then back
        click(win.pause_btn)
        assert runners[-1].paused is paused
        save()
        save()
        assert runners[-1].began_paused is paused and win.pause_btn.text() == ("Resume" if paused else "Pause")
        assert win.tray_pause.text() == win.pause_btn.text()


def test_pause_outlives_calibration_but_not_unread_settings(win, runners, monkeypatch):
    win.s["general"].update(start_watching_on_launch=False, sound_on_clip=False)
    monkeypatch.setattr(win, "_load_settings", lambda: win.s)
    win._lost = "locked"
    win.s["general"]["start_watching_on_launch"] = True  # the standard settings, until yours can be read
    win.start_runner()
    win._lost = ""
    win.s["general"]["start_watching_on_launch"] = False
    win.apply_settings()
    assert runners[-1].began_paused
    click(win.pause_btn)
    monkeypatch.setattr(gui.QProcess, "start", lambda *a: None)
    win.calibrate()
    assert win.runner is None
    win.cal.finished.emit(0, gui.QProcess.NormalExit)
    assert runners[-1].running and not runners[-1].began_paused and win.pause_btn.text() == "Pause"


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


# ---------------------------------------------------------------- lost clips, and closing
def test_message_about_a_lost_clip_goes_away_when_it_no_longer_holds(win, monkeypatch):
    monkeypatch.setattr(winutil, "beep", lambda *a: None)
    away = "Saving clip failed: Can't reach OBS. Make sure OBS is open."
    full = "Saving clip failed: The clip couldn't be moved to D: No space left on device."
    ok, lost = {"ok": True}, {"ok": False, "msg": "Can't reach OBS."}
    win.on_event("error", {"msg": away})  # noticed before the 15 s check did
    win.on_event("recorder", ok)
    assert win.banner.isHidden()
    win.on_event("recorder", lost)
    win.on_event("error", {"msg": away})
    win.on_event("recorder", ok)
    assert win.banner.isHidden()
    win.on_event("error", {"msg": full})
    win.on_event("recorder", ok)
    win.on_event("recorder", ok)
    assert not win.banner.isHidden()  # OBS was never the problem
    req = SimpleNamespace(kills=0, headshots=0, label="Manual")
    win.on_event("clip", {"req": req, "hero": "Ana", "path": ""})
    assert not win.banner.isHidden()
    win.on_event("clip", {"req": req, "hero": "Ana", "path": "a.mp4"})
    assert win.banner.isHidden()


class Runner:
    """Saves its last clip `busy` seconds after you quit."""
    paused, engine, recording_ok_at = False, None, 0.0

    def __init__(self, win, busy):
        self.win, self.busy, self.asked, self.order = win, busy, [], []

    def finish_saves(self, timeout):
        self.asked.append(timeout)
        time.sleep(min(self.busy, 6))
        if self.busy >= 6:
            return False  # by now the window is gone
        self.win._emit("clip", {"req": SimpleNamespace(kills=3, headshots=1, label="Triple"), "hero": "Ana", "path": "a"})
        self.order.append("saved")
        return True

    def stop(self):
        self.order.append("stop")


@pytest.fixture
def closing(win, monkeypatch):
    import threading
    monkeypatch.setattr(gui, "threading", threading)
    monkeypatch.setattr(gui.MainWindow, "_unhook_hotkeys", lambda self: None)
    monkeypatch.setattr(winutil, "beep", lambda *a: None)
    ended, notes = [], []
    monkeypatch.setattr(gui.QApplication, "quit", lambda: ended.append(1))
    real = gui.SavingNote.showEvent
    monkeypatch.setattr(gui.SavingNote, "showEvent", lambda self, e: (notes.append(self), real(self, e)))

    def go(busy):
        win.runner = Runner(win, busy)
        return win.runner, ended, notes
    return go


def test_quitting_lets_the_last_clip_arrive(win, closing):
    runner, ended, notes = closing(.1)
    win.quit()
    assert ended == [1] and not notes and runner.asked == [gui.SAVE_WAIT] and runner.order == ["saved", "stop"]
    assert stats.Stats(stats.STATS_PATH).total("clips") == 1  # it's in the stats that were written
    win.about_to_quit()
    win.quit()
    assert len(runner.asked) == 1  # once is enough


def test_quitting_says_what_it_waits_for(win, closing):
    runner, ended, notes = closing(.9)
    gui.QTimer.singleShot(700, win.quit)  # impatient
    gui.QTimer.singleShot(750, win.close)
    win.quit()
    assert len(notes) == 1 and not win.isVisible() and ended == [1] and len(runner.asked) == 1


def test_quitting_never_hangs(win, closing, monkeypatch):
    runner, ended, notes = closing(6)
    monkeypatch.setattr(gui, "SAVE_WAIT", .6)
    t = time.monotonic()
    win.quit()
    assert time.monotonic() - t < 3 and ended == [1] and "stop" in runner.order
    seen = []
    win.bridge.event.connect(lambda *a: seen.append(a))
    win._emit("clip", {})  # the one that was still busy: too late to touch the window
    assert not seen


def test_an_error_while_closing_does_not_stop_the_rest(win, closing, monkeypatch):
    runner, ended, notes = closing(0)
    monkeypatch.setattr(win.stats, "flush", lambda: 1 / 0)
    monkeypatch.setattr(win.montage_page, "shutdown", lambda: 1 / 0)
    win.s["general"]["minimize_to_tray"] = False
    win.close()
    assert ended == [1] and runner.order == ["saved", "stop"] and not win.tray.isVisible()


# ---------------------------------------------------------------- the Matches page
def test_matches_sits_after_library_and_keeps_the_other_numbers(win):
    lay = win.nav_btns[0].parentWidget().layout()
    shown = sorted(win.nav_btns, key=lay.indexOf)
    assert [b.name for b in shown] == ["REVIEW", "LIBRARY", "MATCHES", "COACH", "MONTAGE", "STATS", "RANK", "SETTINGS"]
    assert win.pages.widget(5) is win.matches and win.page_at("matches") == 5
    win.matches.badge_changed.emit("2 left")
    assert "2 left" in win.nav_btns[5].text()


def test_matches_rests_during_a_game_and_in_the_tray(win, monkeypatch):
    told, pops = [], []
    monkeypatch.setattr(win.matches, "set_gaming", lambda on: told.append(on))
    monkeypatch.setattr(win.matches, "unload", lambda: told.append("unload"))
    monkeypatch.setattr(win.matches, "refresh", lambda: told.append("refresh"))
    monkeypatch.setattr(win.toast, "pop", lambda *a: pops.append(a))
    win.on_event("state", {"state": "watching"})
    win.on_event("recording", {"path": "x.mp4"})
    win.on_event("state", {"state": "waiting"})
    assert told == [True, "refresh", False] and not pops and win.banner.isHidden()
    win.s["general"]["minimize_to_tray"] = True
    win.close()
    assert told[-1] == "unload" and not win.isVisible()


def test_quitting_asks_first_when_clips_are_being_made(win, closing, monkeypatch):
    runner, ended, notes = closing(0)
    win.matches._jobs["x"] = "waiting"
    asked, answer = [], [gui.QMessageBox.No]
    monkeypatch.setattr(gui.QMessageBox, "question", lambda *a: (asked.append(a[2]), answer[0])[1])
    win.quit()
    assert "from a match" in asked[0] and not ended and not runner.asked
    answer[0] = gui.QMessageBox.Yes
    win.quit()
    assert ended == [1]


def test_leaving_matches_ends_full_screen(win):
    win._go(5)
    win.matches.match.rec = object()  # a match is open
    win.matches.toggle_fullscreen()
    assert win.is_full
    win.matches.match.rec = None
    win._go(0)
    assert not win.is_full and not win.matches.match._full and win.pages.currentWidget() is win.review


def test_windows_shutting_down_is_not_held_up(win, closing):
    runner, ended, notes = closing(6)
    win.stats.add("kills", "Ana")
    win.windows_ends()
    assert not win.stats.dirty and win.isVisible() and not runner.asked  # it may still be called off
    t = time.monotonic()
    win.about_to_quit()
    assert time.monotonic() - t < 4 and runner.asked[0] < 3 and not notes and "stop" in runner.order


def test_quitting_later_waits_as_usual_when_the_shutdown_was_called_off(win, closing):
    runner, ended, notes = closing(0)
    win.windows_ends()
    win._session_end -= 61
    win.quit()
    assert runner.asked == [gui.SAVE_WAIT]


# ---------------------------------------------------------------- what the review of the night asked for
def test_no_file_from_obs_is_never_a_clip(win, monkeypatch):
    pops, beeps = [], []
    monkeypatch.setattr(win.toast, "pop", lambda *a: pops.append(a))
    monkeypatch.setattr(winutil, "beep", lambda *a: beeps.append(a))
    win.s["recorder"]["backend"] = "obs"
    win.on_event("clip", {"req": SimpleNamespace(kills=3, headshots=0, label="Triple"), "hero": "Ana", "path": ""})
    QTest.qWait(50)
    assert [p[0] for p in pops] == ["Clip not saved"] and not beeps and not win.banner.isHidden()
    assert win._session["clips"] == 0 and win.stats.total("clips") == 0


@pytest.mark.parametrize("backend, folder, label, says", [
    ("none", "", "Triple", None), ("none", "", "Manual", "set to None"), ("hotkey", "", "Triple", "asked your recorder"),
    ("hotkey", "C:/Clips", "Triple", "found no new video"), ("hotkey", "", "Manual", "asked your recorder")])
def test_no_file_from_other_recorders_is_not_ready_to_review(win, monkeypatch, backend, folder, label, says):
    pops, beeps = [], []
    monkeypatch.setattr(win.toast, "pop", lambda *a: pops.append(a))
    monkeypatch.setattr(winutil, "beep", lambda *a: beeps.append(a))
    win.s["recorder"].update(backend=backend, import_dir=folder)
    win._show_state("watching")
    win.on_event("combo", {})
    win.on_event("clip", {"req": SimpleNamespace(kills=3, headshots=0, label=label), "hero": "Ana", "path": ""})
    QTest.qWait(50)
    assert win._session["clips"] == 0 and win.stats.total("clips") == 0 and win.stat_lbls["clips"].text() == "0"
    assert not beeps and win.banner.isHidden() and win.state_lbl.text() == win.STATES["watching"]
    assert "ready" not in str(pops) and (len(pops) == 1 and says in pops[0][1] if says else not pops)


def test_an_eaten_ultimate_is_announced_as_one(win, monkeypatch, tmp_path):
    pops = []
    monkeypatch.setattr(win.toast, "pop", lambda *a: pops.append(a))
    for label, kills in (("UltEat", 0), ("UltEat", 1), ("Triple", 3)):
        win.on_event("clip", {"req": SimpleNamespace(kills=kills, headshots=0, label=label, marks=[], eats=[1.0]),
                              "hero": "Sigma", "path": str(tmp_path / "a.mp4")})
    assert [p[0] for p in pops] == ["Ate an ultimate", "Ate an ultimate", "Triple kill"]
    assert "kill" not in pops[0][1] and "1 kill " in pops[1][1] and "ate an ultimate" in pops[2][1]


def test_says_once_that_the_game_cannot_be_seen(win, monkeypatch):
    pops, bad = [], {"ok": False, "msg": "CLUTCH can't read the picture of the game."}
    monkeypatch.setattr(win.toast, "pop", lambda *a: pops.append(a))
    win.on_event("screen", bad)
    win.on_event("screen", bad)
    assert len(pops) == 1 and win.banner.text() == bad["msg"] and not win.banner.isHidden()
    win.on_event("screen", {"ok": True})
    assert win.banner.isHidden()
    win.show_banner("Something else")
    win.on_event("screen", {"ok": True})
    assert not win.banner.isHidden()
    win.on_event("screen", bad)
    assert len(pops) == 2  # it happened again


def test_the_log_stays_small(tmp_path, monkeypatch):
    import logging
    monkeypatch.setattr(gui.LogFile, "FULL", 1000)
    path, old = tmp_path / "clutch.log", tmp_path / "clutch.log.1"
    f = gui.LogFile(path)
    h = logging.StreamHandler(f)
    for i in range(200):
        print(f"line {i} é", file=f)
        h.handle(logging.LogRecord("x", 20, "", 0, f"log {i}", (), None))
    assert path.stat().st_size < 1100 and old.stat().st_size < 1100 and len(list(tmp_path.iterdir())) == 2
    assert (old.read_text("utf-8") + path.read_text("utf-8")).endswith("line 199 é\nlog 199\n")
    if sys.platform == "win32":
        with open(path, "rb"):  # open in another program
            for i in range(100):
                print(f"more {i}", file=f)
        assert "more 0\n" in path.read_text("utf-8") + old.read_text("utf-8") and "more 99" in path.read_text("utf-8")
        for i in range(60):
            print(f"after {i}", file=f)
        assert path.stat().st_size < 1100
    f._f.close()


def unknown_clip(win, tmp_path, when="2026-12-26T20:00:00", at=50.0):
    p = tmp_path / "Review" / "new.mp4"
    p.write_bytes(b"x")
    p.with_suffix(".json").write_text(f'{{"captured_at": "{when}", "hero": "Unknown", "kills": 2}}', "utf-8")
    for t in (at, at + 1):
        win.on_event("kill", {"t": t, "total": 1})
    req = SimpleNamespace(kills=2, headshots=0, label="Double", start=at, end=at + 1, marks=[(at, False), (at + 1, False)])
    win.on_event("clip", {"req": req, "hero": "Unknown", "path": str(p)})
    return p


@pytest.mark.parametrize("then", ["there", "moved", "deleted for good", "restarted"])
def test_hero_found_later_reaches_the_stats(win, tmp_path, monkeypatch, then):
    monkeypatch.setattr(win.toast, "pop", lambda *a: None)
    monkeypatch.setattr(winutil, "beep", lambda *a: None)
    p = unknown_clip(win, tmp_path)
    assert not win.stats.d["heroes"]
    at = str(p)
    if then == "moved":  # and renamed: the hero scan was told so
        at = str(p.with_name("best one.mp4"))
        p.rename(at)
        p.with_suffix(".json").rename(at[:-4] + ".json")
    elif then == "deleted for good":
        p.unlink()
        p.with_suffix(".json").unlink()
    elif then == "restarted":
        win.stats.flush()
        win.stats = stats.Stats(win.stats.path)
    for _ in range(2):
        win.on_event("relabeled", {"count": 1, "clips": [{"path": at, "hero": "Mei"}]})
    assert win.stats.d["heroes"] == {"Mei": {"clips": 1, "kills": 2}} and win.stats.total("kills") == 2
    assert stats.Stats(win.stats.path).d["heroes"]["Mei"]["clips"] == 1  # written down at once


def test_a_hero_nobody_told_about_reaches_the_stats_too(win, tmp_path, monkeypatch):
    monkeypatch.setattr(win.toast, "pop", lambda *a: None)
    monkeypatch.setattr(winutil, "beep", lambda *a: None)
    unknown_clip(win, tmp_path)
    win._name_stats()
    assert not win.stats.d["heroes"]
    it = next(c for c in win.store.review_clips() if c.path.name == "new.mp4")
    win.store.keep(it, "Ana", "Named by me")  # you chose the hero, so there's no scan
    win._name_stats()
    win._name_stats()
    assert win.stats.d["heroes"] == {"Ana": {"clips": 1, "kills": 2}} and "unnamed" not in win.stats.d


# ---------------------------------------------------------------- the hero scan files a clip you kept
@pytest.fixture
def shelf(win, tmp_path, monkeypatch):
    """Forty clips in the Library, two of them of nobody yet, and the page that shows them."""
    import threading
    monkeypatch.setattr(gui, "threading", threading)
    def put(hero, name, **more):
        p = tmp_path / "Saved" / hero / f"{name}.mp4"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
        p.with_suffix(".json").write_text(json.dumps({"hero": hero, "title": name, **more}), "utf-8")
        return p
    for i in range(38):
        put("Ana", f"ana {i:02}", captured_at=f"2026-12-20T20:{i:02}:00")
    a, b = (put("Unknown", n, captured_at=f"2026-12-20T20:{m}:30", hero_unsure=True) for n, m in (("one", 20), ("two", 21)))
    win._go(1)
    win.library.reload()
    QApplication.processEvents()
    return a, b


def file(win, path, hero="Mei"):
    """As the hero scan does: from its own thread, while the window goes on."""
    import threading
    got = []
    t = threading.Thread(target=lambda: got.append(win.file_clip(path, hero)))
    t.start()
    end = time.time() + 10
    while t.is_alive() and time.time() < end:
        QApplication.processEvents()
        time.sleep(.002)
    return got[0]


def test_filed_clip_leaves_what_you_were_doing_alone(win, shelf):
    a, b = shelf
    g = win.library.grid
    g.list.select_paths([a, b], emit=True)
    bar = g.list.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    top = bar.value()
    win.montage_page._chosen = {a}
    g.search.blockSignals(True)
    g.search.setText("")
    g.search.blockSignals(False)
    new = file(win, a)
    assert new.parent.name == "Mei" and new.exists() and not a.exists()
    assert set(g.list.selected_paths()) == {new, b} and bar.value() == top > 0
    assert win.montage_page._chosen == {new}
    g.clear_selection()
    g.focus_search()
    g.search.setText("t")
    QTest.keyClicks(g.search, "wo")
    assert file(win, b).parent.name == "Mei"
    assert g.search.text() == "two" and QApplication.focusWidget() is g.search
    QTest.qWait(200)
    assert [c.hero for c in g.shown()] == ["Mei"]


@pytest.mark.parametrize("last", [False, True])
def test_undo_puts_a_clip_back_among_the_ones_you_are_watching(win, shelf, last):
    page, grid = win.library.clip, win.library.grid
    items = grid.shown()[:5] if last else grid.shown()
    at = len(items) - 1 if last else 2
    grid.list.setFocus()
    win.library.open_clip(list(items), at)
    QApplication.processEvents()
    order, gone = [c.path for c in items], items[at].path
    page.setFocus()
    press(win, Qt.Key_Delete)
    assert not gone.exists() and page.pos.text() == f"{min(at + 1, len(order) - 1)} of {len(order) - 1}"
    now = page.current().path
    page.details.note.setPlainText("half a no")
    page.setFocus()
    press(win, Qt.Key_Z, Qt.ControlModifier)
    assert gone.exists() and page.current().path == now and [c.path for c in page.items] == order
    assert page.pos.text() == f"{order.index(now) + 1} of {len(order)}"
    assert page.details.note.toPlainText() == "half a no"
    press(win, Qt.Key_Down if last else Qt.Key_Up)
    assert page.current().path == gone


def test_clip_in_use_is_filed_later(win, shelf, monkeypatch):
    a, b = shelf
    page, store_ = win.library.clip, win.store

    def stays(p=a):
        assert file(win, p) is None and p.exists()
    items = [c for c in store_.saved_clips() if c.path in (a, b)]
    win.library.open_clip(items, [c.path for c in items].index(a))
    stays()  # you're looking at it
    page.name.setText("half a na")
    new_b = file(win, b)  # the one next to it isn't in use
    assert new_b.parent.name == "Mei" and page.name.text() == "half a na" and new_b in [c.path for c in page.items]
    page.name.setText(page.current().title)
    page.close_clip()
    m = gui.QMenu(win)
    m.addAction("Export")
    m.popup(win.mapToGlobal(win.rect().center()))
    stays()
    m.close()
    d = gui.QDialog(win)
    d.setModal(True)
    d.show()
    stays()
    d.close()
    for obj, name, busy in ((gui.common, "working", 1), (gui.common, "retrying", 1), (win.review, "_busy", True),
                            (page, "_busy", True), (store_, "in_montage", {a}), (win, "_lost", "locked"),
                            (win, "_ending", True)):
        was = getattr(obj, name)
        setattr(obj, name, busy)
        stays()
        setattr(obj, name, was)
    from clipper import widgets
    widgets.copy_file_to_clipboard(a)
    stays()
    QApplication.clipboard().clear()
    player = win.montage_page.player
    player.setSource(QUrl.fromLocalFile(str(a)))
    stays()
    player.setSource(QUrl())
    monkeypatch.setattr(store_, "file_hero", lambda *a: (_ for _ in ()).throw(PermissionError("in use")))
    stays()
    monkeypatch.undo()
    assert file(win, a).parent.name == "Mei"


def test_filing_gives_up_when_the_window_is_too_busy(win, shelf, monkeypatch):
    import threading
    a, _b = shelf
    real = threading.Event.wait
    monkeypatch.setattr(threading.Event, "wait", lambda self, t=None: real(self, .1 if t == 5 else t))
    got = []
    t = threading.Thread(target=lambda: got.append(win.file_clip(a, "Mei")))
    t.start()
    t.join(5)  # the window does nothing meanwhile
    assert got == [None]
    QApplication.processEvents()
    assert a.exists()  # nor does it move a clip nobody waits for any more


def test_open_stats_show_the_game_you_just_played(win):
    press(win, Qt.Key_6, Qt.ControlModifier)
    page = win.stats_page
    assert page.isVisible()
    shown = []
    page.refresh = lambda real=page.refresh: (shown.append(1), real())
    win.set_gaming(True)
    win.stats.add("kills", "Hanzo", 4)
    assert not shown  # nothing while you play
    win.set_gaming(False)
    assert shown
    shown.clear()
    QApplication.sendEvent(win, QEvent(QEvent.ActivationChange))  # back to the window, perhaps after midnight
    assert shown
    shown.clear()
    win._go(0)
    win.set_gaming(True)
    win.set_gaming(False)
    assert not shown  # it's drawn when you open it


def test_setup_keeps_its_pictures_when_a_setting_is_saved(win, runners):
    asked = []
    gui.LiveRunner.set_snapshots = lambda self, on: asked.append((self, on))
    win.wizard = SimpleNamespace(isVisible=lambda: True)
    win.start_runner()
    assert asked == [(runners[-1], True)]
    win.wizard = SimpleNamespace(isVisible=lambda: False)
    win.start_runner()
    assert len(asked) == 1
    win.wizard = None


def test_your_name_is_asked_about_after_the_game(win, monkeypatch):
    import numpy as np
    opened = []
    monkeypatch.setattr(win, "open_setup", lambda: opened.append(win.name_guess))
    win.banner.hide()
    img = np.zeros((15, 50), np.uint8)
    win.on_event("name_guess", {"img": img, "sure": False})
    assert win.name_guess is None and win.banner.isHidden()
    win.set_gaming(True)
    win.on_event("name_guess", {"img": img, "sure": True})
    assert win.banner.isHidden()  # nothing while you play
    win.set_gaming(False)
    assert not win.banner.isHidden() and "your name" in win.banner.text()
    win.banner.action.click()
    assert opened == [img] and win.banner.isHidden()


def test_the_name_you_asked_for_is_still_looked_for_after_a_setting_is_saved(win, runners):
    import numpy as np
    img, hunt = np.zeros((15, 50), np.uint8), object()
    win.start_runner()
    win.on_event("name_guess", {"img": img, "sure": False})
    assert win.name_guess is None
    win.runner.search = hunt
    win.apply_settings()  # closing Setup does this too
    assert len(runners) == 2 and win.runner is runners[1] and win.runner.search is hunt
    win.on_event("name_guess", {"img": img, "sure": False})  # you asked: one kill is enough to ask you about it
    assert win.name_guess is img and not win.banner.isHidden()


def test_keeping_a_clip_says_when_your_rank_goes_up(win, tmp_path):
    def clip(folder, i, kills, secs):
        p = tmp_path / folder / f"{folder}{i}.mp4"
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(b"x")
        p.with_suffix(".json").write_text(json.dumps({"hero": "Ana", "kills": kills, "headshots": 0, "combo_seconds": secs,
                                                      "captured_at": f"2026-12-0{i}T20:00:00"}), "utf-8")
        return p
    for i in range(1, 5):
        clip("Saved", i, 3, 7)
    assert win.rank_kept(clip("Saved", 5, 3, 7)).startswith("Your first rank: ")
    assert win.rank_kept(clip("Saved", 6, 3, 8)) == ""         # a weaker one: nothing to cheer about
    assert win.rank_kept(clip("Saved", 7, 5, 4)).startswith("Rank up: ")
    assert win.rank_kept(tmp_path / "Saved" / "gone.mp4") == ""
    before = win.stats.plays()
    (tmp_path / "Saved" / "Saved7.mp4").unlink()               # deleted to free up room
    win._go(win.page_at("rank"))
    assert win.stats.plays() == before and len(before) == 7
    clip("Review", 8, 5, 4)
    win.read_plays()
    assert len(win.stats.plays()) == 7                         # not kept yet, so not counted
