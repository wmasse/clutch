"""The Matches page: the list of recordings, watching one, and making clips from it."""
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest  # noqa: E402
from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from clipper import matches_page as M, sessions, winutil  # noqa: E402
from test_overnight_bugs import win  # noqa: E402,F401


def until(what, ms=8000):
    for _ in range(ms // 20):
        if what():
            return
        QTest.qWait(20)
    pytest.fail("it never happened")


def record(folder, name, plays, day=25, deaths=(), **more):
    """A recording with a double kill at each of these times."""
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.mp4").write_bytes(b"x" * 2048)
    marks = [{"t": t + d, "t_from_end": t + d - 600, "hs": d == 0, "hero": "Hanzo"} for t in plays for d in (0, 2)]
    (folder / f"{name}.json").write_text(json.dumps({
        "kind": "recording", "file": f"{name}.mp4", "label": "Recording", "hero": "Hanzo", "kills": len(marks),
        "headshots": len(plays), "markers": marks, "deaths": list(deaths), "heroes": [{"t": 0, "hero": "Hanzo"}],
        "duration": 600, "captured_at": f"2026-12-{day}T20:00:00", **more}))


@pytest.fixture
def cuts(monkeypatch):
    """What was cut, without ffmpeg. Put an exception in cuts.fail to have the next one go wrong."""
    class Cuts(list):
        fail = None
    done = Cuts()

    def cut(rec, m, _s, progress=None):
        progress(0.5)
        if done.fail:
            raise done.fail
        done.append((rec.path.name, m.start, m.end))
        return rec.path.with_name("clip.mp4")
    monkeypatch.setattr(sessions, "cut_moment", cut)
    monkeypatch.setattr(sessions.Cutter, "WAIT", 0.02)
    return done


@pytest.fixture
def page(win, tmp_path, monkeypatch, cuts):  # noqa: F811
    monkeypatch.setattr(win.toast, "pop", lambda *a: None)
    folder = tmp_path / "Matches"
    record(folder, "old", [50], day=24)
    record(folder, "new", [100, 200, 300], deaths=[150])
    sessions._remember(folder)
    p = M.MatchesPage(win)
    win.pages.addWidget(p)
    win.pages.setCurrentWidget(p)
    win.activateWindow()
    until(lambda: len(p.items) == 2 and all(p.moments_of(r) is not None for r in p.items))
    yield p
    p.shutdown()
    p.unload()


def opened(page):
    page.open_match(page.items[0])
    QApplication.processEvents()
    page.match.player.slider.setRange(0, 600000)  # the tests' player knows only short clips
    return page.match


def key(k):
    QTest.keyClick(QApplication.focusWidget(), k)
    QApplication.processEvents()


def test_list_is_newest_first_with_its_figures(page):
    assert [r.path.stem for r in page.items] == ["new", "old"]
    assert [f[0] for f in page.list.itemDelegate()._figures(page.items[0], 900)] == ["6", "3", "1", "3"]
    assert page.start.currentIndex() == M.LIST


def test_empty_page_names_your_own_key(win, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(win.toast, "pop", lambda *a: None)
    win.s["recorder"]["backend"], win.s["general"]["record_hotkey"] = "obs", "ctrl+f9"
    p = M.MatchesPage(win)
    win.pages.addWidget(p)
    win.pages.setCurrentWidget(p)
    until(lambda: p.start.currentIndex() == M.EMPTY)
    said = []
    monkeypatch.setattr(p.empty, "set", lambda *a: said.append(a[2]))
    p._show_start()
    win.s["general"]["record_hotkey"] = ""
    p._show_start()
    win.s["recorder"]["backend"] = "none"
    p._show_start()
    assert "Ctrl+F9" in said[0] and "Choose a key" in said[1] and "needs OBS" in said[2]


def test_choosing_a_moment_sets_its_range_and_c_makes_it(page, cuts):
    v = opened(page)
    assert v.list.count() == 3 and not v.make_btn.isEnabled()
    key(Qt.Key_C)
    assert not page.running
    key(Qt.Key_Down)
    m = v.rows()[0].moment
    assert v.player.trim_seconds() == pytest.approx((m.start, m.end), abs=0.01) and v._range() is m
    key(Qt.Key_C)
    until(lambda: not page.running)
    assert cuts == [("new.mp4", m.start, m.end)]
    assert v.rows()[0].btn.text() == "Make again" and v.all_btn.text() == "Make 2"
    assert "in Review" in page.notice.text()


def test_make_all_leaves_out_what_is_a_clip(page, cuts):
    v = opened(page)
    first = v.rows()[0].moment
    v.rec.meta["clips"] = [[first.start, first.end]]
    v.show_states()
    v.make_all()
    until(lambda: not page.running)
    assert len(cuts) == 2 and first.start not in [c[1] for c in cuts]
    assert not v.all_btn.isEnabled()
    side = json.loads((v.rec.path.with_suffix(".json")).read_text())
    assert len(side["clips"]) == 2  # remembered for next time


def test_own_range(page, cuts):
    v = opened(page)
    v.player.slider.set_trim(5000, 20000)
    assert v.make_btn.isEnabled()
    v.make_range()
    until(lambda: not page.running)
    assert cuts == [("new.mp4", 5.0, 20.0)]
    v.player.slider.set_trim(0, 400000)
    assert not v.make_btn.isEnabled() and "5 minutes" in v.make_btn.toolTip()


def test_waits_while_you_play_and_can_be_cancelled(page, cuts, monkeypatch):
    front = ["Overwatch.exe"]
    monkeypatch.setattr(winutil, "foreground_process_name", lambda: front[0])
    badges = []
    page.badge_changed.connect(badges.append)
    v = opened(page)
    v.make_all()
    until(lambda: page._held)
    assert "when you leave the game" in page.notice.text() and page.badge == "3 left" and not cuts
    page.cancel()
    assert not page.running and badges[-1] == "" and v.rows()[0].btn.isEnabled()
    v.make_all()
    front[0] = ""
    until(lambda: not page.running)
    assert len(cuts) == 3


def test_says_why_there_is_no_clip(page, cuts):
    cuts.fail = OSError("The disk is full")
    v = opened(page)
    v._make_one(v.rows()[0].moment)
    until(lambda: not page.running)
    assert "The disk is full" in page.notice.text() and v.rows()[0].btn.text() == "Make clip"


def test_player_is_let_go(page, win):  # noqa: F811
    v = opened(page)
    v.player.slider.set_trim(5000, 9000)
    assert v._loaded
    win.gaming = True
    page.set_gaming(True)
    assert not v._loaded
    page.load_current()
    assert not v._loaded  # not while you play
    win.gaming = False
    page.set_gaming(False)
    assert v._loaded and v.player.trim_seconds() == (5.0, 9.0)
    win.pages.setCurrentIndex(1)
    assert not v._loaded


def test_nothing_is_read_while_you_play(page, win, monkeypatch):  # noqa: F811
    reads = []
    monkeypatch.setattr(page, "_start_read", lambda: reads.append(1))
    win.gaming = True
    page.set_gaming(True)
    page.on_event("recording", {"path": "x"})
    assert not reads and page.dirty
    win.gaming = False
    page.set_gaming(False)
    assert reads == [1]


def test_escape_goes_back_one_step_at_a_time(page):
    v = opened(page)
    v.player.slider.set_trim(5000, 9000)
    key(Qt.Key_F)
    assert v._full
    key(Qt.Key_Escape)
    assert not v._full and v.player.slider.has_trim()
    key(Qt.Key_Escape)
    assert not v.player.slider.has_trim() and page.views.currentWidget() is v
    key(Qt.Key_Escape)
    assert page.views.currentWidget() is page.start


def test_recording_deleted_outside_the_app(page):
    v = opened(page)
    v.rec.path.unlink()
    page.refresh()
    until(lambda: len(page.items) == 1)
    assert page.views.currentWidget() is page.start


def test_long_times():
    assert [M.clock(s) for s in (5, 65, 3725)] == ["0:05", "1:05", "1:02:05"]


# ---- keys and clicks sent to the window, like the real ones
def press(win, k, held=0):  # noqa: F811
    for i in range(held + 1):
        QTest.simulateEvent(win.windowHandle(), True, k, Qt.NoModifier, "", i > 0, 0)
        QApplication.processEvents()
    QTest.simulateEvent(win.windowHandle(), False, k, Qt.NoModifier, "", False, 0)
    QApplication.processEvents()


def test_c_twice_makes_one_clip(page, win, cuts):  # noqa: F811
    v = opened(page)
    v.player.slider.set_trim(5000, 20000)
    v.setFocus()
    for _ in range(2):
        press(win, Qt.Key_C)
        until(lambda: not page.running)
    assert len(cuts) == 1 and "already a clip" in page.notice.text()
    v.player.slider.set_trim(5000, 30000)  # another end is another clip
    press(win, Qt.Key_C)
    until(lambda: not page.running)
    assert len(cuts) == 2
    press(win, Qt.Key_Down)  # a moment from the list
    for _ in range(2):
        press(win, Qt.Key_C)
        until(lambda: not page.running)
    assert len(cuts) == 3
    page.notice.action.click()  # "Make again", said out loud
    until(lambda: not page.running)
    assert len(cuts) == 4


def test_the_list_has_the_keyboard_once_it_is_loaded(page, win):  # noqa: F811
    win.pages.setCurrentIndex(0)
    page.items = []
    page.list.clear()
    win.pages.setCurrentWidget(page)
    page.setFocus()  # as the window does: there's no list yet
    until(lambda: page.start.currentIndex() == M.LIST)
    assert page.list.hasFocus()
    press(win, Qt.Key_Down)
    assert page.list.currentRow() == 1
    press(win, Qt.Key_Return)
    assert page.match.rec.path.stem == "old"


def test_double_click_only_opens_the_match(page, win, monkeypatch):  # noqa: F811
    monkeypatch.setattr(QApplication, "doubleClickInterval", staticmethod(lambda: 150))
    at = page.list.viewport().mapTo(win, page.list.visualItemRect(page.list.item(0)).center())
    QTest.mouseClick(win.windowHandle(), Qt.LeftButton, Qt.NoModifier, at)
    assert page.match.rec
    video = page.match.player.video
    for where in (video, page.match.folder_btn):  # the second click lands on what's there now
        folder = []
        monkeypatch.setattr(M, "show_in_folder", folder.append)
        QTest.mouseDClick(win.windowHandle(), Qt.LeftButton, Qt.NoModifier, where.mapTo(win, where.rect().center()))
        assert not page.match._full and not folder
    QTest.mouseDClick(video, Qt.LeftButton)  # on Windows the video hears of it directly
    assert not page.match._full
    QTest.qWait(250)
    QTest.mouseDClick(video, Qt.LeftButton)
    assert page.match._full


def test_holding_escape_takes_one_step(page, win):  # noqa: F811
    v = opened(page)
    v.player.slider.set_trim(5000, 9000)
    v.setFocus()
    press(win, Qt.Key_F)
    assert v._full
    press(win, Qt.Key_Escape, held=6)
    assert not v._full and v.player.slider.has_trim() and page.views.currentWidget() is v


def test_the_page_passes_the_keyboard_on(page, win, cuts, monkeypatch):  # noqa: F811
    def click(w, at=None):
        QTest.mouseClick(win.windowHandle(), Qt.LeftButton, Qt.NoModifier, w.mapTo(win, at or w.rect().center()))
        QApplication.processEvents()

    def works():
        """Down picks a moment, so the keys do reach the match."""
        v.list.setCurrentRow(0)
        press(win, Qt.Key_Down)
        press(win, Qt.Key_Down)  # the very first one picks the first
        return v.list.currentRow() > 0
    monkeypatch.setattr(QApplication, "doubleClickInterval", staticmethod(lambda: 150))
    at = page.list.visualItemRect(page.list.item(0)).center()
    click(page.list.viewport(), at)
    v = page.match
    QTest.mouseDClick(win.windowHandle(), Qt.LeftButton, Qt.NoModifier,
                      v.player.video.mapTo(win, v.player.video.rect().center()))
    assert works()
    QTest.qWait(250)
    v.player.slider.setRange(0, 600000)
    for press_what in (page.notice.close_btn, page.notice.action):
        press(win, Qt.Key_Down)  # another moment, now that the length is known
        for _ in range(2):
            press(win, Qt.Key_C)
            until(lambda: not page.running)
        assert "already a clip" in page.notice.text()
        click(page.notice, page.notice.rect().topLeft() + QPoint(3, 3))
        assert works()
        click(press_what)
        until(lambda: not page.running)
        assert works()
    click(page, page.rect().topLeft() + QPoint(3, 3))
    assert works()
    page.close_match()
    page.list.setCurrentRow(0)
    click(page, page.rect().topLeft() + QPoint(3, 3))
    press(win, Qt.Key_Down)
    assert page.list.currentRow() == 1
    press(win, Qt.Key_Backtab)  # and Shift+Tab isn't caught by the page
    assert QApplication.focusWidget() not in (page, page.list)
