"""Deleting clips: pressing X fast must never show an error or bin a clip twice."""
import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import send2trash  # noqa: E402

from clipper import gui, store  # noqa: E402


@pytest.fixture
def st(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "THUMBS", tmp_path / "thumbs")
    s = store.ClipStore({"recorder": {"review_dir": str(tmp_path / "r"), "save_dir": str(tmp_path / "s")}})
    for i in range(3):
        (tmp_path / "r" / f"{i}.mp4").write_bytes(b"x")
    return s


def test_already_gone_is_not_an_error(st, monkeypatch):
    monkeypatch.setattr(send2trash, "send2trash", lambda p: os.unlink(p))
    it = st.review_clips()[0]
    assert gui.bin_clip(st, it) is True
    assert gui.bin_clip(st, it) is False


def test_vanishing_mid_delete_is_not_an_error(st, monkeypatch):
    def gone(p):
        os.unlink(p)
        raise FileNotFoundError(p)
    monkeypatch.setattr(send2trash, "send2trash", gone)
    st.discard(st.review_clips()[0])


def test_x_pressed_again_while_the_file_is_locked(st, monkeypatch):
    """The lock wait lets key presses through: the second X must be ignored, not delete twice."""
    calls, errors = [], []

    class Page:
        _busy = False
        items = st.review_clips()
        discard = gui.ReviewPage.discard

        class win:
            store = st
            stats = type("S", (), {"add": staticmethod(lambda k: calls.append(k))})
        list = type("L", (), {"currentRow": staticmethod(lambda: 0)})
        unload = staticmethod(lambda: None)

        def current(self):
            return self.items[0]

        def refresh(self, keep_row=None):
            self.items = st.review_clips()

    page, tries = Page(), []

    def locked_once(p):
        tries.append(p)
        if len(tries) == 1:
            raise PermissionError(p)
        os.unlink(p)
    monkeypatch.setattr(send2trash, "send2trash", locked_once)
    monkeypatch.setattr(gui.QApplication, "processEvents", lambda *a: page.discard())  # X again
    monkeypatch.setattr(gui.QMessageBox, "warning", lambda *a: errors.append(a))
    page.discard()
    assert calls == ["deleted"] and not errors and len(st.review_clips()) == 2
