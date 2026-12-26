"""Backups on the Settings page: when the last one was made, making one now, and choosing one to restore.

The work is in backup.py; the main window runs the restore, because it has to read everything again afterwards."""
from __future__ import annotations

import os
import threading
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QListWidget, QListWidgetItem, QMessageBox, QRadioButton,
                               QVBoxLayout, QWidget)

from . import backup, common
from . import theme as T
from .controls import button, confirm, label

if TYPE_CHECKING:
    from .gui import MainWindow


def count(n: int, word: str) -> str:
    return f"{n:,} {word}" + ("" if n == 1 else "es" if word.endswith("o") else "s")


def when(at: datetime) -> str:
    day = datetime.now().date() - at.date()
    word = {0: "today", 1: "yesterday"}.get(day // timedelta(days=1))
    return f"{word} at {at:%H:%M}" if word else f"{at:%b} {at.day}, {at.year} at {at:%H:%M}"


def in_words(r: backup.Restored) -> str:
    """What a restore did, for on the screen."""
    back = [w for w, on in (("your settings", r.settings), ("your stats", r.stats),
                            (count(r.heroes, "hero picture"), r.heroes),
                            (f"the details of {count(r.clips, 'clip')}", r.clips)) if on]
    out = [f"Restored: {', '.join(back)}." if back else "Nothing was missing, so nothing was changed."]
    if r.clips_offline:
        out.append(f"{count(r.clips_offline, 'clip')} couldn't be checked because the drive isn't connected. "
                   "Restore again when it is.")
    if r.clips_missing:
        out.append(f"No longer on this PC, so left out: {count(r.clips_missing, 'clip')}.")
    if r.clips_changed:
        out.append(f"Left alone because the video is a different one now: {count(r.clips_changed, 'clip')}.")
    if r.problems:
        out.append("These couldn't be restored:\n" + "\n".join(r.problems[:8])
                   + (f"\nand {len(r.problems) - 8} more" if len(r.problems) > 8 else ""))
    if r.need_obs_password:
        out.append("Backups never have your OBS password. Enter it again in Settings > Recording.")
    return "\n\n".join(out)


class BackupPanel(QWidget):
    _found = Signal(object)

    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.backups: list[backup.Backup] = []
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(T.S1)
        self.last = label("Looking for backups…", "strong")
        v.addWidget(self.last)
        self.kept = label("", "caption", T.MUTED, wrap=True)
        v.addWidget(self.kept)
        self.error = label("", "caption", T.DANGER, wrap=True)
        self.error.setTextFormat(Qt.PlainText)
        self.error.hide()
        v.addWidget(self.error)
        v.addSpacing(T.S3)
        row = QHBoxLayout()
        row.setSpacing(T.S2)
        self.now_btn = button("Back up now", self.make_one)
        self.folder_btn = button("Open folder", self.open_folder, icon="folder")
        self.restore_btn = button("Restore…", self.choose, icon="undo")
        for b in (self.now_btn, self.folder_btn, self.restore_btn):
            row.addWidget(b)
        row.addStretch()
        v.addLayout(row)
        v.addSpacing(T.S3)
        v.addWidget(label("In a backup: the names, heroes, favorites and kill moments of your clips, your stats, the "
                          "heroes you taught, and your settings.", "caption", T.TEXT_2, wrap=True))
        v.addWidget(label("Not in a backup: your videos and your OBS password. If a video is gone, a backup can't "
                          "bring it back.", "caption", T.TEXT_2, wrap=True))
        self._found.connect(self.show_backups)
        self.restore_btn.setEnabled(False)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.look()

    def look(self) -> None:
        """Reads every backup, so not on this thread."""
        def work():
            found = backup.backups()
            try:
                self._found.emit(found)
            except RuntimeError:
                pass  # the window is gone
        threading.Thread(target=work, name="clutch-backups", daemon=True).start()

    def show_backups(self, found: list[backup.Backup]) -> None:
        self.backups = found
        daily = [b for b in found if not b.before_restore]
        self.restore_btn.setEnabled(bool(found))
        if daily:
            b = daily[0]
            self.last.setText(f"Last backup: {when(b.made_at)}")
            self.kept.setText(f"It has the details of {count(b.clips, 'clip')} and {count(b.heroes, 'hero')}. "
                              f"{count(len(daily), 'backup')} kept, {backup.KEEP} at most.")
        else:
            self.last.setText("No backup yet")
            self.kept.setText("CLUTCH makes one by itself every day, while you're not playing.")
        self.set_problem(getattr(self.win, "backup_problem", ""))

    def set_problem(self, why: str) -> None:
        self.error.setText(why)
        self.error.setVisible(bool(why))

    def make_one(self) -> None:
        self.win.stats.flush()
        settings = self.win.s
        try:
            common.run_with_progress(self.win, "Making a backup…", lambda _progress: backup.make(settings))
        except Exception as e:  # noqa: BLE001 - whatever went wrong, say it here
            self.win.backup_problem = str(e)
            self.set_problem(str(e))
            return
        self.win.backup_problem = ""
        self.win.toast.pop("Backup made", "It's in CLUTCH's backups folder.", T.GOOD, 1800)
        self.look()

    def open_folder(self) -> None:
        try:
            backup.folder().mkdir(parents=True, exist_ok=True)
            os.startfile(backup.folder())
        except OSError as e:
            self.set_problem(f"Couldn't open the folder: {e.strerror or e}")

    def choose(self) -> None:
        d = RestoreDialog(self.win, self.backups)
        if d.exec() == QDialog.Accepted:
            self.win.restore_backup(d.chosen().path, d.replace.isChecked())
            self.look()
        d.deleteLater()


class RestoreDialog(QDialog):
    def __init__(self, parent: QWidget, found: list[backup.Backup]):
        super().__init__(parent)
        self.setWindowTitle("Restore a backup")
        self.setMinimumWidth(520)
        self.found = found
        v = QVBoxLayout(self)
        v.setContentsMargins(T.S5, T.S5, T.S5, T.S5)
        v.setSpacing(T.S2)
        v.addWidget(label("RESTORE A BACKUP", "title"))
        v.addWidget(label("Your videos aren't in a backup and are never touched.", "body", T.TEXT_2, wrap=True))
        v.addSpacing(T.S2)
        self.list = QListWidget()
        self.list.setAccessibleName("Backups")
        self.list.setStyleSheet("QListWidget::item { padding-left: 10px; }")
        for b in found:
            text = f"{when(b.made_at).capitalize()}   ·   {count(b.clips, 'clip')}, {count(b.heroes, 'hero')}"
            item = QListWidgetItem(text + ("   ·   before a restore" if b.before_restore else ""))
            item.setSizeHint(QSize(0, 34))
            self.list.addItem(item)
        self.list.setCurrentRow(0)
        self.list.setFixedHeight(5 * 34 + 8)
        v.addWidget(self.list)
        v.addSpacing(T.S2)
        self.fill = QRadioButton("Fill in what's missing")
        self.replace = QRadioButton("Replace what I have now")
        for b, words in ((self.fill, "Everything you have now stays as it is."),
                         (self.replace, "Your settings, stats and clip details go back to how they were then. CLUTCH "
                                        "makes a backup of now first, so you can undo it.")):
            v.addWidget(b)
            under = QHBoxLayout()
            under.setContentsMargins(29, 0, 0, T.S1)
            under.addWidget(label(words, "caption", T.MUTED, wrap=b is self.replace))
            v.addLayout(under)
        self.fill.setChecked(True)
        v.addSpacing(T.S2)
        v.addStretch(1)  # all of the room to spare, or the choices would share it
        row = QHBoxLayout()
        row.setSpacing(T.S2)
        row.addStretch()
        row.addWidget(button("Cancel", self.reject))
        self.go = button("Restore", self._go, "primary")
        self.go.setDefault(True)
        row.addWidget(self.go)
        v.addLayout(row)
        self.list.setFocus()

    def chosen(self) -> backup.Backup:
        return self.found[self.list.currentRow()]

    def _go(self) -> None:
        if self.list.currentRow() < 0:
            return
        if self.replace.isChecked() and not confirm(
                self, "Replace what you have now?", f"Your settings, stats and clip details go back to "
                f"{when(self.chosen().made_at)}. Names and favorites you changed since then are replaced.",
                "Replace", danger=True):
            return
        self.accept()


def tell(parent: QWidget, r: backup.Restored) -> None:
    (QMessageBox.warning if r.problems else QMessageBox.information)(parent, "Restore a backup", in_words(r))
