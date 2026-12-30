"""MY MONTAGES: every finished montage, in folders you make. Half of the Montage page.

The folders are real ones (see montages.py). Drag montages onto a folder, or select some and press Move to."""
from __future__ import annotations

import os
import re
import subprocess
import threading
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from PySide6.QtCore import QMimeData, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QDrag, QImageReader, QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QShortcut)
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QInputDialog, QLineEdit, QListView,
                               QListWidget, QListWidgetItem, QStackedWidget, QStyle, QStyledItemDelegate, QVBoxLayout,
                               QWidget)

from . import common, icons, montages
from . import theme as T
from .controls import Dropdown, Elided, EmptyState, Menu, Notice, PageHeader, Segmented, button, card, confirm, label, no_wheel
from .library import plain, plural, space
from .montages import Montage, Refused
from .store import recycle_room
from .widgets import fmt_ms

if TYPE_CHECKING:
    from .montage_page import MontagePage

MIME = "application/x-clutch-montages"  # what's dragged stays inside CLUTCH
MONTAGE = Qt.UserRole
ALL, LOOSE, FOLDER, PLACE = "all", "loose", "folder", "place"  # the kinds of row at the left
PAD = 8


def natural(name: str) -> list:
    """Names in the order people count: 92, 92 2, 92 10."""
    return [(0, int(x), "") if x.isdigit() and x.isascii() else (1, 0, plain(x)) for x in re.split(r"(\d+)", name) if x]


SORTS = {"Newest first": lambda m: -m.when, "Oldest first": lambda m: m.when, "Name (A to Z)": lambda m: natural(m.name),
         "Longest first": lambda m: -m.seconds, "Shortest first": lambda m: m.seconds or 1e9,
         "Largest files": lambda m: -m.size}


def day(when: float) -> str:
    d = datetime.fromtimestamp(when)
    return f"{d:%b} {d.day}" + (f", {d.year}" if d.year != datetime.now().year else "")


def holds(n: int, size: int) -> str:
    return plural(n, "montage") + (f" · {space(size)}" if n else "")


# =============================================================================== the folders at the left
class _FolderRow(QStyledItemDelegate):
    def sizeHint(self, _option, _index) -> QSize:
        return QSize(100, 50)

    def paint(self, p, option, index) -> None:
        view: FolderList = self.parent()
        kind, _path, count, there, size = index.data(Qt.UserRole)
        on, over = bool(option.state & QStyle.State_Selected), index.row() == view.over
        p.save()
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        r = QRectF(option.rect).adjusted(1, 1, -1, -1)
        if on or over or option.state & QStyle.State_MouseOver:
            p.setPen(QPen(QColor(T.ACCENT), 2) if over else Qt.NoPen)
            p.setBrush(QColor(T.HOVER if over or not on else T.RAISED))
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), T.R_CONTROL, T.R_CONTROL)
        glyph = {ALL: "video", LOOSE: "montage", FOLDER: "folders", PLACE: "place"}[kind]
        pm = icons.pixmap(glyph, T.ACCENT if on or over else T.TEXT_2 if there else T.DISABLED, 16, view.devicePixelRatioF())
        p.drawPixmap(QPointF(r.left() + 11, r.center().y() - 8), pm)
        x, room, mid = r.left() + 36, r.width() - 46, r.center().y()
        for font, color, y, h, words in (
                ("strong" if on else "body", T.TEXT if there else T.DISABLED, mid - 21, 22, index.data(Qt.DisplayRole)),
                ("caption", T.TEXT_2, mid + 1, 18, holds(count, size) if there else "Can't be reached")):
            p.setFont(T.Fonts.role(font))
            p.setPen(QColor(color))
            p.drawText(QRectF(x, y, room + 2, h), Qt.AlignVCenter | Qt.AlignLeft,
                       p.fontMetrics().elidedText(words, Qt.ElideRight, int(room)))
        if view.hasFocus() and index.row() == view.currentRow() and T.keyboard_moved_focus():
            T.focus_ring(p, r.adjusted(1, 1, -1, -1))
        p.restore()


class FolderList(QListWidget):
    dropped = Signal(object)  # the folder (a Path) montages were let go on

    def __init__(self):
        super().__init__()
        self.over = -1  # the row montages are being dragged over
        self.setAccessibleName("Folders")
        self.setItemDelegate(_FolderRow(self))
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.setContextMenuPolicy(Qt.CustomContextMenu)

    def _target(self, e) -> int:
        """The row under the mouse, if montages can go there. All montages isn't a place."""
        li = self.itemAt(e.position().toPoint())
        if not li or not e.mimeData().hasFormat(MIME):
            return -1
        kind, _path, _n, there, _size = li.data(Qt.UserRole)
        return self.row(li) if kind != ALL and there else -1

    def _light(self, row: int) -> None:
        if row != self.over:
            self.over = row
            self.viewport().update()

    def dragEnterEvent(self, e) -> None:
        e.setAccepted(e.mimeData().hasFormat(MIME))

    def dragMoveEvent(self, e) -> None:
        self._light(self._target(e))
        e.setAccepted(self.over >= 0)

    def dragLeaveEvent(self, _e) -> None:
        self._light(-1)

    def dropEvent(self, e) -> None:
        row = self._target(e)
        self._light(-1)
        if row >= 0:
            e.setDropAction(Qt.CopyAction)  # moving the files is ours to do, not Qt's
            e.accept()
            self.dropped.emit(self.item(row).data(Qt.UserRole)[1])


# =============================================================================== the montages
class _MontageCard(QStyledItemDelegate):
    def sizeHint(self, _option, _index) -> QSize:
        return self.parent().gridSize()

    def paint(self, p, option, index) -> None:
        view: MontageGrid = self.parent()
        m: Montage = index.data(MONTAGE)
        on, hover = bool(option.state & QStyle.State_Selected), bool(option.state & QStyle.State_MouseOver)
        p.save()
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing | QPainter.SmoothPixmapTransform)
        r = QRectF(view.card_rect(option.rect))
        p.setPen(QPen(QColor(T.ACCENT), 2) if on else QPen(QColor(T.LINE), 1))
        p.setBrush(QColor(T.HOVER if hover else T.RAISED if on else T.PANEL))
        p.drawRoundedRect(r.adjusted(1, 1, -1, -1), T.R_CARD, T.R_CARD)
        t = QRectF(r.left() + PAD, r.top() + PAD, r.width() - 2 * PAD, (r.width() - 2 * PAD) * 9 / 16)
        shape = QPainterPath()
        shape.addRoundedRect(t, T.R_THUMB, T.R_THUMB)
        p.fillPath(shape, QColor(T.BG))
        pm = view.picture(m)
        p.save()
        p.setClipPath(shape)
        if pm:
            p.drawPixmap(t, pm, QRectF(pm.rect()))
        else:
            p.drawPixmap(QPointF(t.center().x() - 14, t.center().y() - 14),
                         icons.pixmap("video", T.MUTED, 28, view.devicePixelRatioF()))
        p.restore()
        if m.seconds:
            p.setFont(T.Fonts.role("caption"))
            words = fmt_ms(round(m.seconds) * 1000)
            w = p.fontMetrics().horizontalAdvance(words) + 12
            chip = QRectF(t.right() - w - 6, t.bottom() - 26, w, 20)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(*T.SCRIM))
            p.drawRoundedRect(chip, 4, 4)
            p.setPen(QColor(T.TEXT))
            p.drawText(chip, Qt.AlignCenter, words)
        x, w = r.left() + PAD + 4, r.width() - 2 * PAD - 8
        p.setFont(T.Fonts.role("play"))
        p.setPen(QColor(T.TEXT))
        p.drawText(QRectF(x, t.bottom() + 6, w + 2, 24), Qt.AlignVCenter | Qt.AlignLeft,
                   p.fontMetrics().elidedText(m.name, Qt.ElideRight, int(w)))
        p.setFont(T.Fonts.role("caption"))
        p.setPen(QColor(T.TEXT_2))
        p.drawText(QRectF(x, t.bottom() + 30, w + 2, 18), Qt.AlignVCenter | Qt.AlignLeft,
                   p.fontMetrics().elidedText(view.under(m), Qt.ElideRight, int(w)))
        if view.hasFocus() and index.row() == view.currentRow() and T.keyboard_moved_focus():
            d = 4 if on else 1
            T.focus_ring(p, r.adjusted(d, d, -d, -d))
        p.restore()


class MontageGrid(QListWidget):
    CARD, WORDS, GAP = 220, 58, 10  # the narrowest card, the room for its two lines, and the space between two

    def __init__(self):
        super().__init__()
        self.under = lambda m: day(m.when)
        self._pics: dict[tuple, Optional[QPixmap]] = {}
        self._wanted: deque = deque()
        self._loading = QTimer(self, interval=0, timeout=self._load_one)
        self.setAccessibleName("Montages")
        self.setItemDelegate(_MontageCard(self))
        self.setViewMode(QListView.IconMode)
        self.setMovement(QListView.Static)
        self.setResizeMode(QListView.Adjust)
        self.setUniformItemSizes(True)
        self.setSpacing(0)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragOnly)
        self.setMouseTracking(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self._fit()

    # ---- size
    def _fit(self) -> None:
        room = max(self.CARD, self.width() - 16)  # always room for the scroll bar, so it can't make the cards jump
        w = room // max(1, room // self.CARD)
        self.setGridSize(QSize(w, round((w - self.GAP - 2 * PAD) * 9 / 16) + 2 * PAD + self.WORDS + self.GAP))
        self.verticalScrollBar().setSingleStep(40)

    def resizeEvent(self, e) -> None:
        self._fit()
        super().resizeEvent(e)

    def card_rect(self, cell: QRect) -> QRect:
        return QRect(cell.left(), cell.top(), self.gridSize().width() - self.GAP, self.gridSize().height() - self.GAP)

    # ---- pictures, one at a time, so a page full of them opens at once
    def picture(self, m: Montage) -> Optional[QPixmap]:
        if not m.thumb:
            return None
        key = (str(m.thumb), m.when)
        if key not in self._pics:
            self._pics[key] = None
            self._wanted.append(key)
            self._loading.start()
        return self._pics[key]

    def _load_one(self) -> None:
        if not self._wanted:
            self._loading.stop()
            return
        key = self._wanted.popleft()
        reader = QImageReader(key[0])
        if reader.size().isValid():
            reader.setScaledSize(reader.size().scaled(QSize(640, 360), Qt.KeepAspectRatioByExpanding))
        img = reader.read()
        if not img.isNull():
            w, h = min(img.width(), img.height() * 16 // 9), min(img.height(), img.width() * 9 // 16)
            self._pics[key] = QPixmap.fromImage(img.copy((img.width() - w) // 2, (img.height() - h) // 2, w, h))
            self.viewport().update()

    # ---- content
    def show_montages(self, items: list[Montage]) -> None:
        """Keeps what was selected, if it's still here."""
        was = {m.path for m in self.picked()}
        self.blockSignals(True)
        self.clear()
        for m in items:
            li = QListWidgetItem(m.name)
            li.setData(MONTAGE, m)
            li.setToolTip(f"{m.name}\nDouble-click to watch. Drag it to a folder to move it.")
            self.addItem(li)
            li.setSelected(m.path in was)
        self.blockSignals(False)
        self.itemSelectionChanged.emit()

    def montages(self) -> list[Montage]:
        return [self.item(r).data(MONTAGE) for r in range(self.count())]

    def picked(self) -> list[Montage]:
        return [m for r, m in enumerate(self.montages()) if self.item(r).isSelected()]

    def pick(self, paths: set[Path]) -> None:
        first = None
        for r in range(self.count()):
            li = self.item(r)
            li.setSelected(li.data(MONTAGE).path in paths)
            first = first or (li if li.isSelected() else None)
        if first:
            self.scrollToItem(first)

    # ---- dragging
    def startDrag(self, _actions) -> None:
        items = self.picked()
        if not items:
            return
        d, data = QDrag(self), QMimeData()
        data.setData(MIME, b"1")  # which ones is what's selected here
        d.setMimeData(data)
        d.setPixmap(self._ghost(items))
        d.setHotSpot(QPoint(14, 14))
        d.exec(Qt.CopyAction)

    def _ghost(self, items: list[Montage]) -> QPixmap:
        words = items[0].name if len(items) == 1 else plural(len(items), "montage")
        dpr = self.devicePixelRatioF()
        pm = QPixmap(QSize(220, 40) * dpr)
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        p.setPen(QPen(QColor(T.ACCENT), 2))
        p.setBrush(QColor(T.RAISED))
        p.drawRoundedRect(QRectF(1, 1, 218, 38), T.R_THUMB, T.R_THUMB)
        p.drawPixmap(QPointF(12, 12), icons.pixmap("montage", T.ACCENT, 16, dpr))
        p.setFont(T.Fonts.role("strong"))
        p.setPen(QColor(T.TEXT))
        p.drawText(QRectF(38, 0, 174, 40), Qt.AlignVCenter | Qt.AlignLeft,
                   p.fontMetrics().elidedText(words, Qt.ElideRight, 172))
        p.end()
        return pm


# =============================================================================== the view
class Shelf(QWidget):
    _done = Signal(object)  # from the thread that moves files

    def __init__(self, page: "MontagePage", root):
        super().__init__()
        self.page, self.win, self.root = page, page.win, root  # root() because tests put it elsewhere
        self.setObjectName("page")
        self.busy = False
        self._all: dict[Path, list[Montage]] = {}  # every place and what's in it
        self._here: tuple[str, Optional[Path]] = (ALL, None)
        self._done.connect(self._moved)
        v = QVBoxLayout(self)
        v.setSpacing(T.S3)
        self.head = PageHeader("MY MONTAGES", " ")
        self.head.add(button("Open folder", self.open_folder, icon="folders", tip="Show this folder in Windows"))
        self.switch = self.head.add(Segmented([("Make", 0), ("My montages", 1)], 1))
        self.switch.changed.connect(self._switched)
        v.addWidget(self.head)
        self.note = Notice()
        v.addWidget(self.note)
        cols = QHBoxLayout()
        cols.setSpacing(T.S3)
        v.addLayout(cols, 1)

        side, sv = card(T.S2, T.S1)
        side.setFixedWidth(216)
        cols.addWidget(side)
        row = QHBoxLayout()
        row.setContentsMargins(T.S2, 0, 0, 0)
        row.addWidget(label("Folders", "section"), 1)
        self.new_btn = button("", lambda: self.new_folder(), "quiet", "add", "New folder")
        row.addWidget(self.new_btn)
        sv.addLayout(row)
        self.folders = FolderList()
        self.folders.currentItemChanged.connect(self._folder_picked)
        self.folders.dropped.connect(lambda place: self.move_to(self.grid.picked(), place))
        self.folders.customContextMenuRequested.connect(self._folder_menu)
        sv.addWidget(self.folders, 1)
        self.hint = label("Drag montages onto a folder to put them there.", "caption", T.MUTED, wrap=True)
        self.hint.setContentsMargins(T.S2, 0, T.S2, T.S1)
        sv.addWidget(self.hint)

        right = QVBoxLayout()
        right.setSpacing(T.S3)
        cols.addLayout(right, 1)
        self.bars = QStackedWidget()  # search and sort, or what to do with what's selected
        self.bars.setFixedHeight(T.H_CONTROL)
        self.bars.addWidget(self._filters())
        self.bars.addWidget(self._selection())
        right.addWidget(self.bars)
        self.grid = MontageGrid()
        self.grid.under = self._under
        self.grid.itemSelectionChanged.connect(self._selected)
        self.grid.itemActivated.connect(lambda li: self.watch(li.data(MONTAGE)))
        self.grid.customContextMenuRequested.connect(self._menu)
        right.addWidget(self.grid, 1)
        self.empty = EmptyState()
        right.addWidget(self.empty, 1)
        QShortcut(QKeySequence("Escape"), self, activated=self._escape, context=Qt.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence("F2"), self.folders, activated=self.rename_folder, context=Qt.WidgetShortcut)
        QShortcut(QKeySequence("F2"), self.grid, activated=self.rename, context=Qt.WidgetShortcut)
        QShortcut(QKeySequence("Delete"), self.grid, activated=self.delete, context=Qt.WidgetShortcut)

    def _filters(self) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(T.S2)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search")
        self.search.setAccessibleName("Search montages")
        self.search.setMinimumWidth(120)
        self.search.addAction(icons.icon("search", T.MUTED), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(lambda _t: self._fill())
        self.sort = Dropdown()
        self.sort.setAccessibleName("Sort")
        self.sort.setToolTip("What comes first")
        self.sort.addItems(list(SORTS))
        self.sort.setCurrentIndex(max(0, self.sort.findText(str(self._mine("sort", "")))))
        self.sort.currentIndexChanged.connect(self._sorted)
        no_wheel(self.sort)
        h.addWidget(self.search, 1)
        h.addWidget(self.sort)
        return w

    def _selection(self) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(T.S2)
        self.picked_lbl = Elided("", "strong")
        h.addWidget(self.picked_lbl, 1)
        self.watch_btn = button("Watch", lambda: self.watch(self.grid.picked()[0]), icon="play")
        self.show_btn = button("", lambda: self.show_file(self.grid.picked()[0]), icon="folders", tip="Show in Windows")
        self.name_btn = button("Rename", self.rename, icon="edit", tip="Give this montage another name (F2)")
        self.delete_btn = button("Delete", self.delete, icon="delete", tip="Move to the Recycle Bin (Del)")
        self.move_btn = button("Move to", self._move_menu, "primary", "forward", "Put these in a folder, or anywhere else")
        for b in (self.watch_btn, self.show_btn, self.name_btn, self.delete_btn, self.move_btn):
            h.addWidget(b)
        h.addWidget(button("", self.grid_clear, "quiet", "close", "Clear the selection (Esc)"))
        return w

    # ---------------------------------------------------------------- what CLUTCH remembers: the order and the places
    def _mine(self, key: str, default):
        d = self.win.s.get("montages")
        return d.get(key, default) if isinstance(d, dict) else default

    def _remember(self, key: str, value) -> None:
        self.win.s.setdefault("montages", {})[key] = value
        self.win.save_raw(lambda s: s.setdefault("montages", {}).update({key: value}))

    def places(self) -> list[Path]:
        """Folders outside Videos\\Montages that you have put montages in."""
        got = self._mine("places", [])
        return [Path(p) for p in got if isinstance(p, str) and p] if isinstance(got, list) else []

    # ---------------------------------------------------------------- content
    def refresh(self) -> None:
        """Look at the disk again."""
        root, making = self.root(), self.page.making if self.page.running else ""
        self._all = {root: montages.find(root, making)}
        mine = montages.folders(root, making)
        for d in mine:
            self._all[d] = montages.find(d)
        away = [p for p in self.places() if p not in self._all]
        there = {p: p.is_dir() for p in away}
        for p in away:
            self._all[p] = montages.find(p) if there[p] else []
        rows = [("All montages", ALL, None, [m for ms in self._all.values() for m in ms], True),
                ("Not in a folder", LOOSE, root, self._all[root], True),
                *((d.name, FOLDER, d, self._all[d], True) for d in mine),
                *((p.name or str(p), PLACE, p, self._all[p], there[p]) for p in away)]
        self.folders.blockSignals(True)
        self.folders.clear()
        now = 0
        for i, (name, kind, path, inside, ok) in enumerate(rows):
            n, size = len(inside), sum(m.size for m in inside)
            li = QListWidgetItem(name)
            li.setData(Qt.UserRole, (kind, path, n, ok, size))
            li.setData(Qt.AccessibleTextRole, f"{name}, {holds(n, size)}" if ok else f"{name}, can't be reached")
            li.setToolTip("" if kind == ALL else str(path) + ("" if ok else "\nThis folder can't be reached right now."))
            self.folders.addItem(li)
            if (kind, path) == self._here:
                now = i
        self._here = rows[now][1:3]
        self.folders.setCurrentRow(now)
        self.folders.blockSignals(False)
        self.hint.setVisible(bool(mine or away))
        self._fill()

    def _under(self, m: Montage) -> str:
        """The quiet line on a card; it says the folder only where montages from several are together."""
        where = f" · {m.place.name or m.place}" if self._here[0] == ALL and m.place != self.root() else ""
        return f"{day(m.when)} · {space(m.size)}{where}"

    def _fill(self) -> None:
        kind, place = self._here
        items = [m for ms in self._all.values() for m in ms] if kind == ALL else self._all.get(place, [])
        words = plain(self.search.text()).split()
        shown = [m for m in items if all(w in plain(m.name) for w in words)]
        shown.sort(key=lambda m: natural(m.name))
        shown.sort(key=SORTS[self.sort.currentText()])
        self.grid.show_montages(shown)
        li = self.folders.currentItem()
        name = li.text() if li and kind != ALL else "My montages"
        self.head.set_title(name.upper())
        self.head.set_sub(holds(len(items), sum(m.size for m in items)))
        self.grid.setVisible(bool(shown))
        self.empty.setVisible(not shown)
        if shown:
            return
        if items:
            self.empty.set("search", "No montages match", f'Looking for "{self.search.text().strip()}".',
                           ("Clear search", self.search.clear))
        elif li and not li.data(Qt.UserRole)[3]:
            self.empty.set("warning", "This folder is out of reach", f"Connect the drive it's on: {place}",
                           ("Look again", self.refresh))
        elif not any(self._all.values()):
            self.empty.set("montage", "No montages yet", "The ones you make show up here.",
                           ("Make a montage", self.page.leave_shelf))
        else:
            self.empty.set("folders", "Nothing in here yet" if kind != LOOSE else "Everything is in a folder",
                           "Drag montages onto this folder, or select some and press Move to." if kind != LOOSE else "",
                           ("All montages", self.show_all))

    def show_all(self) -> None:
        self.folders.setCurrentRow(0)

    def show_one(self, path: Path) -> None:
        """Open at this montage, selected and ready to be moved."""
        self._here = (ALL, None)
        self.search.clear()
        self.refresh()
        self.grid.pick({path})

    def _folder_picked(self, li, _old=None) -> None:
        if li:
            self._here = li.data(Qt.UserRole)[:2]
            self.grid.clearSelection()
            self._fill()
            self.grid.scrollToTop()

    def _sorted(self, _i: int) -> None:
        self._remember("sort", self.sort.currentText())
        self._fill()
        self.grid.scrollToTop()

    def _selected(self) -> None:
        items = self.grid.picked()
        self.bars.setCurrentIndex(1 if items else 0)
        self.picked_lbl.setText(f"{len(items)} selected" + (f" · {space(sum(m.size for m in items))}" if len(items) > 1 else "")
                               if items else "")
        for b in (self.watch_btn, self.show_btn, self.name_btn):
            b.setVisible(len(items) == 1)
        self._may_change(not self.busy)

    def _may_change(self, on: bool) -> None:
        for b in (self.name_btn, self.delete_btn, self.move_btn):
            b.setEnabled(on)

    def grid_clear(self) -> None:
        self.grid.clearSelection()

    def _escape(self) -> None:
        if self.grid.picked():
            self.grid_clear()
        else:
            self.search.clear()

    def _switched(self, i: int) -> None:
        if i == 0:
            self.switch.set_index(1)  # it always shows the view it's on
            self.page.leave_shelf()

    # ---------------------------------------------------------------- one montage
    def watch(self, m: Montage) -> None:
        if m.video.exists():
            os.startfile(m.video)
        else:
            self._gone()

    def show_file(self, m: Montage) -> None:
        if m.video.exists():
            subprocess.Popen(f'explorer /select,"{m.video}"')
        else:
            self._gone()

    def _gone(self) -> None:
        self.refresh()
        self.note.show_message("That montage isn't there any more.", "warn")

    def open_folder(self) -> None:
        place = self._here[1] or self.root()
        if place.is_dir():
            os.startfile(place)
        else:
            self.note.show_message(f"{place} isn't there yet." if place == self.root() else f"{place} can't be reached.", "warn")

    def _menu(self, at: QPoint) -> None:
        li = self.grid.itemAt(at)
        if not li:
            return
        if not li.isSelected():
            self.grid.clearSelection()
            li.setSelected(True)
        items = self.grid.picked()
        m = Menu(self)
        if len(items) == 1:
            m.addAction(icons.icon("play"), "Watch", lambda: self.watch(items[0]))
            m.addAction(icons.icon("folders"), "Show in Windows", lambda: self.show_file(items[0]))
            m.addSeparator()
        m.addMenu(self.move_menu(items, m))
        m.addSeparator()
        if len(items) == 1:
            m.addAction(icons.icon("edit"), "Rename…\tF2", self.rename).setEnabled(not self.busy)
        m.addAction(icons.icon("delete"), "Delete…\tDel", self.delete).setEnabled(not self.busy)
        m.exec(self.grid.viewport().mapToGlobal(at))
        m.deleteLater()

    def rename(self) -> None:
        items = self.grid.picked()
        if len(items) != 1 or self.busy:
            return
        m = items[0]

        def check(text: str) -> str:
            name = montages.check_name(m.place, text, m.path)
            if name.lower() != m.name.lower() and (montages.taken(self.root(), name, self.places()) or
                                                   self.page.running and name.lower() == self.page.making.lower()):
                raise Refused(f"There is already a montage or folder called {name}.")  # clips know them by name
            return name
        name = self._ask("Rename montage", m.name, check)
        if not name or name == m.name:
            return
        try:
            new = montages.rename(m.path, name)
        except Refused as e:
            self.refresh()
            self.note.show_message(f"{m.name} wasn't renamed. {e}", "error")
            return
        self.page.montage_moved(m.path, new)
        missed = self.page.rename_in_clips(m.name, name)
        self.refresh()
        self.grid.pick({new})
        self.note.show_message(f"Renamed to {name}." + (f" {plural(missed, 'clip')} still {'has' if missed == 1 else 'have'} "
                               "the old name." if missed else ""), "warn" if missed else "good", ms=6000)

    def delete(self) -> None:
        items = self.grid.picked()
        if not items or self.busy:
            return
        one, size = len(items) == 1, space(sum(m.size for m in items))
        if not confirm(self, f"Delete {items[0].name if one else plural(len(items), 'montage')}?",
                       f"{'It goes' if one else 'They go'} to the Windows Recycle Bin, with the thumbnails and texts "
                       f"({size}). The clips you used stay in your library.", "Delete" if one else f"Delete {len(items)}",
                       danger=True):
            return
        gone, failed = [], []
        for m in items:
            try:
                montages.delete(m.path, recycle_room(m.path))
            except Refused as e:
                failed.append((m.name, str(e)))
            else:
                gone.append(m)
                self.page.montage_deleted(m.path)
        self.grid.clearSelection()
        self.refresh()
        if failed:
            name, why = failed[0]
            more = f" {plural(len(failed) - 1, 'other')} couldn't be deleted either." if len(failed) > 1 else ""
            self.note.show_message(f"{name} wasn't deleted. {why}{more}", "error")
        else:
            self.note.show_message(f"{gone[0].name if one else plural(len(gone), 'montage')} "
                                   f"{'is' if one else 'are'} in the Recycle Bin.", "good", ms=6000)

    # ---------------------------------------------------------------- moving
    def _move_menu(self) -> None:
        m = self.move_menu(self.grid.picked(), self)
        b = self.move_btn
        m.exec(b.mapToGlobal(QPoint(b.width() - m.sizeHint().width(), b.height() + 4)))  # inside the window
        m.deleteLater()

    def move_menu(self, items: list[Montage], parent: QWidget) -> Menu:
        m = Menu("Move to", parent)
        now = {i.place for i in items}
        for r in range(1, self.folders.count()):
            li = self.folders.item(r)
            kind, place, _n, there, _size = li.data(Qt.UserRole)
            a = m.addAction(icons.icon({LOOSE: "montage", FOLDER: "folders", PLACE: "place"}[kind]),
                            li.text().replace("&", "&&"), lambda place=place: self.move_to(items, place))
            a.setEnabled(there and now != {place} and not self.busy)
        m.addSeparator()
        m.addAction(icons.icon("add"), "New folder…", lambda: self.new_folder(items)).setEnabled(not self.busy)
        m.addAction(icons.icon("place"), "Somewhere else on this PC…",
                    lambda: self.move_elsewhere(items)).setEnabled(not self.busy)
        return m

    def move_elsewhere(self, items: list[Montage]) -> None:
        got = QFileDialog.getExistingDirectory(self, "Where should they go?", str(Path.home() / "Videos"))
        if got:
            self.move_to(items, Path(got))

    def move_to(self, items: list[Montage], place: Path) -> None:
        """In a thread: to another drive it takes a while."""
        items = [m for m in items if m.place != place]
        if not items or self.busy:
            return
        self._start([(m.path, place) for m in items], undo=False)

    def _start(self, jobs: list[tuple[Path, Path]], undo: bool) -> None:
        if self.busy:
            return
        self.busy = True
        common.working += 1  # so CLUTCH isn't quit halfway by accident
        self._may_change(False)
        self.note.show_message(f"Moving {plural(len(jobs), 'montage')}…", "info", closable=False)

        def work() -> None:
            done, failed = [], []
            for src, place in jobs:
                try:
                    done.append((src, montages.move(src, place)))
                except Refused as e:
                    failed.append((src.name, str(e)))
                except Exception as e:  # noqa: BLE001 - or the page would say Moving for ever
                    failed.append((src.name, str(e)))
            try:
                self._done.emit((done, failed, undo))
            except RuntimeError:
                pass  # CLUTCH closed meanwhile
        threading.Thread(target=work, name="clutch-move", daemon=True).start()

    def _moved(self, result) -> None:
        done, failed, undo = result
        self.busy = False
        common.working -= 1
        for old, new in done:
            self.page.montage_moved(old, new)
        places = {new.parent for _, new in done}
        fresh = [p for p in places if p != self.root() and p.parent != self.root() and p not in self.places()]
        if fresh:
            self._remember("places", [str(p) for p in [*self.places(), *fresh]])
        self.grid.clearSelection()
        self.refresh()
        if failed:
            name, why = failed[0]
            more = f" {plural(len(failed) - 1, 'other')} couldn't be moved either." if len(failed) > 1 else ""
            self.note.show_message(f"{name} wasn't moved. {why}{more}", "error")
        elif done and undo:
            self.note.show_message("Moved back.", "good", ms=4000)
        elif done:
            what = done[0][1].name if len(done) == 1 else plural(len(done), "montage")
            where = next(iter(places))
            self.note.show_message(f"Moved {what} " + ("out of its folder." if where == self.root() and len(done) == 1 else
                                                       "out of their folders." if where == self.root() else
                                                       f"to {where.name or where}."), "good",
                                   ("Undo", lambda: self._start([(new, old.parent) for old, new in done], undo=True)), ms=12000)
        else:
            self.note.dismiss()

    # ---------------------------------------------------------------- folders
    def _ask(self, title: str, text: str, check) -> str:
        """A name that passes check, or "" when you cancel. What's wrong with a name is said above it."""
        words = "Name:"
        while True:
            text, ok = QInputDialog.getText(self, title, words, QLineEdit.Normal, text)
            if not ok:
                return ""
            try:
                return check(text)
            except Refused as e:
                words = str(e)

    def new_folder(self, items: Optional[list[Montage]] = None) -> None:
        root = self.root()
        name = self._ask("New folder", "", lambda t: montages.check_name(root, t))
        if not name:
            return
        try:
            d = montages.new_folder(root, name)
        except Refused as e:
            self.note.show_message(f"Couldn't make the folder. {e}", "error")
            return
        if items:
            self.refresh()
            self.move_to(items, d)
            return
        self._here = (FOLDER, d)
        self.refresh()

    def rename_folder(self) -> None:
        kind, d = self._here
        if kind != FOLDER:
            return
        root = self.root()
        name = self._ask("Rename folder", d.name, lambda t: montages.check_name(root, t, d))
        if not name or name == d.name:
            return
        try:
            new = montages.rename_folder(root, d, name)
        except Refused as e:
            self.note.show_message(f"{d.name} wasn't renamed. {e}", "error")
            return
        for m in self._all.get(d, []):
            self.page.montage_moved(m.path, new / m.name)
        self._here = (FOLDER, new)
        self.refresh()

    def remove_folder(self) -> None:
        kind, d = self._here
        if kind != FOLDER or self.busy:
            return
        inside = self._all.get(d, [])
        if inside and not confirm(self, f"Remove the folder {d.name}?",
                                  f"Its {plural(len(inside), 'montage')} won't be deleted. "
                                  f"{'It goes' if len(inside) == 1 else 'They go'} back to Not in a folder.", "Remove folder"):
            return
        try:
            montages.remove_folder(self.root(), d)
        except Refused as e:
            self.note.show_message(f"{d.name} wasn't removed. {e}", "error")
        else:
            self._here = (LOOSE, self.root()) if inside else (ALL, None)
        for m in inside:
            if (self.root() / m.name).is_dir():
                self.page.montage_moved(m.path, self.root() / m.name)
        self.refresh()

    def forget_place(self) -> None:
        kind, d = self._here
        if kind == PLACE:
            self._remember("places", [str(p) for p in self.places() if p != d])
            self._here = (ALL, None)
            self.refresh()

    def _folder_menu(self, at: QPoint) -> None:
        li = self.folders.itemAt(at)
        m = Menu(self)
        if li:
            self.folders.setCurrentItem(li)
            kind = li.data(Qt.UserRole)[0]
            m.addAction(icons.icon("folders"), "Show in Windows", self.open_folder)
            if kind == FOLDER:
                m.addAction(icons.icon("edit"), "Rename…\tF2", self.rename_folder)
                m.addAction(icons.icon("delete"), "Remove folder…", self.remove_folder)
            elif kind == PLACE:
                m.addAction(icons.icon("close"), "Take off this list", self.forget_place)
            m.addSeparator()
        m.addAction(icons.icon("add"), "New folder…", lambda: self.new_folder())
        m.exec(self.folders.viewport().mapToGlobal(at))
        m.deleteLater()
