"""The player, thumbnails, and getting a clip ready to share. Real ffmpeg on small generated clips."""
import copy
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QEvent, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QKeySequence, QShortcut  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget  # noqa: E402

from clipper import common, editing as E, settings as S, store, widgets as W  # noqa: E402
from clipper.recorder import AUDIO_TRACKS  # noqa: E402
from clipper.store import ClipItem  # noqa: E402

HZ = [300, 700, 1500, 3000, 6000]


def make(path: Path, secs: float = 4, tracks: int = 5, codec=("-c:v", "libx264", "-preset", "ultrafast")) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [E.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30"]
    for hz in HZ[:tracks]:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=48000"]
    cmd += ["-map", "0:v"] + [a for i in range(1, tracks + 1) for a in ("-map", f"{i}:a")]
    subprocess.run([*cmd, "-t", str(secs), *codec, "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)], check=True)
    return path


def heard(path: Path, track: int = 0) -> list[int]:
    import re
    out = []
    for hz in HZ:
        r = subprocess.run([E.ffmpeg_exe(), "-hide_banner", "-i", str(path), "-map", f"0:a:{track}", "-af",
                            f"bandpass=f={hz}:w=60,volumedetect", "-f", "null", "-"], capture_output=True, text=True)
        if float(re.search(r"mean_volume: ([-\d.]+)", r.stderr)[1]) > -35:
            out.append(hz)
    return out


def wait(cond, secs=10):
    end = time.time() + secs
    while time.time() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    W.T.Fonts.init()
    return a


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    return make(tmp_path_factory.mktemp("c") / "src.mp4")


@pytest.fixture
def win(app, tmp_path, monkeypatch):
    monkeypatch.setattr(S, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(S, "SETTINGS_PATH", tmp_path / "data" / "settings.json")
    monkeypatch.setattr(store, "THUMBS", tmp_path / "thumbs")
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: pytest.fail(str(a[2:])))
    W._discord_copies.clear()

    class Toast:
        said = []

        def pop(self, *a):
            self.said.append(a[:2])
    w = QWidget()
    w.s = copy.deepcopy(S.DEFAULTS)
    w.s["recorder"]["export_dir"] = str(tmp_path / "Exports")
    w.raw_settings = lambda: {**copy.deepcopy(w.s), "other": 1}
    w.toast, Toast.said = Toast(), []
    yield w
    w.deleteLater()


def pasted() -> Path:
    urls = QApplication.clipboard().mimeData().urls()
    assert len(urls) == 1
    return Path(urls[0].toLocalFile())


# ------------------------------------------------------------------------------- copy for Discord
def test_a_small_whole_clip_is_copied_as_it_is(win, clip, tmp_path):
    mine = Path(tmp_path / "Review" / "a.mp4")
    mine.parent.mkdir()
    mine.write_bytes(clip.read_bytes())
    item = ClipItem(mine, {"audio_tracks": AUDIO_TRACKS})
    assert W.copy_for_discord(win, item) and W.copy_for_discord(win, item, (0.0, None))
    assert not (tmp_path / "Exports").exists()  # nothing was made
    assert pasted().read_bytes() == clip.read_bytes() and pasted().name == "a.mp4" and heard(pasted()) == [300]
    assert "The whole clip, 0." in win.toast.said[-1][1]
    mine.rename(mine.with_name("kept.mp4"))  # Keep moves the clip; what's on the clipboard must still paste
    assert pasted().read_bytes() == clip.read_bytes()


def test_too_big_or_trimmed_makes_a_copy_that_fits(win, clip, tmp_path):
    big = make(tmp_path / "big.mp4", 6, 2, ("-c:v", "libx264", "-preset", "ultrafast", "-crf", "1"))
    win.s["recorder"]["discord_mb"] = 0.4
    assert big.stat().st_size > 0.4e6
    assert W.copy_for_discord(win, ClipItem(big, {}))
    assert pasted().parent == tmp_path / "Exports" and pasted().stat().st_size <= 0.4e6
    assert "smaller copy" in win.toast.said[-1][1] and common.working == 0
    win.s["recorder"]["discord_mb"] = 20
    item = ClipItem(clip, {"audio_tracks": AUDIO_TRACKS})
    assert W.copy_for_discord(win, item, (1.0, 3.0))
    out = pasted()
    assert abs(E.probe(out).duration - 2) < 0.15 and heard(out) == [300]
    assert "trimmed part, 2.0 s" in win.toast.said[-1][1]
    assert W.copy_for_discord(win, item, (1.0, 3.0)) and pasted() == out  # again: no second export
    assert len(list(out.parent.iterdir())) == 2


def test_sounds_kept_apart_are_put_together(win, tmp_path):
    item = ClipItem(make(tmp_path / "s.mp4", 2, 3), {"audio_tracks": ["game", "discord", "mic"]})
    assert W.copy_for_discord(win, item) and pasted().parent.name == "Exports"
    assert E.probe(pasted()).audio_streams == 1 and heard(pasted()) == [300, 700, 1500]


def test_a_video_discord_cannot_play_is_converted(win, tmp_path):
    odd = make(tmp_path / "odd.mkv", 1, 1)
    assert W.copy_for_discord(win, ClipItem(odd, {})) and pasted().suffix == ".mp4"
    old = make(tmp_path / "old.mp4", 1, 1, ("-c:v", "mpeg4"))
    assert W.copy_for_discord(win, ClipItem(old, {}))
    assert E.probe(pasted()).video_codec == "h264" and "Discord can play" in win.toast.said[-1][1]


def test_cancelling_leaves_nothing_behind(win, tmp_path):
    long = make(tmp_path / "long.mp4", 60, 1)
    QApplication.clipboard().setText("mine")

    def press():
        job = next(w for w in QApplication.topLevelWidgets() if isinstance(w, W._Job) and w.isVisible())
        assert common.working == 1
        job.cancel.click()
    QTimer.singleShot(700, press)
    t = time.time()
    assert W.copy_for_discord(win, ClipItem(long, {}), (0.5, 59.0)) is False
    assert time.time() - t < 6 and common.working == 0
    assert not list((tmp_path / "Exports").iterdir()) and QApplication.clipboard().text() == "mine"
    assert not win.toast.said


def test_a_missing_clip_says_so(win, tmp_path, monkeypatch):
    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: said.append(a[2]))
    assert not W.copy_for_discord(win, ClipItem(tmp_path / "gone.mp4", {}))
    (tmp_path / "bad.mp4").write_bytes(b"x" * 99)
    assert not W.copy_for_discord(win, ClipItem(tmp_path / "bad.mp4", {}))
    assert "isn't there" in said[0] and "is it a video" in said[1] and not win.toast.said


# ------------------------------------------------------------------------------- the export window
def test_export_remembers_the_sounds(win, clip):
    item = ClipItem(clip, {"audio_tracks": AUDIO_TRACKS})
    d = W.ExportDialog(item, win.s, (0.0, None), win)
    assert d.sound.sounds() is None and not d.choices["trim"].radio.isEnabled() and "instant" not in d.choices
    assert "20 MB" in d.choices["discord"].text.text()
    d.sound.game_btn.click()
    assert d.sound.sounds() == [1]
    d.go.click()
    assert d.close_btn.text() == "Cancel" and wait(lambda: d.out)
    assert heard(d.out) == [700] and "Done" in d.status.text() and common.working == 0
    import json
    raw = json.loads(S.SETTINGS_PATH.read_text())
    assert raw["recorder"]["export_sounds"] == ["game"] and raw["other"] == 1
    assert W.ExportDialog(item, win.s, (0.0, None), win).sound.names() == ["game"]
    two = W.SoundPicker(["all", "mic", "music"], ["game"])  # none of the remembered sounds: all of them
    assert two.names() == [] and two.sounds() is None and two.game_btn.isHidden()


def test_export_can_be_cancelled(win, tmp_path):
    d = W.ExportDialog(ClipItem(make(tmp_path / "long.mp4", 60, 1), {}), win.s, (0.5, 59.0), win, preset="fit")
    d.go.click()
    d.reject()
    assert "Still exporting" in d.status.text()
    d.close_btn.click()
    assert wait(lambda: not d._busy) and d.status.text() == "Cancelled." and not list((tmp_path / "Exports").iterdir())


# ------------------------------------------------------------------------------- player
def test_timeline_only_draws_what_moved(app):
    t, drawn = W.Timeline(), []
    t.resize(520, 36)
    t.setRange(0, 30000)
    t.update = lambda *a: drawn.append(a)
    for ms in range(0, 1000, 16):  # one second at 60 a second moves the dot 17 pixels
        t.setValue(ms)
    assert 10 <= len(drawn) <= 18 and all(a[2] < 25 for a in drawn)


def test_trim_handles_are_easy_to_grab(app):
    t = W.Timeline()
    t.resize(520, 36)
    t.setRange(0, 10000)
    t.set_trim(2000, 6000)
    assert t._handle_at(t._x(2000) - 8) == "in" and t._handle_at(t._x(6000) + 8) == "out"
    assert t._handle_at(t._x(4000)) is None
    t.set_trim(2000, 2300)  # close together: the nearer one
    assert t._handle_at(t._x(2000)) == "in" and t._handle_at(t._x(2300)) == "out"


def test_player_shows_picture_then_video_or_says_it_is_broken(app, clip, tmp_path, monkeypatch):
    monkeypatch.setattr(store, "THUMBS", tmp_path / "thumbs")
    p = W.Player()
    p.resize(700, 400)
    p.show()
    p.load(clip, autoplay=False, markers=[{"t_from_end": -1.0, "hs": True}], sounds=AUDIO_TRACKS)
    assert p.screen.currentIndex() == p.POSTER
    assert wait(lambda: p.slider.max > 3000) and p.screen.currentIndex() == p.POSTER
    assert abs(W.known_length(clip) - 4) < 0.1
    p.toggle()
    assert wait(lambda: p.screen.currentIndex() == p.VIDEO)
    assert not p.vol.isHidden()
    p.resize(500, 400)
    app.processEvents()
    assert p.vol.isHidden() and not p.mute_btn.isHidden()
    p.toggle_mute()
    assert p.audio.isMuted() and "Unmute" in p.mute_btn.toolTip()
    p.release()
    assert p.screen.currentIndex() == p.POSTER
    (tmp_path / "bad.mp4").write_bytes(b"nope" * 50)
    p.load(tmp_path / "bad.mp4")
    assert wait(lambda: p.screen.currentIndex() == p.BROKEN)
    p.release()
    p.close()


def test_trim_row(app):
    p = W.Player()
    host = QWidget()
    row = W.TrimRow(p, lambda: None)
    host.setLayout(row)
    assert not row.action_btn.isEnabled() and "no kill marks" in row.action_btn.toolTip()
    p._pending_markers = [(-10.0, False), (-6.0, True)]
    p._duration(30000)
    assert row.action_btn.isEnabled()
    row.action_btn.click()
    assert p.trim_seconds() == (16.0, 26.5) and row.label.text() == "Keeps 10.5 s (16.0 to 26.5)"
    row.clear_btn.click()
    assert row.label.text() == "Whole clip" and not row.clear_btn.isEnabled()


def test_trim_length_is_never_chopped(app):
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QHelpEvent
    k = W._Kept()
    k.say("Keeps 4.0 s (2.0 to 6.0)", "Keeps 4.0 s", "4.0 s")
    fm = k.fontMetrics()
    for words in k.ways:
        k.resize(fm.horizontalAdvance(words) + 1, 20)
        assert k.shown_text() == words
    k.event(QHelpEvent(QEvent.ToolTip, QPoint(1, 1), QPoint(1, 1)))
    assert k.toolTip() == "Keeps 4.0 s (2.0 to 6.0)"


def test_space_and_enter_press_only_the_focused_button(app):
    page, hits = QWidget(), []
    v = W.QVBoxLayout(page)
    p = W.Player()
    v.addWidget(p)
    for k in ("Space", "Return", "Left", "K"):
        QShortcut(QKeySequence(k), page, activated=lambda k=k: hits.append(k), context=Qt.WidgetWithChildrenShortcut)
    page.setFocusPolicy(Qt.StrongFocus)
    page.show()
    app.processEvents()
    page.activateWindow()
    QTest.qWaitForWindowActive(page)
    p.mute_btn.setFocus(Qt.TabFocusReason)
    QTest.keyClick(p.mute_btn, Qt.Key_Space)
    assert p.audio.isMuted() and hits == []
    QTest.keyClick(p.mute_btn, Qt.Key_Return)
    assert not p.audio.isMuted() and hits == []
    QTest.keyClick(p.mute_btn, Qt.Key_K)
    p.vol.setFocus(Qt.TabFocusReason)
    was = p.vol.value()
    QTest.keyClick(p.vol, Qt.Key_Left)
    assert p.vol.value() < was and hits == ["K"]
    page.setFocus()
    QTest.keyClick(page, Qt.Key_Space)
    assert hits == ["K", "Space"]
    page.close()


def test_own_keys_gets_along_with_a_pages_own_filter(app):
    class Page(QWidget):
        seen = 0

        def eventFilter(self, obj, e):
            Page.seen += 1
            return super().eventFilter(obj, e)
    page, hits = Page(), []
    b = W.QPushButton("Go", page)
    W.own_keys(page)
    b.installEventFilter(page)
    W.own_keys(page)  # twice, and on both sides of the page's filter
    W.own_keys(b)

    def go():
        hits.append(1)
        if len(hits) < 5:  # a click that sends Enter again must not click for ever
            QTest.keyClick(b, Qt.Key_Return)
    b.clicked.connect(go)
    page.show()
    app.processEvents()
    QTest.keyClick(b, Qt.Key_Return)
    assert hits == [1] and 0 < Page.seen < 200
    app.processEvents()
    hits[:] = [1] * 5
    QTest.keyClick(b, Qt.Key_Enter)
    app.processEvents()
    QTest.keyClick(b, Qt.Key_Space)
    assert len(hits) == 7
    page.close()


# ------------------------------------------------------------------------------- thumbnails
def test_thumbnails_two_at_a_time_newest_first(app, tmp_path, monkeypatch):
    monkeypatch.setattr(store, "THUMBS", tmp_path / "thumbs")
    clips = [tmp_path / f"{i}.mp4" for i in range(8)]
    for c in clips:
        c.write_bytes(b"x")
    order, now, most, gate, lock = [], [0], [0], threading.Event(), threading.Lock()

    def slow(video):
        with lock:
            order.append(video.stem)
            now[0] += 1
            most[0] = max(most[0], now[0])
        gate.wait(5)
        time.sleep(0.02)
        with lock:
            now[0] -= 1
        return "" if video.stem == "3" else str(video) + ".jpg"
    monkeypatch.setattr(W, "_make_thumb", slow)
    hub, got = W.ThumbHub(), []
    for c in clips:
        hub.request(c, got.append)
    assert wait(lambda: len(order) == 2)
    hub.request(clips[4], got.append)  # scrolled back to it
    gate.set()
    assert wait(lambda: len(got) == 8)  # 6 other clips once, and clip 4 twice
    assert most[0] == 2 and set(order[:2]) == {"0", "1"} and order[2] == "4" and order[3:5] == ["7", "6"]
    hub.request(clips[3], got.append)  # couldn't be read: not tried again
    time.sleep(0.1)
    assert order.count("3") == 1 and "3" not in hub.waiting

    hub.set_paused(True)
    gate.clear()
    extra = tmp_path / "game.mp4"
    extra.write_bytes(b"x")
    hub.request(extra, got.append)
    time.sleep(0.1)
    assert "game" not in order
    gate.set()
    hub.set_paused(False)
    assert wait(lambda: len(got) == 9)
    assert wait(lambda: hub._workers == 0)  # it signs off just after handing over the last one


def test_one_picture_at_a_time_and_saving_it(app, tmp_path, monkeypatch):
    clip = tmp_path / "steps.mp4"  # picture n is an even grey of 16 + 3n, so its brightness says which one it is
    subprocess.run([E.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=black:s=1280x720:r=60:d=1,format=yuv420p,geq=lum='16+N*3':cb=128:cr=128",
                    "-c:v", "libx264", "-qp", "4", "-g", "30", "-bf", "3", str(clip)], check=True)
    p = W.Player()
    p.s = {"recorder": {"export_dir": str(tmp_path / "out")}}
    p.resize(700, 400)

    def shown() -> int:
        img = p.video.videoSink().videoFrame().toImage()
        return -1 if img.isNull() else round(img.pixelColor(9, 9).red() / (3 * 255 / 219))
    p.step(1)
    p.save_picture()  # nothing is loaded: nothing happens
    p.show()
    p.load(clip)
    assert wait(lambda: p.screen.currentIndex() == p.VIDEO and shown() >= 0)
    p.player.pause()
    p.player.setPosition(400)
    assert wait(lambda: p.player.position() == 400 and shown() in (23, 24))
    at = shown()
    for n in (1, 1, 1, -1, -1, -1, -1):
        p.step(n)
        at += n
        assert wait(lambda: shown() == at), (shown(), at)
    p.save_picture()
    p.snap_btn.click()  # a double click saves one
    assert wait(lambda: not p.saved_btn.isHidden())
    pics = list((tmp_path / "out").iterdir())
    assert len(pics) == 1 and pics[0].name == f"steps 0m{at / 60:05.2f}s.png"
    img = W.QPixmap(str(pics[0])).toImage()
    assert (img.width(), img.height()) == (1280, 720) and round(img.pixelColor(9, 9).red() / (3 * 255 / 219)) == at
    seen = []
    monkeypatch.setattr(W, "show_in_folder", seen.append)
    p.saved_btn.click()
    assert seen == pics
    monkeypatch.setattr(W.QMessageBox, "warning", lambda *a: seen.append(a[1]))
    p.s["recorder"]["export_dir"] = str(clip / "no")  # not a folder
    p.save_picture()
    assert wait(lambda: len(seen) == 2) and "Couldn't save" in seen[1] and p.snap_btn.isEnabled()
    p.release()


def test_a_volume_for_each_sound(app):
    s = W.SoundPicker(["all", "game", "discord", "mic"], title="Sound")
    assert s.volumes.isHidden() and s.sounds() is None
    s.vol_btn.click()
    s.vols[2].setValue(50)
    assert s.sounds() == [(1, 1.0), (2, 0.5), (3, 1.0)] and s.names() == []
    s.game_btn.click()
    assert s.sounds() == [1] and not s.vols[2].isEnabled()  # its volume doesn't matter when it's left out
    assert [c.text() for _, c in W.SoundPicker(["all", "game", "spotify", "music"]).boxes] == ["Game", "Spotify", "Spotify"]
    s.vols[1].setValue(0)
    assert s.sounds() == []
    s.vol_btn.click()  # hidden again: as recorded
    s.pick([])
    assert s.sounds() is None


def test_older_small_thumbnails_are_renewed_quietly(app, tmp_path, monkeypatch):
    monkeypatch.setattr(store, "THUMBS", tmp_path / "thumbs")
    big = tmp_path / "big.mp4"
    subprocess.run([E.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
                    "-t", "1", str(big)], check=True)
    tp = store.thumb_path(big)
    tp.parent.mkdir()

    def old():
        pm = W.QPixmap(320, 180)
        pm.fill(Qt.red)
        assert pm.save(str(tp), "JPG")
    old()
    hub, widths = W.ThumbHub(), []

    def cb(p):
        widths.append(W.QPixmap(p).width())
    hub.request(big, cb)
    assert widths == [320]  # something to look at right away
    assert wait(lambda: widths == [320, 480])
    hub.request(big, cb)
    time.sleep(0.1)
    app.processEvents()
    assert widths == [320, 480, 480] and hub._workers == 0  # and that was the last time
    old()
    hub.set_paused(True)  # in game: nothing is made
    hub.request(big, cb)
    time.sleep(0.1)
    app.processEvents()
    assert len(widths) == 3 and W.QPixmap(str(tp)).width() == 320
    hub.set_paused(False)
    assert wait(lambda: widths[3:] == [480])
    old()
    big.write_bytes(b"broken")  # can't be renewed: the old picture stays, and it isn't tried for ever
    hub.request(big, cb)
    assert wait(lambda: str(big) in hub.failed)
    hub.request(big, cb)
    assert widths[4:] == [320, 320] and W.QPixmap(str(tp)).width() == 320


def test_thumbnail_remembers_the_length(app, clip, tmp_path, monkeypatch):
    monkeypatch.setattr(store, "THUMBS", tmp_path / "thumbs")
    monkeypatch.setattr(W, "_lengths", {})
    hub, got = W.ThumbHub(), []
    hub.request(clip, got.append)
    assert wait(lambda: got) and abs(hub.length_of(clip) - 4) < 0.1
    assert not W.QPixmap(got[0]).isNull() and W.QPixmap(got[0]).width() == 320  # no bigger than the clip
    W._lengths.clear()  # as after a restart
    monkeypatch.setattr(W, "_make_thumb", lambda v: pytest.fail("opened the video again"))
    W.ThumbHub().request(clip, got.append)
    assert len(got) == 2 and abs(hub.length_of(clip) - 4) < 0.1


# ------------------------------------------------------------------------------- upload window (nothing is uploaded)
def test_after_an_upload_only_the_link_is_added(win, tmp_path, monkeypatch):
    from clipper.recorder import read_sidecar, write_sidecar
    monkeypatch.setattr(W.youtube, "connected_channel", lambda interactive=False: "Example")
    monkeypatch.setattr(W.youtube, "upload", lambda *a, **k: pytest.fail("uploaded"))
    p = tmp_path / "u.mp4"
    p.write_bytes(b"x")
    write_sidecar(p, {"kills": 3, "title": "New name"})
    d = W.UploadDialog(ClipItem(p, {"kills": 3, "title": "Old name"}), win.s, win)
    assert d.privacy.currentText() == "Private" and d.privacy.currentData() == "private"
    d._done("https://example.com/v")
    assert read_sidecar(p) == {"kills": 3, "title": "New name", "youtube_url": "https://example.com/v"}

    def full(*_a):
        raise OSError("disk full")
    monkeypatch.setattr(W, "write_sidecar", full)
    d = W.UploadDialog(ClipItem(p, {}), win.s, win)
    d._done("https://example.com/w")
    assert d.result.text().startswith("Uploaded.") and "couldn't save" in d.result.text()
    assert QApplication.clipboard().text() == "https://example.com/w" and d.go.text() == "Done"
    p.unlink()
    p.with_suffix(".json").unlink()
    d = W.UploadDialog(ClipItem(p, {}), win.s, win)
    d._done("https://example.com/x")
    assert "moved meanwhile" in d.result.text() and not p.with_suffix(".json").exists()


@pytest.fixture
def tube(monkeypatch):
    """YouTube, but only a stand-in: it waits for `go` between the parts it takes."""
    class Tube:
        url, error, parts, me = "https://example.com/v", None, 3, "Example"

        def __init__(self):
            self.go, self.signing, self.sent, self.asked = threading.Semaphore(0), threading.Event(), [], []

        def channel(self, interactive=False):
            self.asked.append(interactive)
            if interactive:
                self.signing.wait(10)
            return self.me

        def upload(self, path, title, desc, tags, privacy, progress):
            for n in range(1, self.parts + 1):
                self.go.acquire(timeout=10)
                if self.error:
                    raise self.error
                self.sent.append(n)
                progress(n / self.parts)
            return self.url
    t = Tube()
    monkeypatch.setattr(W.youtube, "connected_channel", t.channel)
    monkeypatch.setattr(W.youtube, "upload", t.upload)
    QApplication.clipboard().setText("mine")
    return t


def upload_window(win, tmp_path, tube):
    p = tmp_path / "up.mp4"
    p.write_bytes(b"x")
    d = W.UploadDialog(ClipItem(p, {}), win.s, win)
    d.show()
    assert wait(lambda: tube.asked and "Checking" not in d.channel.text())
    return d


def test_upload_window_stays_until_it_is_done(win, tmp_path, tube):
    d = upload_window(win, tmp_path, tube)
    QTest.mouseClick(d.go, Qt.LeftButton)
    assert common.working == 1  # quitting waits for it
    tube.go.release()
    assert wait(lambda: d.bar.value() == 33)
    QTest.keyClick(d, Qt.Key_Escape)
    d.close()  # the window's X
    assert d.isVisible() and "Still uploading" in d.result.text()
    tube.go.release(2)
    assert wait(lambda: d.go.text() == "Done") and common.working == 0
    assert QApplication.clipboard().text() == tube.url and d.cancel.text() == "Close"
    QTest.mouseClick(d.cancel, Qt.LeftButton)
    assert not d.isVisible()


def test_failed_upload_is_shown_and_can_be_tried_again(win, tmp_path, tube):
    tube.error = OSError("no <internet>")
    d = upload_window(win, tmp_path, tube)
    QTest.mouseClick(d.go, Qt.LeftButton)
    QTest.keyClick(d, Qt.Key_Escape)
    tube.go.release()
    assert wait(lambda: "no &lt;internet&gt;" in d.result.text())
    assert d.isVisible() and d.go.isEnabled() and common.working == 0
    tube.error = None
    QTest.mouseClick(d.go, Qt.LeftButton)
    tube.go.release(3)
    assert wait(lambda: d.go.text() == "Done") and common.working == 0
    d.close()


def test_upload_can_be_cancelled_between_two_parts(win, tmp_path, tube):
    d = upload_window(win, tmp_path, tube)
    QTest.mouseClick(d.go, Qt.LeftButton)
    tube.go.release()
    assert wait(lambda: d.bar.value() == 33)
    QTest.mouseClick(d.cancel, Qt.LeftButton)
    assert d.isVisible() and common.working == 1 and not d.cancel.isEnabled()
    tube.go.release()
    assert wait(lambda: "Nothing was uploaded" in d.result.text())
    assert tube.sent == [1, 2] and common.working == 0 and QApplication.clipboard().text() == "mine"
    QTest.mouseClick(d.go, Qt.LeftButton)  # again; this time Cancel comes too late, so you do get the link
    tube.go.release(2)
    assert wait(lambda: d.bar.value() == 66)
    QTest.mouseClick(d.cancel, Qt.LeftButton)
    tube.go.release()
    assert wait(lambda: d.go.text() == "Done") and tube.url in d.result.text() and common.working == 0
    d.close()


def test_cancel_does_not_wait_for_the_sign_in(win, tmp_path, tube):
    tube.me = None
    d = upload_window(win, tmp_path, tube)
    QTest.mouseClick(d.go, Qt.LeftButton)
    assert wait(lambda: tube.asked == [False, True]) and common.working == 1
    QTest.mouseClick(d.cancel, Qt.LeftButton)
    assert "Nothing was uploaded" in d.result.text() and common.working == 0
    QTest.keyClick(d, Qt.Key_Escape)
    assert not d.isVisible()
    tube.signing.set()  # you sign in after all
    tube.go.release(3)
    wait(lambda: False, .3)
    assert not tube.sent and QApplication.clipboard().text() == "mine"


def test_windows_opened_with_exec_are_let_go(win, tmp_path, tube, clip):
    from clipper import controls as K
    item = ClipItem(clip, {})

    def left():
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        return win.findChildren(W.QDialog)
    for show in (lambda: W.UploadDialog(item, win.s, win).exec(), lambda: W.ExportDialog(item, win.s, parent=win).exec(),
                 lambda: K.confirm(win, "Stop?", "It's lost.", "Stop")):
        QTimer.singleShot(50, lambda: QTest.keyClick(QApplication.activeModalWidget(), Qt.Key_Escape))
        assert not show() and not left()
    QTimer.singleShot(50, lambda: QTest.keyClick(QApplication.activeModalWidget(), Qt.Key_Return))
    assert K.confirm(win, "Stop?", "It's lost.", "Stop") and not left()


# ------------------------------------------------------------------------------- starting at the action
@pytest.fixture(scope="module")
def ten(tmp_path_factory):
    d = tmp_path_factory.mktemp("ten")
    return make(d / "a.mp4", 10, 1), make(d / "b.mp4", 10, 1)


@pytest.fixture
def plays(app, tmp_path, monkeypatch):
    """Plays a clip for real. Returns the first pictures you see, in seconds."""
    monkeypatch.setattr(store, "THUMBS", tmp_path / "thumbs")
    p = W.Player()
    p.resize(700, 500)
    p.show()
    seen = []

    def came(frame):
        if p.screen.currentIndex() == p.VIDEO and frame.isValid():
            seen.append(frame.startTime() / 1e6)
    p.video.videoSink().videoFrameChanged.connect(came)

    def play(path, *a, **k):
        seen.clear()
        p.load(path, *a, **k)
        assert wait(lambda: len(seen) > 3), "nothing plays"
        return list(seen)
    play.p, play.seen = p, seen
    yield play
    p.release()
    p.close()


def test_clips_start_at_the_action(plays, ten):
    a, b = ten
    p, kill = plays.p, [{"t_from_end": -3.0}, {"t_from_end": -1.0}]
    first = plays(a, markers=kill)  # the first kill is at 7 s
    assert 3.8 < min(first) and first[0] < 4.5, first  # and nothing of the start flashes by
    first = plays(b, markers=[{"t_from_end": -5.0}])  # another clip, just as long
    assert 1.8 < min(first) and first[0] < 2.5, first
    first = plays(b, markers=[{"t_from_end": -5.0}])  # the same one again
    assert 1.8 < min(first) and first[0] < 2.5 and p.slider.max > 9000, first
    p.release()
    assert 3.8 < min(plays(a, markers=kill))  # as after a game
    assert plays(b)[0] < .5  # no kills to start at
    p.start_at_action = False
    assert plays(a, markers=kill)[0] < .5


def test_start_at_the_action_leaves_trim_loop_and_pause_alone(plays, ten):
    a, b = ten
    p, kill = plays.p, [{"t_from_end": -3.0}]
    first = plays(a, markers=kill, trim=(1.0, 2.0))  # put back when you return to a clip you had trimmed
    assert .8 < min(first) and first[0] < 1.5, first
    assert p.trim_seconds() == (1.0, 2.0)
    plays.seen.clear()
    assert wait(lambda: len(plays.seen) > 40) and max(plays.seen) < 2.3  # it goes round inside the trim
    plays(b, markers=kill)
    p.seek(5000)
    plays.seen.clear()
    assert wait(lambda: any(s > 9 for s in plays.seen)) and wait(lambda: 3.8 < plays.seen[-1] < 5)  # round again
    p.to_start()
    assert wait(lambda: plays.seen[-1] < 1)  # Home still goes to the real start
    p.release()
    p.load(a, autoplay=False, markers=kill)
    assert wait(lambda: p.slider.max > 9000)
    wait(lambda: False, .3)
    assert p.screen.currentIndex() == p.POSTER and p.play_btn.toolTip().startswith("Play")
    plays.seen.clear()
    QTest.mouseClick(p.play_btn, Qt.LeftButton)
    assert wait(lambda: len(plays.seen) > 3) and 3.8 < min(plays.seen) < 4.5
    p.toggle()
    at = p.player.position()
    wait(lambda: False, .3)
    assert p.player.position() == at


def test_the_tests_themselves_are_silent(app):
    """Someone may be wearing headphones (conftest.py)."""
    from PySide6.QtMultimedia import QAudioOutput

    from clipper import montage_page, widgets
    for made in (widgets.Player().audio, montage_page.audio_output()):
        made.setMuted(False)
        assert QAudioOutput.isMuted(made) and not made.isMuted()
    root = Path(widgets.__file__).parent
    users = {f.name for f in root.rglob("*.py") if "audio_output()" in f.read_text(encoding="utf-8")}
    assert users == {"audioout.py", "widgets.py", "montage_page.py"}  # a new one has to be silenced as well


def test_a_stopping_video_never_waits_for_python(app):
    """Else it can freeze the app (audioout.py)."""
    import gc

    import shiboken6
    from PySide6.QtMultimedia import QMediaPlayer

    from clipper.audioout import audio_output
    for _ in range(20):
        player, a, heard = QMediaPlayer(), audio_output(), []
        a.mutedChanged.connect(heard.append)
        player.setAudioOutput(a)
        a.setMuted(True)
        a.setVolume(.25)
        assert heard == [True] and abs(a.volume() - .25) < .01
        assert not shiboken6.createdByPython(a)
        del player
        gc.collect()
        assert a.isMuted()
