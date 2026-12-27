"""Clip cards: one painter for every list of clips, so 300 clips cost no more than the dozen on screen.

    view = ClipView("grid" | "row" | "pick", settings, win.thumbs)
    view.set_items(store.saved_clips())

grid  Library. Ctrl/Shift+click picks several, double-click or Enter opens.
row   The Review queue. One clip at a time.
pick  Montage. A click puts a clip in or takes it out.

Selection is by file, so it survives set_items(). Changing it from code is silent unless you ask
otherwise; signals are for what the user does. The painter never touches a video file.
"""
from __future__ import annotations

import html
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Callable, Iterable, Optional

from PySide6.QtCore import (QAbstractListModel, QItemSelection, QItemSelectionModel, QModelIndex, QPoint,
                            QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal)
from PySide6.QtGui import (QBrush, QColor, QContextMenuEvent, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap,
                           QPolygonF, Qt as GuiQt, QTransform)
from PySide6.QtWidgets import QAbstractItemView, QFrame, QListView, QStyle, QStyledItemDelegate

from . import theme as T
from .heroes import ROLE_COLORS, role_of
from .store import ClipItem

GRID, ROW, PICK = "grid", "row", "pick"
ItemRole, PathRole, TagRole = Qt.UserRole, Qt.UserRole + 1, Qt.UserRole + 2
SEP = " · "
GAP = T.S3                      # between cards
PAD = T.S2                      # inside a card
ROW_H, ROW_GAP, ROW_THUMB = 84, T.S2, (112, 63)
WIDTHS = {GRID: 262, PICK: 176}  # the card width to aim for, gap included; cards stretch from there
WIDEST = 380                    # with only a few clips, a grid's cards may grow to this (see grow_for)
KEEP_CARDS, KEEP_BYTES = 200, 48 * 1024 * 1024  # thumbnails held in memory, whichever is reached first
LOAD_TIME = 0.03                # s of reading pictures per repaint; the rest follow in the next one
LEFT = Qt.AlignLeft | Qt.AlignVCenter | Qt.TextSingleLine | Qt.TextDontClip
FORGET_AFTER = 60_000           # ms out of sight before the thumbnails are let go


def _key(path) -> str:
    return str(path)


def _clock(secs: float) -> str:
    return f"{int(secs + .5) // 60}:{int(secs + .5) % 60:02d}"


def _count(n, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _saved_date(item: ClipItem) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(item.meta["captured_at"])
    except (KeyError, TypeError, ValueError):
        return None


def _file_date(item: ClipItem) -> Optional[datetime]:
    try:
        return datetime.fromtimestamp(item.path.stat().st_mtime)
    except OSError:
        return None  # it has just been moved


# =============================================================================== what a card says
@dataclass(slots=True)
class Card:
    """Everything the painter needs to know about a clip, worked out once."""
    key: str
    title: str
    hero: str
    kills: list[tuple[int, str]]  # (what to leave out first when space is short, words)
    when: Optional[datetime]
    montages: list[str]
    fav: bool
    timed: bool                   # CLUTCH knows when the kills are
    online: bool
    length: str
    tags: list[str]
    remark: str                   # the note you wrote on the clip
    note: Optional[tuple[str, str]] = None  # the view's own words: on the picture, and under the name
    fit: Optional[tuple] = None   # (width, elided title, caption, elided hero) from the last paint

    @property
    def tag(self) -> str:
        if self.note:
            return self.note[0]
        return "Used in montage" if self.montages else "Not used yet"

    def words(self) -> list[str]:
        return [w for _, w in self.kills]

    def spoken(self) -> str:
        bits = [self.title, self.hero, *self.words()]
        if self.when:
            bits.append(f"{self.when:%b} {self.when.day}, {self.when:%H:%M}")
        if self.length:
            bits.append(f"length {self.length}")
        if self.tags:
            bits.append("tags " + ", ".join(self.tags))
        bits += self.note[::-1] if self.note else [self.tag]
        return ", ".join(bits + ["favorite"] * self.fav + ["on YouTube"] * self.online)

    def tip(self) -> str:
        lines = [self.title, SEP.join([self.hero, *self.words()])]
        if self.when:
            lines.append(f"{self.when:%a %b} {self.when.day}, {self.when:%H:%M}")
        if self.note:
            lines += self.note[::-1]
        if self.tags:
            lines.append("Tags: " + ", ".join(self.tags))
        if self.remark:
            lines.append(self.remark if len(self.remark) <= 120 else self.remark[:119].rstrip() + "…")
        lines.append("Used in: " + ", ".join(self.montages) if self.montages else "Not used in a montage yet")
        if self.online:
            lines.append("Uploaded to YouTube")
        if not self.timed:
            lines.append("Saved by hand, so CLUTCH doesn't know when the kills are")
        text = "\n".join(lines)
        return text if not GuiQt.mightBeRichText(text) else html.escape(text).replace("\n", "<br>")


def make_card(item: ClipItem, when: Optional[datetime]) -> Card:
    m = item.meta
    kills = []
    if m.get("kills"):
        kills.append((9, _count(m["kills"], "kill")))
    if m.get("headshots"):
        kills.append((3, _count(m["headshots"], "headshot")))
    if m.get("ult_kills"):
        kills.append((5, "ultimate"))
    if m.get("env_kills"):
        kills.append((4, "environmental"))
    if m.get("ult_eats"):
        kills.append((6, "ate ultimate"))
    secs = m.get("duration")
    length = _clock(secs) if isinstance(secs, (int, float)) and secs > 0 else ""
    tags, remark = m.get("tags"), m.get("note")
    tags = [t for t in tags if isinstance(t, str)] if isinstance(tags, list) else []
    remark = " ".join(remark.split()) if isinstance(remark, str) else ""
    return Card(_key(item.path), " ".join(item.title.split()), item.hero, kills, when, list(item.montages),
                bool(m.get("fav")), bool(m.get("markers")), bool(m.get("youtube_url")), length, tags, remark)


class ClipModel(QAbstractListModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._items: list[ClipItem] = []
        self._rows: dict[str, int] = {}
        self._cards: dict[str, Card] = {}
        self._dates: dict[str, Optional[datetime]] = {}  # of clips whose details don't say
        self._thumbs: dict[str, str] = {}
        self._lengths: dict[str, float] = {}  # that came with the pictures, for clips whose details don't say
        self.describe: Optional[Callable[[ClipItem], tuple[str, str]]] = None

    # ---- clips
    def set_items(self, items: list[ClipItem]) -> None:
        new = {_key(it.path): it for it in items}
        for key, it in new.items():
            if (r := self._rows.get(key)) is not None:
                old = self._items[r].meta
                if old is not it.meta and any(old.get(k) != it.meta.get(k) for k in ("trimmed", "markers")):
                    self._thumbs.pop(key, None)  # cut since, so it has a new picture
                    self._lengths.pop(key, None)
            if key not in self._dates and _saved_date(it) is None:
                self._dates[key] = _file_date(it)  # here, so that painting never has to touch the file
        self.beginResetModel()
        self._items = list(items)
        self._rows = {key: r for r, key in enumerate(new)} if len(new) == len(items) else {
            _key(it.path): r for r, it in enumerate(items)}
        self._cards.clear()
        self.endResetModel()

    def items(self) -> list[ClipItem]:
        return list(self._items)

    def item(self, row: int) -> Optional[ClipItem]:
        return self._items[row] if 0 <= row < len(self._items) else None

    def row_of(self, path: Path | str) -> int:
        """-1 if the clip isn't in the list."""
        return self._rows.get(_key(path), -1)

    def path_of(self, key: str) -> Path:
        return self._items[self._rows[key]].path

    def card(self, row: int) -> Card:
        it = self._items[row]
        key = _key(it.path)
        c = self._cards.get(key)
        if c is None:
            c = self._cards[key] = make_card(it, _saved_date(it) or self._dates.get(key))
            c.note = self.describe(it) if self.describe else None
            if not c.length and key in self._lengths:
                c.length = _clock(self._lengths[key])
        return c

    def refresh(self, path: Path | str) -> None:
        """A clip's details or picture changed in place (favorite, tag, trim): read them again."""
        key = _key(path)
        self._cards.pop(key, None)
        self._thumbs.pop(key, None)
        self._lengths.pop(key, None)
        if (r := self._rows.get(key)) is not None:
            self.dataChanged.emit(self.index(r), self.index(r))

    # ---- pictures
    def thumb(self, path: Path | str) -> str:
        return self._thumbs.get(_key(path), "")

    def set_length(self, key: str, secs: Optional[float]) -> None:
        if secs and secs > 0:
            self._lengths[key] = secs
            if (c := self._cards.get(key)) and not c.length:
                c.length = _clock(secs)

    def set_thumb(self, path: Path | str, jpg: str) -> None:
        key = _key(path)
        self._thumbs[key] = jpg
        if (r := self._rows.get(key)) is not None:
            self.dataChanged.emit(self.index(r), self.index(r), [Qt.DecorationRole])

    # ---- Qt
    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._items)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= len(self._items):
            return None
        if role == ItemRole:
            return self._items[index.row()]
        if role == PathRole:
            return self._items[index.row()].path
        if role == Qt.DisplayRole:
            return self.card(index.row()).title
        if role == TagRole:
            return self.card(index.row()).tag
        if role == Qt.AccessibleTextRole:
            return self.card(index.row()).spoken()
        if role == Qt.ToolTipRole:
            return self.card(index.row()).tip()
        return None


# =============================================================================== drawing
def _tick(p: QPainter, c: QPointF, size: float, color: QColor, width: float) -> None:
    p.setPen(QPen(color, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)
    p.drawPolyline(QPolygonF([QPointF(c.x() - size * .5, c.y() + size * .02),
                              QPointF(c.x() - size * .14, c.y() + size * .38),
                              QPointF(c.x() + size * .5, c.y() - size * .36)]))


def _play(c: QPointF, size: float) -> QPainterPath:
    path = QPainterPath()  # its middle is a little right of the box's, or it looks off centre
    path.addPolygon(QPolygonF([QPointF(c.x() - size * .34, c.y() - size * .5), QPointF(c.x() + size * .56, c.y()),
                               QPointF(c.x() - size * .34, c.y() + size * .5)]))
    path.closeSubpath()
    return path


def _star() -> QPolygonF:
    from math import cos, pi, sin
    return QPolygonF([QPointF(r * sin(i * pi / 5), -r * cos(i * pi / 5)) for i, r in enumerate((1, .42) * 5)])


class ClipDelegate(QStyledItemDelegate):
    """Draws a card. Lives and dies with its ClipView, which owns the pictures and the measurements."""

    def __init__(self, view: "ClipView"):
        super().__init__(view)
        self.view = view
        self.name_font = T.Fonts.role("nav" if view.mode == PICK else "play")
        self.text_font = T.Fonts.role("caption")
        self.name_fm, self.text_fm = QFontMetrics(self.name_font), QFontMetrics(self.text_font)
        self.c = {n: QColor(getattr(T, n)) for n in (
            "BG", "PANEL", "RAISED", "HOVER", "LINE", "CONTROL", "TEXT", "TEXT_2", "MUTED", "ACCENT", "ACCENT_2")}
        self.scrim = QColor(*T.SCRIM)
        self.out = QColor(0, 0, 0, 90)  # over a clip that isn't in the montage: 35% black
        self.star = _star()
        self.roles: dict[str, QColor] = {}
        # Title and caption lines are as tall as the fonts really are, so no descender is ever cut.
        self.name_h = max(self.name_fm.height(), 22 if view.mode == PICK else 24)
        self.text_h = max(self.text_fm.height(), 16)
        self.chip_h = self.text_h + 4

    def sizeHint(self, _option, _index) -> QSize:
        return self.view.cell

    def height_for(self, width: int) -> int:
        """Card height for a card this wide."""
        if self.view.mode == ROW:
            return ROW_H
        line = self.chip_h if self.view.mode == GRID else self.text_h
        return PAD + round((width - 2 * PAD) * 9 / 16) + T.S2 + self.name_h + T.S1 + line + PAD

    def role_color(self, hero: str) -> QColor:
        c = self.roles.get(hero)
        if c is None:
            extra = (self.view.settings.get("heroes") or {}).get("extra")
            c = self.roles[hero] = QColor(ROLE_COLORS.get(role_of(hero, extra), T.MUTED))
        return c

    # ---- words
    def _caption(self, bits: list[tuple[int, str]], width: float) -> str:
        """As many of the words as fit. The least important go first; what's left is never cut mid-word
        unless even one doesn't fit."""
        bits = list(bits)
        while True:
            text = SEP.join(w for _, w in bits)
            if len(bits) < 2 or self.text_fm.horizontalAdvance(text) <= width:
                return self.text_fm.elidedText(text, Qt.ElideRight, int(width))
            bits.remove(min(bits, key=lambda b: b[0]))

    def _fit(self, card: Card, width: int) -> tuple:
        if card.fit and card.fit[0] == width:
            return card.fit
        name = self.name_fm.elidedText(card.title, Qt.ElideRight, width - 3)  # 3: the last letter leans out
        hero, room, bits = card.hero, width, list(card.kills)
        if self.view.mode == GRID:
            hero = self.text_fm.elidedText(card.hero, Qt.ElideRight, int(width * .6))
            room -= self._chip_w(hero) + T.S2
        else:
            bits.insert(0, (10, card.hero))
        if card.online and self.view.mode == GRID:
            bits.append((1, "YouTube"))
        if card.note:
            bits = [(1, card.note[1])]
        elif card.when:
            bits.append((8, f"{card.when:%H:%M}") if self.view.mode == ROW else
                        (2 if self.view.mode == GRID else 9.5, f"{card.when:%b} {card.when.day}"))
        if card.tags and not card.note and self.view.mode == GRID:
            bits.append((.5, "#" + card.tags[0]))  # only when everything else fits
        card.fit = (width, name, self._caption(bits, room), hero)
        return card.fit

    def _chip_w(self, hero: str) -> int:
        return self.text_fm.horizontalAdvance(hero) + 27

    # ---- pieces
    def _line(self, p: QPainter, x: float, y: float, w: float, h: int, text: str, font, color: QColor) -> None:
        p.setFont(font)
        p.setPen(color)
        p.drawText(QRectF(x, y, w, h), LEFT, text)

    def _chip(self, p: QPainter, x: float, y: float, card: Card, hero: str, lit: bool) -> None:
        r = QRectF(x, y, self._chip_w(hero), self.chip_h)
        p.fillPath(T.slant_path(r, T.SLANT_CHIP), self.c["LINE" if lit else "RAISED"])
        bar = QPolygonF([QPointF(r.left() + T.SLANT_CHIP, r.top()), QPointF(r.left() + T.SLANT_CHIP + 4, r.top()),
                         QPointF(r.left() + 4, r.bottom()), QPointF(r.left(), r.bottom())])
        p.setPen(Qt.NoPen)
        p.setBrush(self.role_color(card.hero))
        p.drawPolygon(bar)
        self._line(p, r.left() + 15, r.top(), r.width() - 18, self.chip_h, hero, self.text_font, self.c["TEXT"])

    def _pill(self, p: QPainter, x: float, y: float, text: str, color: QColor, tick=False, right=False) -> None:
        w = self.text_fm.horizontalAdvance(text) + 14 + (15 if tick else 0)
        r = QRectF(x - w if right else x, y, w, self.text_h + 4)
        p.setPen(Qt.NoPen)
        p.setBrush(self.scrim)
        p.drawRoundedRect(r, 4, 4)
        if tick:
            _tick(p, QPointF(r.left() + 12, r.center().y()), 8, color, 1.8)
        self._line(p, r.left() + (22 if tick else 7), r.top(), w, int(r.height()), text, self.text_font, color)

    def _mark(self, p: QPainter, c: QPointF, on: bool) -> None:
        """The round tick: in or out."""
        p.setPen(QPen(self.c["ACCENT" if on else "TEXT"], 1.5))
        p.setBrush(self.c["ACCENT"] if on else self.scrim)
        p.drawEllipse(c, 10, 10)
        if on:
            _tick(p, c, 10, self.c["BG"], 2.4)

    def _thumb(self, p: QPainter, r: QRectF, card: Card, lit: bool, play=True) -> QRectF:
        """The picture, on whole screen pixels at any display scaling. Returns where it went."""
        dpr = p.device().devicePixelRatioF()
        t = p.deviceTransform()
        at = t.map(r.topLeft())
        w, h = round(r.width() * dpr), round(r.height() * dpr)
        back, _ok = t.inverted()
        r = QRectF(back.map(QPointF(round(at.x()), round(at.y()))), QPointF())
        r.setSize(QRectF(0, 0, w / dpr, h / dpr).size())
        pm = self.view._picture(card.key, w, h, T.R_THUMB * dpr)
        if pm is None:
            p.setPen(Qt.NoPen)
            p.setBrush(self.c["LINE" if lit else "RAISED"])
            p.drawRoundedRect(r, T.R_THUMB, T.R_THUMB)
            if play:
                p.fillPath(_play(r.center(), min(26, r.height() * .3)), self.c["CONTROL"])
        elif pm.width() == w and pm.height() == h:
            p.setRenderHint(QPainter.SmoothPixmapTransform, False)
            p.drawPixmap(r, pm, QRectF(0, 0, w, h))
        else:  # being resized: stretch the old one, a sharp one follows
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawPixmap(r, pm, QRectF(pm.rect()))
        return r

    # ---- the card
    def paint(self, p: QPainter, option, index) -> None:
        view, row = self.view, index.row()
        card = view.clips.card(row)
        r = QRectF(view.card_rect(row))
        on = bool(option.state & QStyle.State_Selected)
        hover = bool(option.state & QStyle.State_MouseOver)
        p.save()
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        p.setPen(Qt.NoPen)
        # A chosen montage clip is marked by its tick, edge and brightness.
        p.setBrush(self.c["HOVER" if hover else "RAISED" if on else "PANEL"])
        p.drawRoundedRect(r, T.R_CARD, T.R_CARD)
        (self._row if view.mode == ROW else self._tile)(p, r, card, on, hover)
        p.setBrush(Qt.NoBrush)
        if on:
            p.setPen(QPen(self.c["ACCENT"], 2))
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), T.R_CARD - 1, T.R_CARD - 1)
        if view.shows_focus(row):  # inside the orange edge, so both can be seen
            d = 4 if on else 1
            p.setPen(QPen(self.c["ACCENT_2"], 2))
            p.drawRoundedRect(r.adjusted(d, d, -d, -d), T.R_CARD - d, T.R_CARD - d)
        p.restore()

    def _tile(self, p: QPainter, r: QRectF, card: Card, on: bool, hover: bool) -> None:
        pick = self.view.mode == PICK
        x, w = r.left() + PAD, int(r.width()) - 2 * PAD
        th = round(w * 9 / 16)
        t = self._thumb(p, QRectF(x, r.top() + PAD, w, th), card, on or hover, pick or not hover)
        if pick and not on and not hover:
            p.setPen(Qt.NoPen)
            p.setBrush(self.out)
            p.drawRoundedRect(t, T.R_THUMB, T.R_THUMB)
        # on the picture
        m = 6
        if card.montages and not card.note:
            self._pill(p, t.left() + m, t.top() + m, "Used" if pick else card.tag, self.c["ACCENT"], tick=True)
        elif not pick or not card.timed:
            self._pill(p, t.left() + m, t.top() + m, "Saved by hand" if pick else card.tag, self.c["TEXT_2"])
        if card.length:
            self._pill(p, t.right() - m, t.bottom() - m - self.text_h - 4, card.length, self.c["TEXT"], right=True)
        c = QPointF(t.right() - m - 11, t.top() + m + 11)
        if pick or on:
            self._mark(p, c, on)
            c -= QPointF(27, 0)
        if card.fav and not pick:
            p.setPen(Qt.NoPen)
            p.setBrush(self.scrim)
            p.drawEllipse(c, 11, 11)
            p.setBrush(self.c["ACCENT"])
            p.drawPolygon(QTransform(6.5, 0, 0, 6.5, c.x(), c.y() + .5).map(self.star))
        if hover and not pick:
            p.setPen(Qt.NoPen)
            p.setBrush(self.scrim)
            p.drawEllipse(t.center(), 22, 22)
            p.fillPath(_play(t.center(), 18), self.c["TEXT"])
        # under it
        _, name, caption, hero = self._fit(card, w)
        y = r.top() + PAD + th + T.S2
        self._line(p, x, y, w, self.name_h, name, self.name_font, self.c["TEXT" if on or not pick else "TEXT_2"])
        y += self.name_h + T.S1
        quiet = self.c["TEXT_2" if hover or on else "MUTED"]
        if pick:
            self._line(p, x, y, w, self.text_h, caption, self.text_font, quiet)
            return
        self._chip(p, x, y, card, hero, on or hover)
        dx = self._chip_w(hero) + T.S2
        self._line(p, x + dx, y, w - dx, self.chip_h, caption, self.text_font, quiet)

    def _row(self, p: QPainter, r: QRectF, card: Card, on: bool, hover: bool) -> None:
        tw, th = ROW_THUMB
        if on:  # a bar as well as an edge: not told by colour alone
            p.setPen(Qt.NoPen)
            p.setBrush(self.c["ACCENT"])
            p.drawRoundedRect(QRectF(r.left() + 6.5, r.top() + 22, 3, r.height() - 44), 1.5, 1.5)
        t = self._thumb(p, QRectF(r.left() + T.S3, r.top() + (r.height() - th) / 2, tw, th), card, on or hover)
        if card.length:
            self._pill(p, t.right() - 4, t.bottom() - 4 - self.text_h - 4, card.length, self.c["TEXT"], right=True)
        x = r.left() + T.S3 + tw + T.S3
        w = max(10, int(r.right() - x) - T.S3)
        _, name, caption, _ = self._fit(card, w)
        y = r.top() + (r.height() - self.name_h - T.S1 - self.text_h) / 2
        self._line(p, x, y, w, self.name_h, name, self.name_font, self.c["TEXT"])
        self._line(p, x, y + self.name_h + T.S1, w, self.text_h, caption, self.text_font,
                   self.c["TEXT_2" if hover or on else "MUTED"])


# =============================================================================== the list
class ClipView(QListView):
    opened = Signal(int)               # double-click or Enter on a clip (not in "pick")
    current_changed = Signal(int)      # the row the user moved to; "row" is what Review shows
    selection_changed = Signal()       # which clips are selected; also after set_items() dropped some
    menu_requested = Signal(int, QPoint)  # right-click or the menu key on a clip: row, position on screen

    def __init__(self, mode: str, settings: dict, thumbs=None, parent=None):
        super().__init__(parent)
        if mode not in (GRID, ROW, PICK):
            raise ValueError(f"no such layout: {mode}")
        self.mode, self.settings, self.thumbs = mode, settings, thumbs
        self.cols, self.cell, self._card_w, self._card_h = 1, QSize(100, 100), 100, 100
        self.grow_for: Optional[int] = None  # how many clips there are, filtered out ones too: if they'd all fit
        # with bigger cards, a grid uses those. Set it before set_items(). None = always the normal size.
        self._quiet = False          # changing things from code
        self._focusing = False
        self._keys = False           # the last thing used was the keyboard, so show where it is
        self._pictures: OrderedDict[str, QPixmap] = OrderedDict()  # rounded and scaled, oldest first
        self._bytes = 0
        self._asked: set[str] = set()
        self._painting = self._late = self._read = False
        self._stop = 0.0
        self._settled = QTimer(self, singleShot=True, timeout=lambda: self.viewport().update())
        self._forget = QTimer(self, singleShot=True, interval=FORGET_AFTER, timeout=self.release)

        self.setObjectName("clips")
        self.setAccessibleName("Clips")
        self.setStyleSheet("ClipView { background: transparent; border: none; padding: 0; }")
        self.setFrameShape(QFrame.NoFrame)
        self.viewport().setAutoFillBackground(False)
        self.setMouseTracking(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(32)
        self.setUniformItemSizes(True)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionMode({GRID: QAbstractItemView.ExtendedSelection, ROW: QAbstractItemView.SingleSelection,
                               PICK: QAbstractItemView.MultiSelection}[mode])
        if mode != ROW:
            self.setFlow(QListView.LeftToRight)
            self.setWrapping(True)
        self.clips = ClipModel(self)
        self.delegate = ClipDelegate(self)
        self.setItemDelegate(self.delegate)
        self.setModel(self.clips)
        self.selectionModel().selectionChanged.connect(self._selected)
        self.selectionModel().currentChanged.connect(self._moved)
        if mode != PICK:
            self.activated.connect(lambda i: self.opened.emit(i.row()))
        self._measure()

    # ---- clips
    def set_items(self, items: list[ClipItem]) -> None:
        """Show these clips. The same files stay selected and current; ones that are gone drop out. Never
        emits current_changed: if current_row() is now -1, choose one with set_current_row()."""
        before, cur = set(self._selected_keys()), self._current_key()
        had = set(self.clips._thumbs)
        old, top = set(self.clips._rows), self.verticalScrollBar().value()
        self._quiet = True
        try:
            self.delegate.roles.clear()  # a hero may have been added
            self.clips.set_items(items)
            for key in had - set(self.clips._thumbs):  # trimmed since: its picture has to be made again
                self._drop_picture(key)
                self._asked.discard(key)
            self._choose(before)
            if (r := self.clips.row_of(cur)) >= 0:
                self.selectionModel().setCurrentIndex(self.clips.index(r), QItemSelectionModel.NoUpdate)
        finally:
            self._quiet = False
        self._measure(force=True)
        same = len(old ^ set(self.clips._rows)) <= 3  # one deleted or renamed: stay put. A new search: start at the top
        self.verticalScrollBar().setValue(top if same else 0)
        if set(self._selected_keys()) != before:
            self.selection_changed.emit()

    def items(self) -> list[ClipItem]:
        return self.clips.items()

    def item(self, row: int) -> Optional[ClipItem]:
        return self.clips.item(row)

    def count(self) -> int:
        return self.clips.rowCount()

    def row_of(self, path: Path | str) -> int:
        return self.clips.row_of(path)

    def refresh(self, path: Path | str) -> None:
        """Draw one clip again after its details or its picture changed in place."""
        self._asked.discard(_key(path))
        self._drop_picture(_key(path))
        self.clips.refresh(path)

    @property
    def describe(self) -> Optional[Callable[[ClipItem], tuple[str, str]]]:
        """Set to a function of a clip to say something else on its card: (on the picture, under the name)."""
        return self.clips.describe

    @describe.setter
    def describe(self, fn: Optional[Callable[[ClipItem], tuple[str, str]]]) -> None:
        self.clips.describe = fn

    # ---- selection
    def _selected_keys(self) -> list[str]:
        return [_key(p) for p in self.selected_paths()]

    def _current_key(self) -> str:
        it = self.current_item()
        return _key(it.path) if it else ""

    def selected_rows(self) -> list[int]:
        return sorted(i.row() for i in self.selectionModel().selectedIndexes())

    def selected_items(self) -> list[ClipItem]:
        """In the order they're shown."""
        return [self.clips.item(r) for r in self.selected_rows()]

    def selected_paths(self) -> list[Path]:
        return [it.path for it in self.selected_items()]

    def select_paths(self, paths: Iterable[Path | str], emit: bool = False) -> None:
        """Select exactly these clips. Ones that aren't in the list are skipped."""
        want, before, quiet = {_key(p) for p in paths}, set(self._selected_keys()), self._quiet
        self._quiet = True
        try:
            self._choose(want)
        finally:
            self._quiet = quiet
        if emit and set(self._selected_keys()) != before:
            self.selection_changed.emit()

    def _choose(self, keys: set[str]) -> None:
        rows = sorted(r for k in keys if (r := self.clips.row_of(k)) >= 0)
        sel, i = QItemSelection(), 0
        while i < len(rows):  # neighbours as one range
            j = i
            while j + 1 < len(rows) and rows[j + 1] == rows[j] + 1:
                j += 1
            sel.select(self.clips.index(rows[i]), self.clips.index(rows[j]))
            i = j + 1
        self.selectionModel().select(sel, QItemSelectionModel.ClearAndSelect)

    def current_row(self) -> int:
        """-1 if there's none."""
        return self.currentIndex().row()

    def current_item(self) -> Optional[ClipItem]:
        return self.clips.item(self.current_row())

    def set_current_row(self, row: int, emit: bool = True) -> None:
        """Go to a clip and bring it into view (in "row" and "grid" it's selected too). Out of range: none."""
        quiet, self._quiet = self._quiet, self._quiet or not emit
        try:
            idx = self.clips.index(row) if 0 <= row < self.count() else QModelIndex()
            if idx.isValid():
                self.selectionModel().setCurrentIndex(idx, QItemSelectionModel.NoUpdate if self.mode == PICK
                                                      else QItemSelectionModel.ClearAndSelect)
                self.scrollTo(idx)
            else:
                self.selectionModel().clear() if self.mode != PICK else self.selectionModel().clearCurrentIndex()
        finally:
            self._quiet = quiet

    def _selected(self, *_a) -> None:
        if not self._quiet:
            self.selection_changed.emit()

    def _moved(self, now: QModelIndex, _was) -> None:
        if not self._quiet:
            self.current_changed.emit(now.row())

    def selectionCommand(self, index, event=None):
        if self.mode == ROW:  # one clip is always the current one: Ctrl+click or a click on nothing changes nothing
            return QItemSelectionModel.ClearAndSelect if index.isValid() else QItemSelectionModel.NoUpdate
        return super().selectionCommand(index, event)

    def setSelection(self, rect: QRect, command) -> None:
        """Shift+click and dragging take every clip in between, in reading order, like Explorer."""
        a, b = rect.topLeft(), rect.bottomRight()
        if a == b:
            i = self.indexAt(a)
            lo, hi = (i.row(), i.row()) if i.isValid() else (0, -1)
        else:
            lo, hi = sorted((self._near(a), self._near(b)))
            hi = min(hi, self.count() - 1)
        sel = QItemSelection()
        if 0 <= lo <= hi:
            sel.select(self.clips.index(lo), self.clips.index(hi))
        self.selectionModel().select(sel, command)

    def _near(self, pos: QPoint) -> int:
        y = max(0, pos.y() + self.verticalOffset())
        col = max(0, min(self.cols - 1, pos.x() // self.cell.width()))
        return y // self.cell.height() * self.cols + col

    # ---- layout
    def _measure(self, force: bool = False) -> None:
        """Columns and card size for this width. The scroll bar is settled here too, rather than left to
        Qt: cards get shorter when it appears, which can make it unnecessary, and round it goes."""
        full, high = self.contentsRect().width(), self.contentsRect().height()
        bar = self.verticalScrollBar().sizeHint().width()
        gap = ROW_GAP if self.mode == ROW else GAP

        def sizes(room: int, cols: int) -> tuple[int, int, int, bool]:
            wide = max(80, (room - 1) // cols)  # 1 to spare: Qt starts a new line when it's an exact fit
            card = wide - -(-gap * (cols - 1) // cols)
            tall = self.delegate.height_for(card)
            return wide, card, tall, -(-n // cols) * (tall + gap) - gap <= high
        n = self.count()
        for room, scrolls in ((full, False), (full - bar - 2, True)):
            cols = 1 if self.mode == ROW else max(2, int((room + GAP) / WIDTHS[self.mode] + .5))
            wide, card, tall, fits = sizes(room, cols)
            if fits:  # also when it only fits because room was left for the bar
                scrolls = False
                n = max(n, self.grow_for or 0)
                while self.mode != ROW and self.grow_for and cols > 2:
                    bigger = sizes(room, cols - 1)
                    if not bigger[3] or bigger[1] > WIDEST:
                        break
                    cols, (wide, card, tall, _) = cols - 1, bigger
                break
        cell = QSize(wide, tall + gap)
        if (cols, cell, card) == (self.cols, self.cell, self._card_w) and not force:
            return
        self.cols, self.cell, self._card_w, self._card_h = cols, cell, card, tall
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn if scrolls else Qt.ScrollBarAlwaysOff)
        self.doItemsLayout()
        self.viewport().update()

    def card_rect(self, row: int) -> QRect:
        """Where a card is drawn, in viewport coordinates. Cells share the gaps out so that the first and
        last cards of a line touch the edges of the page."""
        c = self.visualRect(self.clips.index(row))
        dx = row % self.cols * (self._card_w + (ROW_GAP if self.mode == ROW else GAP) - self.cell.width())
        return QRect(c.left() + dx, c.top(), self._card_w, self._card_h)

    def indexAt(self, pos: QPoint) -> QModelIndex:
        i = super().indexAt(pos)
        return i if i.isValid() and self.card_rect(i.row()).contains(pos) else QModelIndex()  # not the gaps

    def moveCursor(self, action, modifiers) -> QModelIndex:
        n, r, A = self.count(), self.current_row(), QAbstractItemView.CursorAction
        if not n or (self._focusing and self.mode == ROW):  # Review decides which clip comes first
            return QModelIndex()
        page = max(1, self.viewport().height() // self.cell.height()) * self.cols
        step = {A.MoveLeft: -1, A.MovePrevious: -1, A.MoveRight: 1, A.MoveNext: 1, A.MoveUp: -self.cols,
                A.MoveDown: self.cols, A.MovePageUp: -page, A.MovePageDown: page}.get(action)
        if r < 0 or action == A.MoveHome:
            to = 0
        elif action == A.MoveEnd:
            to = n - 1
        else:
            to = r + step
            if to >= n:  # down from the last full line goes to the last clip
                to = n - 1 if step > 1 and r // self.cols < (n - 1) // self.cols else r
            elif to < 0:
                to = r % self.cols if step < -1 else r
        return self.clips.index(to)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        if self._pictures and e.oldSize().width() != e.size().width():
            self._settled.start(120)  # scale the pictures once, when the dragging stops
        self._measure()

    # ---- keyboard and mouse
    def shows_focus(self, row: int) -> bool:
        return self._keys and row == self.current_row() and self.hasFocus()

    def _by_keys(self, on: bool) -> None:
        if on != self._keys:
            self._keys = on
            self.viewport().update()

    def keyPressEvent(self, e) -> None:
        self._by_keys(True)
        super().keyPressEvent(e)

    def keyboardSearch(self, text: str) -> None:
        if self.mode == GRID:  # elsewhere letters are shortcuts, or would jump around by surprise
            super().keyboardSearch(text)

    def mousePressEvent(self, e) -> None:
        self._by_keys(False)
        if self.mode == PICK and e.button() != Qt.LeftButton:
            return  # a right-click is not a yes
        super().mousePressEvent(e)

    def focusInEvent(self, e) -> None:
        if e.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason):
            self._by_keys(True)
        quiet, self._quiet, self._focusing = self._quiet, True, True
        super().focusInEvent(e)  # with no current clip, Qt makes the first one current without selecting it
        self._quiet, self._focusing = quiet, False
        self.viewport().update()

    def focusOutEvent(self, e) -> None:
        super().focusOutEvent(e)
        self.viewport().update()

    def contextMenuEvent(self, e) -> None:
        if e.reason() == QContextMenuEvent.Keyboard:
            row = self.current_row()
            pos = self.card_rect(row).center() if row >= 0 else QPoint()
        else:
            row, pos = self.indexAt(e.pos()).row(), e.pos()
        if row >= 0:
            self.menu_requested.emit(row, self.viewport().mapToGlobal(pos))
        e.accept()

    # ---- pictures
    def paintEvent(self, e) -> None:
        self._painting, self._late, self._read, self._stop = True, False, False, time.perf_counter() + LOAD_TIME
        try:
            super().paintEvent(e)
        finally:
            self._painting = False
        if self._late:
            QTimer.singleShot(0, self.viewport(), self.viewport().update)

    def _picture(self, key: str, w: int, h: int, radius: float) -> Optional[QPixmap]:
        """A clip's picture at this size in screen pixels, for the painter only: this is what asks for
        thumbnails, so only clips that were on screen are ever asked for."""
        pm = self._pictures.get(key)
        if pm is not None and (self._settled.isActive() or (pm.width(), pm.height()) == (w, h)):
            self._pictures.move_to_end(key)
            return pm
        if self._read and time.perf_counter() > self._stop:  # a slow disk: show the page first
            self._late = True
            return pm
        self._read = True  # at least one each time, so it always gets there
        src = QPixmap(self.clips.thumb(key))
        if src.isNull() and self.clips._thumbs.pop(key, None):  # the file has gone, so ask again
            self._asked.discard(key)
        if src.isNull() and self.thumbs is not None and key not in self._asked:
            self._asked.add(key)
            self.thumbs.request(self.clips.path_of(key), partial(self._got, key))  # may answer straight away
            src = QPixmap(self.clips.thumb(key))
            if src.isNull():
                self.clips._thumbs.pop(key, None)  # not ready, or unreadable: not asked for again
        if src.isNull():
            return None
        self._drop_picture(key)
        pm = _rounded(src, w, h, radius)
        self._pictures[key] = pm
        self._bytes += w * h * 4
        while len(self._pictures) > KEEP_CARDS or (self._bytes > KEEP_BYTES and len(self._pictures) > 1):
            self._drop_picture(next(iter(self._pictures)))
        return pm

    def _drop_picture(self, key: str) -> None:
        pm = self._pictures.pop(key, None)
        if pm is not None:
            self._bytes -= pm.width() * pm.height() * 4

    def _got(self, key: str, jpg: str) -> None:
        self._drop_picture(key)
        if length_of := getattr(self.thumbs, "length_of", None):
            self.clips.set_length(key, length_of(key))
        if self._painting:  # it was ready and waiting; the painter picks it up right now
            self.clips._thumbs[key] = jpg
        else:
            self.clips.set_thumb(key, jpg)

    def release(self) -> None:
        """Give the memory back. The pictures are read again when the cards are next on screen."""
        self._pictures.clear()
        self._bytes = 0

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self._settled.stop()
        if self._pictures:
            self._forget.start()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self._forget.stop()


def _rounded(src: QPixmap, w: int, h: int, radius: float) -> QPixmap:
    """Fill w x h, cutting off what doesn't fit, with smooth corners."""
    s = src.scaled(w, h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    out = QPixmap(w, h)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    brush = QBrush(s)
    brush.setTransform(QTransform.fromTranslate(-((s.width() - w) // 2), -((s.height() - h) // 2)))
    p.setBrush(brush)
    p.drawRoundedRect(QRectF(0, 0, w, h), radius, radius)
    p.end()
    return out
