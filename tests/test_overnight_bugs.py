"""Bugs found on Dec 26: each of these used to lose something or leave CLUTCH stuck."""
import copy
import os
import sys
import threading
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from PySide6.QtCore import QEvent, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from clipper import common, gui, library, review_page, settings as S, settings_page, stats, store, winutil  # noqa: E402
from clipper.recorder import read_sidecar, write_sidecar  # noqa: E402


@pytest.fixture
def st(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "THUMBS", tmp_path / "thumbs")
    return store.ClipStore({"recorder": {"review_dir": str(tmp_path / "r"), "save_dir": str(tmp_path / "s")}})


def clip(st, name, **meta):
    p = st.review_dir / name
    p.write_bytes(name.encode())
    write_sidecar(p, {"hero": "Ana", **meta})
    return store.ClipItem(p, read_sidecar(p))


def test_same_name_other_type_keeps_its_own_details(st):
    a = st.keep(clip(st, "a.mp4", kills=3), "Ana", "Best")
    b = st.keep(clip(st, "b.mkv", kills=5), "Ana", "Best")
    assert a.stem != b.stem and read_sidecar(a)["kills"] == 3 and read_sidecar(b)["kills"] == 5
    short = st.save_dir / "t.tmp"
    short.write_bytes(b"short")
    new = st.swap_in_trim(b, short, 30, 0, 10)
    assert a.read_bytes() == b"a.mp4" and new.read_bytes() == b"short"


def test_rename_to_a_name_with_other_case(st):
    p = st.keep(clip(st, "a.mp4"), "Ana", "best play")
    assert st.rename(store.ClipItem(p, read_sidecar(p)), "Best Play").name == "Best Play.mp4"


def test_locked_details_file_does_not_strip_the_clip(st, monkeypatch):
    it, real = clip(st, "a.mp4", kills=4, markers=[{"t_from_end": -3}]), Path.unlink

    def locked(self, *a, **k):
        if self.suffix == ".json":
            raise PermissionError(self)
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "unlink", locked)
    p = st.keep(it, "Ana")
    assert read_sidecar(p)["kills"] == 4 and read_sidecar(p)["markers"]


def test_clips_in_a_running_montage_stay_put(st):
    p = st.keep(clip(st, "a.mp4"), "Ana")
    it = store.ClipItem(p, read_sidecar(p))
    st.in_montage = {p}
    for change in (lambda: st.rename(it, "x"), lambda: st.retag(it, "Genji"), lambda: st.discard(it),
                   lambda: st.swap_in_trim(p, p, 1, 0, 1)):
        with pytest.raises(store.InUse, match="montage"):
            change()
    st.in_montage = set()
    assert p.exists() and st.rename(it, "x").exists()


@pytest.fixture
def win(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    gui.T.Fonts.init()
    monkeypatch.setattr(store, "THUMBS", tmp_path / "thumbs")
    monkeypatch.setattr(stats, "STATS_PATH", tmp_path / "stats.json", raising=False)
    for m in (S, library, gui, review_page):
        monkeypatch.setattr(m, "DATA_DIR", tmp_path / "data")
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
    monkeypatch.setattr(review_page.Player, "load", lambda self, *a, trim=None, **k: self._fake(trim), raising=False)
    monkeypatch.setattr(review_page.Player, "_fake", lambda self, trim: (
        self.slider.setRange(0, 30000), self.slider.set_trim(*([int(x * 1000) for x in trim] if trim else (None, None)))),
        raising=False)
    w = gui.MainWindow()
    w.show()
    yield w
    w._quitting = True
    w.close()
    app.processEvents()
    w.deleteLater()  # or every later test that sets a stylesheet restyles this window too
    app.sendPostedEvents(None, QEvent.DeferredDelete)


def test_refresh_leaves_your_work_alone(win, tmp_path):
    r = win.review
    path = r.current().path
    r.rename.setText("My best play")
    r.hero.setCurrentText("Ana")
    r.player.slider.set_trim(5000, 9000)
    (tmp_path / "Review" / "c.mp4").write_bytes(b"x")
    r.refresh()
    win.set_gaming(True)
    win.set_gaming(False)
    assert len(r.items) == 3 and r.current().path == path
    assert (r.rename.text(), r.hero.currentText()) == ("My best play", "Ana")
    assert r.player.trim_seconds() == (5, 9)


def test_new_clip_during_a_trim_does_not_change_the_name(win, tmp_path, monkeypatch):
    r = win.review
    old = r.current().path

    def slow(self, title, fn):
        (tmp_path / "Review" / "new.mp4").write_bytes(b"x")
        r._select(0)  # what a refresh used to do
        t = tmp_path / "short.mp4"
        t.write_bytes(b"short")
        return t
    monkeypatch.setattr(review_page, "run_with_progress", slow)
    r.rename.setText("My best play")
    r.hero.setCurrentText("Ana")
    r.player.slider.set_trim(5000, 9000)
    dst = r._keep()
    assert dst.name == "My best play.mp4" and dst.parent.name == "Ana" and dst.read_bytes() == b"short"
    assert not old.exists() and win.store.binned_clips()


def test_closing_during_a_job_is_not_success(win):
    go = threading.Event()
    QTimer.singleShot(50, lambda: QApplication.exit(0))  # what quit() does to a waiting window
    try:
        with pytest.raises(RuntimeError, match="Stopped"):
            common.run_with_progress(win, "Trimming", lambda cb: go.wait(5))
    finally:
        go.set()
    assert common.working == 0
    QTimer.singleShot(0, lambda: QApplication.exit(0))
    QApplication.exec()  # clears Qt's "quitting" flag, which would end the next test's waiting windows at once


def test_cannot_quit_while_a_video_is_being_written(win, monkeypatch):
    said = []
    monkeypatch.setattr(gui.QMessageBox, "information", lambda *a: said.append(a))
    monkeypatch.setattr(common, "working", 1)
    assert win._ok_to_quit() is False and said


def test_close_without_tray_really_quits(win, monkeypatch):
    done = []
    monkeypatch.setattr(gui.QApplication, "quit", lambda *a: done.append(1))
    win.s["general"]["minimize_to_tray"] = False
    win.close()
    assert done


def test_bad_folder_is_refused_and_never_fatal(win, monkeypatch, tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("x")
    said, saved = [], []
    monkeypatch.setattr(gui.QMessageBox, "warning", lambda *a: said.append(a[2]))
    monkeypatch.setattr(settings_page, "save_settings", saved.append)
    win.settings_page.widgets[("recorder", "save_dir")][1].setText(str(blocked / "in"))
    win.settings_page.save()
    assert said and not saved
    bad = store.ClipStore({"recorder": {"review_dir": str(blocked / "r"), "save_dir": str(blocked / "s")}})
    assert "Can't use" in bad.problem and bad.review_clips() == [] == bad.saved_clips()


def test_deleted_in_explorer(win, tmp_path):
    p = tmp_path / "Saved" / "Ana" / "x.mp4"
    p.parent.mkdir(parents=True)
    p.write_bytes(b"x")
    win.library.dirty = True
    assert len(win.library.clips()) == 1
    p.unlink()
    assert win.library.clips() == []


def test_playback_starts_at_the_action():
    QApplication.instance() or QApplication([])
    from clipper.widgets import Player
    pl, at = Player(), []
    pl.player.setPosition = at.append
    pl._pending_markers = [(-10.0, False), (-6.0, True)]
    pl._duration(30000)
    assert at == []  # Qt would forget it now
    pl.player.mediaStatusChanged.emit(pl.player.MediaStatus.LoadedMedia)
    pl.player.mediaStatusChanged.emit(pl.player.MediaStatus.BufferedMedia)
    assert at == [17000]  # once
    pl.trim_to_action()
    assert pl.trim_seconds() == (16.0, 26.5) and at[-1] == 16000
    pl.release()


def test_undo_brings_back_the_last_deleted_clip(win):
    r = win.review
    before = [c.path for c in r.items]
    r.discard()
    r.discard()
    assert not r.items and win.stats.total("deleted") == 2
    assert {win.undo_delete(), win.undo_delete()} == set(before) and win.undo_delete() is None
    assert len(r.items) == 2 and win.stats.total("deleted") == 0


def test_saving_settings_keeps_every_key(win, monkeypatch):
    """The page shows some settings. The rest of the file must come through a save untouched."""
    saved = []
    raw = copy.deepcopy(win.s)
    raw["general"]["from_a_newer_version"] = {"x": [1, 2]}
    raw["recorder"]["obs_password"] = "not-a-real-one"
    monkeypatch.setattr(win, "raw_settings", lambda: copy.deepcopy(raw))
    monkeypatch.setattr(settings_page, "save_settings", saved.append)
    monkeypatch.setattr(win, "apply_settings", lambda: None)
    win.s = copy.deepcopy(raw)
    win.settings_page.load()
    win.settings_page.save()
    assert saved == [raw]
