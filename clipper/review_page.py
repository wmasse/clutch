"""The Review page: watch each new clip, then keep, trim, upload or bin it."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QStackedWidget, QVBoxLayout, QWidget)

from . import theme as T
from .common import bin_clip, page_header as _page_header, retry as _retry, run_with_progress
from .settings import DATA_DIR
from .store import ClipItem
from .widgets import ClipCard, Player, TrimRow, UploadDialog, fill_hero_combo, hero_color, lbl

if TYPE_CHECKING:
    from .gui import MainWindow


class _Queue(QListWidget):
    """Review queue: prefers 370px, but gives way (to 300) before the player's buttons do."""

    def sizeHint(self) -> QSize:
        return QSize(370, 400)


class ReviewPage(QWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.setObjectName("page")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)
        outer.addLayout(_page_header("REVIEW", "Keep the bangers. Bin the rest."))
        root = QHBoxLayout()
        root.setSpacing(24)
        outer.addLayout(root, 1)

        self.list = _Queue()  # 370 wide when there's room, down to 300 in a small window
        self.list.setMinimumWidth(300)
        self.list.setMaximumWidth(370)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.currentRowChanged.connect(self._select)
        root.addWidget(self.list)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        empty = QWidget()
        ev = QVBoxLayout(empty)
        ev.addStretch()
        big = lbl("ALL CAUGHT UP", font=T.Fonts.disp(44))
        big.setAlignment(Qt.AlignCenter)
        ev.addWidget(big)
        sub = lbl("New clips land here the moment they're captured. Go frag.", "muted")
        sub.setAlignment(Qt.AlignCenter)
        ev.addWidget(sub)
        ev.addStretch()
        self.stack.addWidget(empty)

        content = QWidget()
        cv = QVBoxLayout(content)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(12)
        top = QHBoxLayout()
        self.title = lbl("", font=T.Fonts.disp(36))
        top.addWidget(self.title)
        top.addStretch()
        self.chip = T.HeroChip("", T.MUTED)
        top.addWidget(self.chip)
        cv.addLayout(top)
        self.meta = lbl("", "muted")
        self.meta.setWordWrap(True)  # wraps in a narrow window instead of forcing it wider
        cv.addWidget(self.meta)
        self.player = Player()
        cv.addWidget(self.player, 1)

        cv.addLayout(TrimRow(self.player, self.export))
        self.player.slider.trimChanged.connect(self._trim_changed)

        edit = QHBoxLayout()
        edit.addWidget(lbl("HERO", "h2"))
        self.hero = QComboBox()
        self.hero.setMinimumWidth(180)
        self.hero.setMaxVisibleItems(18)
        edit.addWidget(self.hero)
        edit.addSpacing(12)
        edit.addWidget(lbl("NAME", "h2"))
        self.rename = QLineEdit()
        self.rename.setPlaceholderText("Optional, e.g. 'Nano blade 5k on Lijiang'")
        edit.addWidget(self.rename, 1)
        cv.addLayout(edit)

        actions = QHBoxLayout()
        actions.setSpacing(14)
        self.del_btn = T.SlantButton("Delete", T.DANGER, filled=False, hint="X  ·  Del")
        self.up_btn = T.SlantButton("Keep + Upload", T.ACCENT_2, filled=False, hint="U")
        self.keep_btn = T.SlantButton("Keep", T.ACCENT, hint="K  ·  Enter")
        for b in (self.del_btn, self.up_btn, self.keep_btn):
            b.setMinimumHeight(58)
            actions.addWidget(b, 1)
        self.del_btn.clicked.connect(self.discard)
        self.up_btn.clicked.connect(lambda: self.keep(upload=True))
        self.keep_btn.clicked.connect(self.keep)
        cv.addLayout(actions)
        self.stack.addWidget(content)

        # QLineEdit claims plain letters/Delete while typing, so these never fire mid-rename.
        for keys, fn in ((("K", "Return", "Enter"), self.keep), (("X", "Delete"), self.discard),
                         (("U",), lambda: self.keep(upload=True)), (("Space",), self.player.toggle),
                         (("Left",), lambda: self.player.seek(-2000)), (("Right",), lambda: self.player.seek(2000)),
                         (("I",), self.player.mark_in), (("O",), self.player.mark_out),
                         (("Escape",), self.player.clear_trim), (("E",), self.export),
                         (("Period",), lambda: self.player.jump_marker(1)),
                         (("Comma",), lambda: self.player.jump_marker(-1))):
            for k in keys:
                QShortcut(QKeySequence(k), self, activated=fn, context=Qt.WidgetWithChildrenShortcut,
                          autoRepeat=fn not in (self.keep, self.discard))  # holding X mustn't bin them all
        QShortcut(QKeySequence("Down"), self, activated=lambda: self._step(1), context=Qt.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence("Up"), self, activated=lambda: self._step(-1), context=Qt.WidgetWithChildrenShortcut)

        self.items: list[ClipItem] = []
        self._loaded = None
        self._draft = None  # (clip, trim) while the player is closed because you went into the game
        self._busy = False  # trimming/moving: don't let anything reopen (and lock) the file

    def _step(self, d: int) -> None:
        if self.items:
            self.list.setCurrentRow(max(0, min(len(self.items) - 1, self.list.currentRow() + d)))

    def refresh(self, keep_row: int | None = None) -> None:
        cur = self.current()
        cur_path = cur.path if cur else None
        self.items = self.win.store.review_clips()
        self.list.blockSignals(True)
        self.list.clear()
        row_to_select = 0
        for i, it in enumerate(self.items):
            card = ClipCard(it, self.win.s)
            li = QListWidgetItem()
            li.setSizeHint(card.sizeHint())
            self.list.addItem(li)
            self.list.setItemWidget(li, card)
            self.win.thumbs.request(it.path, card.set_thumb)
            if it.path == cur_path:
                row_to_select = i
        self.list.blockSignals(False)
        if keep_row is not None:
            row_to_select = min(keep_row, len(self.items) - 1)
        self.win.set_review_count(len(self.items))
        if cur_path and keep_row is None and self.items and self.items[row_to_select].path == cur_path:
            # still on the same clip: leave the name, hero and trim you're working on alone
            self.list.blockSignals(True)
            self.list.setCurrentRow(row_to_select)
            self.list.blockSignals(False)
            it = self.items[row_to_select]
            if it.hero != cur.hero:  # found out who you were playing meanwhile
                self.chip.set(it.hero, hero_color(it.hero, self.win.s))
                if self.hero.currentText() == cur.hero:
                    self.hero.setCurrentText(it.hero)
            self.load_current()
            return
        if not self.items:
            self.unload()
            self.list.hide()  # empty state uses the full width so it sits centred
            self.stack.setCurrentIndex(0)
            return
        self.list.show()
        self.stack.setCurrentIndex(1)
        if self.list.currentRow() != row_to_select:
            self.list.setCurrentRow(row_to_select)
        else:
            self._select(row_to_select)

    def current(self) -> ClipItem | None:
        r = self.list.currentRow()
        return self.items[r] if 0 <= r < len(self.items) else None

    def _select(self, row: int) -> None:
        it = self.current()
        if not it:
            return
        self.title.setText(it.title)
        self.chip.set(it.hero, hero_color(it.hero, self.win.s))
        m = it.meta
        parts = []
        if m.get("kills"):
            parts.append(f"{m['kills']} kills in {m.get('combo_seconds', 0):.1f}s")
        if m.get("headshots"):
            parts.append(f"{m['headshots']} lethal headshot{'s' if m['headshots'] != 1 else ''}")
        parts.append(it.when.strftime("%a %b %d, %H:%M"))
        if m.get("markers"):
            parts.append("◆ press , and . to jump between kills")
        self.meta.setText("   ·   ".join(parts))
        fill_hero_combo(self.hero, self.win.s)
        self.hero.setCurrentText(it.hero)
        self.rename.clear()
        self._loaded = self._draft = None
        self.load_current()
        self._trim_changed()
        self.list.setFocus()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.load_current()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.player.player.pause()  # no sound from a page you can't see

    def load_current(self) -> None:
        """Load the selected clip into the player, unless you're in game (saves memory) or the
        window is hidden. Called again when you come back to CLUTCH, so it never stays black."""
        it = self.current()
        if self._busy or not it or self.win.gaming or not self.isVisible() or self._loaded == it.path:
            return
        self._loaded = it.path
        draft, self._draft = self._draft, None
        self.player.start_at_action = self.win.s["general"].get("start_at_action", True)
        self.player.load(it.path, autoplay=self.win.isActiveWindow(), markers=it.meta.get("markers"),
                         sounds=it.meta.get("audio_tracks"),
                         trim=draft[1] if draft and draft[0] == it.path else None)

    def unload(self) -> None:
        if self._loaded and self.player.slider.has_trim():  # put back when the clip is shown again
            self._draft = (self._loaded, self.player.trim_seconds())
        self.player.release()
        self._loaded = None

    def _trim_changed(self) -> None:
        self.keep_btn.hint = "K  ·  trimmed" if self.player.slider.has_trim() else "K  ·  Enter"
        self.keep_btn.updateGeometry()
        self.keep_btn.update()

    def export(self) -> None:
        from .widgets import ExportDialog
        it = self.current()
        if it:
            ExportDialog(it, self.win.s, self.player.trim_seconds(), self.win).exec()

    def keep(self, upload: bool = False) -> None:
        if self._busy:
            return
        self._busy = True
        try:
            dst = self._keep()
        finally:
            self._busy = False
        self.load_current()
        if dst and upload:
            from .recorder import read_sidecar
            UploadDialog(ClipItem(dst, read_sidecar(dst)), self.win.s, self.win).exec()

    def _keep(self) -> Path | None:
        it = self.current()
        if not it:
            return None
        row = self.list.currentRow()
        a, b = self.player.trim_seconds()
        duration = self.player.player.duration() / 1000
        hero, name = self.hero.currentText(), self.rename.text()  # now: new clips may arrive while it trims
        trimmed = None
        self.unload()
        if b is not None or a > 0:
            from . import editing as E
            tmp_dir = DATA_DIR / "tmp"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            tmp = tmp_dir / f"{it.path.stem}.mp4"
            try:
                trimmed = run_with_progress(self, "Trimming…", lambda cb: E.export_trim(it.path, tmp, a, b, cb,
                                                                                            all_tracks=True))
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "Couldn't trim clip", f"{e}\n\nThe clip is still in Review, untouched.")
                return None
        try:
            dst = _retry(lambda: self.win.store.keep(it, hero, name))
            self.win.stats.add("kept")
            if trimmed:
                dst = self.win.store.swap_in_trim(dst, trimmed, duration, a, b if b is not None else duration)
        except OSError as e:
            QMessageBox.warning(self, "Couldn't keep clip", str(e))
            return None
        self.win.toast.pop("Saved", f"{hero}  ·  {dst.name}", T.GOOD, 1800)
        self.refresh(keep_row=row)
        self.win.library.dirty = True
        return dst

    def discard(self) -> None:
        it = self.current()
        if self._busy or not it:  # X again while this clip is still being deleted
            return
        row = self.list.currentRow()
        self._busy = True
        try:
            self.unload()
            self.win.note_binned(bin_clip(self.win.store, it))
        except OSError as e:
            QMessageBox.warning(self, "Couldn't delete clip", str(e))
            return
        finally:
            self._busy = False
        self.refresh(keep_row=row)
