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
    from clipper import library
    lib = win.library
    assert lib.currentIndex() == library.CLIPS and lib.grid.list.count() == 2  # opens on the clips, not the heroes
    lib.open_hero("Hanzo")
    assert lib.grid.list.count() == 2 and lib.grid.title.text() == "HANZO"
    lib.grid.watch(0)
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


# ---- finding clips
def add(win, name, hero="Hanzo", days_ago=0.0, **meta):
    """A clip that's only a name and its details: nothing here plays it."""
    from datetime import datetime, timedelta
    p = Path(win.s["recorder"]["save_dir"]) / hero / f"{name}.mp4"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x")
    when = datetime.now() - timedelta(days=days_ago)
    p.with_suffix(".json").write_text(json.dumps({"title": name, "hero": hero, "kills": 3,
                                                  "captured_at": when.isoformat(), **meta}))
    return p


@pytest.fixture
def lib(win):
    for c in win.store.saved_clips():
        c.path.with_suffix(".json").unlink()
        c.path.unlink()
    add(win, "alpha", "Hanzo", 0, ult_kills=1, score=1)
    add(win, "bravo", "Lúcio", 3, kills=5, fav=True, score=9)
    add(win, "charlie", "Ana", 12, youtube_url="x", montages=["Midnight Drive"])
    add(win, "delta", "Hanzo", 60, env_kills=1, kills=4, headshots=2)
    win.library.reload()
    return win.library


def names(lib):
    return [c.title for c in lib.grid.shown()]


def search(lib, text):
    lib.grid.search.setText(text)
    lib.grid._fill()
    return names(lib)


def test_search_looks_at_names_heroes_dates_and_tags(lib):
    from datetime import datetime, timedelta
    assert names(lib) == ["alpha", "bravo", "charlie", "delta"]  # by the clip's own date
    for text, want in (("lucio", ["bravo"]), ("LÚC", ["bravo"]), ("ultimate", ["alpha"]), ("5 kills", ["bravo"]),
                       ("hanzo environ", ["delta"]), ("youtube", ["charlie"]), ("midnight", ["charlie"]),
                       ("fav", ["bravo"]), ("today", ["alpha"]), ("headshot", ["delta"]), ("lph", ["alpha"]),
                       ("zzz", [])):
        assert search(lib, text) == want, text
    old = datetime.now() - timedelta(days=60)
    assert "delta" in search(lib, f"{old:%B} {old.day}")
    lib.grid.search.setText("alpha")  # waits until you stop typing
    assert "alpha" not in names(lib) or len(names(lib)) != 1
    assert wait(lambda: names(lib) == ["alpha"], 2)


def test_filters_sorting_and_clear(lib):
    g = lib.grid
    assert g.clear_btn.isHidden()
    for text, want in (("Today", ["alpha"]), ("Last 7 days", ["alpha", "bravo"]),
                       ("Last 30 days", ["alpha", "bravo", "charlie"]),
                       ("Any time", ["alpha", "bravo", "charlie", "delta"])):
        g.days.setCurrentText(text)
        assert names(lib) == want
    g.sort.setCurrentText("Best plays")
    assert names(lib)[0] == "bravo"
    g.sort.setCurrentText("Oldest")
    assert names(lib) == ["delta", "charlie", "bravo", "alpha"]
    g.sort.setCurrentText("Newest")
    g.heroes.setCurrentText("Support")
    assert names(lib) == ["bravo", "charlie"]
    g.heroes.setCurrentText("Hanzo")
    assert names(lib) == ["alpha", "delta"] and g.title.text() == "HANZO" and not g.teach_btn.isHidden()
    g.fav_only.setChecked(True)
    assert names(lib) == [] and not g.empty.isHidden() and "Hanzo, favorites" in g.empty.text.text()
    g.clear_btn.click()
    assert len(names(lib)) == 4 and g.clear_btn.isHidden() and g.empty.isHidden() and g.title.text() == "LIBRARY"


def test_ctrl_f_brings_the_search_box_out(lib, win):
    lib.grid.list.set_current_row(1)
    assert lib.grid.bars.currentIndex() == 1  # the selection's buttons cover it
    win.search()
    assert lib.grid.bars.currentIndex() == 0 and not lib.grid.selected()
    lib.show_deleted()
    win.search()
    assert lib.currentIndex() == 1 and lib.grid.bars.currentIndex() == 0


def test_coming_back_from_a_clip_keeps_your_place(lib, win):
    for i in range(80):
        add(win, f"n{i:02}", "Genji", 1 + i / 100)
    lib.reload()
    lib.grid.list.set_current_row(60)
    QApplication.processEvents()
    at = lib.grid.list.verticalScrollBar().value()
    assert at > 0
    lib.grid.watch(60)
    lib.clip.close_clip()
    QApplication.processEvents()
    assert lib.grid.list.verticalScrollBar().value() == at and lib.grid.list.selected_rows() == [60]
    lib.grid.watch(60)
    lib.clip.step(1)
    lib.clip.close_clip()
    assert lib.grid.list.selected_rows() == [61]  # the one you watched last


# ---- several clips at once
def test_actions_on_a_selection(lib, win, monkeypatch):
    from clipper import library
    g = lib.grid
    pick = lambda *rows: g.list.select_paths([g.list.item(r).path for r in rows], emit=True)
    pick(0)
    assert g.bars.currentIndex() == 1 and g.copy_btn.isEnabled() and not g.montage_btn.isEnabled()
    pick(0, 1)
    assert not g.copy_btn.isEnabled() and g.montage_btn.isEnabled() and g.picked.text() == "2 selected"
    g.fav_btn.click()  # one of them already is: both are now
    assert [bool(read_sidecar(c.path).get("fav")) for c in g.shown()] == [True, True, False, False]
    assert g.list.selected_rows() == [0, 1] and g.fav_btn.text() == "Unfavorite"
    used = []
    monkeypatch.setattr(win.montage_page, "use_clips", used.extend)
    g.use_btn.click()
    assert used == g.list.selected_paths()

    asked = []
    monkeypatch.setattr(library, "confirm", lambda *a, **k: asked.append(a) or False)
    g.delete_selected()
    assert len(asked) == 1 and len(g.shown()) == 4
    monkeypatch.setattr(library, "confirm", lambda *a, **k: asked.append(a) or True)
    g.delete_selected()
    assert names(lib) == ["charlie", "delta"] and g.bars.currentIndex() == 0
    pick(0)
    g.delete_selected()  # one clip: no question
    assert len(asked) == 2 and names(lib) == ["delta"] and len(win.store.binned_clips()) == 3
    assert win.undo_delete() and wait(lambda: len(names(lib)) == 2, 2)
    assert win.undo_delete()  # the two that were deleted together come back together
    assert wait(lambda: len(names(lib)) == 4, 2)


def test_a_clip_in_a_montage_being_made_stays(lib, win, monkeypatch):
    from clipper import library
    said = []
    monkeypatch.setattr(library, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: said.append(a[2]))
    keep = lib.grid.shown()[1]
    win.store.in_montage = {keep.path}
    lib.grid._delete(lib.grid.shown()[:3])
    assert [c.path for c in lib.grid.shown()][0] == keep.path and len(names(lib)) == 2
    assert said and "montage" in said[0]


def test_recently_deleted(lib, win):
    from clipper import library
    d = lib.deleted
    lib.show_deleted()
    assert lib.currentIndex() == library.DELETED and not d.empty.isHidden() and d.restore_btn.isHidden()
    lib.show_clips()
    lib.grid._delete([lib.grid.shown()[0]])
    lib.grid._delete([lib.grid.shown()[0]])
    lib.show_deleted()
    assert d.list.count() == 2 and not d.restore_btn.isEnabled() and "7 days" in d.header.sub.text()
    card = d.list.clips.card(0)
    assert card.tag == "7 days left" and card.note[1].startswith("Deleted today")
    d.list.selectAll()
    assert d.restore_btn.text() == "Restore 2"
    d.restore_btn.click()
    assert d.list.count() == 0 and win.store.binned_clips() == []
    lib.home()
    assert lib.currentIndex() == library.CLIPS and len(names(lib)) == 4


# ---- heroes
def test_heroes_with_clips_come_first(lib, win, monkeypatch):
    from clipper import library
    monkeypatch.setattr(library.LibraryPage, "teach_again", lambda self: {"Genji"})
    clips, heroes = (w.findChild(library.Segmented) for w in (lib.grid, lib.heroes))
    assert (clips.index(), heroes.index()) == (0, 1)
    clips.group.button(1).click()
    assert lib.currentIndex() == library.HEROES and (clips.index(), heroes.index()) == (0, 1)
    shown = lambda: [t.hero for t in lib.heroes.scroll.widget().findChildren(library.HeroTile)]
    assert shown() == ["Hanzo", "Ana", "Lúcio", "Genji"]  # Genji has no clips, but needs teaching again
    lib.heroes.more.click()
    assert wait(lambda: len(shown()) > 30, 2)
    lib.open_hero("Genji")
    assert lib.grid.teach_btn.text() == "Teach again" and "No Genji clips yet" == lib.grid.empty.title.text()
    lib.show_clips()
    assert lib.grid.hero is None and len(names(lib)) == 4


# ---- one clip's page
def test_clip_page_keys(win):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    lib = win.library
    lib.grid.watch(0)
    page, slider = lib.clip, lib.clip.player.slider
    assert wait(lambda: slider.max > 3000 and len(slider.markers) == 2)
    page.setFocus()
    key = lambda k: (QTest.keyClick(page, k), QApplication.processEvents())
    key(Qt.Key_A)
    assert slider.has_trim()
    key(Qt.Key_Escape)
    assert not slider.has_trim() and lib.currentIndex() == 2
    key(Qt.Key_B)
    assert read_sidecar(page.current().path)["fav"] and page.fav.text() == "Unfavorite"
    first = page.current().path
    key(Qt.Key_X)  # only in Review
    assert first.exists() and len(page.items) == 2
    key(Qt.Key_Down)
    assert page.i == 1
    page.name.setFocus()
    page.name.setText("")
    QTest.keyClicks(page.name, "bad idea")
    assert page.name.text() == "bad idea" and page.i == 1  # letters only type here
    QTest.keyClick(page.name, Qt.Key_Return)
    assert page.current().title == "bad idea"
    page.fav.setFocus(Qt.TabFocusReason)
    playing = page.player.player.playbackState()
    before = bool(page.current().meta.get("fav"))
    QTest.keyClick(page.fav, Qt.Key_Space)
    assert bool(page.current().meta.get("fav")) != before and page.player.player.playbackState() == playing
    page.setFocus()
    key(Qt.Key_Delete)
    assert len(page.items) == 1 and len(win.store.binned_clips()) == 1


def test_filtering_300_clips_is_quick(lib, win):
    for i in range(300):
        add(win, f"n{i:03}", "Genji" if i % 2 else "Ana", i / 10)
    lib.reload()
    best = 9.0
    for text in ("genji", "", "dec", "genji 3 kills", ""):
        t = time.perf_counter()
        search(lib, text)
        best = min(best, time.perf_counter() - t)
        print(text, round((time.perf_counter() - t) * 1000, 1), "ms")
    assert best < 0.05
