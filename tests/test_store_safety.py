"""Nothing that goes wrong with a file or a drive may cost a clip or what CLUTCH knows about it."""
import errno
import json
import os
import shutil
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import send2trash  # noqa: E402

from clipper import settings as S  # noqa: E402
from clipper import store  # noqa: E402
from clipper.recorder import read_sidecar  # noqa: E402
from clipper.stats import Stats  # noqa: E402

META = {"hero": "Hanzo", "kills": 4, "label": "Quad", "markers": [{"t_from_end": -2.0}]}
FULL = OSError(errno.ENOSPC, "No space left on device")
windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows file names and locks")


@pytest.fixture
def st(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "THUMBS", tmp_path / "thumbs")
    for name, file in (("SETTINGS_PATH", "settings.json"), ("CALIBRATION_PATH", "calibration.json")):
        monkeypatch.setattr(S, name, tmp_path / "data" / file)
    monkeypatch.setattr(S, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    return store.ClipStore({"recorder": {"review_dir": str(tmp_path / "c" / "r"), "save_dir": str(tmp_path / "c" / "s")}})


def add(st, name="a", meta=META, folder=None):
    p = (folder or st.review_dir) / f"{name}.mp4"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"video " + name.encode())
    if meta is not None:
        p.with_suffix(".json").write_text(json.dumps(meta), encoding="utf-8")
    return store.ClipItem(p, dict(meta or {}))


def full_disk(m):
    """Nothing new can be written; renaming still works."""
    def no(*a, **k):
        raise FULL
    m.setattr(Path, "write_text", no)
    m.setattr(os, "fsync", no)


def other_drive(m):
    """Every rename from one folder to another behaves as if the folders were on two drives."""
    real = os.rename

    def rename(a, b, **k):
        if Path(a).parent != Path(b).parent:
            raise OSError(errno.EXDEV, "another drive")
        real(a, b, **k)
    m.setattr(os, "rename", rename)


# ---- a crash, a full disk, a file in use ----------------------------------------------
@pytest.mark.parametrize("act", ["keep", "bin", "rename", "restore"])
def test_details_are_in_place_before_the_video_moves(st, monkeypatch, act):
    """A crash at any moment: wherever the video is, its details are next to it."""
    it = add(st)
    if act == "restore":
        it = st.discard(it)
    seen, real = [], os.rename

    def rename(a, b, **k):
        if Path(a).suffix == ".mp4":
            seen.append((Path(a).with_suffix(".json").exists(), Path(b).with_suffix(".json").exists()))
        real(a, b, **k)
    monkeypatch.setattr(os, "rename", rename)
    {"keep": lambda: st.keep(it, "Hanzo"), "bin": lambda: st.discard(it),
     "rename": lambda: st.rename(it, "Nice"), "restore": lambda: st.restore(it)}[act]()
    assert seen == [(True, True)]


@pytest.mark.parametrize("act", ["keep", "rename"])
def test_full_disk_changes_nothing(st, monkeypatch, act):
    it = add(st)
    with monkeypatch.context() as m:
        full_disk(m)
        with pytest.raises(OSError):
            st.keep(it, "Hanzo", "Nice") if act == "keep" else st.rename(it, "Nice")
    assert sorted(p.name for p in st.review_dir.iterdir()) == ["a.json", "a.mp4"]
    assert read_sidecar(it.path) == META and not [p for p in st.save_dir.rglob("*") if p.is_file()]


def test_full_disk_can_still_delete_and_restore(st, monkeypatch):
    it = add(st)
    with monkeypatch.context() as m:
        full_disk(m)
        gone = st.discard(it)
        assert gone.path.parent == st.bin_dir and read_sidecar(gone.path) == META
        back = st.restore(gone)
    assert back == it.path and read_sidecar(back) == META


def test_copy_to_another_drive_is_whole_or_not_there(st, monkeypatch):
    it, names = add(st), []

    def half(src, dst, **k):
        names.append(Path(dst))
        Path(dst).write_bytes(b"vid")  # and then the power goes: no clean-up runs
        raise KeyboardInterrupt
    other_drive(monkeypatch)
    monkeypatch.setattr(shutil, "copy2", half)
    with pytest.raises(KeyboardInterrupt):
        st.keep(it, "Hanzo")
    assert names and names[0].suffix not in store.VIDEO_EXT
    assert it.path.read_bytes() == b"video a" and read_sidecar(it.path) == META
    assert not st.saved_clips()


def test_short_copy_never_replaces_the_original(st, monkeypatch):
    it = add(st)
    other_drive(monkeypatch)
    monkeypatch.setattr(shutil, "copy2", lambda s, d, **k: Path(d).write_bytes(b"vid"))
    with pytest.raises(OSError):
        st.keep(it, "Hanzo")
    assert it.path.read_bytes() == b"video a" and not [p for p in st.save_dir.rglob("*") if p.is_file()]


def test_between_drives_everything_comes_along(st, monkeypatch):
    it = add(st)
    other_drive(monkeypatch)
    dst = st.keep(it, "Hanzo")
    assert dst.read_bytes() == b"video a" and read_sidecar(dst)["kills"] == 4 and not list(st.review_dir.iterdir())


@windows
def test_details_in_use_are_not_replaced_by_old_ones(st):
    """OneDrive or a virus scanner has the details file: wait, don't write what was in memory over it."""
    import ctypes
    it = add(st, meta={**META, "fav": True})
    it.meta = {"hero": "Unknown"}
    open_file = ctypes.windll.kernel32.CreateFileW
    open_file.restype = ctypes.c_void_p
    h = open_file(str(it.path.with_suffix(".json")), 0x80000000, 0, None, 3, 0, None)  # shared with nobody
    try:
        with pytest.raises(PermissionError):
            st.keep(it, "Hanzo")
        assert it.path.exists()
    finally:
        ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(h))
    assert read_sidecar(st.keep(it, "Hanzo"))["fav"] is True


def test_newer_details_on_disk_win(st):
    """The hero scan and the montage maker write details while the list on screen is older."""
    it = add(st)
    it.path.with_suffix(".json").write_text(json.dumps({**META, "fav": True, "montages": ["M"]}), encoding="utf-8")
    new = read_sidecar(st.rename(it, "Nice"))
    assert new["fav"] and new["montages"] == ["M"] and new["title"] == "Nice"


def test_damaged_details_are_set_aside(st):
    it = add(st)
    it.path.with_suffix(".json").write_text('{"hero": "Han', encoding="utf-8")
    dst = st.keep(it, "Hanzo")
    aside = [p for p in st.review_dir.iterdir() if "broken" in p.name]
    assert len(aside) == 1 and aside[0].read_text(encoding="utf-8") == '{"hero": "Han'
    assert read_sidecar(dst)["kills"] == 4


@pytest.mark.parametrize("text", ["[]", "null", '{"captured_at": null}'])
def test_one_odd_details_file_does_not_hide_the_others(st, text):
    add(st, "good")
    add(st, "odd").path.with_suffix(".json").write_text(text, encoding="utf-8")
    assert {c.path.stem for c in st.review_clips()} == {"good", "odd"}
    assert all(c.hero and c.when for c in st.review_clips())


def test_clip_that_vanishes_while_listing(st, monkeypatch):
    add(st, "a"), add(st, "b")
    real = store._videos
    monkeypatch.setattr(store, "_videos", lambda *a, **k: real(*a, **k) + [st.review_dir / "gone.mp4"])
    assert {"a", "b"} <= {c.path.stem for c in st.review_clips()}


def test_trim_interrupted_is_finished_later(st, tmp_path, monkeypatch):
    kept = st.keep(add(st), "Hanzo")
    (tmp_path / "t.mp4").write_bytes(b"short")
    real = os.rename

    def power_cut(a, b, **k):
        if str(a).endswith(".trimming"):
            raise KeyboardInterrupt
        real(a, b, **k)
    with monkeypatch.context() as m:
        m.setattr(os, "rename", power_cut)
        with pytest.raises(KeyboardInterrupt):
            st.swap_in_trim(kept, tmp_path / "t.mp4", 30, 10, 29)
    assert st.binned_clips()[0].path.read_bytes() == b"video a"
    ready = next(st.save_dir.rglob("*.trimming"))
    assert st.recover() == 0 and ready.exists()  # may still be busy: only touched after an hour
    monkeypatch.setattr(store, "_age", lambda p: 7200)
    assert st.recover() == 1
    assert kept.read_bytes() == b"short" and read_sidecar(kept)["trimmed"] and read_sidecar(kept)["kills"] == 4


# ---- names ----------------------------------------------------------------------------
@windows
@pytest.mark.parametrize("title", ["CON", "nul", "com1.best", "Aux. ", "...", "x" * 400, "Good one. "])
def test_names_windows_does_not_allow(st, title):
    it = add(st)
    dst = st.keep(it, "Hanzo", title)
    assert dst.read_bytes() == b"video a" and [c.path for c in st.saved_clips()] == [dst]
    assert read_sidecar(dst)["title"] == title.strip() and len(str(dst)) < 250
    again = st.rename(st.saved_clips()[0], title + "2")
    assert [c.path for c in st.saved_clips()] == [again] and read_sidecar(again)["kills"] == 4


@windows
@pytest.mark.parametrize("hero", ["Con", "Mr. New.", "h" * 300])
def test_hero_names_windows_does_not_allow(st, hero):
    dst = st.keep(add(st), hero)
    assert [c.path for c in st.saved_clips()] == [dst] and st.saved_clips()[0].hero == hero


def test_rename_that_only_changes_capitals(st):
    dst = st.rename(add(st, "nice one"), "Nice One")
    assert dst.name == "Nice One.mp4" and read_sidecar(dst)["kills"] == 4 and len(list(st.review_dir.iterdir())) == 2


# ---- a drive that isn't there ---------------------------------------------------------
def test_unplugged_drive_is_not_a_deleted_clip(st, monkeypatch):
    it = add(st)
    it.path = Path(next(f"{c}:\\" for c in "QXYZWV" if not Path(f"{c}:\\").exists())) / "r" / "a.mp4"
    with pytest.raises(OSError):  # None would mean: it's gone, take it off the list
        st.discard(it)
    with pytest.raises(OSError):
        st.keep(it, "Hanzo")
    assert not [p for p in st.save_dir.rglob("*") if p.is_file()]


def test_problem_follows_the_drive(st, monkeypatch):
    assert st.offline() == ""
    monkeypatch.setattr(store, "drive_there", lambda p: False)
    assert "connect" in st.offline().lower()


# ---- deleting -------------------------------------------------------------------------
@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(send2trash, "send2trash", lambda p: (out.append(Path(p).name), os.unlink(p)))
    return out


def test_purge_leaves_clips_with_no_known_delete_date(st, sent):
    """The date a file was made isn't the date you deleted it: a year-old clip would have gone at once."""
    st.bin_dir.mkdir()
    mine = add(st, "my own video", None, st.bin_dir).path
    half = add(st, "half", None, st.bin_dir).path
    half.with_suffix(".json").write_text("{", encoding="utf-8")
    odd = add(st, "odd", {"binned": {"at": "yesterday"}}, st.bin_dir).path
    assert st.purge_binned(0) == 0 and not sent and mine.exists() and half.exists() and odd.exists()
    assert all((datetime.now() - store.binned_at(c)) < timedelta(minutes=1) for c in st.binned_clips())


def test_purge_only_where_there_is_a_recycle_bin(st, sent, monkeypatch):
    """On a USB stick or network drive Windows deletes for good instead."""
    st.discard(add(st))
    monkeypatch.setattr(store, "recycle_room", lambda p: 0)
    assert st.purge_binned(0) == 0 and not sent and len(st.binned_clips()) == 1
    monkeypatch.setattr(store, "recycle_room", lambda p: 10 ** 9)
    assert st.purge_binned(0) == 1 and sent == ["a.mp4", "a.json"]


def test_library_above_the_other_folders_does_not_show_deleted_clips(tmp_path):
    s = store.ClipStore({"recorder": {"review_dir": str(tmp_path / "c" / "Review"), "save_dir": str(tmp_path / "c")}})
    kept = s.keep(add(s, "k"), "Hanzo")
    add(s, "r")
    s.discard(add(s, "d"))
    assert [c.path for c in s.saved_clips()] == [kept] and [c.path.stem for c in s.review_clips()] == ["r"]


def test_restored_old_clip_is_not_tidied_away_again(st):
    it = add(st)
    old = time.time() - 90 * 86400
    os.utime(it.path, (old, old))
    assert len(store.old_review_clips(st, 30)) == 1
    st.restore(st.discard(it))
    assert len(st.review_clips()) == 1 and not store.old_review_clips(st, 30)


def test_restore_never_takes_another_clips_details(st):
    gone = st.discard(add(st))
    add(st, "a", {"hero": "Ana"})
    back = st.restore(gone)
    assert back.stem != "a" and read_sidecar(back)["hero"] == "Hanzo"
    assert read_sidecar(st.review_dir / "a.mp4")["hero"] == "Ana"


# ---- stats and settings ---------------------------------------------------------------
@pytest.mark.parametrize("text", ["{not json", "[]", "\0\0\0\0", '{"days": 3}'])
def test_damaged_stats_are_set_aside(tmp_path, text):
    p = tmp_path / "stats.json"
    p.write_text(text, encoding="utf-8")
    s = Stats(p)
    s.add("kills", "Ana")
    s.flush()
    assert (tmp_path / "stats.broken.json").read_text(encoding="utf-8") == text and Stats(p).total("kills") == 1


def test_stats_in_use_at_start_are_added_to_later(tmp_path, monkeypatch):
    p = tmp_path / "stats.json"
    a = Stats(p)
    a.add("kills", "Ana", 100)
    a.flush()
    real = Path.read_text

    def locked(self, *x, **k):
        if self == p:
            raise PermissionError(13, "in use")
        return real(self, *x, **k)
    with monkeypatch.context() as m:
        m.setattr(Path, "read_text", locked)
        s = Stats(p)
        s.add("kills", "Ana", 2)
        s.flush()
    assert Stats(p).total("kills") == 100
    s.flush()
    assert Stats(p).total("kills") == 102 and Stats(p).d["heroes"]["Ana"]["kills"] == 102 and s.total("kills") == 102


def test_stats_on_a_full_disk(tmp_path, monkeypatch):
    p = tmp_path / "stats.json"
    s = Stats(p)
    s.add("kills", n=5)
    s.flush()
    s.add("kills", n=1)
    with monkeypatch.context() as m:
        full_disk(m)
        s.flush()  # runs on a timer: it must not raise an error box every 15 seconds
    assert Stats(p).total("kills") == 5 and s.dirty and [f.name for f in tmp_path.iterdir()] == ["stats.json"]
    s.flush()
    assert Stats(p).total("kills") == 6


@pytest.mark.parametrize("raw", [b"{half", b"\xff\xfe\x00", b"[]", b"null"])
def test_damaged_settings_are_set_aside(st, raw):
    S.SETTINGS_PATH.write_bytes(raw)
    s = S.load_settings()
    assert s["combo"] == S.DEFAULTS["combo"]
    S.save_settings(s)
    assert (S.DATA_DIR / "settings.broken.json").read_bytes() == raw
    S.SETTINGS_PATH.write_bytes(b"{second")
    S.save_settings(s)
    assert {p.read_bytes() for p in S.DATA_DIR.glob("settings.broken*")} == {raw, b"{second"}


def test_settings_section_that_is_not_a_section(st):
    S.SETTINGS_PATH.write_text('{"general": null, "combo": {"min_kills": 5}}', encoding="utf-8")
    s = S.load_settings()
    assert s["general"] == S.DEFAULTS["general"] and s["combo"]["min_kills"] == 5


def test_settings_that_cannot_be_read_are_not_replaced(st, monkeypatch):
    S.save_settings({"combo": {"min_kills": 5}})
    before = S.SETTINGS_PATH.read_bytes()

    def locked(self, *a, **k):
        raise PermissionError(13, "in use")
    with monkeypatch.context() as m:
        m.setattr(Path, "read_text", locked)
        with pytest.raises(OSError):
            S.save_settings({})
        with pytest.raises(OSError):
            S.read_raw()
    assert S.SETTINGS_PATH.read_bytes() == before and S.read_raw() == {"combo": {"min_kills": 5}}


@pytest.mark.parametrize("save", ["save_settings", "save_calibration"])
def test_settings_on_a_full_disk(st, monkeypatch, save):
    getattr(S, save)({"a": 1})
    with monkeypatch.context() as m:
        m.setattr(os, "fsync", lambda *_: (_ for _ in ()).throw(FULL))
        with pytest.raises(OSError):
            getattr(S, save)({"a": 2})
    files = [p for p in S.DATA_DIR.iterdir()]
    assert len(files) == 1 and json.loads(files[0].read_text(encoding="utf-8")) == {"a": 1}


# ---- two videos that share one details file ("Ace.mkv" and "Ace.mp4", from before names were kept apart) ----
TWIN = {**META, "title": "Ace", "fav": True, "montages": ["M"]}


@pytest.fixture
def twins(st):
    folder = st.save_dir / "Hanzo"
    folder.mkdir()
    for x in ("mkv", "mp4"):
        (folder / f"Ace.{x}").write_bytes(x.encode() * 5)
    (folder / "Ace.json").write_text(json.dumps(TWIN), encoding="utf-8")
    return {c.path.suffix[1:]: c for c in st.saved_clips()}


@pytest.mark.parametrize("which", ["mkv", "mp4"])
@pytest.mark.parametrize("act", ["bin", "hero", "rename", "capitals"])
def test_moving_one_of_two_leaves_the_others_details(st, twins, act, which):
    it, other = twins[which], twins["mp4" if which == "mkv" else "mkv"]
    new = {"bin": lambda: st.discard(it).path, "hero": lambda: st.retag(it, "Ana"),
           "rename": lambda: st.rename(it, "Nice"), "capitals": lambda: st.rename(it, "ACE")}[act]()
    assert read_sidecar(other.path) == TWIN and other.path.exists()
    assert new.read_bytes() == which.encode() * 5 and new.with_suffix(".json") != other.path.with_suffix(".json")
    got = read_sidecar(new)
    assert got["fav"] and got["montages"] == ["M"] and got["markers"] == TWIN["markers"]


@pytest.mark.parametrize("which", ["mkv", "mp4"])
def test_deleting_one_of_two_and_getting_it_back(st, twins, which):
    back = st.restore(st.discard(twins[which]))
    assert read_sidecar(back) == TWIN and back.read_bytes() == which.encode() * 5
    assert len(st.saved_clips()) == 2 and all(c.meta == TWIN for c in st.saved_clips())


@pytest.mark.parametrize("fail", [False, True])
@pytest.mark.parametrize("which", ["mkv", "mp4"])
def test_trimming_one_of_two(st, twins, tmp_path, monkeypatch, which, fail):
    it, other = twins[which], twins["mp4" if which == "mkv" else "mkv"]
    (tmp_path / "t.mp4").write_bytes(b"short")
    real = os.rename

    def rename(a, b, **k):
        if fail and str(a).endswith(".trimming"):
            raise PermissionError(13, "in use")
        real(a, b, **k)
    monkeypatch.setattr(os, "rename", rename)
    if fail:
        with pytest.raises(PermissionError):
            st.swap_in_trim(it.path, tmp_path / "t.mp4", 30, 10, 29)
        assert all(c.meta == TWIN for c in st.saved_clips())
    else:
        new = st.swap_in_trim(it.path, tmp_path / "t.mp4", 30, 10, 29)
        assert new.read_bytes() == b"short" and read_sidecar(new)["markers"] == [{"t_from_end": -1.0}]
        assert st.binned_clips()[0].path.read_bytes() == which.encode() * 5
    assert read_sidecar(other.path) == TWIN and other.path.read_bytes() == other.path.suffix[1:].encode() * 5
    assert len(st.saved_clips()) == 2 and not list(st.save_dir.rglob("*.trimming"))


def test_one_of_two_on_a_full_disk_stays(st, twins, monkeypatch):
    """There's no room for a second details file, and the only one is the other clip's too."""
    with monkeypatch.context() as m:
        full_disk(m)
        with pytest.raises(OSError):
            st.discard(twins["mkv"])
    assert len(st.saved_clips()) == 2 and all(c.meta == TWIN for c in st.saved_clips())


def test_purge_one_of_two(st, sent, monkeypatch):
    add(st, "a", {**META, "binned": {"at": "2020-01-01T00:00:00"}}, st.bin_dir)
    busy = st.bin_dir / "a.mkv"
    busy.write_bytes(b"in use")
    ok = send2trash.send2trash

    def held(p):
        if Path(p) == busy:
            raise PermissionError(13, "in use")
        ok(p)
    monkeypatch.setattr(send2trash, "send2trash", held)
    assert st.purge_binned(7) == 1 and sent == ["a.mp4"]
    monkeypatch.setattr(send2trash, "send2trash", ok)
    assert st.purge_binned(7) == 1 and sent == ["a.mp4", "a.mkv", "a.json"]
