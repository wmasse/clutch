"""Saved clips: rename, trim, delete and pick a sound, all in the main window's Library page."""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import send2trash  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from clipper import editing as E, store  # noqa: E402
from clipper.recorder import AUDIO_TRACKS, read_sidecar  # noqa: E402

HZ = [300, 700, 1500, 3000, 6000]


def make(path: Path, secs: int = 4) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [E.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30"]
    for hz in HZ:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=48000"]
    cmd += ["-map", "0:v"] + [a for i in range(1, 6) for a in ("-map", f"{i}:a")]
    subprocess.run([*cmd, "-t", str(secs), "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", str(path)], check=True)
    path.with_suffix(".json").write_text(json.dumps({
        "label": "Triple", "kills": 3, "headshots": 1, "audio_tracks": AUDIO_TRACKS,
        "markers": [{"t_from_end": -3.5, "hs": False}, {"t_from_end": -1.0, "hs": True}]}))
    return path


def heard(path: Path, track: int = 0) -> list[int]:
    out = []
    for hz in HZ:
        r = subprocess.run([E.ffmpeg_exe(), "-hide_banner", "-i", str(path), "-map", f"0:a:{track}", "-af",
                            f"bandpass=f={hz}:w=60,volumedetect", "-f", "null", "-"], capture_output=True, text=True)
        if float(re.search(r"mean_volume: ([-\d.]+)", r.stderr)[1]) > -35:
            out.append(hz)
    return out


@pytest.fixture(scope="module")
def tracks(tmp_path_factory):
    return make(tmp_path_factory.mktemp("t") / "src.mp4")


def test_exports_keep_only_the_chosen_sound(tracks, tmp_path):
    assert heard(E.with_sound(tracks, tmp_path / "g.mp4", [1])) == [700]
    assert heard(E.with_sound(tracks, tmp_path / "two.mp4", [1, 3])) == [700, 3000]
    assert heard(E.export_trim(tracks, tmp_path / "t.mp4", 0, 2)) == [300]  # default: the full mix
    assert heard(E.export_trim(tracks, tmp_path / "t2.mp4", 0, 2, sounds=[2])) == [1500]
    assert heard(E.export_discord(tracks, tmp_path / "d.mp4", sounds=[1, 2])) == [700, 1500]
    for mode in ("crop", "fit"):
        assert heard(E.export_vertical(tracks, tmp_path / f"{mode}.mp4", 0, 1, mode, sounds=[4])) == [6000]
    assert not E.probe(E.with_sound(tracks, tmp_path / "s.mp4", [])).has_audio
    assert heard(E.export_montage([tracks, tracks], tmp_path / "m.mp4", height=180)) == [300]


def test_trimming_keeps_every_track(tracks, tmp_path):
    out = E.export_trim(tracks, tmp_path / "t.mp4", 1, 3, all_tracks=True)
    assert E.probe(out).audio_streams == 5 and heard(out, 3) == [3000]


@pytest.fixture
def win(tmp_path, monkeypatch):
    from clipper import gui, library, settings as S, stats, winutil
    app = QApplication.instance() or QApplication([])
    gui.T.Fonts.init()
    monkeypatch.setattr(store, "THUMBS", tmp_path / "thumbs")
    monkeypatch.setattr(stats, "STATS_PATH", tmp_path / "stats.json", raising=False)
    monkeypatch.setattr(library, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(winutil, "foreground_process_name", lambda: "")
    monkeypatch.setattr(send2trash, "send2trash", lambda p: os.unlink(p))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: pytest.fail(str(a[2:])))
    import copy
    s = copy.deepcopy(S.DEFAULTS)
    s["recorder"].update(review_dir=str(tmp_path / "Review"), save_dir=str(tmp_path / "Saved"), backend="none")
    s["general"]["setup_done"] = True
    monkeypatch.setattr(gui, "load_settings", lambda: s)
    monkeypatch.setattr(gui.MainWindow, "start_runner", lambda self: None)
    monkeypatch.setattr(gui.MainWindow, "register_hotkeys", lambda self: None)
    for n in ("one", "two"):
        make(tmp_path / "Saved" / "Hanzo" / f"{n}.mp4")
    w = gui.MainWindow()
    w.resize(1300, 850)
    w.show()
    w._go(1)
    yield w
    w._quitting = True
    w.close()
    app.processEvents()


def wait(cond, secs=8):
    end = time.time() + secs
    while time.time() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_library_flow(win):
    lib = win.library
    assert lib.currentIndex() == 0
    lib.open_hero("Hanzo")
    assert lib.grid.list.count() == 2 and lib.grid.title.text() == "HANZO"
    lib.grid.watch(lib.grid.list.item(0))
    page = lib.clip
    assert lib.currentIndex() == 2 and len(QApplication.topLevelWidgets()) >= 1 and page.window() is win
    slider = page.player.slider
    assert wait(lambda: len(slider.markers) == 2)  # kill + headshot markers show on saved clips
    assert [hs for _, hs in slider.markers] == [False, True]
    assert [page.player.sound.itemText(i) for i in range(5)] == ["All sound", "Game", "Discord", "Mic", "Spotify"]
    page.player.sound.setCurrentIndex(2)
    assert wait(lambda: page.player.player.activeAudioTrack() == 2)

    page.name.setText("Dragon: 4k!?")
    page.rename()
    it = page.current()
    assert it.title == "Dragon: 4k!?" and it.path.name == "Dragon 4k.mp4" and it.path.exists()
    assert read_sidecar(it.path)["kills"] == 3
    assert len(list(it.path.parent.glob("*.json"))) == 2

    assert wait(lambda: slider.max > 3000)
    slider.set_trim(1500, 3500)
    assert page.save_trim.isEnabled()
    page.do_trim()
    assert abs(E.probe(page.current().path).duration - 2) < 0.2
    assert [m["hs"] for m in page.current().meta["markers"]] == [True]
    assert E.probe(page.current().path).audio_streams == 5

    page.toggle_fullscreen()
    assert win.isFullScreen() and not win.side.isVisible() and not page.head.isVisible()
    page.escape()
    assert not win.isFullScreen() and win.side.isVisible() and page.head.isVisible()

    page.hero.setCurrentText("Genji")
    page.retag()
    assert page.current().path.parent.name == "Genji" and page.current().title == "Dragon: 4k!?"
    page.delete()
    assert len(page.items) == 1 and lib.currentIndex() == 2
    page.delete()
    assert lib.currentIndex() == 1 and lib.grid.list.count() == 0 and not lib.grid.empty.isHidden()


def test_reset_only_clears_the_session_counters(win):
    for kind in ("kill", "kill", "headshot"):
        win.on_event(kind, {})
    win.stat_lbls["clips"].setText("4")
    assert [win.stat_lbls[k].text() for k in ("kills", "headshots")] == ["2", "1"]
    saved = win.stats.total("kills"), win.stats.total("headshots")
    win.reset_btn.click()
    assert [win.stat_lbls[k].text() for k in ("kills", "headshots", "clips")] == ["0", "0", "4"]
    assert (win.stats.total("kills"), win.stats.total("headshots")) == saved != (0, 0)  # all-time totals stay
    win.on_event("kill", {})
    assert win.stat_lbls["kills"].text() == "1"


def test_rename_never_overwrites_another_clip(win):
    a, b = win.store.saved_clips()
    new = win.store.rename(a, b.path.stem)
    assert new.exists() and b.path.exists() and new != b.path
