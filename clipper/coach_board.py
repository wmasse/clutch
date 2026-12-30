"""The Coach's list of games and clips: matches as wide cards, clips as tiles under them, all in one scroll.

One painter for all of them, like cards.py, so 300 videos cost no more than the dozen on screen. The board never opens
a video: pictures come from the Library's thumbnails. Things that aren't videos (what to work on, the headings) are
ordinary widgets that scroll along."""
from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

from PySide6.QtCore import QAbstractListModel, QEvent, QModelIndex, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap, QRegion, QTextLayout, QTextOption
from PySide6.QtWidgets import QAbstractItemView, QFrame, QListView, QWidget

from . import icons, theme as T
from .cards import _play, _rounded, _tick

if TYPE_CHECKING:
    from .coach_page import Entry

DONE, TODO, MAKING, WAITING, FAILED = "done", "todo", "making", "waiting", "failed"
WORK, WELL, PLAIN = "work", "well", "plain"   # what the headline is
KICKERS = {WORK: "Work on this", WELL: "Went well", PLAIN: "Reviewed"}
ACTIONS = {TODO: "Review", MAKING: "Cancel", WAITING: "Cancel", FAILED: "Try again"}
GAP, PAD = T.S3, T.S2
TILE, MATCH, TWO_FROM = 262, 134, 1360  # a tile's width to aim for, a match's height, and two matches side by side from here
COL = 74                         # a figure at the right of a match
KEEP, LOAD_TIME = 160, .03       # pictures in memory, and seconds of reading them in one repaint
FORGET_AFTER = 60_000            # ms out of sight before the pictures are let go
LEFT = Qt.AlignLeft | Qt.AlignVCenter | Qt.TextSingleLine | Qt.TextDontClip


def count(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def clock(secs: float) -> str:
    s = int(secs + .5)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def when_of(iso: str, hour: bool = True) -> str:
    try:
        d = datetime.fromisoformat(iso)
        return f"{d:%a %b} {d.day}, {d:%H:%M}" if hour else f"{d:%b} {d.day}"
    except (TypeError, ValueError):
        return ""


# =============================================================================== what a card says
@dataclass
class Say:
    """Everything the painter needs to know about a video, worked out once for each state it's in."""
    state: str
    head: str
    kicker: str = ""
    what: str = PLAIN
    sub: str = ""                 # why it couldn't be read, or what happens next
    pct: float = 0.0
    heroes: list[str] = field(default_factory=list)
    when: str = ""
    day: str = ""
    length: str = ""
    figures: list[tuple[str, str]] = field(default_factory=list)   # (number, word)
    fights: list[str] = field(default_factory=list)                # "won" | "lost" | "even", in order
    more: int = 0                 # other things to work on in there
    match: bool = False

    @property
    def action(self) -> str:
        return ACTIONS.get(self.state, "")

    def spoken(self) -> str:
        bits = ["Match" if self.match else "Clip", self.when, *self.heroes, *(
            f"{w}: {n.replace('–', ' won, ')} lost" if "–" in n else f"{n} {w}" for n, w in self.figures)]
        bits += [f"{self.kicker}: {self.head}" if self.kicker else self.head, self.sub]
        return ", ".join(b for b in bits if b)

    def tip(self) -> str:
        return "\n".join(b for b in (self.head, self.sub, " · ".join(b for b in (*self.heroes, self.when) if b)) if b)


def headline(r: dict) -> tuple[str, str]:
    """(kind, words): the one main thing in a review."""
    if r.get("work"):
        return WORK, r["work"][0]["title"]
    if r.get("good"):
        return WELL, r["good"][0]["title"]
    v = (r.get("verdict") or "").strip()
    return PLAIN, ("Nothing stands out" if v.startswith("Nothing stands out") else v.rstrip(".")) or "Nothing to say"


def say(e: "Entry", state: str, stage: str = "", pct: float = 0.0, held: bool = False, problem: str = "") -> Say:
    """state: what the line of videos says about it: "making", "waiting" or ""."""
    r, m = e.report, e.meta
    match = e.kind != "clip"
    names = [h for h in dict.fromkeys([e.hero, *(x.get("hero") for x in (m.get("heroes") or r.get("heroes") or []))])
             if h and h != "Unknown"]
    secs = m.get("duration") or r.get("seconds")
    s = Say(DONE, "", heroes=names if match else names[:1], when=when_of(e.when), day=when_of(e.when, False), match=match,
            length=clock(secs) if isinstance(secs, (int, float)) and secs > 0 else "")
    f = r.get("figures") or {}
    kills = f.get("kills", m.get("kills"))
    deaths = f.get("deaths", len(m["deaths"]) if isinstance(m.get("deaths"), list) else None)
    s.figures = [(str(n), w if n != 1 else w[:-1]) for n, w in ((kills, "kills"), (deaths, "deaths"))
                 if n is not None and (n or match)]
    if match and f.get("fights"):
        s.figures.append((f"{f['won']}–{f['lost']}", "fights"))
        s.fights = [x["result"] or "even" for x in r["match"]["fights"] if x["lost"] + x["won_"] >= 2]
    name = " ".join(str(m.get("title") or "").split())
    if state == MAKING:
        s.state, s.pct = MAKING, pct
        s.kicker, s.head = (f"Paused, {pct:.0f}%", "Goes on when you leave the game") if held else \
            (f"Being reviewed, {pct:.0f}%", stage or "Starting")
    elif state and not r:  # one that's only being made again can still be read
        s.state, s.kicker = WAITING, "Waiting"
        s.head = "Starts when you leave the game" if held else "Waiting for its turn"
    elif r:
        s.what, s.head = headline(r)
        s.more = max(0, len(r.get("work") or []) - 1)
        s.kicker = KICKERS[s.what] + (" first" if s.more else "")
    elif problem:
        s.state, s.kicker, s.head, s.sub = FAILED, "Couldn't be reviewed", name or ("Match" if match else "Clip"), problem
    else:
        s.state, s.kicker = TODO, "Not reviewed yet"
        s.head = name or ", ".join(f"{n} {w}" for n, w in s.figures) or ("Match" if match else "Clip")
    return s


class _Model(QAbstractListModel):
    def __init__(self, board: "Board"):
        super().__init__(board)
        self.board, self.entries = board, []

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.entries)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= len(self.entries):
            return None
        if role == Qt.UserRole:
            return self.entries[index.row()]
        if role in (Qt.DisplayRole, Qt.AccessibleTextRole):
            return self.board.say(index.row()).spoken()
        if role == Qt.ToolTipRole:
            return self.board.say(index.row()).tip()
        return None

    def set(self, entries: list) -> None:
        self.beginResetModel()
        self.entries = entries
        self.endResetModel()


# =============================================================================== the board
class Board(QListView):
    """set_blocks([widget | (entries, "match" | "tile" | "line"), ...]) puts them under each other. "line" is one line of
    tiles, however many fit; only as the last one."""
    opened = Signal(object)      # an Entry you clicked, or pressed Enter on
    pressed_button = Signal(object)

    def __init__(self, thumbs, hero_color: Callable[[str], str], describe: Callable[["Entry"], Say]):
        super().__init__()
        self.thumbs, self.hero_color, self.describe = thumbs, hero_color, describe
        self.model_ = _Model(self)
        self._blocks: list = []
        self._rects: list[QRect] = []      # one for each entry, in the page's own coordinates
        self._high = 0
        self._says: dict[int, Say] = {}
        self._keys = False
        self._down: tuple[int, bool] = (-1, False)
        self._on_button = -1
        self._pictures: OrderedDict[str, QPixmap] = OrderedDict()
        self._files: dict[str, str] = {}
        self._asked: set[str] = set()
        self._wrapped: dict[tuple, list[str]] = {}
        self._painting = self._late = self._read = False
        self._stop = 0.0
        self.play, self.nav, self.small, self.strong = (T.Fonts.role(r) for r in ("play", "nav", "caption", "strong"))
        self.chip_h = QFontMetrics(self.small).height() + 4
        self._forget = QTimer(self, singleShot=True, interval=FORGET_AFTER, timeout=self.release)
        self._settled = QTimer(self, singleShot=True, interval=120, timeout=lambda: self.viewport().update())
        self.setFrameShape(QFrame.NoFrame)
        self.setAccessibleName("Your games and clips")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setAutoScroll(False)  # only the keys bring a card into view: new reviews mustn't move the page
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setSelectionMode(QAbstractItemView.NoSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setMouseTracking(True)
        self.viewport().setAutoFillBackground(False)
        self.setModel(self.model_)

    # ---- what's on it
    @property
    def entries(self) -> list:
        return self.model_.entries

    def set_blocks(self, blocks: list) -> None:
        cur = self.current()
        for w in (b for b in self._blocks if isinstance(b, QWidget) and b not in blocks):
            w.hide()
        self._blocks = blocks
        for w in (b for b in blocks if isinstance(b, QWidget)):
            if w.parent() is not self.viewport():
                w.setParent(self.viewport())
                for c in (w, *w.findChildren(QWidget)):
                    c.installEventFilter(self)
            w.show()
        self._says.clear()
        self._on_button, self._down = -1, (-1, False)
        self.model_.set([e for b in blocks if not isinstance(b, QWidget) for e in b[0]])
        self.doItemsLayout()
        row = next((i for i, e in enumerate(self.entries) if cur and e.key == cur.key), 0)
        if self.entries:
            self.setCurrentIndex(self.model_.index(row))

    def current(self):
        r = self.currentIndex().row()
        return self.entries[r] if 0 <= r < len(self.entries) else None

    def say(self, row: int) -> Say:
        if row not in self._says:
            self._says[row] = self.describe(self.entries[row])
        return self._says[row]

    def refresh(self) -> None:
        """The state of some changed."""
        self._says.clear()
        self.viewport().update()

    # ---- layout: worked out here, not by Qt, since it holds cards of two kinds and widgets
    def _tile_h(self, w: int) -> int:
        return PAD + round((w - 2 * PAD) * 9 / 16) + T.S2 + self._line(self.small) + 2 + 2 * self._line(self.nav) \
            + T.S2 + self.chip_h + PAD

    @staticmethod
    def _line(f: QFont) -> int:
        return max(16, QFontMetrics(f).height())

    def doItemsLayout(self) -> None:
        """The scroll bar is settled here too, not left to Qt: cards get lower when it appears, which can make it
        unnecessary, and round it goes."""
        full, bar = self.contentsRect().width(), self.verticalScrollBar().sizeHint().width()
        scrolls = self._lay(full) > self.contentsRect().height()
        if scrolls:
            self._lay(full - bar - T.S2)  # it isn't pressed against the cards
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn if scrolls else Qt.ScrollBarAlwaysOff)
        self.updateGeometries()
        self.viewport().update()

    def _lay(self, wide: int) -> int:
        """Put everything in its place at this width. Returns how high it is."""
        y, self._rects = 0, []
        off = self.verticalScrollBar().value()
        for b in self._blocks:
            if isinstance(b, QWidget):
                h = b.heightForWidth(wide) if b.hasHeightForWidth() else b.sizeHint().height()
                b.setGeometry(0, y - off, wide, h)
                y += h + GAP
                continue
            entries, kind = b
            if not entries:
                continue
            cols = (2 if wide >= TWO_FROM else 1) if kind == "match" else max(2, int((wide + GAP) / TILE + .5))
            w = (wide - GAP * (cols - 1)) // cols
            h = MATCH if kind == "match" else self._tile_h(w)
            if kind == "line":
                entries = entries[:cols]
            for i in range(len(entries)):
                self._rects.append(QRect(i % cols * (w + GAP), y + i // cols * (h + GAP), w, h))
            y += -(-len(entries) // cols) * (h + GAP)
            y += T.S2
        self._high = max(0, y - GAP)
        return self._high

    def updateGeometries(self) -> None:
        bar, h = self.verticalScrollBar(), self.viewport().height()
        bar.setSingleStep(32)
        bar.setPageStep(h)
        bar.setRange(0, max(0, self._high - h))

    def scrollContentsBy(self, _dx: int, dy: int) -> None:
        self.viewport().scroll(0, dy)

    def verticalOffset(self) -> int:
        return self.verticalScrollBar().value()

    def horizontalOffset(self) -> int:
        return 0

    def resizeEvent(self, e) -> None:
        if self._pictures and e.oldSize().width() != e.size().width():
            self._settled.start()  # scale the pictures once, when the dragging stops
        self.doItemsLayout()

    def visualRect(self, index) -> QRect:
        r = index.row()
        return self._rects[r].translated(0, -self.verticalOffset()) if 0 <= r < len(self._rects) else QRect()

    def visualRegionForSelection(self, _sel) -> QRegion:
        return QRegion()

    def indexAt(self, pos: QPoint) -> QModelIndex:
        at = pos + QPoint(0, self.verticalOffset())
        return next((self.model_.index(i) for i, r in enumerate(self._rects) if r.contains(at)), QModelIndex())

    def scrollTo(self, index, _hint=QAbstractItemView.EnsureVisible) -> None:
        if index.isValid() and index.row() < len(self._rects):
            r = self._rects[index.row()]
            self._show(0 if index.row() == 0 else r.top() - T.S2, r.bottom() + T.S2)

    def _show(self, top: int, bottom: int) -> None:
        bar = self.verticalScrollBar()
        if top < bar.value():
            bar.setValue(top)
        elif bottom > bar.value() + self.viewport().height():
            bar.setValue(bottom - self.viewport().height())

    # ---- keyboard and mouse
    def moveCursor(self, action, _modifiers) -> QModelIndex:
        n, r, A = len(self._rects), self.currentIndex().row(), QAbstractItemView.CursorAction
        if not n:
            return QModelIndex()
        if r < 0 or action == A.MoveHome:
            return self.model_.index(0)
        if action == A.MoveEnd:
            return self.model_.index(n - 1)
        if action in (A.MoveLeft, A.MovePrevious, A.MoveRight, A.MoveNext):
            return self.model_.index(max(0, min(n - 1, r + (1 if action in (A.MoveRight, A.MoveNext) else -1))))
        me = self._rects[r]
        down = action in (A.MoveDown, A.MovePageDown)
        far = self.viewport().height() - me.height() if action in (A.MovePageDown, A.MovePageUp) else 0
        there = [i for i, q in enumerate(self._rects) if (q.top() > me.top() if down else q.top() < me.top())]
        if not there:
            return self.model_.index(r)
        want = me.top() + (far if down else -far)  # the line nearest to a page away, or simply the next one
        tops = {self._rects[i].top() for i in there}
        line = min(tops, key=lambda t: abs(t - (want if far else me.top())))
        return self.model_.index(min((i for i in there if self._rects[i].top() == line),
                                     key=lambda i: abs(self._rects[i].left() - me.left())))

    def keyPressEvent(self, e) -> None:
        self._by_keys(True)
        if e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space) and self.current():
            self._go(self.currentIndex().row(), True)
        elif e.key() in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right, Qt.Key_Home, Qt.Key_End, Qt.Key_PageUp,
                         Qt.Key_PageDown):
            super().keyPressEvent(e)
            self.scrollTo(self.currentIndex())
        else:
            e.ignore()  # the page's shortcuts, and no jumping around by letter

    def _by_keys(self, on: bool) -> None:
        if on != self._keys:
            self._keys = on
            self.viewport().update()

    def focusInEvent(self, e) -> None:
        if e.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason):
            self._by_keys(True)
        super().focusInEvent(e)
        self.viewport().update()

    def focusOutEvent(self, e) -> None:
        super().focusOutEvent(e)
        self.viewport().update()

    def _go(self, row: int, button: bool) -> None:
        e, s = self.entries[row], self.say(row)
        if s.state == DONE:
            self.opened.emit(e)
        elif button or s.state in (TODO, FAILED):  # a click beside "Cancel" doesn't cancel
            self.pressed_button.emit(e)

    def button_rect(self, row: int) -> QRect:
        """Where the button of a card is, in viewport coordinates; empty if it has none."""
        s, r = self.say(row), self.visualRect(self.model_.index(row))
        if not s.action:
            return QRect()
        w = QFontMetrics(self.strong).horizontalAdvance(s.action) + 28
        if s.match:
            return QRect(r.right() - T.S4 - w, r.center().y() - 16, w, 32)
        th = round((r.width() - 2 * PAD) * 9 / 16)
        return QRect(r.center().x() - w // 2, r.top() + PAD + (th - 32) // 2, w, 32)

    def _at(self, pos: QPoint) -> tuple[int, bool]:
        row = self.indexAt(pos).row()
        return row, row >= 0 and self.button_rect(row).contains(pos)

    def mousePressEvent(self, e) -> None:
        self._by_keys(False)
        if e.button() != Qt.LeftButton:
            return
        self._down = self._at(e.position().toPoint())
        if self._down[0] >= 0:
            self.setCurrentIndex(self.model_.index(self._down[0]))
        self.viewport().update()

    def mouseReleaseEvent(self, e) -> None:
        was, self._down = self._down, (-1, False)
        if e.button() == Qt.LeftButton and was[0] >= 0 and self._at(e.position().toPoint()) == was:
            self._go(*was)
        self.viewport().update()

    def mouseDoubleClickEvent(self, e) -> None:
        self._down = (-1, False)  # the first click did it already: a second one must not undo it

    def mouseMoveEvent(self, e) -> None:
        super().mouseMoveEvent(e)
        row, on = self._at(e.position().toPoint())
        s = self.say(row) if row >= 0 else None
        self.viewport().setCursor(Qt.PointingHandCursor if s and (on or s.state in (DONE, TODO, FAILED)) else Qt.ArrowCursor)
        if (row if on else -1) != self._on_button:
            self._on_button = row if on else -1
            self.viewport().update()

    def eventFilter(self, w, e) -> bool:
        """The widgets on the board: reached with Tab they come into view, and when their words change they get room."""
        if e.type() == QEvent.FocusIn and e.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason):
            y = w.mapTo(self.viewport(), QPoint(0, 0)).y() + self.verticalOffset()
            self._show(y - T.S4, y + w.height() + T.S4)
        elif e.type() == QEvent.Wheel and w.parent() is self.viewport():
            self.wheelEvent(e)
            return True
        return super().eventFilter(w, e)

    # ---- pictures
    def picture(self, e: "Entry", w: int, h: int, radius: float) -> Optional[QPixmap]:
        """This video's thumbnail at this size in screen pixels. Only ever asked for by the painter."""
        path = str(e.path or e.report.get("video") or "")  # a video that's gone may still have its picture
        if not path:
            return None
        key = f"{path}|{int(e.kind != 'clip')}"
        pm = self._pictures.get(key)
        if pm is not None and (self._settled.isActive() or (pm.width(), pm.height()) == (w, h)):
            self._pictures.move_to_end(key)
            return pm
        if self._read and time.perf_counter() > self._stop:  # a slow disk: show the page first
            self._late = True
            return pm
        self._read = True
        if path not in self._files and path not in self._asked:
            self._asked.add(path)
            self.thumbs.request(Path(path), partial(self._got, path))  # may answer straight away
        src = QPixmap(self._files.get(path, ""))
        if src.isNull():
            return None
        pm = self._pictures[key] = _rounded(src, w, h, radius)
        while len(self._pictures) > KEEP:
            self._pictures.popitem(last=False)
        return pm

    def _got(self, path: str, jpg: str) -> None:
        self._files[path] = jpg
        for k in (f"{path}|0", f"{path}|1"):
            self._pictures.pop(k, None)
        if not self._painting:
            self.viewport().update()

    def release(self) -> None:
        """Give the memory back. The pictures are read again when the cards are next on screen."""
        self._pictures.clear()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self._settled.stop()
        self._forget.start()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self._forget.stop()

    # ---- drawing
    def paintEvent(self, e) -> None:
        self._painting, self._late, self._read, self._stop = True, False, False, time.perf_counter() + LOAD_TIME
        off, area = self.verticalOffset(), e.rect()
        p = QPainter(self.viewport())
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        mouse = self.viewport().mapFromGlobal(self.cursor().pos()) if self.viewport().underMouse() else None
        try:
            for row, r in enumerate(self._rects):
                r = r.translated(0, -off)
                if not r.intersects(area):
                    continue
                s = self.say(row)
                lit = mouse is not None and r.contains(mouse)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(T.HOVER if lit else T.PANEL))
                p.drawRoundedRect(QRectF(r), T.R_CARD, T.R_CARD)
                (self._match if s.match else self._tile)(p, QRectF(r), self.entries[row], s, lit)
                if s.action:
                    self._button(p, row, s)
                if self._keys and self.hasFocus() and row == self.currentIndex().row():
                    p.setBrush(Qt.NoBrush)
                    p.setPen(QPen(QColor(T.ACCENT_2), 2))
                    p.drawRoundedRect(QRectF(r).adjusted(1, 1, -1, -1), T.R_CARD - 1, T.R_CARD - 1)
        finally:
            p.end()
            self._painting = False
        if self._late:
            QTimer.singleShot(0, self.viewport(), self.viewport().update)

    def _text(self, p: QPainter, x: float, y: float, w: float, text: str, font: QFont, color: str, lines: int = 1) -> float:
        """At most this many lines, the last ending in … if there's more. Returns the y under them."""
        key = (text, font.key(), int(w), lines)
        got = self._wrapped.get(key)
        if got is None:
            got = self._wrapped[key] = _wrap(text, font, int(w), lines)
            if len(self._wrapped) > 2000:
                self._wrapped.clear()
        h = self._line(font)
        p.setFont(font)
        p.setPen(QColor(color))
        for ln in got:
            p.drawText(QRectF(x, y, w, h), LEFT, ln)
            y += h
        return y

    def _pill(self, p: QPainter, right: float, bottom: float, text: str) -> None:
        w, h = QFontMetrics(self.small).horizontalAdvance(text) + 14, self.chip_h
        r = QRectF(right - w, bottom - h, w, h)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(*T.SCRIM))
        p.drawRoundedRect(r, 4, 4)
        p.setPen(QColor(T.TEXT))
        p.setFont(self.small)
        p.drawText(r, Qt.AlignCenter, text)

    def _thumb(self, p: QPainter, r: QRectF, e: "Entry", s: Say, lit: bool) -> None:
        dpr = p.device().devicePixelRatioF()
        w, h = round(r.width() * dpr), round(r.height() * dpr)
        pm = self.picture(e, w, h, T.R_THUMB * dpr)
        p.setPen(Qt.NoPen)
        if pm is None:
            p.setBrush(QColor(T.LINE if lit else T.RAISED))
            p.drawRoundedRect(r, T.R_THUMB, T.R_THUMB)
            if s.match or not s.action:
                p.drawPixmap(QPointF(r.center().x() - 12, r.center().y() - 12), icons.pixmap("video", T.CONTROL, 24, dpr))
        else:
            p.setRenderHint(QPainter.SmoothPixmapTransform, (pm.width(), pm.height()) != (w, h))
            p.drawPixmap(r, pm, QRectF(pm.rect()))
        if s.state != DONE:  # its review isn't there yet: the picture steps back
            p.setBrush(QColor(11, 14, 20, 120))
            p.drawRoundedRect(r, T.R_THUMB, T.R_THUMB)
        if s.length:
            self._pill(p, r.right() - 6, r.bottom() - 6, s.length)
        if lit and s.state == DONE:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(*T.SCRIM))
            p.drawEllipse(r.center(), 22, 22)
            p.fillPath(_play(r.center(), 18), QColor(T.TEXT))

    def _bar(self, p: QPainter, r: QRectF, pct: float) -> None:
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(T.LINE))
        p.drawRoundedRect(r, 2, 2)
        p.setBrush(QColor(T.ACCENT))
        p.drawRoundedRect(QRectF(r.left(), r.top(), max(4.0, r.width() * min(100.0, pct) / 100), r.height()), 2, 2)

    def _kicker(self, p: QPainter, x: float, y: float, w: float, s: Say, lit: bool) -> float:
        """The small line over the headline: what the headline is. A sign and a word, not just a colour."""
        h = self._line(self.small)
        c = QPointF(x + 6, y + h / 2)
        color = {WORK: T.ACCENT, WELL: T.GOOD}.get(s.what, T.TEXT_2) if s.state == DONE else \
            T.WARN if s.state == FAILED else T.ACCENT if s.state == MAKING else T.TEXT_2
        if s.state == DONE and s.what == WORK:
            p.setPen(QPen(QColor(color), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(c, 5, 5)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(color))
            p.drawEllipse(c, 1.8, 1.8)
        elif s.state == DONE:
            _tick(p, c, 9, QColor(color), 1.8)
        else:
            name = {FAILED: "warning", WAITING: "clock", MAKING: "coach"}.get(s.state, "video")
            p.drawPixmap(QPointF(c.x() - 6, c.y() - 6), icons.pixmap(name, color, 12, p.device().devicePixelRatioF()))
        return self._text(p, x + 18, y, w - 18, s.kicker, self.small, color)

    def _match(self, p: QPainter, r: QRectF, e: "Entry", s: Say, lit: bool) -> None:
        th = r.height() - 2 * T.S3
        tw = round(th * 16 / 9)
        self._thumb(p, QRectF(r.left() + T.S3, r.top() + T.S3, tw, th), e, s, lit)
        quiet = T.TEXT_2 if lit else T.MUTED
        x, right = r.left() + T.S3 + tw + T.S4, r.right() - T.S4
        if s.action:
            right -= QFontMetrics(self.strong).horizontalAdvance(s.action) + 28 + T.S4
        else:
            shown = s.figures if r.width() >= 660 else s.figures[:2]
            right -= COL * len(shown)
            for i, (n, word) in enumerate(shown):
                box = QRectF(right + i * COL, r.top() + r.height() / 2 - 28, COL, 28)
                p.setFont(self.play)
                p.setPen(QColor(T.TEXT))
                p.drawText(box, Qt.AlignCenter, n)
                p.setFont(self.small)
                p.setPen(QColor(quiet))
                p.drawText(box.translated(0, 28), Qt.AlignCenter, word.capitalize())
            right -= T.S2
        w = right - x
        y = r.top() + T.S3
        # who and when
        cx, fm = x, QFontMetrics(self.small)
        need = fm.horizontalAdvance(s.when) + T.S3
        for i, hero in enumerate(s.heroes):
            size = T.chip_size(hero)
            if cx + size.width() + need > x + w and i:
                break
            T.paint_chip(p, QRectF(cx, y, size.width(), size.height()), hero, self.hero_color(hero))
            cx += size.width() + 6
        self._text(p, cx + (T.S1 if s.heroes else 0), y + (24 - self._line(self.small)) / 2, x + w - cx, s.when, self.small, quiet)
        y = self._kicker(p, x, y + 24 + T.S2, w, s, lit) + 2
        lines = 2 if s.state in (DONE, MAKING, WAITING, TODO) and not s.sub else 1
        top = y
        y = self._text(p, x, y, w, s.head, self.play, T.TEXT, lines)
        if s.sub:
            self._text(p, x, y + 2, w, s.sub, self.small, T.TEXT_2, 2)
        elif s.state == MAKING:
            self._bar(p, QRectF(x, y + T.S2, min(w, 420), 4), s.pct)
        elif s.state == TODO:
            self._text(p, x, y + 2, w, "A review tells you what to work on. It waits while you play.", self.small, quiet)
        elif s.state == DONE and y - top < 1.5 * self._line(self.play):
            self._fights(p, x, y + T.S2, w, s, quiet)

    def _fights(self, p: QPainter, x: float, y: float, w: float, s: Say, quiet: str) -> None:
        """Every fight in order: won stands on the line, lost hangs under it. Then how much more there is to read."""
        mid, step = y + 8, 11
        if s.fights and w > 160:
            n = min(len(s.fights), int((w - 130) // step))
            p.setPen(Qt.NoPen)
            for i, f in enumerate(s.fights[:n]):
                p.setBrush(QColor({"won": T.GOOD, "lost": T.DANGER}.get(f, T.CONTROL)))
                p.drawRoundedRect(QRectF(x + i * step, {"won": mid - 7, "lost": mid + 1}.get(f, mid - 1), 8,
                                         7 if f in ("won", "lost") else 2), 1.5, 1.5)
            x += n * step + T.S2
        if s.more:
            self._text(p, x, mid - self._line(self.small) / 2, max(20.0, w), f"and {count(s.more, 'more thing')}", self.small, quiet)

    def _tile(self, p: QPainter, r: QRectF, e: "Entry", s: Say, lit: bool) -> None:
        x, w = r.left() + PAD, r.width() - 2 * PAD
        th = round(w * 9 / 16)
        self._thumb(p, QRectF(x, r.top() + PAD, w, th), e, s, lit)
        if s.state == MAKING:
            self._bar(p, QRectF(x + 6, r.top() + PAD + th - 10, w - 12 - (52 if s.length else 0), 4), s.pct)
        quiet = T.TEXT_2 if lit else T.MUTED
        y = self._kicker(p, x, r.top() + PAD + th + T.S2, w, s, lit) + 2
        if s.sub:  # why it couldn't be read says more than its name
            self._text(p, x, y, w, s.sub, self.small, T.TEXT_2, 4)
            return
        self._text(p, x, y, w, s.head, self.nav, T.TEXT, 2)
        y = r.bottom() - PAD - self.chip_h
        fm = QFontMetrics(self.small)
        if s.heroes:
            hero = fm.elidedText(s.heroes[0], Qt.ElideRight, int(w * .6))
            c = QRectF(x, y, fm.horizontalAdvance(hero) + 27, self.chip_h)
            p.fillPath(T.slant_path(c, T.SLANT_CHIP), QColor(T.LINE if lit else T.RAISED))
            p.save()
            p.setClipPath(T.slant_path(c, T.SLANT_CHIP))
            p.fillPath(T.slant_path(QRectF(c.left(), c.top(), T.SLANT_CHIP + 4, c.height()), T.SLANT_CHIP),
                       QColor(self.hero_color(s.heroes[0])))
            p.restore()
            self._text(p, c.left() + 15, y + 2, c.width(), hero, self.small, T.TEXT)
            x += c.width() + T.S2
            w -= c.width() + T.S2
        kills = [] if "final blow" in s.head else [f"{n} {word}" for n, word in s.figures]
        bits = [*kills, s.day]
        while len(bits) > 1 and fm.horizontalAdvance(" · ".join(bits)) > w:
            bits.pop(0)
        self._text(p, x, y + 2, w, " · ".join(b for b in bits if b), self.small, quiet)

    def _button(self, p: QPainter, row: int, s: Say) -> None:
        r, on = QRectF(self.button_rect(row)), row == self._on_button
        down = on and self._down == (row, True)
        p.setPen(QPen(QColor(T.MUTED if on else T.CONTROL), 1))
        p.setBrush(QColor(T.LINE if down else T.HOVER if on else T.RAISED))
        p.drawRoundedRect(r.adjusted(.5, .5, -.5, -.5), T.R_CONTROL, T.R_CONTROL)
        p.setFont(self.strong)
        p.setPen(QColor(T.TEXT))
        p.drawText(r, Qt.AlignCenter, s.action)


def _wrap(text: str, font: QFont, w: int, lines: int) -> list[str]:
    fm = QFontMetrics(font)
    if lines == 1 or fm.horizontalAdvance(text) <= w - 3:  # 3: the last letter of the display face leans out
        return [fm.elidedText(text, Qt.ElideRight, w - 3)]
    lay, out = QTextLayout(text, font), []
    lay.setTextOption(QTextOption(Qt.AlignLeft))  # breaks between words
    lay.beginLayout()
    while len(out) < lines:
        ln = lay.createLine()
        if not ln.isValid():
            break
        ln.setLineWidth(max(20, w - 3))
        a, n = ln.textStart(), ln.textLength()
        out.append(fm.elidedText(text[a:], Qt.ElideRight, w - 3) if len(out) == lines - 1 else text[a:a + n].rstrip())
    lay.endLayout()
    return out
