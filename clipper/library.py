"""Library: pick a hero, see their clips, watch and edit them. All inside the main window."""
from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (QApplication, QComboBox, QFrame, QGridLayout, QHBoxLayout, QInputDialog, QLineEdit,
                               QListView, QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton, QScrollArea,
                               QStackedWidget, QVBoxLayout, QWidget)

from . import theme as T
from .common import bin_clip, page_header, retry, run_with_progress
from .detect import safe_name
from .engine import teach_hero_from_screen
from .heroes import ROLE_COLORS, all_heroes, role_of
from .settings import DATA_DIR, save_settings
from .store import ClipItem, fmt_size
from .widgets import ExportDialog, LibTile, Player, TrimRow, UploadDialog, fill_hero_combo, lbl

if TYPE_CHECKING:
    from .gui import MainWindow

HEROES, CLIPS, CLIP = 0, 1, 2  # the three views


def ghost(text: str, fn, tip: str = "") -> QPushButton:
    b = QPushButton(text)
    b.setObjectName("ghost")
    b.setToolTip(tip)
    b.clicked.connect(lambda *_: fn())
    return b


# =============================================================================== heroes
class HeroTile(QPushButton):
    def __init__(self, hero: str, color: str, clips: int, learned: bool, again: bool = False):
        super().__init__()
        self.again = again  # taught, but no icons are readable in that snapshot
        if again:
            self.setToolTip("Something covered the ability icons when this hero was taught. Teach it again.")
        self.hero, self.color, self.clips, self.learned = hero, QColor(color), clips, learned
        self.setAccessibleName(hero)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(160, 64)
        self.setAttribute(Qt.WA_Hover)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self.rect().adjusted(2, 2, -2, -2)
        rf = QRectF(r)
        lit = self.underMouse() or self.hasFocus()
        path = T.slant_path(rf, 12)
        p.fillPath(path, QColor(T.RAISED if lit or self.clips else T.PANEL))
        p.fillPath(T.slant_path(QRectF(rf.left() + 6, rf.top(), 6, rf.height()), 12), self.color)
        p.setPen(QPen(QColor(T.ACCENT if lit else T.LINE), 2 if lit else 1))
        p.drawPath(path)
        p.setPen(QColor(T.TEXT))
        size = 15
        while size > 10:  # shrink long names (Junker Queen, Wrecking Ball) to fit the tile
            p.setFont(T.Fonts.disp(size))
            if p.fontMetrics().horizontalAdvance(self.hero.upper()) <= r.width() - 44:
                break
            size -= 1
        p.drawText(r.adjusted(24, 6, -8, -26), Qt.AlignLeft | Qt.AlignVCenter, self.hero.upper())
        p.setFont(QFont(T.Fonts.body, 8, QFont.Bold if self.clips else QFont.Normal))
        p.setPen(QColor(T.ACCENT if self.clips else T.MUTED))
        sub = f"{self.clips} clip{'s' if self.clips != 1 else ''}"
        p.drawText(r.adjusted(22, 30, -8, -6), Qt.AlignLeft | Qt.AlignVCenter, sub)
        p.setFont(QFont(T.Fonts.body, 8))
        if self.again:
            p.setPen(QColor(T.DANGER))
            p.drawText(r.adjusted(0, 30, -14, -6), Qt.AlignRight | Qt.AlignVCenter, "TEACH AGAIN")
        elif self.learned:
            p.setPen(QColor(T.GOOD))
            p.drawText(r.adjusted(0, 30, -14, -6), Qt.AlignRight | Qt.AlignVCenter, "● LEARNED")


class HeroGrid(QWidget):
    def __init__(self, page: "LibraryPage"):
        super().__init__()
        self.page, self.win = page, page.win
        v = QVBoxLayout(self)
        v.setContentsMargins(28, 24, 28, 24)
        v.setSpacing(12)
        head = QHBoxLayout()
        head.addLayout(page_header("LIBRARY", "Click a hero to see their clips."))
        head.addStretch()
        self.all_btn = ghost("All clips", lambda: page.open_hero(None), "Every clip you kept, from every hero")
        head.addWidget(self.all_btn, 0, Qt.AlignBottom)
        head.addWidget(ghost("+ Add hero", self._add_hero, "For heroes released after this version of CLUTCH"),
                       0, Qt.AlignBottom)
        v.addLayout(head)
        row = QHBoxLayout()
        self.mode = lbl("", "muted")
        self.mode.setWordWrap(True)  # wraps instead of pushing the window wider
        self.unlock = ghost("Back to auto-detect", lambda: self.win.set_manual_hero(""))
        row.addWidget(self.mode, 1)
        row.addWidget(self.unlock)
        v.addLayout(row)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setMinimumWidth(360)  # the grid reflows to fit; it must not push the window wider
        v.addWidget(self.scroll, 1)
        self._built_cols = 0

    def _cols(self) -> int:
        """As many 160px tiles as fit, so the grid never forces the window wider or gets cut off."""
        avail = self.scroll.viewport().width() if self.scroll.isVisible() else self.width() - 80
        return max(2, (avail - 24) // (160 + 8))

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.build()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        if self.isVisible() and self._cols() != self._built_cols:
            QTimer.singleShot(0, self.build)  # after the resize settles

    def build(self) -> None:
        from .detect import fix_garbled_names
        counts: dict[str, int] = {}
        for c in self.page.clips():
            counts[c.hero] = counts.get(c.hero, 0) + 1
        hero_dir = DATA_DIR / "heroes"
        if hero_dir.exists():
            fix_garbled_names(hero_dir)
        cols = self._built_cols = self._cols()
        eng = self.win.runner.engine if self.win.runner else None
        again = set(eng.hero_det.unusable) if eng else set()
        old = self.scroll.verticalScrollBar().value()
        body = QWidget()
        body.setObjectName("page")
        bv = QVBoxLayout(body)
        bv.setSpacing(6)
        roles = dict(all_heroes(self.win.s["heroes"].get("extra")))
        known = {n for names in roles.values() for n in names}
        other = sorted(set(counts) - known)  # Unknown, or a hero that isn't on the list
        if other:
            roles["Other"] = other
        for role, names in roles.items():
            color = ROLE_COLORS.get(role, T.MUTED)
            t = lbl(role.upper(), font=T.Fonts.disp(18))
            t.setStyleSheet(f"color:{color}; margin-top:10px;")
            bv.addWidget(t)
            grid = QGridLayout()
            grid.setSpacing(8)
            for i, n in enumerate(names):
                tile = HeroTile(n, color, counts.get(n, 0), (hero_dir / f"{safe_name(n)}.png").exists(), n in again)
                tile.clicked.connect(lambda _=False, n=n: self.page.open_hero(n))
                grid.addWidget(tile, i // cols, i % cols)
            grid.setColumnStretch(cols, 1)
            bv.addLayout(grid)
        bv.addStretch()
        self.scroll.setWidget(body)
        QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(old))
        self.all_btn.setText(f"All clips ({sum(counts.values())})")
        self.update_mode()

    def update_mode(self) -> None:
        mh = self.win.s["heroes"].get("manual_hero")
        self.unlock.setVisible(bool(mh))
        self.mode.setText(f"Locked to {mh}: every new clip is tagged {mh}." if mh else
                          "New clips are tagged by reading your ability bar. If a hero isn't marked Learned, "
                          "open them and press Teach.")

    def _add_hero(self) -> None:
        name, ok = QInputDialog.getText(self, "Add hero", "Hero name:")
        if not ok or not name.strip():
            return
        role, ok = QInputDialog.getItem(self, "Add hero", "Role:", ["Tank", "Damage", "Support"], 1, False)
        if not ok:
            return
        extra = self.win.s["heroes"].setdefault("extra", {})
        extra.setdefault(role, [])
        if name.strip() not in extra[role]:
            extra[role].append(name.strip())
        save_settings(self.win.raw_settings())
        self.build()


# =============================================================================== one hero's clips
class ClipGrid(QWidget):
    taught = Signal(str, str)

    def __init__(self, page: "LibraryPage"):
        super().__init__()
        self.page, self.win = page, page.win
        self.hero: Optional[str] = None  # None = every hero
        self.taught.connect(self._taught)
        v = QVBoxLayout(self)
        v.setContentsMargins(28, 24, 28, 24)
        v.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(16)
        self.back = ghost("‹  Heroes", page.show_heroes, "Back to all heroes (Esc)")
        head.addWidget(self.back)
        self.title = lbl("", "h1")
        head.addWidget(self.title)
        self.count = lbl("", "muted")
        head.addWidget(self.count)
        head.addStretch()
        self.lock_btn = ghost("Lock", self._lock)
        self.teach_btn = ghost("Teach", self._teach, "Shows CLUTCH this hero's ability icons. You get 5 seconds to "
                                                     "switch to the game, alive and with your abilities ready.")
        head.addWidget(self.lock_btn)
        head.addWidget(self.teach_btn)
        v.addLayout(head)

        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search")
        self.search.setMinimumWidth(90)
        self.role = QComboBox()
        self.role.addItems(["All roles", "Tank", "Damage", "Support"])
        self.sort = QComboBox()
        self.sort.addItems(["Newest", "Best plays", "Most kills", "Most lethal headshots", "Favorites first", "Oldest"])
        self.fav_only = ghost("★  Favorites", lambda: None)
        self.fav_only.setCheckable(True)
        self.used = QComboBox()
        self.used.addItems(["Used or not", "Not used yet", "Used in montage"])
        self.used.setToolTip("Show only clips that have, or haven't, been in a montage")
        self.used.currentTextChanged.connect(self.populate)
        for w in (self.sort, self.used):
            w.setMinimumWidth(100)  # shrink these in a small window instead of making the window wider
        self.montage_btn = ghost("Montage", self.montage,
                                 "Ctrl+click or Shift+click two or more clips, then join them into one video")
        self.montage_btn.setEnabled(False)
        folder = ghost("Folder", self._folder, "Open these clips in Explorer")
        self.search.textChanged.connect(self.populate)
        self.role.currentTextChanged.connect(self.populate)
        self.sort.currentTextChanged.connect(self.populate)
        self.fav_only.toggled.connect(self.populate)
        bar.addWidget(self.search, 1)
        for w in (self.role, self.sort, self.used, self.fav_only, self.montage_btn, folder):
            bar.addWidget(w)
        v.addLayout(bar)

        self.empty = lbl("", "muted")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setWordWrap(True)
        v.addWidget(self.empty, 1)
        self.list = QListWidget()
        self.list.setViewMode(QListView.IconMode)
        self.list.setResizeMode(QListView.Adjust)
        self.list.setMovement(QListView.Static)
        self.list.setSpacing(6)
        self.list.setUniformItemSizes(True)
        self.list.setSelectionMode(QListWidget.ExtendedSelection)
        self.list.itemSelectionChanged.connect(self._sel_changed)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        self.list.itemActivated.connect(self.watch)  # double-click, or Enter on a selected clip
        v.addWidget(self.list, 1)
        for key, fn in (("Escape", page.show_heroes), ("F2", self._rename_selected)):
            QShortcut(QKeySequence(key), self, activated=fn, context=Qt.WidgetWithChildrenShortcut)
        self._countdown, self._teaching = 0, ""
        self._timer = QTimer(self, interval=1000, timeout=self._tick)

    # ---- content
    def show_hero(self, hero: Optional[str]) -> None:
        self.hero = hero
        for w in (self.search, self.role, self.used, self.fav_only):  # start each hero with nothing filtered out
            w.blockSignals(True)
        self.used.setCurrentIndex(0)
        self.search.clear()
        self.role.setCurrentIndex(0)
        self.fav_only.setChecked(False)
        for w in (self.search, self.role, self.used, self.fav_only):
            w.blockSignals(False)
        self.title.setText((hero or "All clips").upper())
        real = bool(hero) and hero != "Unknown"
        self.role.setVisible(not hero)
        self.lock_btn.setVisible(real)
        self.teach_btn.setVisible(real)
        self.update_mode()
        self.populate()

    def update_mode(self) -> None:
        locked = bool(self.hero) and self.win.s["heroes"].get("manual_hero") == self.hero
        self.lock_btn.setText("Unlock" if locked else "Lock")
        self.lock_btn.setToolTip("Go back to detecting your hero automatically" if locked else
                                 f"Tag every new clip as {self.hero} until you unlock")

    def shown(self) -> list[ClipItem]:
        return [self.list.item(r).data(Qt.UserRole) for r in range(self.list.count())]

    def populate(self) -> None:
        q = self.search.text().lower().strip()
        role, extra = self.role.currentText(), self.win.s["heroes"].get("extra")
        mine = [c for c in self.page.clips() if not self.hero or c.hero == self.hero]
        items = [c for c in mine
                 if (role == "All roles" or role_of(c.hero, extra) == role)
                 and (not self.fav_only.isChecked() or c.meta.get("fav"))
                 and (self.used.currentIndex() == 0 or bool(c.montages) == (self.used.currentIndex() == 2))
                 and (not q or q in c.path.stem.lower() or q in c.title.lower() or q in c.hero.lower())]
        key = {"Most kills": lambda c: -c.meta.get("kills", 0), "Oldest": lambda c: c.when,
               "Best plays": lambda c: (-c.meta.get("score", 0), -c.meta.get("kills", 0), -c.meta.get("headshots", 0)),
               "Favorites first": lambda c: not c.meta.get("fav"),
               "Most lethal headshots": lambda c: -c.meta.get("headshots", 0)}.get(self.sort.currentText())
        if key:
            items.sort(key=key)
        self.list.clear()
        for it in items:
            tile = LibTile(it, self.win.s)
            li = QListWidgetItem()
            li.setData(Qt.UserRole, it)
            li.setSizeHint(tile.sizeHint())
            self.list.addItem(li)
            self.list.setItemWidget(li, tile)
            self.win.thumbs.request(it.path, tile.set_thumb)
        size = fmt_size(sum(c.path.stat().st_size for c in items if c.path.exists()))
        self.count.setText(f"{len(items)} clip{'s' if len(items) != 1 else ''}" + (f"  ·  {size}" if items else ""))
        self.list.setVisible(bool(items))
        self.empty.setVisible(not items)
        self.empty.setText("No clips match these filters." if mine else
                           f"No {self.hero} clips yet. Clips you keep in Review show up here." if self.hero else
                           "No clips yet. Clips you keep in Review show up here.")

    def _folder(self) -> None:
        d = self.win.store.save_dir
        mine = d / safe_name(self.hero) if self.hero else d
        os.startfile(mine if mine.exists() else d)

    def _sel_changed(self) -> None:
        n = len(self.list.selectedItems())
        self.montage_btn.setEnabled(n >= 2)
        self.montage_btn.setText(f"Montage ({n})" if n >= 2 else "Montage")

    # ---- clip actions
    def watch(self, li) -> None:
        if li is not None:
            self.page.open_clip(self.shown(), self.list.row(li))

    def _menu(self, pos) -> None:
        li = self.list.itemAt(pos)
        if not li:
            return
        it: ClipItem = li.data(Qt.UserRole)
        m = QMenu(self)
        m.addAction("▶  Watch and edit", lambda: self.watch(li))
        m.addAction("Rename…\tF2", lambda: self._rename(it))
        m.addAction("Unfavorite" if it.meta.get("fav") else "★  Favorite", lambda: self._fav(it))
        m.addAction("Mark as not used in a montage" if it.montages else "Mark as used in a montage",
                    lambda: self._mark_used(it))
        m.addAction("Export (Discord, Shorts, one sound)…", lambda: ExportDialog(it, self.win.s, parent=self.win).exec())
        m.addAction("Copy file (paste into Discord)", lambda: self._copy(it))
        m.addSeparator()
        m.addAction("Upload to YouTube…", lambda: UploadDialog(it, self.win.s, self.win).exec())
        if it.meta.get("youtube_url"):
            m.addAction("Copy YouTube link", lambda: QApplication.clipboard().setText(it.meta["youtube_url"]))
        sub = m.addMenu("Change hero")
        for role, names in all_heroes(self.win.s["heroes"].get("extra")).items():
            rm = sub.addMenu(role)
            for n in names:
                rm.addAction(n, lambda n=n: self._retag(it, n))
        m.addAction("Open in another player", lambda: os.startfile(it.path))
        m.addAction("Show in Explorer", lambda: subprocess.Popen(["explorer", "/select,", str(it.path)]))
        m.addSeparator()
        m.addAction("Move to Recycle Bin", lambda: self._delete(it))
        m.exec(self.list.mapToGlobal(pos))

    def _rename_selected(self) -> None:
        sel = self.list.selectedItems()
        if len(sel) == 1:
            self._rename(sel[0].data(Qt.UserRole))

    def _rename(self, it: ClipItem) -> None:
        name, ok = QInputDialog.getText(self, "Rename clip", "Clip name:", text=it.meta.get("title") or it.title)
        if ok and name.strip():
            self._do(lambda: self.win.store.rename(it, name), "Couldn't rename clip")

    def _do(self, fn, problem: str) -> None:
        try:
            retry(fn)
        except OSError as e:
            QMessageBox.warning(self, problem, str(e))
        self.page.reload()

    def _fav(self, it: ClipItem) -> None:
        self.page.toggle_fav(it)
        self.populate()

    def _mark_used(self, it: ClipItem) -> None:
        from .recorder import set_montages
        self._do(lambda: set_montages(it.path, [] if it.montages else ["Marked by hand"]), "Couldn't change the tag")

    def _copy(self, it: ClipItem) -> None:
        from .widgets import copy_file_to_clipboard
        copy_file_to_clipboard(it.path)
        self.win.toast.pop("Copied", f"{it.path.name}: paste it into Discord with Ctrl+V", T.ACCENT_2, 2500)

    def _retag(self, it: ClipItem, hero: str) -> None:
        self._do(lambda: self.win.store.retag(it, hero), "Couldn't change hero")

    def _delete(self, it: ClipItem) -> None:
        self._do(lambda: self.win.store.discard(it), "Couldn't delete clip")

    def montage(self) -> None:
        from . import editing as E
        from .widgets import show_in_folder
        # oldest first reads like a story; the order you see is newest first
        items = sorted((li.data(Qt.UserRole) for li in self.list.selectedItems()), key=lambda c: c.when)
        if len(items) < 2:
            return
        out_dir = Path(self.win.s["recorder"].get("export_dir") or self.win.store.save_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        heroes = sorted({c.hero for c in items})
        name = safe_name(f"Montage {time.strftime('%Y-%m-%d %H.%M')} - {heroes[0] if len(heroes) == 1 else 'Mixed'}")
        dst = E.unique_path(out_dir / f"{name}.mp4")
        try:
            run_with_progress(self, f"Making a montage of {len(items)} clips…",
                              lambda cb: E.export_montage([c.path for c in items], dst, cb))
        except Exception as e:  # noqa: BLE001
            if dst.exists():
                dst.unlink()
            QMessageBox.warning(self, "Montage failed", str(e))
            return
        from .recorder import read_sidecar, set_montages
        for c in items:
            set_montages(c.path, (read_sidecar(c.path).get("montages") or []) + [dst.stem])
        self.page.reload()
        self.win.toast.pop("Montage ready", dst.name, T.GOOD, 3000)
        show_in_folder(dst)

    # ---- hero detection
    def _lock(self) -> None:
        locked = self.win.s["heroes"].get("manual_hero") == self.hero
        self.win.set_manual_hero("" if locked else self.hero or "")

    def _teach(self) -> None:
        self._countdown, self._teaching = 5, self.hero or ""
        self.teach_btn.setEnabled(False)
        self.teach_btn.setText("5…")
        self.win.toast.pop(f"Teaching {self._teaching}", "Switch to Overwatch now: 5 seconds.", T.ACCENT, 4000)
        self._timer.start()

    def _tick(self) -> None:
        self._countdown -= 1
        if self._countdown > 0:
            self.teach_btn.setText(f"{self._countdown}…")
            return
        self._timer.stop()
        hero = self._teaching

        def work():
            try:
                self.taught.emit(hero, teach_hero_from_screen(self.win.s, hero))
            except Exception as e:  # noqa: BLE001
                self.taught.emit(hero, f"ERROR {e}")

        threading.Thread(target=work, daemon=True).start()

    def _taught(self, hero: str, result: str) -> None:
        self.teach_btn.setEnabled(True)
        self.teach_btn.setText("Teach")
        if result.startswith("ERROR"):
            self.win.toast.pop("Couldn't learn hero", result[6:], T.DANGER)
            return
        self.win.runner_reload_heroes()
        self.win.toast.pop(f"Learned {hero}", "Clips will now be tagged automatically.", T.GOOD)


# =============================================================================== one clip
class ClipPage(QWidget):
    """Watch and edit one saved clip: same trimming and kill markers as Review, plus rename."""

    def __init__(self, page: "LibraryPage"):
        super().__init__()
        self.page, self.win = page, page.win
        self.items: list[ClipItem] = []
        self.i = 0
        self._busy = False
        self._loaded: Optional[Path] = None
        self.v = v = QVBoxLayout(self)
        self.MARGINS = (28, 20, 28, 20)
        v.setContentsMargins(*self.MARGINS)
        v.setSpacing(10)

        self.head = QWidget()
        hv = QVBoxLayout(self.head)
        hv.setContentsMargins(0, 0, 0, 0)
        hv.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.back = ghost("‹  Back", self.close_clip, "Back to the clips (Esc)")
        row.addWidget(self.back)
        self.name = QLineEdit()
        self.name.setFont(T.Fonts.disp(18))
        self.name.setMinimumWidth(140)
        self.name.setMaxLength(100)
        self.name.setToolTip("Click to rename (F2). Enter saves, Esc cancels.")
        self.name.editingFinished.connect(self.rename)
        row.addWidget(self.name, 1)
        row.addWidget(ghost("Rename", self._edit_name, "Give this clip a new name (F2)"))
        self.pos = lbl("", "muted")
        row.addWidget(self.pos)
        self.prev = ghost("‹  Prev", lambda: self.step(-1), "Previous clip (↑)")
        self.next = ghost("Next  ›", lambda: self.step(1), "Next clip (↓)")
        row.addWidget(self.prev)
        row.addWidget(self.next)
        hv.addLayout(row)
        self.info = lbl("", "muted")
        self.info.setWordWrap(True)
        hv.addWidget(self.info)
        v.addWidget(self.head)

        self.player = Player(fullscreen=self.toggle_fullscreen)
        self.player.video.setMinimumHeight(200)
        v.addWidget(self.player, 1)

        self.tools = QWidget()
        tv = QVBoxLayout(self.tools)
        tv.setContentsMargins(0, 0, 0, 0)
        tv.setSpacing(10)
        self.trim = TrimRow(self.player, self.export)
        self.save_trim = QPushButton("Save trim · S")
        self.save_trim.setObjectName("primary")
        self.save_trim.setToolTip("Keep only the trimmed part. The full clip goes to the Recycle Bin.")
        self.save_trim.clicked.connect(self.do_trim)
        self.trim.addWidget(self.save_trim)
        self.player.slider.trimChanged.connect(lambda: self.save_trim.setEnabled(self.player.slider.has_trim()))
        tv.addLayout(self.trim)
        low = QHBoxLayout()
        low.addWidget(lbl("HERO", "h2"))
        self.hero = QComboBox()
        self.hero.setMinimumWidth(150)
        self.hero.setMaxVisibleItems(18)
        self.hero.activated.connect(self.retag)
        low.addWidget(self.hero)
        low.addStretch()
        self.fav = ghost("", self.toggle_fav)
        low.addWidget(self.fav)
        low.addWidget(ghost("Upload · U", self.upload, "Upload to YouTube"))
        low.addWidget(ghost("Delete · X", self.delete, "Move this clip to the Recycle Bin"))
        tv.addLayout(low)
        v.addWidget(self.tools)

        for w in self.findChildren(QWidget):  # keep keys for the shortcuts below
            if isinstance(w, (QPushButton, QComboBox)):
                w.setFocusPolicy(Qt.NoFocus)
        self.setFocusPolicy(Qt.StrongFocus)
        self.name.installEventFilter(self)
        self.player.video.installEventFilter(self)
        p = self.player
        once = (self.delete, self.upload, self.export, self.do_trim, self.toggle_fullscreen)
        for keys, fn in ((("F",), self.toggle_fullscreen), (("Escape",), self.escape), (("Space",), p.toggle),
                         (("Left",), lambda: p.seek(-2000)), (("Right",), lambda: p.seek(2000)),
                         (("Up",), lambda: self.step(-1)), (("Down",), lambda: self.step(1)),
                         (("Comma",), lambda: p.jump_marker(-1)), (("Period",), lambda: p.jump_marker(1)),
                         (("I",), p.mark_in), (("O",), p.mark_out), (("S",), self.do_trim), (("E",), self.export),
                         (("U",), self.upload), (("X", "Delete"), self.delete), (("M",), p.toggle_mute),
                         (("F2",), self._edit_name)):
            for k in keys:
                QShortcut(QKeySequence(k), self, activated=fn, context=Qt.WidgetWithChildrenShortcut,
                          autoRepeat=fn not in once)

    # ---- showing clips
    def current(self) -> Optional[ClipItem]:
        return self.items[self.i] if 0 <= self.i < len(self.items) else None

    def open(self, items: list[ClipItem], i: int) -> None:
        self.items, self.i = items, i
        self.show_clip()

    def show_clip(self) -> None:
        it = self.current()
        if not it:
            self.page.close_clip()
            return
        m = it.meta
        self.name.setText(it.title)
        bits = [it.hero]
        if m.get("kills"):
            bits.append(f"{m['kills']} kill{'s' if m['kills'] != 1 else ''}")
        if m.get("headshots"):
            bits.append(f"{m['headshots']} lethal headshot{'s' if m['headshots'] != 1 else ''}")
        bits.append(it.when.strftime("%a %b %d, %H:%M"))
        if m.get("markers"):
            red = f", <span style='color:{T.DANGER}'>◆</span> lethal headshot" if any(
                k.get("hs") for k in m["markers"]) else ""
            bits.append(f"◆ kill{red}: press , and . to jump")
        self.info.setText(" &nbsp;·&nbsp; ".join(bits))
        self.pos.setText(f"{self.i + 1} / {len(self.items)}")
        self.prev.setEnabled(self.i > 0)
        self.next.setEnabled(self.i < len(self.items) - 1)
        fill_hero_combo(self.hero, self.win.s)
        if self.hero.findText(it.hero) < 0:
            self.hero.addItem(it.hero)
        self.hero.setCurrentText(it.hero)
        self.fav.setText("★  Favorited" if m.get("fav") else "☆  Favorite")
        self._loaded = None
        self.load()
        self.save_trim.setEnabled(False)
        self.setFocus()

    def load(self) -> None:
        """Load the clip unless you're in game (saves memory) or it isn't on screen."""
        it = self.current()
        if self._busy or not it or self.win.gaming or not self.isVisible() or self._loaded == it.path:
            return
        self._loaded = it.path
        self.player.start_at_action = self.win.s["general"].get("start_at_action", True)
        self.player.load(it.path, self.win.isActiveWindow(), it.meta.get("markers"), it.meta.get("audio_tracks"))

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.load()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.unload()
        if self.win.is_full:
            self.toggle_fullscreen()

    def unload(self) -> None:
        self.player.release()
        self._loaded = None

    def step(self, d: int) -> None:
        if not self._busy and 0 <= self.i + d < len(self.items):
            self.i += d
            self.show_clip()

    # ---- changing clips
    def _change(self, fn, problem: str) -> Optional[Path]:
        """Let go of the file, change it, then show it again. fn returns the clip's new path."""
        from .recorder import read_sidecar
        it = self.current()
        if self._busy or not it:
            return None
        self._busy = True
        self.unload()
        try:
            new = retry(fn)
            self.items[self.i] = ClipItem(new, read_sidecar(new))
            self.page.dirty = True
            return new
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, problem, str(e))
            return None
        finally:
            self._busy = False
            self.show_clip()

    def _edit_name(self) -> None:
        self.name.setFocus()
        self.name.selectAll()

    def rename(self) -> None:
        it, name = self.current(), self.name.text().strip()
        if self._busy or not it or name == it.title:
            return
        if not name:
            self.name.setText(it.title)
            return
        if self._change(lambda: self.win.store.rename(it, name), "Couldn't rename clip"):
            self.win.toast.pop("Renamed", name, T.GOOD, 1500)

    def retag(self, *_a) -> None:
        it, hero = self.current(), self.hero.currentText()
        if it and hero != it.hero:
            self._change(lambda: self.win.store.retag(it, hero), "Couldn't change hero")

    def do_trim(self) -> None:
        it = self.current()
        if self._busy or not it or not self.player.slider.has_trim():
            return
        from . import editing as E
        a, b = self.player.trim_seconds()
        tmp = DATA_DIR / "tmp" / f"{it.path.stem}.mp4"
        tmp.parent.mkdir(parents=True, exist_ok=True)

        def work() -> Path:
            if not tmp.exists():  # a retry after a brief file lock doesn't encode again
                run_with_progress(self, "Trimming…",
                                  lambda cb: E.export_trim(it.path, tmp, a, b, cb, all_tracks=True))
            return self.win.store.swap_in_trim(it.path, tmp, E.probe(it.path).duration, a, b)

        tmp.unlink(missing_ok=True)
        try:
            if self._change(work, "Couldn't trim clip"):
                self.win.toast.pop("Trimmed", f"Now {b - a:.1f}s. The full clip is in Recently deleted.", T.GOOD, 2500)
        finally:
            tmp.unlink(missing_ok=True)

    def toggle_fav(self) -> None:
        it = self.current()
        if it:
            self.page.toggle_fav(it)
            self.fav.setText("★  Favorited" if it.meta.get("fav") else "☆  Favorite")

    def export(self) -> None:
        it = self.current()
        if it and not self._busy:
            self.player.player.pause()
            ExportDialog(it, self.win.s, self.player.trim_seconds(), self.win).exec()

    def upload(self) -> None:
        it = self.current()
        if it and not self._busy:
            self.player.player.pause()
            UploadDialog(it, self.win.s, self.win).exec()

    def delete(self) -> None:
        it = self.current()
        if self._busy or not it:  # X again while this clip is still being deleted
            return
        self._busy = True
        self.unload()
        gone = False
        try:
            bin_clip(self.win.store, it)
            gone = True
        except OSError as e:
            QMessageBox.warning(self, "Couldn't delete clip", str(e))
        finally:
            self._busy = False
        if gone:
            self.page.dirty = True
            self.items.pop(self.i)
            self.i = max(0, min(self.i, len(self.items) - 1))
            self.win.toast.pop("Deleted", f"{it.title}  ·  moved to Recycle Bin", T.DANGER, 1800)
        self.show_clip()

    # ---- leaving / full screen
    def escape(self) -> None:
        if self.win.is_full:
            self.toggle_fullscreen()
        elif self.player.slider.has_trim():
            self.player.clear_trim()
        else:
            self.close_clip()

    def close_clip(self) -> None:
        if not self._busy:
            self.page.close_clip()

    def toggle_fullscreen(self) -> None:
        on = not self.win.is_full
        self.head.setVisible(not on)
        self.tools.setVisible(not on)
        self.v.setContentsMargins(*((0, 0, 0, 8) if on else self.MARGINS))
        self.win.set_fullscreen(on)
        self.setFocus()

    def eventFilter(self, obj, e) -> bool:
        if obj is self.player.video and e.type() == QEvent.MouseButtonDblClick:
            self.toggle_fullscreen()
            return True
        if obj is self.name and e.type() in (QEvent.KeyPress, QEvent.ShortcutOverride):
            if e.key() == Qt.Key_Escape:
                e.accept()
                if e.type() == QEvent.KeyPress:
                    it = self.current()
                    self.name.setText(it.title if it else "")
                    self.setFocus()
                return True
            if e.key() in (Qt.Key_Return, Qt.Key_Enter) and e.type() == QEvent.KeyPress:
                self.setFocus()  # leaving the field saves the name
                return True
        return super().eventFilter(obj, e)


# =============================================================================== the page
class LibraryPage(QStackedWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.dirty = True
        self._clips: list[ClipItem] = []
        self._seen = 0
        self.setObjectName("page")
        self.heroes, self.grid, self.clip = HeroGrid(self), ClipGrid(self), ClipPage(self)
        for w in (self.heroes, self.grid, self.clip):
            w.setObjectName("page")
            self.addWidget(w)

    def _stamp(self) -> int:
        """Changes when another program (the montage maker) edits a clip's details."""
        try:
            return max((p.stat().st_mtime_ns for p in self.win.store.save_dir.rglob("*.json")), default=0)
        except OSError:
            return 0

    def clips(self) -> list[ClipItem]:
        if (stamp := self._stamp()) != self._seen:
            self._seen, self.dirty = stamp, True
        if self.dirty:
            self._clips = self.win.store.saved_clips()
            self.dirty = False
        self._clips = [c for c in self._clips if c.path.exists()]  # deleted or moved in Explorer
        return self._clips

    def showEvent(self, e) -> None:
        super().showEvent(e)
        if self.dirty or self._stamp() != self._seen:
            self.refresh()

    def refresh(self) -> None:
        if self.currentIndex() == HEROES:
            self.heroes.build()
        elif self.currentIndex() == CLIPS:
            self.grid.populate()

    def reload(self) -> None:
        self.dirty = True
        self.refresh()

    def show_heroes(self) -> None:
        self.setCurrentIndex(HEROES)
        self.heroes.setFocus()

    def open_hero(self, hero: Optional[str]) -> None:
        self.grid.show_hero(hero)
        self.setCurrentIndex(CLIPS)
        self.grid.list.setFocus()

    def open_clip(self, items: list[ClipItem], i: int) -> None:
        self.setCurrentIndex(CLIP)
        self.clip.open(items, i)

    def close_clip(self) -> None:
        self.setCurrentIndex(CLIPS)  # first: leaving the clip saves a name you were still typing
        self.grid.populate()
        self.grid.list.setFocus()

    def toggle_fav(self, it: ClipItem) -> None:
        from .recorder import write_sidecar
        it.meta["fav"] = not it.meta.get("fav")
        write_sidecar(it.path, it.meta)

    def update_mode(self) -> None:
        self.heroes.update_mode()
        self.grid.update_mode()

    # the main window calls these when you go in and out of the game
    def unload(self) -> None:
        self.clip.unload()

    def load_current(self) -> None:
        if self.currentIndex() == CLIP:
            self.clip.load()
