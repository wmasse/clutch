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
    monkeypatch.setattr(S, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(S, "SETTINGS_PATH", tmp_path / "data" / "settings.json")
    monkeypatch.setattr(S, "CALIBRATION_PATH", tmp_path / "data" / "calibration.json")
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
    assert not g.copy_btn.isEnabled() and g.montage_btn.isEnabled() and g.picked.text() == "2 selected · 1 MB"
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


# ---- tags and a note
def saved(path, key):
    return read_sidecar(path).get(key)


def test_note_and_tags_are_never_lost(win, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    lib, page = win.library, win.library.clip
    lib.grid.watch(0)
    d, first = page.details, page.current().path
    before = read_sidecar(first)
    d.new.setFocus()
    QTest.keyClicks(d.new, "#Clutch,1v3 bad idea")  # letters only type here; a comma ends a tag
    assert d.tags == ["Clutch"] and page.i == 0 and len(page.items) == 2
    QTest.keyClick(d.new, Qt.Key_Return)
    assert saved(first, "tags") == ["Clutch", "1v3 bad idea"]
    QTest.keyClicks(d.new, "half typed")
    d.note.setPlainText("Replay code 7KX2QM")
    page.step(1)  # another clip
    second = page.current().path
    assert second != first and d.tags == [] and d.note.toPlainText() == "" and d.new.text() == ""
    after = read_sidecar(first)
    assert after["note"] == "Replay code 7KX2QM" and after["tags"] == ["Clutch", "1v3 bad idea", "half typed"]
    assert {k: after[k] for k in before} == before  # nothing else changed
    d.note.setPlainText("two")
    win.set_gaming(True)  # into the game
    assert saved(second, "note") == "two"
    win.set_gaming(False)
    d.note.setPlainText("three")
    page.close_clip()  # back to the clips
    assert saved(second, "note") == "three"
    lib.grid.watch(1)
    d.note.setPlainText("four")
    win._go(3)  # another page
    assert saved(second, "note") == "four"
    win._go(1)
    d.note.setPlainText("five")
    page.name.setText("renamed")
    page.rename()
    renamed = page.current().path
    assert renamed.stem == "renamed" and saved(renamed, "note") == "five" and d.note.toPlainText() == "five"
    d.note.setPlainText("six")
    page.delete()
    assert saved(win.undo_delete(), "note") == "six"


def test_note_saves_itself_and_keeps_newer_details(win):
    page = win.library.clip
    win.library.grid.watch(0)
    p = page.current().path
    p.with_suffix(".json").write_text(json.dumps({**read_sidecar(p), "duration": 4.0, "montages": ["New"]}))
    page.details.note.setPlainText("x" * 500)
    assert wait(lambda: saved(p, "note") == "x" * 400, 3)
    page.toggle_fav()
    assert saved(p, "duration") == 4.0 and saved(p, "montages") == ["New"] and saved(p, "fav")
    page.details.note.setPlainText("")
    page.details.save()
    assert "note" not in read_sidecar(p)


def test_a_note_that_cant_be_saved_stays(win, monkeypatch):
    from clipper import library
    page, asked = win.library.clip, []
    win.library.grid.watch(0)
    monkeypatch.setattr(library, "save_details", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "Disk full")))
    monkeypatch.setattr(library, "confirm", lambda *a, **k: asked.append(a) and False)
    page.details.note.setPlainText("keep me")
    page.step(1)
    assert page.i == 0 and page.details.note.toPlainText() == "keep me" and "Disk full" in asked[0][2]
    page.toggle_fav()  # says so, and doesn't pretend
    assert page.fav.text() == "Favorite"
    page.details.note.setPlainText("")


def test_tag_field_keys_and_suggestions(win):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    lib, page = win.library, win.library.clip
    lib.grid.set_tag([lib.grid.shown()[1]], "Clutch, funny", True)
    lib.grid.watch(0)
    d = page.details
    assert sorted(d.found.model().stringList()) == ["Clutch", "funny"]
    d.new.setFocus()
    QTest.keyClicks(d.new, "clutch")
    QTest.keyClick(d.new, Qt.Key_Return)
    assert d.tags == ["Clutch"] and d.found.model().stringList() == ["funny"]  # spelled as before, not suggested again
    d._picked("funny")
    QApplication.processEvents()
    assert d.tags == ["Clutch", "funny"] and d.new.text() == ""
    d._remove("Clutch")
    QApplication.processEvents()
    assert saved(page.current().path, "tags") == ["funny"]
    d._add(", ".join(f"t{i}" for i in range(30)))
    assert len(d.tags) == 12
    d.note.setFocus()
    QTest.keyClick(d.note, Qt.Key_Escape)  # out of the field, not out of the clip
    assert lib.currentIndex() == 2 and not d.note.hasFocus()


def test_details_can_be_sized_before_a_clip_is_shown(win):
    """An error in resizeEvent made every event filter after it fail inside the next one, until Python crashed."""
    from clipper.library import Details
    errors, was = [], sys.excepthook
    sys.excepthook = lambda *a: errors.append(a)
    try:
        d = Details(win.library, win.library.clip)
        d.resize(264, 300)
        d.show()
        QApplication.processEvents()
        d.hide()
    finally:
        sys.excepthook = was
    assert not errors


def test_broken_tags_and_notes_do_no_harm(lib, win):
    add(win, "odd", "Ana", 0, tags="clutch", note=5)
    add(win, "odder", "Ana", 0, tags=[1, None, "ok"], note=["x"])
    lib.reload()
    assert search(lib, "ok") == ["odder"] and lib.grid.tag.count() == 2
    lib.grid.watch(0)
    assert lib.clip.details.tags == ["ok"] and lib.clip.details.note.toPlainText() == ""


def test_search_and_filter_by_tag(lib, win):
    g = lib.grid
    assert g.tag.isHidden()  # no tags, no filter
    g.set_tag([g.shown()[0], g.shown()[2]], "Clutch", True)
    lib.grid.watch(1)
    lib.clip.details.note.setPlainText("Best 1v3, code 7KX2QM")
    lib.clip.close_clip()
    assert not g.tag.isHidden() and [g.tag.itemText(i) for i in range(g.tag.count())] == ["Any tag", "Clutch"]
    for text, want in (("clutch", ["alpha", "charlie"]), ("#clu", ["alpha", "charlie"]), ("7kx2", ["bravo"]),
                       ("#", ["alpha", "bravo", "charlie", "delta"])):
        assert search(lib, text) == want, text
    g.clear_filters()
    g.tag.setCurrentText("Clutch")
    assert names(lib) == ["alpha", "charlie"] and not g.clear_btn.isHidden()
    g.set_tag(g.shown(), "clutch", False)  # the last ones: the filter goes, and everything is back
    assert g.tag.isHidden() and len(names(lib)) == 4 and g.clear_btn.isHidden()
    assert "tags" not in read_sidecar(g.shown()[0].path)


def test_tagging_a_selection(lib, win, monkeypatch):
    from clipper import library
    g = lib.grid
    g.list.select_paths([c.path for c in g.shown()[:3]], emit=True)
    g.set_tag(g.selected()[:1], "Clutch", True)
    menu = g.tag_menu(g.selected())
    tag = menu.actions()[-1]
    assert tag.text() == "Clutch  (1 of 3)" and not tag.isChecked()
    tag.trigger()
    assert [library.tags_of(c) for c in g.shown()] == [["Clutch"]] * 3 + [[]] and len(g.selected()) == 3
    menu = g.tag_menu(g.selected())
    assert menu.actions()[-1].isChecked()
    menu.actions()[-1].trigger()
    assert not lib.tags() and len(g.selected()) == 3
    monkeypatch.setattr(library.QInputDialog, "getText", lambda *a, **k: ("a & b, two", True))
    g._new_tag(g.selected())
    assert lib.tags() == {"a & b": 3, "two": 3}


# ---- storage
def test_storage_suggests_and_only_selects(lib, win):
    from clipper import library
    for i in range(14):
        p = add(win, f"m{i:02}", "Genji", 20 + i, montages=["X"], fav=i == 13)
        p.write_bytes(b"x" * (1000 + i * 1000))
    lib.reload()
    before = lib.grid.sort.currentText()
    lib.show_storage()
    s = lib.storage
    bars = s.findChildren(library.HeroBar)
    assert bars[0].hero == "Genji" and bars[0].clips == 14 and bars[0].share == 1
    biggest, oldest = (items for _b, items in s.picks)
    assert [c.title for c in biggest] == [f"m{i:02}" for i in range(12, 2, -1)]  # not the favorite
    assert [c.title for c in oldest] == [f"m{i:02}" for i in range(12, 2, -1)]
    s.picks[0][0].click()
    assert lib.currentIndex() == library.CLIPS and {c.title for c in lib.grid.selected()} == {c.title for c in biggest}
    assert len(win.store.saved_clips()) == 18 and not win.store.binned_clips()  # nothing deleted
    lib.grid.clear_filters()
    assert lib.grid.sort.currentText() == before and len(names(lib)) == 18
    lib.show_storage()
    s.findChildren(library.HeroBar)[0].click()
    assert lib.grid.hero == "Genji"


def test_storage_with_few_clips(lib, win):
    lib.show_storage()
    assert [len(items) for _b, items in lib.storage.picks] == [1]  # charlie, by name
    for c in list(lib.clips()):
        c.path.unlink()
    lib.refresh()
    assert not lib.storage.picks


def test_sizes_in_words():
    from clipper.library import space
    mb = 1024 ** 2
    assert [space(n) for n in (0, 5, 702 * mb, 1012 * mb, 5.1 * 1024 * mb, 412 * 1024 * mb, 1.8 * 1024 ** 2 * mb)] == [
        "0 MB", "1 MB", "702 MB", "1.0 GB", "5.1 GB", "412 GB", "1.8 TB"]


def test_a_missing_drive_is_the_reason(lib, win, monkeypatch):
    for c in list(lib.clips()):
        c.path.unlink()
    lib.reload()
    assert lib.grid.empty.title.text() == "No clips yet"
    monkeypatch.setattr(win.store, "offline", lambda: "Drive E: isn't connected.")
    lib.reload()
    assert "Drive E:" in lib.grid.empty.text.text() and lib.grid.empty.title.text() != "No clips yet"
    lib.show_deleted()
    assert "Drive E:" in lib.deleted.empty.text.text()
    lib.show_heroes()
    assert "Drive E:" in lib.heroes.header.sub.text()


def test_joining_survives_a_locked_details_file(lib, win, monkeypatch):
    from clipper import editing, library, recorder
    said = []
    monkeypatch.setattr(library, "run_with_progress", lambda _p, _t, fn: None)
    monkeypatch.setattr(editing, "export_montage", lambda *a, **k: None)
    monkeypatch.setattr(library.widgets, "show_in_folder", lambda *a: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: said.append(a[2]))
    real = recorder.set_montages

    def locked(path, names):
        if path.stem == "alpha":
            raise OSError(28, "Disk full")
        return real(path, names)
    monkeypatch.setattr(recorder, "set_montages", locked)
    lib.grid.list.select_paths([c.path for c in lib.grid.shown()[:2]], emit=True)
    lib.grid.montage()
    assert len(said) == 1 and "alpha" in said[0] and "ready" in said[0]
    assert [bool(c.montages) for c in lib.grid.shown()] == [False, True, True, False]


# ---- real keys, sent to the window like the keyboard's
def press(win, k, mod=None, held=0):
    """held: how many times the key repeats before it's let go."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    to, mod = (QApplication.activeModalWidget() or win).windowHandle(), mod or Qt.NoModifier
    text = chr(k.value).lower() if 32 <= k.value < 127 else ""
    for i in range(held + 1):
        QTest.simulateEvent(to, True, k, mod, text, i > 0, 0)
        QApplication.processEvents()
    QTest.simulateEvent(to, False, k, mod, text, False, 0)
    QApplication.processEvents()


@pytest.fixture
def clip(win, monkeypatch):
    """The first of two saved clips, open, with the keyboard."""
    monkeypatch.setattr(win.toast, "pop", lambda *a: None)
    win.activateWindow()
    win.library.grid.watch(0)
    page = win.library.clip
    assert wait(lambda: page.player.slider.max > 3000 and QApplication.activeWindow() is win)
    page.setFocus()
    return page


def test_library_shows_clips_that_montage_read_first(win):
    from PySide6.QtCore import Qt
    win.activateWindow()
    assert wait(win.isActiveWindow) and len(names(win.library)) == 2
    win._go(2)
    add(win, "kept")
    win.library.dirty = True
    win.library.clips()  # Montage lists them, and nothing looks changed any more
    press(win, Qt.Key_2, Qt.ControlModifier)
    assert win.pages.currentWidget() is win.library
    assert "kept" in names(win.library)


def test_full_screen_keys_never_reach_what_is_hidden(clip, win):
    from PySide6.QtCore import Qt
    before = clip.current().path
    press(win, Qt.Key_F)
    assert win.is_full
    for k in (Qt.Key_F2, Qt.Key_X, Qt.Key_T, Qt.Key_X, Qt.Key_N, Qt.Key_X, Qt.Key_H):
        press(win, k)
        assert clip.hasFocus() and not clip.hero.view().isVisible()
    press(win, Qt.Key_Return)
    press(win, Qt.Key_Escape)
    assert not win.is_full and clip.current().path == before and before.exists()
    assert clip.name.text() == clip.current().title and not clip.details.tags and not clip.details.note.toPlainText()


def test_arrows_save_the_name_you_are_typing(clip, win):
    from PySide6.QtCore import Qt
    first = clip.current().path
    press(win, Qt.Key_F2)
    for k in (Qt.Key_A, Qt.Key_C, Qt.Key_E):
        press(win, k)
    assert clip.name.text() == "ace"
    press(win, Qt.Key_Down)
    assert clip.i == 1 and not first.exists() and first.with_name("ace.mp4").exists()
    press(win, Qt.Key_Up)
    assert clip.i == 0 and clip.current().title == "ace"


def test_holding_escape_takes_one_step(clip, win):
    from PySide6.QtCore import Qt
    press(win, Qt.Key_A)
    press(win, Qt.Key_F)
    press(win, Qt.Key_Escape, held=6)
    assert not win.is_full and clip.player.slider.has_trim() and win.library.currentIndex() == 2
    press(win, Qt.Key_Escape, held=6)
    assert not clip.player.slider.has_trim() and win.library.currentIndex() == 2
    press(win, Qt.Key_Escape)
    assert win.library.currentIndex() == 1


def test_undo_on_the_clip_page_puts_the_clip_back_in_line(clip, win):
    from PySide6.QtCore import Qt
    order = [c.path for c in clip.items]
    press(win, Qt.Key_Delete)
    assert clip.pos.text() == "1 of 1"
    press(win, Qt.Key_Z, Qt.ControlModifier)
    assert [c.path for c in clip.items] == order and clip.pos.text() == "2 of 2"  # you stay where you are
    press(win, Qt.Key_Up)
    assert clip.current().path == order[0] and clip.pos.text() == "1 of 2"


def test_renaming_a_clip_whose_file_is_gone(clip, win, monkeypatch):
    from PySide6.QtCore import Qt
    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: said.append(a[2]))
    clip.player.release()
    clip.current().path.unlink()
    press(win, Qt.Key_F2)
    press(win, Qt.Key_A)
    press(win, Qt.Key_Return)
    assert said == ["The clip's file isn't there any more."]


def test_trim_is_still_there_after_a_game(clip, win):
    from PySide6.QtCore import Qt
    clip.player.player.setPosition(1000)
    assert wait(lambda: clip.player.player.position() >= 1000)
    press(win, Qt.Key_I)
    trim, path = clip.player.trim_seconds(), clip.current().path
    assert clip.player.slider.has_trim()
    win.set_gaming(True)
    win.set_gaming(False)
    win.set_gaming(True)  # back in before the video had even opened
    win.set_gaming(False)
    assert wait(clip.player.slider.has_trim) and clip.player.trim_seconds() == pytest.approx(trim, abs=0.05)
    win.set_gaming(True)
    press(win, Qt.Key_Down)  # another clip hasn't got it, nor has this one when you come back to it
    win.set_gaming(False)
    assert wait(lambda: clip.player.slider.max > 3000)
    assert clip.current().path != path and not clip.player.slider.has_trim()
    press(win, Qt.Key_Up)
    assert wait(lambda: clip.player.slider.max > 3000)
    assert clip.current().path == path and not clip.player.slider.has_trim()


def test_a_saved_trim_is_not_put_back(clip, win):
    from PySide6.QtCore import Qt
    clip.player.slider.set_trim(1000, 3000)
    press(win, Qt.Key_S)
    assert wait(lambda: 0 < clip.player.slider.max < 2600)
    assert not clip.player.slider.has_trim()
    win.set_gaming(True)
    win.set_gaming(False)
    assert wait(lambda: clip.player.slider.max > 0) and not clip.player.slider.has_trim()


def test_a_game_does_not_finish_your_tag(clip, win):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QWidget
    path, d = clip.current().path, clip.details
    press(win, Qt.Key_T)
    for k in (Qt.Key_C, Qt.Key_L, Qt.Key_U):
        press(win, k)
    game = QWidget()
    game.show()
    game.activateWindow()
    assert wait(lambda: not win.isActiveWindow())
    win.set_gaming(True)
    assert d.new.text() == "clu" and not d.tags and not read_sidecar(path).get("tags")
    win.set_gaming(False)
    game.close()
    game.deleteLater()
    win.activateWindow()
    assert wait(win.isActiveWindow) and d.new.hasFocus() and d.new.text() == "clu"
    QTest.keyClicks(d.new, "tch")
    press(win, Qt.Key_Tab)  # done with the field
    assert d.tags == ["clutch"] and read_sidecar(path)["tags"] == ["clutch"] and d.new.text() == ""


@pytest.fixture
def game(win):
    """Call it to have a game come to the front, and again to go back to CLUTCH. Then type into the field itself, at
    once: without a real Windows the video takes the keyboard when it appears."""
    from PySide6.QtWidgets import QWidget
    other = QWidget()

    def switch():
        there = win.isActiveWindow()
        other.setVisible(there)
        (other if there else win).activateWindow()
        assert wait(lambda: win.isActiveWindow() != there)
        win.set_gaming(there)
        QApplication.processEvents()
    yield switch
    other.close()
    other.deleteLater()


def test_a_game_does_not_finish_the_clips_name(clip, win, game):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    path, trim = clip.current().path, (1.0, 3.0)
    clip.player.slider.set_trim(1000, 3000)
    press(win, Qt.Key_F2)
    for k in (Qt.Key_A, Qt.Key_C):
        press(win, k)
    for _ in range(2):
        game()
        assert path.exists() and clip.current().path == path and clip.name.text() == "ac"
        game()
        assert clip.name.hasFocus() and clip.name.text() == "ac"
    QTest.keyClicks(clip.name, "e")
    QTest.keyClick(clip.name, Qt.Key_Return)
    assert not path.exists() and path.with_name("ace.mp4").exists() and clip.current().title == "ace"
    assert wait(clip.player.slider.has_trim) and clip.player.trim_seconds() == trim  # the same clip, renamed


def test_a_name_from_before_the_game_is_saved_when_you_leave_the_clip(clip, win, game):
    from PySide6.QtCore import Qt
    first = clip.current().path
    press(win, Qt.Key_F2)
    press(win, Qt.Key_A)
    game()
    win._go(0)  # a new clip's message was clicked, say
    game()
    win._go(1)
    assert first.exists() and clip.name.text() == "a"
    win._go(1)  # LIBRARY again: back to the clips
    assert win.library.currentIndex() == 1 and first.with_name("a.mp4").exists() and not first.exists()


def test_a_game_leaves_the_note_as_you_were_typing_it(clip, win, game):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    path, note = clip.current().path, clip.details.note
    press(win, Qt.Key_N)
    for k in (Qt.Key_A, Qt.Key_C):
        press(win, k)
    game()
    assert read_sidecar(path)["note"] == "ac"  # a note is saved as you go
    game()
    assert note.hasFocus()
    QTest.keyClicks(note, "e")
    assert note.toPlainText() == "ace"


def test_a_game_leaves_the_name_in_review_as_you_were_typing_it(win, game, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    monkeypatch.setattr(win.toast, "pop", lambda *a: None)
    folder = Path(win.s["recorder"]["review_dir"])
    path = make(folder / "a.mp4")
    win.activateWindow()
    assert wait(win.isActiveWindow)
    win.review.refresh()
    win._go(0)
    p = win.review.player
    assert wait(lambda: p.screen.currentIndex() == p.VIDEO)  # the first video takes the keyboard when it appears
    wait(lambda: False, 0.2)
    press(win, Qt.Key_F2)
    for k in (Qt.Key_A, Qt.Key_C):
        press(win, k)
    game()
    make(folder / "b.mp4")  # saved while you play
    assert path.exists() and win.review.rename.text() == "ac"
    game()
    r = win.review
    assert len(r.items) == 2 and r.current().path == path and r.rename.hasFocus()
    QTest.keyClicks(r.rename, "e")
    assert r.rename.text() == "ace"


def test_closed_windows_and_menus_are_freed(clip, win):
    from PySide6.QtCore import QEvent, Qt, QTimer
    from PySide6.QtWidgets import QDialog, QMenu
    from clipper.widgets import ExportDialog, UploadDialog
    seen = []

    def close():
        w = QApplication.activeModalWidget() or QApplication.activePopupWidget()
        seen.append(type(w))
        w.reject() if isinstance(w, QDialog) else w.close()

    def left(kind):
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        return win.findChildren(kind)
    QTimer.singleShot(200, close)
    press(win, Qt.Key_E)
    QTimer.singleShot(200, close)
    clip.upload()
    grid = win.library.grid
    for name in ("Export (Shorts, one sound)…", "Upload to YouTube…"):
        menu = grid.clip_menu(0)
        QTimer.singleShot(200, close)
        next(a for a in menu.actions() if a.text() == name).trigger()
        menu.deleteLater()
    assert seen == [ExportDialog, UploadDialog] * 2 and not left(ExportDialog) and not left(UploadDialog)
    before = len(left(QMenu))
    QTimer.singleShot(200, close)
    grid._more_menu()
    assert issubclass(seen[-1], QMenu) and len(left(QMenu)) == before


def test_only_clips_in_review_count_for_the_keep_rate(clip, win):
    from PySide6.QtCore import Qt
    count = lambda: win.stats.total("deleted")  # noqa: E731
    press(win, Qt.Key_Delete)
    assert len(clip.items) == 1 and count() == 0
    press(win, Qt.Key_Z, Qt.ControlModifier)
    assert len(clip.items) == 2 and count() == 0
    press(win, Qt.Key_Delete)
    win.library.show_deleted()
    page = win.library.deleted
    page.list.selectAll()
    page.restore_btn.click()
    assert len(win.store.saved_clips()) == 2 and count() == 0
    waiting = Path(win.s["recorder"]["review_dir"]) / "new.mp4"  # one from Review does count, both ways
    waiting.parent.mkdir(parents=True, exist_ok=True)
    waiting.write_bytes(b"x")
    win.review.refresh()
    win._go(0)
    press(win, Qt.Key_X)
    assert count() == 1
    win.library.show_deleted()
    win._go(1)
    page.populate()
    page.list.selectAll()
    page.restore_btn.click()
    assert waiting.exists() and count() == 0


def test_a_clip_that_is_gone_is_neither_favorited_nor_deleted(clip, win, monkeypatch):
    from PySide6.QtCore import Qt
    said, gone = [], clip.current().path
    monkeypatch.setattr(win.toast, "pop", lambda *a: said.append(a[1]))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: said.append(a[2]))
    clip.player.release()
    gone.unlink()
    gone.with_suffix(".json").unlink()
    press(win, Qt.Key_B)
    assert said == ["The clip's file isn't there any more."] and not gone.with_suffix(".json").exists()
    assert clip.fav.text() == "Favorite"
    press(win, Qt.Key_Delete)
    assert said == ["The clip's file isn't there any more."] * 2 and not win._binned
    assert len(clip.items) == 1 and clip.current().path != gone


def test_the_window_after_keep_and_upload_is_quiet(win, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtMultimedia import QMediaPlayer
    from clipper.widgets import UploadDialog
    monkeypatch.setattr(win.toast, "pop", lambda *a: None)
    for n in ("a", "b"):
        make(Path(win.s["recorder"]["review_dir"]) / f"{n}.mp4")
    win.activateWindow()
    assert wait(win.isActiveWindow)
    win.review.refresh()
    win._go(0)
    p, states = win.review.player, []
    playing = QMediaPlayer.PlaybackState.PlayingState
    assert wait(lambda: p.player.playbackState() == playing and p.slider.max > 3000)

    def exec_(_d):
        assert wait(lambda: p.slider.max > 3000)  # the next clip has opened
        at = p.player.position()
        wait(lambda: False, 0.5)
        states.append((p.player.playbackState() == playing, p.player.position() - at))
    monkeypatch.setattr(UploadDialog, "exec", exec_)
    press(win, Qt.Key_U)
    assert len(win.review.items) == 1 and states == [(False, 0)]


def test_filtering_300_clips_is_quick(lib, win):
    for i in range(300):
        add(win, f"n{i:03}", "Genji" if i % 2 else "Ana", i / 10, tags=["clutch"] * (i % 3 == 0), note="n" * 300)
    lib.reload()
    best = 9.0
    for text in ("genji", "", "dec", "genji 3 kills", ""):
        t = time.perf_counter()
        search(lib, text)
        best = min(best, time.perf_counter() - t)
        print(text, round((time.perf_counter() - t) * 1000, 1), "ms")
    assert best < 0.05


def test_unknown_on_purpose_from_the_hero_list(win):
    """Choosing Unknown for a clip nobody could name is a choice: the hero scan leaves it there."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    lib = win.library
    add(win, "who", "Unknown", hero_unsure=True)
    lib.reload()
    lib.grid.show_hero("Unknown")
    lib.grid.watch(0)
    page = lib.clip
    assert win.store.unsure(page.current())
    page.hero.setFocus()
    page.hero.showPopup()
    view = page.hero.view()
    QTest.keyClick(view, Qt.Key_Home)
    QTest.keyClick(view, Qt.Key_Return)
    QApplication.processEvents()
    it = page.current()
    assert it.hero == "Unknown" and it.path.exists() and not win.store.unsure(it)
    assert not win.store.unsure(store.ClipItem(it.path, read_sidecar(it.path)))


def test_quitting_saves_the_name_and_tag_you_were_typing(clip, win, game, monkeypatch):
    from PySide6.QtCore import Qt
    first = clip.current().path
    press(win, Qt.Key_T)
    for k in (Qt.Key_C, Qt.Key_L):
        press(win, k)
    press(win, Qt.Key_F2)
    press(win, Qt.Key_A)
    clip.details.new.setText("cl")  # a game keeps both half typed
    game()
    assert first.exists()
    monkeypatch.setattr("clipper.gui.QApplication.quit", lambda: None)  # only CLUTCH closes, not the tests
    win.quit()
    assert not first.exists() and read_sidecar(first.with_name("a.mp4"))["tags"] == ["cl"]
