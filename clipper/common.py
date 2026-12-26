"""Small helpers shared by the pages."""
from __future__ import annotations

import threading
import time

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QApplication, QVBoxLayout

from . import theme as T
from .store import ClipItem, ClipStore
from .widgets import lbl


retrying = 0  # file changes that are waiting out a lock right now: they know the clip by where it is


def retry(fn, tries: int = 15):
    """Windows can hold a file lock briefly after the player lets go."""
    global retrying
    retrying += 1
    try:
        for i in range(tries):
            try:
                return fn()
            except PermissionError:
                if i == tries - 1:
                    raise
                QApplication.processEvents()
                time.sleep(0.12)
    finally:
        retrying -= 1


def bin_clip(store: ClipStore, item: ClipItem) -> ClipItem | None:
    """Delete a clip, waiting out a brief file lock. Returns it in Recently deleted, or None if it was
    already gone."""
    return retry(lambda: store.discard(item))


working = 0  # jobs behind a progress window right now


def run_with_progress(parent, title: str, fn):
    """Run fn(progress_cb) on a worker thread behind a small progress window; returns its result or
    re-raises its error. The UI stays responsive meanwhile."""
    from PySide6.QtCore import QEventLoop
    from PySide6.QtWidgets import QProgressDialog

    class _Sig(QObject):
        prog = Signal(float)
        fin = Signal()

    global working
    sig, box = _Sig(), {}
    dlg = QProgressDialog(title, None, 0, 1000, parent)
    dlg.setWindowTitle("CLUTCH")
    dlg.setWindowModality(Qt.WindowModal)
    dlg.setMinimumDuration(0)
    dlg.setMinimumWidth(420)
    sig.prog.connect(lambda f: dlg.setValue(int(f * 1000)))
    loop = QEventLoop()
    sig.fin.connect(loop.quit)

    def work():
        try:
            box["ok"] = fn(sig.prog.emit)
        except Exception as e:  # noqa: BLE001
            box["err"] = e
        sig.fin.emit()
    threading.Thread(target=work, daemon=True).start()
    dlg.show()
    working += 1
    try:
        if "ok" not in box and "err" not in box:
            loop.exec()
    finally:
        working -= 1
        dlg.close()
        dlg.deleteLater()  # its parent would keep it until CLUTCH closes
    if "ok" not in box and "err" not in box:  # CLUTCH is closing: the file isn't finished, so don't use it
        raise RuntimeError("Stopped before it was finished.")
    if "err" in box:
        raise box["err"]
    return box.get("ok")


def page_header(title: str, sub: str) -> QVBoxLayout:
    """The older page title; new pages use controls.PageHeader."""
    v = QVBoxLayout()
    v.setSpacing(2)
    v.addWidget(lbl(title, font=T.Fonts.role("title")))
    v.addWidget(lbl(sub, "sub"))
    return v
