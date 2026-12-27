"""The Review page: watch each new clip, then keep, trim, upload or bin it."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QLineEdit, QMenu, QMessageBox,
                               QStackedWidget, QVBoxLayout, QWidget)

from . import controls as K, icons, theme as T
from .cards import ClipView
from .combo import ASSIST_REASON, EAT_REASON
from .common import bin_clip, retry as _retry, run_with_progress
from .settings import DATA_DIR
from .store import ClipItem, DriveAway, details
from .widgets import Player, TrimRow, UploadDialog, fill_hero_combo, hero_color, own_keys, why_not

if TYPE_CHECKING:
    from .gui import MainWindow

UNDO_MS = 6000
EMPTY, CLIP = 0, 1


def _count(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def facts(it: ClipItem) -> str:
    """The one line under a clip's name."""
    m, parts = it.meta, []
    if m.get("kills"):
        secs = m.get("combo_seconds") or 0
        parts.append(_count(m["kills"], "kill") + (f" in {secs:.1f} s" if m["kills"] > 1 and secs else ""))
    if m.get("headshots"):
        parts.append(_count(m["headshots"], "headshot"))
    parts.append(f"{it.when:%a %b} {it.when.day}, {it.when:%H:%M}")
    return "  ·  ".join(parts)


def badges(meta: dict) -> list[str]:
    """What's special about a clip, in words."""
    out = []
    for key, one in (("ult_kills", "Ultimate kill"), ("env_kills", "Environmental kill")):
        if n := meta.get(key):
            out.append(one if n == 1 else f"{n} {one.lower()}s")
    if n := meta.get("ult_eats"):
        out.append("Ate an ultimate" if n == 1 else f"Ate {n} ultimates")
    why = meta.get("reason") or ""
    if why == ASSIST_REASON:
        out.append("With assists")
    elif why and not why[0].isdigit() and why not in out:  # "2 kills in 5 s" says nothing new
        if not (meta.get("env_kills") and why == "Environmental kill" or meta.get("ult_eats") and why == EAT_REASON):
            out.append(why)
    return out


class ReviewPage(QWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.setObjectName("page")
        self.outer = QVBoxLayout(self)
        self.head = K.PageHeader("REVIEW")
        self.outer.addWidget(self.head)
        root = QHBoxLayout()
        self.root = root
        self.outer.addLayout(root, 1)

        # ---- the clips waiting
        self.side = QWidget()
        sv = QVBoxLayout(self.side)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(T.S2)
        self.list = ClipView("row", win.s, win.thumbs)
        self.list.setAccessibleName("Clips waiting for review")
        self.list.current_changed.connect(self._select)
        self.list.menu_requested.connect(self._menu)
        sv.addWidget(self.list, 1)
        root.addWidget(self.side)
        self.undo = K.Notice()
        self.undo.action.setToolTip("Bring the clip back (Ctrl+Z)")

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        empty = QWidget()
        self.empty_box = QVBoxLayout(empty)
        self.empty_box.setContentsMargins(0, 0, 0, 0)
        self.none = K.EmptyState(big=True)
        self.empty_box.addWidget(self.none, 1)
        self.stack.addWidget(empty)

        # ---- the clip you're on
        content = QWidget()
        cv = QVBoxLayout(content)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(T.S2)
        self.cv = cv
        self.about = QWidget()
        av = QVBoxLayout(self.about)
        av.setContentsMargins(0, 0, 0, 0)
        av.setSpacing(T.S1)
        top = QHBoxLayout()
        top.setSpacing(T.S2)
        self.title = K.Elided("", "title")
        top.addWidget(self.title, 1)
        self.fav_btn = K.button("", self.toggle_fav, "quiet", "star", "Favorite (B)")
        self.copy_btn = K.button("", self.copy_for_discord, "quiet", "copy", "Copy for Discord (D)")
        top.addWidget(self.fav_btn)
        top.addWidget(self.copy_btn)
        av.addLayout(top)
        line = QHBoxLayout()
        line.setSpacing(T.S2)
        self.chip = T.HeroChip("", T.MUTED)
        line.addWidget(self.chip)
        line.addSpacing(T.S1)
        self.meta = K.Elided("", "body")
        self.meta.setObjectName("sub")
        line.addWidget(self.meta)
        self.badge_row = QHBoxLayout()
        self.badge_row.setSpacing(6)
        line.addSpacing(T.S1)
        line.addLayout(self.badge_row)
        line.addStretch(1)
        av.addLayout(line)
        cv.addWidget(self.about)

        self.player = Player(fullscreen=self.toggle_fullscreen)
        self.player.video.setMinimumHeight(120)  # with two messages above, in the smallest window
        self.player.video.installEventFilter(self)
        cv.addWidget(self.player, 1)

        self.tools = QWidget()
        tv = QVBoxLayout(self.tools)
        tv.setContentsMargins(0, 0, 0, 0)
        tv.setSpacing(T.S2)
        tv.addLayout(TrimRow(self.player, self.export))
        self.player.slider.trimChanged.connect(self._trim_changed)

        edit = QHBoxLayout()
        edit.setSpacing(T.S2)
        self.hero = K.Dropdown()
        self.hero.setAccessibleName("Hero")
        self.hero.setToolTip("Who you were playing (H)")
        self.hero.setMinimumWidth(170)
        self.hero.setMaxVisibleItems(18)
        self.hero.activated.connect(self._hero_picked)
        self._chosen = False  # you picked the hero yourself, Unknown included
        edit.addWidget(self.hero)
        self.rename = QLineEdit()
        self.rename.setAccessibleName("Name")
        self.rename.setPlaceholderText("Name (optional)")
        self.rename.setMaxLength(100)
        self.rename.setToolTip("Name this clip (F2). Enter keeps it.")
        edit.addWidget(self.rename, 1)
        tv.addLayout(edit)
        self._hero_keys = (self.hero, self.hero.view(), self.hero.view().parentWidget())  # the last is its popup
        for w in self._hero_keys:
            w.installEventFilter(self)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, T.S1, 0, 0)
        actions.setSpacing(T.S3)
        self.del_btn = T.SlantButton("Delete", T.DANGER, filled=False, hint="X")
        self.up_btn = T.SlantButton("Keep + upload", T.ACCENT_2, filled=False, hint="U")
        self.keep_btn = T.SlantButton("Keep", T.ACCENT, hint="K")
        self.del_btn.setToolTip("Goes to Recently deleted, so you can undo it (X or Delete)")
        self.up_btn.setToolTip("Keep it, then upload it to YouTube (U)")
        self.keep_btn.setToolTip("Move it to your Library (K or Enter)")
        for b, share in ((self.del_btn, 2), (self.up_btn, 2), (self.keep_btn, 3)):
            actions.addWidget(b, share)
        self.del_btn.clicked.connect(self.discard)
        self.up_btn.clicked.connect(lambda: self.keep(upload=True))
        self.keep_btn.clicked.connect(lambda: self.keep())
        tv.addLayout(actions)
        cv.addWidget(self.tools)
        self.stack.addWidget(content)
        K.no_wheel(self)
        own_keys(self.player)  # no_wheel lets a click give the lists the keyboard; the player's never keep it

        p = self.player
        once = (self.keep, self.discard, self._keep_upload, self.toggle_fullscreen, self.toggle_fav,
                self.copy_for_discord, self.export, self.escape, p.toggle,
                p.toggle_mute)  # holding X mustn't bin them all
        # Fields you type in claim the letters first (see eventFilter), so these never fire mid-word.
        for keys, fn in ((("K", "Return", "Enter"), self.keep), (("X", "Delete"), self.discard),
                         (("U",), self._keep_upload), (("Space",), p.toggle),
                         (("Left",), lambda: p.seek(-2000)), (("Right",), lambda: p.seek(2000)),
                         (("I",), p.mark_in), (("O",), p.mark_out), (("A",), p.trim_to_action),
                         (("Home",), p.to_start), (("Escape",), self.escape), (("E",), self.export),
                         ((".",), lambda: p.jump_marker(1)), ((",",), lambda: p.jump_marker(-1)),
                         (("Down",), lambda: self._step(1)), (("Up",), lambda: self._step(-1)),
                         (("D",), self.copy_for_discord), (("F",), self.toggle_fullscreen), (("M",), p.toggle_mute),
                         (("F2",), self.edit_name), (("H",), self.pick_hero), (("B",), self.toggle_fav)):
            for k in keys:
                QShortcut(QKeySequence(k), self, activated=fn, context=Qt.WidgetWithChildrenShortcut,
                          autoRepeat=fn not in once)

        self.items: list[ClipItem] = []
        self._loaded = None
        self._names: dict[Path, str] = {}  # typed, but not kept yet
        self.rename.textChanged.connect(self._name_typed)
        self._draft = None  # (clip, trim) while the player is closed because you went into the game
        self._busy = False  # trimming/moving: don't let anything reopen (and lock) the file
        self._full = False
        self._binned: ClipItem | None = None  # what the Undo button is about
        self._roomy: tuple | None = None
        self._fit()

    # ---- layout
    def _fit(self) -> None:
        """Margins and the queue's width for this much room."""
        w, h = self.width(), self.height()
        self.head.setVisible(not self._full and h >= 500)  # messages above the page took its room
        look = (self._full, w < 940, w >= 1500, h < 700)
        if look == self._roomy:
            return
        self._roomy = look
        full, narrow, wide, low = look
        if full:
            self.outer.setContentsMargins(0, 0, 0, T.S2)
        else:
            self.outer.setContentsMargins(T.MARGIN, T.MARGIN, T.MARGIN, T.S3 if low else T.MARGIN)
        self.outer.setSpacing(0 if full else T.S2 if low else T.S4)
        self.root.setSpacing(0 if full else T.S3 if narrow else T.S5)
        self.side.setFixedWidth(256 if narrow else 360 if wide else 300)
        self.cv.setSpacing(T.S2 if low else T.S3)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit()

    def _page(self, i: int) -> None:
        self.win._go(i)
        self.win.nav_btns[i].setChecked(True)

    # ---- the queue
    def _step(self, d: int) -> None:
        if self.items and not self._typing():
            self.list.set_current_row(max(0, min(len(self.items) - 1, self.list.current_row() + d)))

    def refresh(self, keep_row: int | None = None) -> None:
        cur = self.current()
        cur_path = cur.path if cur else None
        self.items = self.win.store.review_clips()
        self.list.set_items(self.items)
        for m in self.findChildren(QMenu, options=Qt.FindDirectChildrenOnly):
            m.close()  # it was about a clip that may no longer be the current one
        self.win.set_review_count(len(self.items))
        self.head.set_sub(f"{_count(len(self.items), 'clip')} waiting" if self.items else "")
        if self._binned and not self._binned.path.exists():
            self.undo.dismiss()  # brought back some other way, such as Ctrl+Z
        self._place_undo()
        if not self.items:
            self._leave_fullscreen()
            self.unload()
            self.side.hide()  # empty state uses the full width so it sits centred
            away = self.win.store.offline()  # its clips may be waiting on a drive that isn't connected
            self.none.set("warning" if away else "tick", "NO CLIPS TO SHOW" if away else "ALL CAUGHT UP",
                          away or "New clips land here when you play.", ("Open library", lambda: self._page(1)),
                          ("Clip now", self.win.clip_now))
            self.stack.setCurrentIndex(EMPTY)
            return
        self.side.setVisible(not self._full)
        self.stack.setCurrentIndex(CLIP)
        row = self.list.row_of(cur_path) if cur_path else -1
        if row >= 0 and keep_row is None:
            # still on the same clip: leave the name, hero and trim you're working on alone
            self.list.set_current_row(row, emit=False)
            it = self.items[row]
            if it.hero != cur.hero:  # found out who you were playing meanwhile
                if self.hero.currentText() == cur.hero and not self._chosen:
                    self._set_hero(it.hero)
            self._describe(it)
            self.load_current()
            return
        row = max(0, min(keep_row or 0, len(self.items) - 1))
        self.list.set_current_row(row, emit=False)
        self._select(row)

    def current(self) -> ClipItem | None:
        r = self.list.current_row()
        return self.items[r] if 0 <= r < len(self.items) else None

    def _hero_picked(self, *_a) -> None:
        self._chosen = True

    def _set_hero(self, hero: str) -> None:
        if self.hero.findText(hero) < 0:  # or keeping the clip would file it under Unknown
            self.hero.addItem(hero)
        self.hero.setCurrentText(hero)

    def _name_typed(self, text: str) -> None:
        """Remember it, for when you look at another clip and come back."""
        if it := self.current():
            self._names[it.path] = text

    def _describe(self, it: ClipItem) -> None:
        """Everything on the page that only shows the clip's details."""
        self.title.setText(it.title)
        self.chip.set(it.hero, hero_color(it.hero, self.win.s))
        self.meta.setText(facts(it))
        while self.badge_row.count():
            w = self.badge_row.takeAt(0).widget()
            w.hide()
            w.deleteLater()
        for text in badges(it.meta):
            b = QLabel(text)
            b.setFont(T.Fonts.role("caption"))
            b.setStyleSheet(f"color:{T.TEXT}; background:{T.LINE}; border-radius:4px; padding:3px 8px;")
            self.badge_row.addWidget(b)
        fav = bool(it.meta.get("fav"))
        self.fav_btn.setIcon(icons.icon("star-filled" if fav else "star", T.ACCENT if fav else T.TEXT_2))
        self.fav_btn.setToolTip("Remove from favorites (B)" if fav else "Favorite (B)")
        self.fav_btn.setAccessibleName("Favorite, on" if fav else "Favorite")

    def _select(self, _row: int) -> None:
        it = self.current()
        if not it:
            return
        self._describe(it)
        fill_hero_combo(self.hero, self.win.s)
        self._set_hero(it.hero)
        self._chosen = False
        self.rename.setText(self._names.get(it.path, ""))
        self._loaded = self._draft = None
        self.load_current()
        self._trim_changed()
        self.list.setFocus()

    def _menu(self, row: int, pos: QPoint) -> None:
        if self._busy:
            return
        self.list.set_current_row(row)
        it = self.current()
        if not it:
            return
        m = K.Menu(self)
        m.setAttribute(Qt.WA_DeleteOnClose)
        for words, key, fn in self._menu_rows(it):
            if not words:
                m.addSeparator()
                continue
            # After the tab is only a hint. The keys themselves belong to the page.
            m.addAction(f"{words}\t{key}" if key else words).triggered.connect(lambda *_, f=fn: f())
        m.popup(pos)

    def _menu_rows(self, it: ClipItem) -> tuple:
        line = ("", "", None)
        return (("Keep", "K", self.keep), ("Keep and upload…", "U", self._keep_upload), line,
                ("Copy for Discord", "D", self.copy_for_discord), ("Export…", "E", self.export), line,
                ("Remove from favorites" if it.meta.get("fav") else "Favorite", "B", self.toggle_fav),
                ("Name this clip", "F2", self.edit_name), ("Show in Explorer", "", self.show_in_folder), line,
                ("Delete", "X", self.discard))

    # ---- typing
    def _typing(self) -> bool:
        return self.rename.hasFocus() or self.hero.view().isVisible()

    def edit_name(self) -> None:
        if self.current() and not self._full:
            self.rename.setFocus(Qt.ShortcutFocusReason)
            self.rename.selectAll()

    def pick_hero(self) -> None:
        if self.current() and not self._full:
            self.hero.setFocus(Qt.ShortcutFocusReason)
            self.hero.showPopup()

    def eventFilter(self, obj, e) -> bool:
        kind = e.type()
        if kind == QEvent.MouseButtonDblClick and obj is self.player.video:
            self.toggle_fullscreen()
            return True
        if kind == QEvent.Hide and obj is self._hero_keys[-1]:  # chosen: K keeps again, rather than finding Kiriko
            QTimer.singleShot(0, self, self.list.setFocus)
        if kind == QEvent.ShortcutOverride and obj in self._hero_keys:
            # Letters find a hero here, and Enter chooses one: neither may keep or delete the clip.
            open_ = self.hero.view().isVisible()
            if (e.text().isprintable() and e.text() and not e.modifiers() & Qt.ControlModifier) or (
                    open_ and e.key() in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Home, Qt.Key_End, Qt.Key_Return, Qt.Key_Enter,
                                          Qt.Key_Escape, Qt.Key_Delete, Qt.Key_Left, Qt.Key_Right)):
                e.accept()
                return e.key() not in (Qt.Key_Return, Qt.Key_Enter)  # the list only chooses if it sees this too
        return super().eventFilter(obj, e)

    def escape(self) -> None:
        if self._full:
            self.toggle_fullscreen()
        elif self.rename.hasFocus() or self.hero.hasFocus():
            self.list.setFocus()
        else:
            self.player.clear_trim()

    # ---- the player
    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.load_current()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.player.player.pause()  # no sound from a page you can't see
        self._leave_fullscreen()

    def toggle_fullscreen(self) -> None:
        if not self._full and not self.current():
            return
        self._full = not self._full
        for w in (self.head, self.side, self.about, self.tools):
            w.setVisible(not self._full)
        self._fit()
        self.win.set_fullscreen(self._full)
        self.list.setFocus() if not self._full else self.setFocus()

    def _leave_fullscreen(self) -> None:
        if self._full:
            self.toggle_fullscreen()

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
        self.keep_btn.hint = "K  ·  trimmed" if self.player.slider.has_trim() else "K"
        self.keep_btn.updateGeometry()
        self.keep_btn.update()

    # ---- what you can do with a clip
    def toggle_fav(self) -> None:
        from .recorder import write_sidecar
        it = self.current()
        if self._busy or not it:
            return
        fav = not it.meta.get("fav")
        if not it.path.exists():  # or its details would be written down next to nothing
            QMessageBox.warning(self, "Couldn't change favorite", why_not(DriveAway(it.path), it.path))
            self.refresh()
            return
        try:  # what's on disk may be newer than the copy here, and is never written over unread
            _retry(lambda: write_sidecar(it.path, {**(details(it.path, {}) or it.meta), "fav": fav}))
        except OSError:
            QMessageBox.warning(self, "Couldn't change favorite", "Another program is using this clip's details, or "
                                "the drive is full. Nothing changed. Try again in a moment.")
            return
        it.meta["fav"] = fav
        self.list.refresh(it.path)
        self._describe(it)

    def copy_for_discord(self) -> None:
        from . import widgets
        it = self.current()
        if self._busy or not it:
            return
        self.player.player.pause()
        self._busy = True  # the clip must stay where it is while the copy is made
        try:
            widgets.copy_for_discord(self.win, it,
                                     self.player.trim_seconds() if self.player.slider.has_trim() else None)
        finally:
            self._busy = False
        self.refresh()

    def show_in_folder(self) -> None:
        from .widgets import show_in_folder
        if it := self.current():
            show_in_folder(it.path)

    def export(self) -> None:
        from .widgets import ExportDialog
        it = self.current()
        if it and not self._busy:
            self.player.player.pause()
            ExportDialog(it, self.win.s, self.player.trim_seconds(), self.win).exec()

    def _keep_upload(self) -> None:
        self.keep(upload=True)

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
            self.player.player.pause()  # the next clip, which would play on behind the window
            UploadDialog(ClipItem(dst, read_sidecar(dst)), self.win.s, self.win).exec()

    def _keep(self) -> Path | None:
        it = self.current()
        if not it:
            return None
        row = self.list.current_row()
        a, b = self.player.trim_seconds()
        duration = self.player.player.duration() / 1000
        # now: new clips may arrive while it trims
        hero, name, chosen = self.hero.currentText(), self.rename.text(), self._chosen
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
                there = it.path.exists()
                QMessageBox.warning(self, "Couldn't trim clip", why_not(e, it.path) + (
                    "\n\nThe clip is still in Review, untouched." if there else ""))
                if not there:
                    self.refresh(keep_row=row)
                return None
        try:
            dst = _retry(lambda: self.win.store.keep(it, hero, name, chosen))
            self.win.stats.add("kept")
            if trimmed:
                dst = self.win.store.swap_in_trim(dst, trimmed, duration, a, b if b is not None else duration)
        except OSError as e:
            QMessageBox.warning(self, "Couldn't keep clip", why_not(e, it.path))
            if not it.path.exists():
                self.refresh(keep_row=row)
            return None
        self._names.pop(it.path, None)
        up = self.win.rank_kept(dst)
        self.win.toast.pop(up or "Saved", f"{hero}  ·  {dst.name}", T.GOOD, 3500 if up else 1800)
        self.refresh(keep_row=row)
        self.win.library.dirty = True
        return dst

    def discard(self) -> None:
        it = self.current()
        if self._busy or not it:  # X again while this clip is still being deleted
            return
        row = self.list.current_row()
        self._busy = True
        try:
            self.unload()
            gone = bin_clip(self.win.store, it)
            self.win.note_binned(gone)
        except OSError as e:
            QMessageBox.warning(self, "Couldn't delete clip", str(e))
            return
        finally:
            self._busy = False
        self.refresh(keep_row=row)
        if gone:
            self._offer_undo(gone)

    # ---- undo
    def _offer_undo(self, gone: ClipItem) -> None:
        self._binned = gone
        self.undo.show_message("Deleted", "info", ("Undo", self.undo_delete), closable=False, ms=UNDO_MS)
        self._place_undo()

    def _place_undo(self) -> None:
        """Under the queue, where it moves neither the video nor the buttons. With no clips left, under the
        empty page's words."""
        if self.items:
            self.side.layout().addWidget(self.undo)
        else:
            self.empty_box.addWidget(self.undo, 0, Qt.AlignHCenter)
        self.undo.setMinimumWidth(0 if self.items else 300)

    def undo_delete(self) -> None:
        self.undo.dismiss()
        idle = not self.rename.text() and not self.player.slider.has_trim()
        path = self.win.undo_delete()
        if path and idle and (row := self.list.row_of(path)) >= 0:
            self.list.set_current_row(row)  # unless you've started on the next clip, show the one that's back
