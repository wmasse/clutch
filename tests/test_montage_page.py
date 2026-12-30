"""The Montage page, with a stand-in for the montage maker (which takes minutes and lives outside CLUTCH)."""
import ctypes
import json
import subprocess
import sys
from pathlib import Path

import pytest

from clipper import editing as E, montage_page as M
from clipper.recorder import read_sidecar, set_montages
from tests.test_library import make, wait, win as library_win  # noqa: F401

from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication, QMessageBox

FAKE = r'''
import argparse, ctypes, json, os, subprocess, sys, time
ap = argparse.ArgumentParser()
for a in ("--song", "--name", "--length", "--energy", "--start"): ap.add_argument(a)
ap.add_argument("--clips", nargs="*"); ap.add_argument("--events", action="store_true")
o = ap.parse_args(); song = os.path.basename(o.song)
ev = lambda **d: print("@@" + json.dumps(d), flush=True)
out = os.path.join(r"@OUT@", o.name); os.makedirs(out, exist_ok=True)
k = ctypes.WinDLL("kernel32"); k.GetCurrentProcess.restype = ctypes.c_void_p; k.GetPriorityClass.argtypes = [ctypes.c_void_p]
json.dump(dict(vars(o), path=os.environ["PATH"], utf8=os.environ["PYTHONUTF8"], tmp=os.environ["TEMP"],
               priority=k.GetPriorityClass(k.GetCurrentProcess())), open(os.path.join(r"@OUT@", "args.json"), "w"))
print("using the full PC"); ev(stage="Finding kills \u2014 caf\u00e9", pct=7)
if "slow" in song:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    open(os.path.join(out, "pids"), "w").write(f"{os.getpid()} {child.pid}"); ev(stage="Rendering", pct=41); time.sleep(60)
if "fail" in song: ev(error="Less than 15 GB free: make some room first."); sys.exit(1)
if "crash" in song: print("almost there"); raise RuntimeError("boom")
from PIL import Image
video = os.path.join(out, o.name + " (1080p60).mp4"); open(video, "wb").write(b"x"); thumbs = []
for i in range(3): thumbs.append(os.path.join(out, f"thumbnail {i}.jpg")); Image.new("RGB", (1280, 720), [(200, 90, 40), (40, 90, 200), (60, 160, 90)][i]).save(thumbs[-1])
yt = os.path.join(out, "youtube.txt")
open(yt, "w", encoding="utf-8").write("TITLE\nSong | Overwatch Montage (Hanzo)\n\nDESCRIPTION\nLine one\n\n#Overwatch\n\nTAGS\noverwatch,hanzo\n")
for c in o.clips:
    side = os.path.splitext(c)[0] + ".json"; m = json.load(open(side)); m["montages"] = m.get("montages", []) + [o.name]; json.dump(m, open(side, "w"))
bad = ["A/V length"] if "bad" in song else []
sys.stdout.write("@@" + json.dumps(dict(done=True, video=video, folder=out, thumbnails=thumbs, youtube=yt, failed_checks=bad)))
sys.stdout.flush(); sys.exit(2 if bad else 0)
'''


def tone(path: Path, hz: int = 440, title: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([E.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency={hz}", "-t", "6",
                    *(["-metadata", f"title={title}"] if title else []), str(path)], check=True)
    return path


@pytest.fixture
def out(tmp_path, monkeypatch):
    """Everything the page touches, away from your real videos."""
    from clipper import settings
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path / "data")  # the stylesheet writes its small pictures there
    folder = tmp_path / "Montages"
    engine = tmp_path / "montage.py"
    engine.write_text(FAKE.replace("@OUT@", str(folder)), encoding="utf-8")
    monkeypatch.setattr(M, "MONTAGES", folder)
    monkeypatch.setattr(M, "ENGINE", engine)
    monkeypatch.setattr(M, "PYTHON", Path(sys.executable))
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    monkeypatch.setattr(M, "confirm", lambda *a, **k: True)
    yield folder
    for w in QApplication.topLevelWidgets():  # closed by now; left alive, every later test restyles it too
        if type(w).__name__ == "MainWindow":
            w.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)


@pytest.fixture
def page(out, library_win, monkeypatch):  # noqa: F811
    import os
    import shutil
    import send2trash
    monkeypatch.setattr(send2trash, "send2trash", lambda p: shutil.rmtree(p) if os.path.isdir(p) else os.unlink(p))
    library_win._go(2)
    p = library_win.montage_page
    p.audio.setMuted(True)
    assert library_win.pages.currentWidget() is p and p.currentIndex() == M.SETUP
    return p


def drop(page, *urls) -> bool:
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(str(u)) if isinstance(u, Path) else QUrl(u) for u in urls])
    enter = QDragEnterEvent(page.rect().center(), Qt.CopyAction, md, Qt.LeftButton, Qt.NoModifier)
    page.dragEnterEvent(enter)
    if enter.isAccepted():
        page.dropEvent(QDropEvent(QPointF(page.rect().center()), Qt.CopyAction, md, Qt.LeftButton, Qt.NoModifier))
    return enter.isAccepted()


def click_clip(page, path) -> None:
    from PySide6.QtTest import QTest
    QTest.mouseClick(page.clips.viewport(), Qt.LeftButton, pos=page.clips.card_rect(page.clips.row_of(path)).center())


def finished(page, tmp_path, song="one.mp3"):
    drop(page, tone(tmp_path / "in" / song))
    page.make()
    assert wait(lambda: not page.running) and page.currentIndex() == M.DONE


def names(page) -> list[str]:
    return [page.songs.item(r).data(Qt.UserRole).name for r in range(page.songs.count())]


def alive(pid: int) -> bool:
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = ctypes.c_void_p
    k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k.OpenProcess(0x100000, False, pid)
    if not h:
        return False
    try:
        return k.WaitForSingleObject(h, 0) == 258
    finally:
        k.CloseHandle(h)


def test_dropping_songs(page, out, tmp_path):
    assert page.songs.isHidden() and page.preview.isHidden() and not page.make_btn.isEnabled()
    assert page.why.text() == "Add a song first."
    a = tone(tmp_path / "in" / "01 - Artist - Song (Official).mp3")
    assert drop(page, a)
    assert names(page) == [a.name] and (out / "Music" / a.name).exists() and a.exists()
    assert page.song == out / "Music" / a.name and page.name.text() == "Artist - Song"
    assert page.make_btn.isEnabled() and not page.preview.isHidden()

    other = tone(tmp_path / "in2" / a.name, 880)  # same file name, different song
    drop(page, other)
    assert names(page) == [f"{other.stem} (1).mp3", a.name]
    assert (out / "Music" / a.name).read_bytes() == a.read_bytes()
    drop(page, a)  # again: no third copy, just picked and back on top
    assert names(page) == [a.name, f"{other.stem} (1).mp3"] and page.song.name == a.name
    assert not list((out / "Music").glob("*.part"))

    drop(page, "https://open.spotify.com/track/1")
    assert "link" in page.note.text() and not page.note.isHidden()
    txt = tmp_path / "notes.txt"
    txt.write_text("x")
    drop(page, txt)
    assert "notes.txt isn't a song" in page.note.text() and len(names(page)) == 2


def test_picking_playing_and_removing_a_song(page, out, tmp_path):
    drop(page, tone(tmp_path / "in" / "one.wav"))
    drop(page, tone(tmp_path / "in" / "two.mp3", title="Real Title"))
    assert wait(lambda: page.name.text() == "Real Title")
    page.songs.setCurrentRow(-1)
    assert page.why.text() == "Choose a song first." and not page.make_btn.isEnabled()
    page.clips.select_paths([], emit=True)
    assert page.why.text() == "Choose a song and a clip first."
    page.songs.setCurrentRow(1)
    assert page.song.name == "one.wav" and page.name.text() == "one"
    page._name_typed("Mine")
    page.name.setText("Mine")
    page.songs.setCurrentRow(0)
    assert page.name.text() == "Mine"  # a name you typed stays
    page.songs.setCurrentRow(1)

    assert wait(lambda: page.slider.max > 5000) and page.here.isEnabled() and page.hear.isHidden()
    page.slider.setValue(2500)
    page._seek(2500)
    page.here.click()
    assert page.starts[page.song] == 2.5 and "0:02.5" in page.start_lbl.text() and page.slider.markers
    page._seek(0)
    page.hear.click()
    assert wait(lambda: page.player.position() > 2400)
    page.player.pause()
    page.auto.click()
    assert not page.starts and "CLUTCH picks" in page.start_lbl.text() and page.hear.isHidden()
    page._seek(2500)

    row = page.songs.itemWidget(page.songs.item(1))
    row.play.click()
    assert wait(lambda: row.playing) and wait(lambda: page.player.position() > 2300)
    page.win._go(0)
    assert wait(lambda: not row.playing)
    page.win._go(2)
    page.remove_song(page.song)
    assert wait(lambda: names(page) == ["two.mp3"]) and page.song is None and not page.make_btn.isEnabled()
    assert (tmp_path / "in" / "one.wav").exists() and not (out / "Music" / "one.wav").exists()


def test_deleting_songs(page, out, tmp_path):
    from PySide6.QtTest import QTest
    for n in ("one.mp3", "two.mp3"):
        drop(page, tone(tmp_path / "in" / n))
    page.starts[page.song] = 1.0
    QTest.keyClick(page.songs, Qt.Key_Delete)  # the chosen one
    assert wait(lambda: names(page) == ["one.mp3"]) and page.song is None and not page.starts
    row = page.songs.itemWidget(page.songs.item(0))
    next(b for b in row.findChildren(M.QPushButton) if b.accessibleName() == "Delete one").click()
    assert wait(lambda: not names(page)) and not list((out / "Music").iterdir())
    assert (tmp_path / "in" / "one.mp3").exists()  # your own file stays


def test_choosing_clips(page, tmp_path):
    save = page.win.store.save_dir
    make(save / "Genji" / "manual.mp4", 1).with_suffix(".json").write_text('{"label": "Manual"}')
    used = save / "Hanzo" / "one.mp4"
    set_montages(used, ["82 92"])
    page.refresh()
    assert [p.name for p in page.chosen()] == ["two.mp4"] and page.clip_note.isHidden()
    assert page.tally.text() == "1 chosen"
    assert "manual.mp4" not in [p.name for p in page.chosen()]  # saved by hand: never picked for you, but you can add it

    where = {c.path.name: c.path for c in page.clips.items()}
    click = lambda n: click_clip(page, where[n])
    click("manual.mp4")
    assert len(page.chosen()) == 2
    click("manual.mp4")
    click("one.mp4")
    assert len(page.chosen()) == 2
    click("two.mp4")
    assert page.chosen() == [used]
    make(save / "Hanzo" / "three.mp4", 1)  # a new clip doesn't undo your choice
    page.win.library.dirty = True
    page.refresh()
    assert page.chosen() == [used]
    page.clear_clips()
    assert not page.chosen() and page.tally.text() == "None chosen" and not page.clear_btn.isEnabled()
    page.pick_for_me()
    assert sorted(p.name for p in page.chosen()) == ["three.mp4", "two.mp4"]


def test_all_clips_used(page):
    for t in page.win.library.clips():
        set_montages(t.path, ["Old"])
    page._mine = False
    page.refresh()
    assert not page.chosen() and "already been in a montage" in page.clip_note.text()
    page.pick_for_me()
    assert len(page.chosen()) == 2


def test_making_one(page, out, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(M.os, "startfile", lambda p: opened.append(Path(p).name), raising=False)
    drop(page, tone(tmp_path / "in" / "Bad “quotes” & café.mp3"))
    page.starts[page.song] = 2.5
    page.effects.group.button(0).click()
    page.length.setCurrentIndex(0)
    clips = page.chosen()
    nav = page.win.nav_btns[2]
    page.make_btn.click()
    assert page.running and page.currentIndex() == M.WORKING
    page.win._go(0)  # keeps going on another page
    assert wait(lambda: not page.running)
    sent = json.loads((out / "args.json").read_text())
    assert sent["song"] == str(page.song) and sent["clips"] == [str(c) for c in clips] and sent["events"]
    assert (sent["length"], sent["energy"], sent["start"], sent["utf8"]) == ("30", "0.6", "2.5", "1")
    assert sent["priority"] == 0x4000 and "windows" in sent["path"].lower()
    assert not Path(sent["tmp"]).exists() and nav.text() == "MONTAGE"
    page.win._go(2)
    assert page.currentIndex() == M.DONE and "READY" in page.done_title.text() and page.thumbs.count() == 3
    page.thumbs.itemClicked.emit(page.thumbs.item(1))
    page.watch_btn.click()
    page.folder_btn.click()
    assert opened[0] == "thumbnail 1.jpg" and opened[1].endswith("(1080p60).mp4") and opened[2] == page.making

    monkeypatch.setattr("clipper.youtube.connected_channel", lambda interactive: "Me")
    seen = {}
    monkeypatch.setattr(M.MontageUpload, "exec", lambda d: seen.update(t=d.title.text(), d=d.desc.toPlainText(),
                                                                       g=d.tags.text(), v=d.privacy.currentText().lower()))
    page.up_btn.click()
    assert seen == {"t": "Song | Overwatch Montage (Hanzo)", "d": "Line one\n\n#Overwatch", "g": "overwatch, hanzo",
                    "v": "private"}

    page.again_btn.click()  # those clips are used now; the same name isn't used twice
    assert page.currentIndex() == M.SETUP and not page.chosen() and all(read_sidecar(c)["montages"] for c in clips)
    assert M.free_name(sent["name"]) == f"{sent['name']} 2"


def test_make_another_starts_fresh(page, tmp_path):
    """The way on from a finished montage: seen at once, and one key press away."""
    from PySide6.QtTest import QTest
    new = make(page.win.store.save_dir / "Genji" / "new.mp4", 1)
    page.length.setCurrentIndex(2)
    page.effects.set_index(2)
    page._name_typed("Mine")
    page.name.setText("Mine")
    page.refresh()
    click_clip(page, new)  # leave this one out
    finished(page, tmp_path)
    assert page.again_btn.isVisible() and page.focusWidget() is page.again_btn
    page.win._go(0)
    page.win._go(2)
    assert wait(lambda: page.focusWidget() is page.again_btn)  # also when you come back later
    assert "2 clips" in page.done_sub.text() and "Mine" in page.done_sub.text()
    QTest.keyClick(page.again_btn, Qt.Key_Return)
    assert page.currentIndex() == M.SETUP and page.song is None and page.name.text() == ""
    assert page.songs.currentRow() == -1 and page.chosen() == [new]
    assert (page.length.currentIndex(), page.effects.index()) == (2, 2)

    page.win._go(0)
    page.win._go(2)
    page.songs.setFocus(Qt.TabFocusReason)
    assert page.song is None and page.songs.currentRow() == -1  # looking around doesn't choose a song
    QTest.keyClick(page.songs, Qt.Key_Down)
    assert page.song is not None

    page.last_btn.click()  # left too soon: it's still there
    assert page.currentIndex() == M.DONE and "MINE IS READY" == page.done_title.text()
    page.again_btn.click()
    page.songs.setCurrentRow(0)
    page.make()
    assert wait(lambda: not page.running) and page.making == "one"  # the name typed last time isn't used again


def test_a_song_dropped_on_the_finished_page(page, tmp_path):
    finished(page, tmp_path)
    drop(page, "https://example.com/track")
    assert page.currentIndex() == M.DONE and "link" in page.done_note.text()  # a wrong drop doesn't lose the page
    drop(page, tone(tmp_path / "in" / "two.mp3", 880))
    assert page.currentIndex() == M.SETUP and page.song.name == "two.mp3" and page.name.text() == "two"
    assert page.note.isHidden()


def test_copy_the_finished_file(page, tmp_path, monkeypatch):
    finished(page, tmp_path)
    copied = []
    monkeypatch.setattr(M, "copy_file_to_clipboard", copied.append)
    page.copy_btn.click()
    assert copied == [Path(page.result["video"])] and "Copied" in page.done_note.text()


def test_filters_hide_clips_without_taking_them_out(page):
    save = page.win.store.save_dir
    old = make(save / "Genji" / "old.mp4", 1)
    old.with_suffix(".json").write_text(json.dumps({"kills": 2, "markers": [{"t_from_end": -1}], "montages": ["A"],
                                                    "captured_at": "2020-01-01T10:00:00"}))
    page.win.library.dirty = True
    page.refresh()
    assert page.clips.items()[-1].path == old  # newest first
    assert [page.hero.itemText(i) for i in range(page.hero.count())] == ["All heroes", "Genji (1)", "Hanzo (2)"]
    both = page.chosen()
    assert len(both) == 2
    page.hero.setCurrentIndex(1)
    assert [c.path for c in page.clips.items()] == [old] and page.chosen() == both
    assert page.tally.text() == "2 chosen, 2 not shown"
    click_clip(page, old)
    assert set(page.chosen()) == {*both, old}
    page.unused.setChecked(True)
    assert page.clips.isHidden() and not page.no_clips.isHidden() and "Genji" in page.no_clips.text.text()
    page._clear_filters()
    assert set(page.clips.selected_paths()) == set(page.chosen()) == {*both, old} and page.clips.count() == 3
    page.hero.setCurrentIndex(1)
    page.pick_for_me()
    assert page.chosen() == [old]


def test_use_clips(page, tmp_path):
    one, two = sorted(c.path for c in page.win.library.clips())
    page.win._go(1)
    page.unused.setChecked(True)
    page.use_clips([two])
    assert page.isVisible() and page.chosen() == [two] and not page.unused.isChecked()
    page.use_clips([one, tmp_path / "gone.mp4"])
    assert page.chosen() == [one] and "1 of those clips is not" in page.note.text()
    finished(page, tmp_path)
    page.use_clips([one, two])  # from the finished page too, also when they've been used
    assert page.currentIndex() == M.SETUP and set(page.chosen()) == {one, two} and page.song is None


def test_clips_sent_while_making_one_wait_for_the_next(page, tmp_path):
    two = next(c.path for c in page.win.library.clips() if c.path.stem == "two")
    drop(page, tone(tmp_path / "in" / "slow.mp3"))
    page.make()
    assert wait(lambda: page.stage.text() == "Rendering")
    page.win._go(1)
    assert not page._clock.isActive()  # nothing ticks behind another page
    page.use_clips([two])
    assert page.running and page.currentIndex() == M.WORKING and not page.next_lbl.isHidden()
    assert page._clock.isActive()
    page.cancel()
    assert wait(lambda: not page.running) and page.chosen() == [two] and "cancelled" in page.note.text()


def test_watching_a_clip_first(page):
    clip = page.clips.item(0).path
    before = page.chosen()
    page.peek(0)
    d = page._peek
    assert d.isVisible() and wait(lambda: d.player.player.duration() > 0)
    page.peek(1)
    assert page._peek is d  # never two players
    d.reject()
    assert page._peek is None and d.player.player.source().isEmpty() and page.chosen() == before
    clip.rename(clip.with_suffix(".tmp"))  # the file has been let go
    clip.with_suffix(".tmp").rename(clip)
    page.peek(0)
    page._peek.accept()  # it was in, so this takes it out
    assert clip not in page.chosen() and page._peek is None
    page.peek(0)
    page.win.set_gaming(True)
    assert page._peek is None
    page.peek(0)
    assert page._peek is None  # not while you play
    page.win.set_gaming(False)


def test_failed_checks_are_shown(page, tmp_path):
    drop(page, tone(tmp_path / "in" / "bad.mp3"))
    page.make()
    assert wait(lambda: not page.running) and page.currentIndex() == M.DONE
    assert "1 check failed: A/V length" in page.checks.text() and not page.checks.isHidden()


@pytest.mark.parametrize("song, says", [("fail", "make some room first"), ("crash", "RuntimeError: boom")])
def test_failure_says_why(page, tmp_path, song, says):
    drop(page, tone(tmp_path / "in" / f"{song}.mp3"))
    clips = page.chosen()
    page.make()
    assert wait(lambda: not page.running) and page.currentIndex() == M.SETUP
    assert says in page.note.text() and not page.note.isHidden()
    assert page.chosen() == clips and page.make_btn.isEnabled()  # ready to try again
    assert page.last_btn.isHidden() and page.note.action.text() == "Try again"
    page.note.action.click()
    assert page.running and page.note.isHidden() and wait(lambda: not page.running)


def test_montage_maker_wont_start(page, tmp_path, monkeypatch):
    drop(page, tone(tmp_path / "in" / "a.mp3"))
    broken = tmp_path / "python.exe"
    broken.write_text("not a program")
    monkeypatch.setattr(M, "PYTHON", broken)
    page.make()
    assert wait(lambda: not page.running) and "didn't start" in page.note.text()


def test_cancel_stops_everything_it_started(page, out, tmp_path, monkeypatch):
    drop(page, tone(tmp_path / "in" / "slow.mp3"))
    page.make()
    assert wait(lambda: page.stage.text() == "Rendering")
    assert page.pct.text() == "41%" and page.win.nav_btns[2].text() == "MONTAGE   (41%)"
    pids = [int(x) for x in (out / "slow" / "pids").read_text().split()]
    assert all(map(alive, pids))
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.No)
    monkeypatch.setattr(M, "confirm", lambda *a, **k: False)
    page.cancel_btn.click()
    page.win.quit()  # also asks, and No means no
    assert page.running and not page.win._quitting and all(map(alive, pids))
    monkeypatch.setattr(M, "confirm", lambda *a, **k: True)
    page.cancel_btn.click()
    assert wait(lambda: not page.running) and wait(lambda: not any(map(alive, pids)))
    assert page.currentIndex() == M.SETUP and "cancelled" in page.note.text() and not (out / "slow").exists()
    assert not any(read_sidecar(c.path).get("montages") for c in page.win.library.clips())


def test_closing_clutch_stops_it(page, out, tmp_path):
    drop(page, tone(tmp_path / "in" / "slow.mp3"))
    page.make()
    assert wait(lambda: page.stage.text() == "Rendering")
    pids = [int(x) for x in (out / "slow" / "pids").read_text().split()]
    page.shutdown()
    assert not page.running and not any(map(alive, pids))


def test_a_song_that_vanished(page, tmp_path):
    page.load_current = lambda: None  # the player would keep the file open
    drop(page, tone(tmp_path / "in" / "a.mp3"))
    page.song.unlink()
    page.make()
    assert not page.running and "isn't there any more" in page.note.text()
    assert page.song is None and not page.make_btn.isEnabled()


def test_missing_montage_maker(page, tmp_path, monkeypatch):
    monkeypatch.setattr(M, "ENGINE", tmp_path / "nope.py")
    page.refresh()
    assert page.currentIndex() == M.MISSING and "nope.py" in page.missing.text()


def test_page_does_not_widen_the_window(page, tmp_path):
    from PySide6.QtGui import QFont, QFontDatabase
    from PySide6.QtWidgets import QApplication
    from clipper import theme as T
    for f in ("bahnschrift.ttf", "segoeui.ttf", "segoeuib.ttf"):  # sizes only mean something in the real fonts
        QFontDatabase.addApplicationFont(f"C:/Windows/Fonts/{f}")
    app, w = QApplication.instance(), page.win
    font = app.font()
    T.Fonts.init()
    app.setFont(QFont(T.Fonts.body, 10))
    app.setStyleSheet(T.stylesheet())
    try:
        drop(page, tone(tmp_path / "in" / f"{'very_long_name_' * 5}.mp3"))
        page.say("x" * 300)
        page.done_sub.setText("C:/" + "y" * 300)
        wait(lambda: False, 0.2)
        for i in range(page.count()):
            assert page.widget(i).minimumSizeHint().width() <= 896, i  # 960 less the narrow sidebar
        page.setParent(None)  # on its own: the other pages may need more
        page.setMinimumSize(1, 1)  # like the window, which has its own smallest size
        page.show()
        page.resize(896, 600)
        for i in (M.SETUP, M.DONE):
            page.setCurrentIndex(i)
            wait(lambda: False, 0.2)
            need = page.widget(i).minimumSizeHint()
            assert page.size().toTuple() == (896, 600) and need.height() <= 600, (i, need)
            b = page.make_btn if i == M.SETUP else page.again_btn
            at = b.mapTo(page, b.rect().bottomRight())
            assert b.isVisible() and page.rect().contains(at) and page.rect().contains(b.mapTo(page, QPoint(0, 0)))
        row = page.songs.itemWidget(page.songs.item(0))
        assert row.width() <= page.songs.viewport().width()  # the remove button stays in view
    finally:
        app.setStyleSheet("")
        app.setFont(font)


def test_dot_jumps_to_the_next_kill_in_a_preview(page, monkeypatch):
    from PySide6.QtTest import QTest
    item = page.clips.item(0)
    item.meta["markers"] = [{"t_from_end": -3.0, "hs": False}]
    d = M.ClipPreview(item, False, page.win.s, page)
    went = []
    monkeypatch.setattr(d.player, "jump_marker", went.append)
    d.show()
    d.activateWindow()
    d.setFocus()
    QApplication.processEvents()
    QTest.keyClick(d.windowHandle(), ".")
    QTest.keyClick(d.windowHandle(), ",")
    d.reject()
    d.deleteLater()
    assert went == [1, -1]
