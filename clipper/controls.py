"""The parts every page is built from. Looks live in theme.py; this file only puts them together.

Imports nothing but theme and icons, so any page can use it."""
from __future__ import annotations

import re
from typing import Callable, Iterable, Optional

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPen
from PySide6.QtWidgets import (QAbstractItemView, QAbstractSpinBox, QButtonGroup, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel,
                               QMenu, QPushButton, QSizePolicy, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget)

from . import icons
from . import theme as T


# =============================================================================== words
def label(text: str = "", role: str = "body", color: str = "", wrap: bool = False) -> QLabel:
    """Text in one of theme.Fonts.ROLES. color is a theme colour; empty = the normal text colour."""
    w = QLabel(text)
    w.setFont(T.Fonts.role(role))
    if color:
        w.setStyleSheet(f"color:{color};")
    if wrap:
        w.setWordWrap(True)
        w.setMinimumWidth(10)  # one long word (a path, a file name) must not push the window wider
    return w


class Elided(QLabel):
    """One line of text that ends in … when there isn't room, instead of pushing the window wider. The whole text is
    then the tooltip, unless you set one yourself."""

    def __init__(self, text: str = "", role: str = "", parent=None):
        super().__init__(text, parent)
        self.setTextFormat(Qt.PlainText)
        self._own_tip = True
        if role:
            self.setFont(T.Fonts.role(role))

    def setToolTip(self, tip: str) -> None:
        self._own_tip = not tip
        super().setToolTip(tip)

    def minimumSizeHint(self) -> QSize:
        return QSize(20, super().minimumSizeHint().height())

    def shown_text(self) -> str:
        return self.fontMetrics().elidedText(self.text(), Qt.ElideRight, self.contentsRect().width())

    def event(self, e) -> bool:
        if e.type() == QEvent.ToolTip and self._own_tip:
            super().setToolTip(self.text() if self.shown_text() != self.text() else "")
        return super().event(e)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setPen(self.palette().color(self.foregroundRole()))
        p.setFont(self.font())
        p.drawText(self.contentsRect(), self.alignment() | Qt.AlignVCenter, self.shown_text())


class KeyCap(QLabel):
    """A key, drawn like one: KeyCap("Alt+C")."""

    def __init__(self, key: str, parent=None):
        super().__init__(key, parent)
        self.setObjectName("kbd")
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)


# =============================================================================== buttons
def set_variant(b: QPushButton, kind: str) -> None:
    """Change a button's look: "" standard, "primary", "danger" or "quiet"."""
    b.setProperty("variant", kind)
    b.style().unpolish(b)
    b.style().polish(b)
    b.update()


def button(text: str, fn: Optional[Callable[[], object]] = None, kind: str = "", icon: str = "",
           tip: str = "") -> QPushButton:
    """A normal button. kind as in set_variant; icon is a name from icons.GLYPHS. Reached with Tab, but a click
    doesn't take the keyboard away from the page's shortcuts."""
    b = QPushButton(text)
    b.setProperty("variant", kind)
    b.setFocusPolicy(Qt.TabFocus)
    b.setToolTip(tip)
    if icon:
        color = {"primary": T.BG, "danger": T.DANGER, "quiet": T.TEXT_2}.get(kind, T.TEXT)
        gap = 5 if text else 0  # Qt puts the words almost against the icon
        b.setIcon(icons.icon(icon, color, 16, gap))
        b.setIconSize(QSize(16 + gap, 16))
        if not text:
            b.setProperty("square", True)
            b.setFixedSize(T.H_CONTROL, T.H_CONTROL)
            b.setAccessibleName(tip or icon)
    if fn:
        b.clicked.connect(lambda *_: fn())
    return b


def ghost(text: str, fn: Callable[[], object], tip: str = "") -> QPushButton:
    """The older name for a standard button."""
    b = button(text, fn, tip=tip)
    b.setObjectName("ghost")
    return b


class NavButton(QPushButton):
    """A page in the sidebar. set_badge draws a count or a percentage at the right; text() is then
    "REVIEW   (24)". Compact shows only the icon, with the words as its tooltip."""

    def __init__(self, name: str, icon: str, parent=None):
        super().__init__(name, parent)
        self.name, self.icon_name, self.badge, self.compact = name, icon, "", False
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setAttribute(Qt.WA_Hover)
        self.setFixedHeight(40)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def setText(self, text: str) -> None:
        """Also takes the older form with the badge written in: "REVIEW   (24)"."""
        m = re.fullmatch(r"(.*?)\s+\(([^()]*)\)", text)
        self.name, self.badge = m.groups() if m else (text, "")
        super().setText(text)
        self._words()

    def set_badge(self, badge: str | int | None) -> None:
        self.setText(f"{self.name}   ({badge})" if badge not in (None, "", 0) else self.name)

    def set_compact(self, on: bool) -> None:
        self.compact = on
        self._words()
        self.updateGeometry()
        self.update()

    def _words(self) -> None:
        words = self.name.capitalize() + (f" ({self.badge})" if self.badge else "")
        self.setAccessibleName(words)
        self.setToolTip(words if self.compact else "")

    def sizeHint(self) -> QSize:
        return QSize(64 if self.compact else 200, 40)

    minimumSizeHint = sizeHint

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on, lit = self.isChecked(), self.underMouse() or self.isDown()
        r = self.rect()
        if on or lit:
            p.fillRect(r, QColor(T.RAISED if on else T.HOVER))
        if on:
            p.fillRect(0, 0, 3, r.height(), QColor(T.ACCENT))
        color = T.TEXT if on else T.TEXT_2
        pm = icons.pixmap(self.icon_name, T.ACCENT if on else T.TEXT_2, 18, self.devicePixelRatioF())
        p.drawPixmap((r.width() - 18) // 2 if self.compact else 20, (r.height() - 18) // 2, pm)
        if self.compact:
            if self.badge:  # there is something here: how many is in the tooltip
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(T.ACCENT))
                p.drawEllipse(QRectF(r.width() / 2 + 7, 8, 8, 8))
        else:
            right = r.width() - 14
            if self.badge:
                p.setFont(T.Fonts.role("caption"))
                w = max(24, p.fontMetrics().horizontalAdvance(self.badge) + 14)
                pill = QRectF(right - w, r.height() / 2 - 10, w, 20)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(T.LINE))
                p.drawRoundedRect(pill, 10, 10)
                p.setPen(QColor(T.TEXT))
                p.drawText(pill, Qt.AlignCenter, self.badge)
                right -= w + 8
            p.setFont(T.Fonts.role("nav"))
            p.setPen(QColor(color))
            p.drawText(QRectF(50, 0, right - 50, r.height()), Qt.AlignLeft | Qt.AlignVCenter,
                       p.fontMetrics().elidedText(self.name.upper(), Qt.ElideRight, int(right - 50)))
        if T.shows_focus(self):
            T.focus_ring(p, QRectF(r).adjusted(4, 3, -4, -3))


class Segmented(QWidget):
    """A few choices joined into one switch: Segmented([("Soft", 0.6), ("Normal", 1.0)], 1)."""
    changed = Signal(int)

    def __init__(self, options: Iterable[tuple[str, object]], current: int = 0, tip: str = "", parent=None):
        super().__init__(parent)
        self.options = list(options)
        self.group = QButtonGroup(self)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        last = len(self.options) - 1
        for i, (text, _) in enumerate(self.options):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setProperty("seg", "only" if not last else "first" if i == 0 else "last" if i == last else "mid")
            b.setFocusPolicy(Qt.TabFocus)
            b.setToolTip(tip)
            b.setMinimumWidth(QFontMetrics(T.Fonts.role("strong")).horizontalAdvance(text) + 32)  # it's bold when chosen
            self.group.addButton(b, i)
            h.addWidget(b)
        self.set_index(current)
        self.group.idToggled.connect(lambda i, on: self.changed.emit(i) if on else None)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def index(self) -> int:
        return self.group.checkedId()

    def set_index(self, i: int) -> None:
        self.group.button(i).setChecked(True)

    def value(self):
        """What belongs to the chosen option."""
        return self.options[self.index()][1]


class _NoWheel(QObject):
    def eventFilter(self, w, e) -> bool:
        if e.type() == QEvent.Wheel and not w.hasFocus():
            e.ignore()  # the page scrolls instead
            return True
        return False


_no_wheel = _NoWheel()


def no_wheel(root: QWidget) -> None:
    """Scrolling a page must not change the dropdowns and numbers it passes over. Call once the page is built."""
    for kind in (QComboBox, QAbstractSpinBox):
        for w in [root] if isinstance(root, kind) else root.findChildren(kind):
            w.setFocusPolicy(Qt.StrongFocus)  # the wheel alone doesn't give it the keyboard either
            w.installEventFilter(_no_wheel)


# =============================================================================== menus
def _round(w: QWidget) -> None:
    """Let a popup have round corners: what's outside them has to be see-through. Before it's shown for the first time."""
    w.setWindowFlags(w.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
    w.setAttribute(Qt.WA_TranslucentBackground)


class Menu(QMenu):
    """A menu with round corners and quiet key hints at the right ("Delete\\tDel")."""

    def __init__(self, *args):
        super().__init__(*args)
        self._hints = True  # False while drawing: then they're drawn here
        _round(self)

    def addMenu(self, *args):
        if len(args) == 1 and isinstance(args[0], str):  # Qt would make a plain one
            m = Menu(args[0], self)
            super().addMenu(m)
            return m
        return super().addMenu(*args)

    def initStyleOption(self, option, action) -> None:
        super().initStyleOption(option, action)
        if not self._hints:
            option.text = option.text.split("\t")[0]

    def paintEvent(self, e) -> None:
        self._hints = False
        try:
            super().paintEvent(e)
        finally:
            self._hints = True
        p = QPainter(self)
        for a in self.actions():
            hint = a.text().partition("\t")[2]
            if hint and a.isVisible():
                p.setPen(QColor(T.DISABLED if not a.isEnabled() else T.TEXT_2 if a is self.activeAction() else T.MUTED))
                p.drawText(self.actionGeometry(a).adjusted(0, 0, -12, 0), Qt.AlignRight | Qt.AlignVCenter, hint)


class _Rows(QStyledItemDelegate):
    """The rows of a dropdown: a tick at the chosen one, a soft highlight at the one you're on."""
    ROW, LINE, TICK = 32, 9, 30  # heights, and the room for the tick at the right

    def __init__(self, box: QComboBox):
        super().__init__(box)
        self.box = box

    def sizeHint(self, option, index) -> QSize:
        if index.data(Qt.AccessibleDescriptionRole) == "separator":
            return QSize(0, self.LINE)
        icon = 24 if index.data(Qt.DecorationRole) is not None else 0
        words = self.box.fontMetrics().horizontalAdvance(str(index.data(Qt.DisplayRole) or ""))
        return QSize(words + icon + 12 + self.TICK, self.ROW)

    def paint(self, p, option, index) -> None:
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(option.rect)
        if index.data(Qt.AccessibleDescriptionRole) == "separator":
            p.fillRect(QRectF(r.left() + 8, r.center().y(), r.width() - 16, 1), QColor(T.EDGE))
            p.restore()
            return
        on = bool(option.state & QStyle.State_Enabled)
        if on and option.state & (QStyle.State_Selected | QStyle.State_MouseOver):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(T.PICKED))
            p.drawRoundedRect(r, 5, 5)
        x, icon = r.left() + 10, index.data(Qt.DecorationRole)
        if isinstance(icon, QIcon) and not icon.isNull():
            icon.paint(p, int(x), int(r.center().y() - 8), 16, 16)
            x += 24
        chosen = index.row() == self.box.currentIndex()
        p.setFont(self.box.font())
        color = index.data(Qt.ForegroundRole)
        p.setPen(QColor(T.DISABLED) if not on else color.color() if color is not None else QColor(T.TEXT))
        room = r.right() - self.TICK - x
        words = p.fontMetrics().elidedText(str(index.data(Qt.DisplayRole) or ""), Qt.ElideRight, int(room) + 1)
        p.drawText(QRectF(x, r.top(), room + 2, r.height()), Qt.AlignVCenter | Qt.AlignLeft, words)
        if chosen:
            pm = icons.pixmap("tick", T.ACCENT, 12, self.box.devicePixelRatioF())
            p.drawPixmap(QPointF(r.right() - 22, r.center().y() - 6), pm)
        p.restore()


class Dropdown(QComboBox):
    """A combo box whose list opens under it, in the look of the menus."""
    GAP = 4

    def __init__(self, parent=None):
        super().__init__(parent)
        self._dressed = False
        self.setMaxVisibleItems(12)

    def showPopup(self) -> None:
        view = self.view()
        pop = view.window()
        if not self._dressed:
            self._dressed = True
            self.setItemDelegate(_Rows(self))
            view.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
            view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            view.setTextElideMode(Qt.ElideRight)
            _round(pop)
        bar = 14 if self.count() > self.maxVisibleItems() else 0
        view.setMinimumWidth(min(420, max(self.width(), view.sizeHintForColumn(0) + 10 + bar)))
        super().showPopup()
        under = self.mapToGlobal(QPoint(0, self.height())).y()
        pop.move(pop.x(), pop.y() + (self.GAP if pop.y() >= under - 2 else -self.GAP))


# =============================================================================== parts of a page
class PageHeader(QWidget):
    """The page's title, one quiet line under it, and its buttons at the right."""

    def __init__(self, title: str, sub: str = "", parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(T.S2)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.title = Elided(title, "title")
        self.sub = Elided(sub, "body")
        self.sub.setObjectName("sub")
        self.sub.setVisible(bool(sub))
        words.addWidget(self.title)
        words.addWidget(self.sub)
        words.addStretch()  # the title is at the same height on every page, whatever is beside or under it
        self.row.addLayout(words, 1)

    def set_title(self, text: str) -> None:
        self.title.setText(text)

    def set_sub(self, text: str) -> None:
        self.sub.setText(text)
        self.sub.setVisible(bool(text))

    def add(self, w: QWidget) -> QWidget:
        """Put a button (or any widget) at the right; returns it."""
        self.row.addWidget(w, 0, Qt.AlignVCenter)
        return w


Action = tuple[str, Callable[[], object]]


class EmptyState(QWidget):
    """What a page shows when it has nothing: an icon, a title, a sentence and what to do next. big=True uses the
    display face for the title."""

    def __init__(self, icon: str = "", title: str = "", text: str = "", action: Optional[Action] = None,
                 second: Optional[Action] = None, big: bool = False, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(T.S4, T.S4, T.S4, T.S4)
        v.setSpacing(T.S2)
        v.addStretch()
        self.icon = QLabel()
        self.icon.setAlignment(Qt.AlignCenter)
        v.addWidget(self.icon)
        self.title = label("", "title" if big else "section", wrap=True)
        self.title.setAlignment(Qt.AlignCenter)
        v.addWidget(self.title)
        self.text = label("", "body", T.TEXT_2, wrap=True)
        self.text.setAlignment(Qt.AlignCenter)
        self.text.setMaximumWidth(420)
        row = QHBoxLayout()  # centred, 420 wide when there's room and narrower when there isn't
        row.addStretch(1)
        row.addWidget(self.text, 1000)
        row.addStretch(1)
        v.addLayout(row)
        self.buttons = QHBoxLayout()
        self.buttons.setContentsMargins(0, T.S2, 0, 0)
        self.buttons.setSpacing(T.S2)
        v.addLayout(self.buttons)
        v.addStretch()
        self.set(icon, title, text, action, second)

    def set(self, icon: str = "", title: str = "", text: str = "", action: Optional[Action] = None,
            second: Optional[Action] = None) -> None:
        """Change everything at once. An action is (words, function)."""
        self.icon.setPixmap(icons.pixmap(icon, T.MUTED, 32, self.devicePixelRatioF()) if icon else icons.QPixmap())
        self.icon.setVisible(bool(icon))
        self.title.setText(title)
        self.text.setText(text)
        self.text.setVisible(bool(text))
        while self.buttons.count():
            if w := self.buttons.takeAt(0).widget():
                w.hide()
                w.deleteLater()
        self.buttons.addStretch()
        for a in (action, second):
            if a:
                self.buttons.addWidget(button(*a))
        self.buttons.addStretch()


class Notice(QFrame):
    """A message across a page. kind: "error", "warn", "good" or "info". Hidden until there's something to say.

    A long message shows its first line and a "Show details" button."""
    closed = Signal()
    KINDS = {"error": (T.DANGER, "error"), "warn": (T.WARN, "warning"), "good": (T.GOOD, "tick"),
             "info": (T.ACCENT_2, "info")}

    def __init__(self, kind: str = "info", text: str = "", action: Optional[Action] = None, closable: bool = True,
                 parent=None):
        super().__init__(parent)
        self.setObjectName("notice")
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        h = QHBoxLayout(self)
        h.setContentsMargins(T.S4, T.S2, T.S2, T.S2)
        h.setSpacing(T.S3)
        h.addStrut(T.H_CONTROL)  # as tall without a button as with one
        self._icon = QLabel()
        h.addWidget(self._icon)
        self.label = label("", "body", wrap=True)
        self.label.setTextFormat(Qt.PlainText)
        self.label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.label.setFocusPolicy(Qt.NoFocus)
        h.addWidget(self.label, 1)
        self.more = button("Show details", self._more, "quiet")
        h.addWidget(self.more)
        self.action = button("", kind="")
        self.action.clicked.connect(lambda *_: self._fn and self._fn())
        h.addWidget(self.action)
        self.close_btn = button("", self.dismiss, "quiet", "close", "Close this message")
        h.addWidget(self.close_btn)
        self._fn: Optional[Callable[[], object]] = None
        self._full, self._open = "", False
        self._hide = QTimer(self, singleShot=True, timeout=self.dismiss)
        self.hide()
        self.show_message(text, kind, action, closable)

    def sizeHint(self) -> QSize:
        """The height the words need at the real width. Qt would reserve what they need at the narrowest one, which
        is 250 px more, and push the page taller."""
        s, w = super().sizeHint(), self.width()
        return QSize(s.width(), self.layout().heightForWidth(w)) if w >= self.minimumSizeHint().width() else s

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        if e.size().width() != e.oldSize().width():
            self.updateGeometry()

    def text(self) -> str:
        """The whole message, also when only its start is showing."""
        return self._full

    def show_message(self, text: str, kind: str = "error", action: Optional[Action] = None, closable: bool = True,
                     ms: int = 0) -> None:
        """Say something; empty text takes the notice away. ms > 0 also takes it away after that long."""
        self._hide.stop()
        self.kind, self._full, self._open = kind, text, False
        color, icon = self.KINDS[kind]
        c = QColor(color)
        self.setStyleSheet(f"#notice {{ background:rgba({c.red()},{c.green()},{c.blue()},30); border:none;"
                           f"border-left:3px solid {color}; border-radius:{T.R_CONTROL}px; }}")
        self._icon.setPixmap(icons.pixmap(icon, color, 18, self.devicePixelRatioF()))
        self._fn = action[1] if action else None
        self.action.setText(action[0] if action else "")
        self.action.setVisible(bool(action))
        self.close_btn.setVisible(closable)
        self._fill()
        self.setVisible(bool(text))
        if text and ms:
            self._hide.start(ms)

    def _first(self) -> str:
        line = " ".join(w if len(w) <= 80 else f"{w[:30]}…{w[-45:]}"  # a long path: both ends say the most
                        for w in self._full.split("\n", 1)[0].split(" "))
        if len(line) > 220:
            line = line[:200].rsplit(" ", 1)[0] + " …"
        return line

    def _fill(self) -> None:
        first = self._first()
        self.label.setText(self._full if self._open else first)
        self.more.setVisible(first != self._full)
        self.more.setText("Hide details" if self._open else "Show details")

    def _more(self) -> None:
        self._open = not self._open
        self._hide.stop()  # it's being read
        self._fill()

    def dismiss(self) -> None:
        self._hide.stop()
        if not self.isHidden():
            self.hide()
            self.closed.emit()


def card(pad: int = T.S4, gap: int = T.S3) -> tuple[QFrame, QVBoxLayout]:
    """A panel and the layout inside it. Never put one inside another."""
    f = QFrame()
    f.setObjectName("card")
    v = QVBoxLayout(f)
    v.setContentsMargins(pad, pad, pad, pad)
    v.setSpacing(gap)
    return f, v


# =============================================================================== questions
class ConfirmDialog(QDialog):
    def __init__(self, parent, title: str, text: str, yes: str, no: str = "Cancel", danger: bool = False):
        super().__init__(parent)
        self.setObjectName("confirm")  # always shows which button Enter presses
        self.setWindowTitle("CLUTCH")
        self.setMinimumWidth(420)
        v = QVBoxLayout(self)
        v.setContentsMargins(T.S5, T.S5, T.S5, T.S5)
        v.setSpacing(T.S3)
        v.addWidget(label(title, "section", wrap=True))
        body = label(text, "body", T.TEXT_2, wrap=True)
        v.addWidget(body)
        v.addSpacing(T.S2)
        row = QHBoxLayout()
        row.setSpacing(T.S2)
        row.addStretch()
        self.no = button(no, self.reject)
        self.yes = button(yes, self.accept, "danger" if danger else "primary")
        row.addWidget(self.no)
        row.addWidget(self.yes)
        v.addLayout(row)
        first = self.no if danger else self.yes  # Enter never loses work by accident
        first.setDefault(True)
        first.setFocus()


def confirm(parent, title: str, text: str, yes: str, no: str = "Cancel", danger: bool = False) -> bool:
    """Ask before doing something. Name the action on the button ("Cancel montage", not "Yes"). danger=True is for
    anything that loses work: red button, and Enter or Esc keeps things as they are."""
    d = ConfirmDialog(parent, title, text, yes, no, danger)
    try:
        return d.exec() == QDialog.Accepted
    finally:
        d.deleteLater()  # its parent lives as long as CLUTCH does
