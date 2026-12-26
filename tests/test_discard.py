"""Deleting clips: pressing X fast must never show an error or bin a clip twice."""
import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import send2trash  # noqa: E402

from clipper import common, review_page, store  # noqa: E402


@pytest.fixture
def st(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "THUMBS", tmp_path / "thumbs")
    s = store.ClipStore({"recorder": {"review_dir": str(tmp_path / "r"), "save_dir": str(tmp_path / "s")}})
    for i in range(3):
        (tmp_path / "r" / f"{i}.mp4").write_bytes(b"x")
    return s


def test_already_gone_is_not_an_error(st):
    it = st.review_clips()[0]
    assert common.bin_clip(st, it).path.exists()
    assert common.bin_clip(st, it) is None


def test_vanishing_mid_delete_is_not_an_error(st, monkeypatch):
    def gone(src, dst):
        os.unlink(src)
        raise FileNotFoundError(src)
    monkeypatch.setattr(store, "move_file", gone)
    st.discard(st.review_clips()[0])


def test_x_pressed_again_while_the_file_is_locked(st, monkeypatch):
    """The lock wait lets key presses through: the second X must be ignored, not delete twice."""
    calls, errors = [], []

    class Page:
        _busy = False
        items = st.review_clips()
        discard = review_page.ReviewPage.discard

        class win:
            store = st
            note_binned = staticmethod(lambda it: calls.append("deleted") if it else None)
        list = type("L", (), {"current_row": staticmethod(lambda: 0)})
        unload = staticmethod(lambda: None)
        _offer_undo = staticmethod(lambda gone: calls.append("undo offered"))

        def current(self):
            return self.items[0]

        def refresh(self, keep_row=None):
            self.items = st.review_clips()

    page, tries = Page(), []

    move = store.move_file

    def locked_once(src, dst):
        tries.append(src)
        if len(tries) == 1:
            raise PermissionError(src)
        move(src, dst)
    monkeypatch.setattr(store, "move_file", locked_once)
    monkeypatch.setattr(common.QApplication, "processEvents", lambda *a: page.discard())  # X again
    monkeypatch.setattr(review_page.QMessageBox, "warning", lambda *a: errors.append(a))
    page.discard()
    assert calls == ["deleted", "undo offered"] and not errors and len(st.review_clips()) == 2


def _clip(st, name="0"):
    from clipper.recorder import write_sidecar
    it = next(c for c in st.review_clips() if c.path.stem == name)
    write_sidecar(it.path, {"hero": "Hanzo", "kills": 3, "montages": ["A"], "markers": [{"t_from_end": -2.0}]})
    return next(c for c in st.review_clips() if c.path.stem == name)


def test_restore_brings_everything_back(st):
    it = _clip(st)
    binned = st.discard(it)
    assert [c.path for c in st.binned_clips()] == [binned.path] and len(st.review_clips()) == 2
    assert st.restore(binned) == it.path
    assert _meta(it.path) == {"hero": "Hanzo", "kills": 3, "montages": ["A"], "markers": [{"t_from_end": -2.0}]}
    assert not list(st.bin_dir.iterdir())


def _meta(p):
    from clipper.recorder import read_sidecar
    return read_sidecar(p)


def test_restore_never_overwrites(st):
    binned = st.discard(_clip(st))
    (st.review_dir / "0.mp4").write_bytes(b"new one")
    back = st.restore(binned)
    assert back.name == "0 (1).mp4" and (st.review_dir / "0.mp4").read_bytes() == b"new one"


def test_same_name_binned_twice(st):
    a = st.discard(_clip(st))
    (st.review_dir / "0.mp4").write_bytes(b"second")
    b = st.discard(_clip(st))
    assert a.path != b.path and a.path.exists() and b.path.read_bytes() == b"second"


def test_restored_when_the_folder_moved(st):
    binned = st.discard(_clip(st))
    binned.meta["binned"]["from"] = r"Q:\gone\0.mp4"
    assert st.restore(binned).parent == st.review_dir


def test_trim_keeps_the_full_clip_and_survives_failure(st, tmp_path, monkeypatch):
    kept = st.keep(_clip(st), "Hanzo")
    (tmp_path / "t.mp4").write_bytes(b"short")
    real = os.rename

    def fail(src, dst):
        if str(src).endswith(".trimming"):
            raise PermissionError(src)
        real(src, dst)
    monkeypatch.setattr(store.os, "rename", fail)
    with pytest.raises(OSError):
        st.swap_in_trim(kept, tmp_path / "t.mp4", 30, 10, 29)
    assert kept.read_bytes() == b"x" and _meta(kept)["kills"] == 3 and not st.binned_clips()
    assert not list(kept.parent.glob("*.trimming"))
    monkeypatch.setattr(store.os, "rename", real)
    (tmp_path / "t.mp4").write_bytes(b"short")
    new = st.swap_in_trim(kept, tmp_path / "t.mp4", 30, 10, 29)
    assert new.read_bytes() == b"short" and _meta(new)["markers"] == [{"t_from_end": -1.0}] and _meta(new)["duration"] == 19
    full = st.restore(st.binned_clips()[0])
    assert full.name == "0 (full).mp4" and full.read_bytes() == b"x" and new.read_bytes() == b"short"
    assert _meta(full)["markers"] == [{"t_from_end": -2.0}] and "trimmed" not in _meta(full)


def test_old_binned_clips_go_to_the_recycle_bin(st, monkeypatch):
    from clipper.recorder import write_sidecar
    sent = []
    monkeypatch.setattr(send2trash, "send2trash", lambda p: (sent.append(p), os.unlink(p)))
    old, new = st.discard(_clip(st, "0")), st.discard(_clip(st, "1"))
    old.meta["binned"]["at"] = "2020-01-01T00:00:00"
    write_sidecar(old.path, old.meta)
    assert st.purge_binned(7) == 1 and sent[0] == str(old.path)
    assert [c.path for c in st.binned_clips()] == [new.path]
