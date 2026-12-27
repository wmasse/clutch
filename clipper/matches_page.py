"""The Matches page: your full recordings with your plays marked on them, and clips cut from them.

Nothing is read or watched while the page is hidden or you're in game. Clips are made by sessions.Cutter, which
waits for you to leave the game."""
from __future__ import annotations

import threading
from collections import Counter
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QListWidget, QListWidgetItem, QStackedWidget, QStyle,
                               QStyledItemDelegate, QVBoxLayout, QWidget)

from . import controls as K, sessions, theme as T
from .store import ClipItem, fmt_size
from .widgets import KeyButton, Player, TrimRow, _cover, hero_color, own_keys, show_in_folder

if TYPE_CHECKING:
    from .gui import MainWindow

LOADING, EMPTY, LIST = 0, 1, 2
LONGEST = 5 * 60  # seconds: more than this isn't a clip
MOMENTS = 20      # how many best moments are listed
WORDS = {"Kill": "One kill", "Double": "Double kill", "Triple": "Triple kill", "Quad": "Quad kill",
         "Penta": "Penta kill", "TeamWipe": "Team wipe", "EnvKill": "Environmental kill", "UltEat": "Ate an ultimate",
         "Manual": "Clip"}


def count(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def clock(secs: float) -> str:
    s = int(secs + 0.5)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def day(rec: ClipItem) -> str:
    return f"{rec.when:%a %b} {rec.when.day}, {rec.when:%H:%M}"


def heroes(rec: ClipItem) -> list[str]:
    """Who you played, the one with most kills first."""
    kills = Counter(m.get("hero") for m in rec.meta.get("markers") or [])
    names = list(dict.fromkeys([rec.hero, *(h.get("hero") for h in rec.meta.get("heroes") or [])]))
    return sorted((n for n in names if n and n != "Unknown"), key=lambda n: -kills[n])


def seconds(rec: ClipItem) -> float:
    d = rec.meta.get("duration")
    return float(d) if isinstance(d, (int, float)) else 0.0


# =============================================================================== the list of recordings
class _Row(QStyledItemDelegate):
    """One recording: picture, when, who, and its figures in columns that line up."""
    H, TW, TH, COL = 92, 128, 72, 76

    def __init__(self, page: "MatchesPage"):
        super().__init__(page)
        self.page = page
        self.name, self.small, self.fig = (T.Fonts.role(r) for r in ("play", "caption", "play"))

    def sizeHint(self, _o, _i) -> QSize:
        return QSize(200, self.H + T.S2)

    def paint(self, p: QPainter, o, index) -> None:
        rec: ClipItem = index.data(Qt.UserRole)
        r = QRectF(o.rect).adjusted(1, 1, -1, -T.S2)
        lit, on = bool(o.state & QStyle.State_MouseOver), bool(o.state & QStyle.State_Selected)
        p.save()
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(T.HOVER if lit else T.PANEL))
        p.drawRoundedRect(r, T.R_CARD, T.R_CARD)
        if on and self.page.list.hasFocus() and T.shows_focus(self.page.list):
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(T.ACCENT_2), 2))
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), T.R_CARD - 1, T.R_CARD - 1)
        pic = QRectF(r.left() + 10, r.top() + (r.height() - self.TH) / 2, self.TW, self.TH)
        self._picture(p, pic, rec)

        figures = self._figures(rec, r.width())
        right = r.right() - T.S3 - self.COL * len(figures)
        for i, (n, word, color) in enumerate(figures):
            box = QRectF(right + i * self.COL, r.top() + 22, self.COL, 26)
            p.setFont(self.fig)
            p.setPen(QColor(color))
            p.drawText(box, Qt.AlignCenter, n)
            p.setFont(self.small)
            p.setPen(QColor(T.TEXT_2 if lit else T.MUTED))
            p.drawText(box.translated(0, 26), Qt.AlignCenter, word)

        x = pic.right() + T.S4
        w = right - x - T.S2
        p.setFont(self.name)
        p.setPen(QColor(T.TEXT))
        p.drawText(QRectF(x, r.top() + 10, w, 26), Qt.AlignLeft | Qt.AlignVCenter,
                   QFontMetrics(self.name).elidedText(day(rec), Qt.ElideRight, int(w) - 3))
        cx = x
        names = heroes(rec)
        for i, hero in enumerate(names):
            size = T.chip_size(hero)
            more = f"+{len(names) - i}"
            if cx + size.width() + (30 if i + 1 < len(names) else 0) > x + w:
                p.setFont(self.small)
                p.setPen(QColor(T.TEXT_2))
                p.drawText(QRectF(cx, r.top() + 39, 30, 22), Qt.AlignVCenter | Qt.AlignLeft, more)
                break
            T.paint_chip(p, QRectF(cx, r.top() + 39, size.width(), size.height()), hero,
                         QColor(hero_color(hero, self.page.win.s)))
            cx += size.width() + 6
        p.setFont(self.small)
        p.setPen(QColor(T.TEXT_2 if lit else T.MUTED))
        size = self.page.sizes.get(rec.path)
        p.drawText(QRectF(x, r.top() + 64, w, 18), Qt.AlignLeft | Qt.AlignVCenter, fmt_size(size) if size else "")
        p.restore()

    def _figures(self, rec: ClipItem, width: float) -> list[tuple[str, str, str]]:
        found = self.page.moments_of(rec)
        good = "…" if found is None else str(len(found))
        out = [(str(rec.meta.get("kills") or 0), "Kills", T.TEXT),
               (str(rec.meta.get("headshots") or 0), "Headshots", T.TEXT),
               (str(len(rec.meta.get("deaths") or [])), "Deaths", T.TEXT),
               (good, "Moments", T.ACCENT if found else T.TEXT_2)]
        return out if width > 640 else [out[0], out[3]]

    def _picture(self, p: QPainter, r: QRectF, rec: ClipItem) -> None:
        pm = self.page.picture(rec, self.TW, self.TH, p.device().devicePixelRatioF())
        path = QPainterPath()
        path.addRoundedRect(r, T.R_THUMB, T.R_THUMB)
        if pm:
            p.save()
            p.setClipPath(path)
            p.drawPixmap(r, pm, QRectF(pm.rect()))
            p.restore()
        else:
            p.fillPath(path, QColor(T.RAISED))
            icon = K.icons.pixmap("video", T.CONTROL, 22, p.device().devicePixelRatioF())
            p.drawPixmap(QPointF(r.center().x() - 11, r.center().y() - 11), icon)
        if seconds(rec):
            text = clock(seconds(rec))
            w = QFontMetrics(self.small).horizontalAdvance(text) + 12
            pill = QRectF(r.right() - w - 4, r.bottom() - 24, w, 20)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(*T.SCRIM))
            p.drawRoundedRect(pill, 4, 4)
            p.setFont(self.small)
            p.setPen(QColor(T.TEXT))
            p.drawText(pill, Qt.AlignCenter, text)


# =============================================================================== one recording
class _Deaths(QWidget):
    """Small crosses under the player's timeline, where you died. The mouse goes straight through."""

    def __init__(self, line: QWidget):
        super().__init__(line)
        self.line, self.times = line, []
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        line.installEventFilter(self)
        self.setGeometry(line.rect())

    def eventFilter(self, _w, e) -> bool:
        if e.type() == QEvent.Resize:
            self.setGeometry(self.line.rect())
        return False

    def set_times(self, times: list[float]) -> None:
        self.times = times
        self.update()

    def paintEvent(self, _e) -> None:
        if not self.line.max:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(T.TEXT_2), 1.6))
        y = self.height() / 2 + 14
        for t in self.times:
            x = self.line._x(int(t * 1000))
            p.drawLine(QPointF(x - 3, y - 3), QPointF(x + 3, y + 3))
            p.drawLine(QPointF(x - 3, y + 3), QPointF(x + 3, y - 3))


class _Moment(QWidget):
    """A row in Best moments: click it to watch, or make the clip straight away."""

    def __init__(self, m: sessions.Moment, several: bool, make):
        super().__init__()
        self.moment, self._make = m, make
        h = QHBoxLayout(self)
        h.setContentsMargins(T.S3, 6, 6, 6)
        h.setSpacing(T.S2)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.title = K.Elided(WORDS.get(m.label, m.label), "strong")
        self.sub = K.Elided("", "caption")
        self.sub.setObjectName("sub")
        words.addWidget(self.title)
        words.addWidget(self.sub)
        h.addLayout(words, 1)
        self.btn = K.button("Make clip", self._pressed)
        own_keys(self.btn)
        h.addWidget(self.btn)
        bits = [clock(m.req.start)]
        if m.headshots:
            bits.append(count(m.headshots, "headshot"))
        if m.req.ult_kills:
            bits.append("ultimate")
        if m.req.env_kills and m.label != "EnvKill":
            bits.append("environmental")
        if m.req.eats and m.label != "UltEat":
            bits.append("ate an ultimate")
        if several and m.hero != "Unknown":
            bits.insert(1, m.hero)
        self.facts = " · ".join(bits)
        self.title.setAttribute(Qt.WA_TransparentForMouseEvents)  # a click anywhere here chooses the row
        self.sub.setAttribute(Qt.WA_TransparentForMouseEvents)

    def _pressed(self) -> None:
        self._make(self.moment)

    def show_state(self, state: str, done: bool) -> None:
        """state: "" | "waiting" | "making". done: there's a clip of it already."""
        self.btn.setText({"waiting": "Waiting", "making": "Making…"}.get(state, "Make again" if done else "Make clip"))
        self.btn.setEnabled(not state)
        K.set_variant(self.btn, "quiet" if done and not state else "")
        self.sub.setText(f"{clock(self.moment.req.start)} · already a clip" if done else self.facts)
        self.setToolTip(self.facts if done else "")


class MatchView(QWidget):
    """One recording: the player, and its best moments beside it."""

    def __init__(self, page: "MatchesPage"):
        super().__init__()
        self.page, self.win = page, page.win
        self.rec: Optional[ClipItem] = None
        self._loaded: Optional[Path] = None
        self._draft = None       # the trim to put back after the player was closed
        self._chosen: Optional[sessions.Moment] = None  # the moment whose range is on the timeline
        self._full = False
        self._look = None
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(0, 0, 0, 0)

        self.head = QWidget()
        hv = QHBoxLayout(self.head)
        hv.setContentsMargins(0, 0, 0, 0)
        hv.setSpacing(T.S3)
        self.back = K.button("Back", self.page.close_match, icon="back", tip="Back to your matches (Esc)")
        hv.addWidget(self.back)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.title = K.Elided("", "play")
        self.info = K.Elided("", "body")
        self.info.setObjectName("sub")
        words.addWidget(self.title)
        words.addWidget(self.info)
        hv.addLayout(words, 1)
        self.coach_btn = K.button("Coach", lambda: self.rec and self.win.open_coach(self.rec.path), icon="coach",
                                  tip="What to work on in this match")
        hv.addWidget(self.coach_btn)
        self.folder_btn = K.button("Show in folder", self.show_in_folder, icon="folder",
                                   tip="Full recordings are big. Delete the ones you're done with there.")
        hv.addWidget(self.folder_btn)
        self.v.addWidget(self.head)

        self.body = QHBoxLayout()
        self.v.addLayout(self.body, 1)
        left = QVBoxLayout()
        left.setSpacing(T.S2)
        self.player = Player(fullscreen=self.toggle_fullscreen)
        self.player.video.setMinimumHeight(180)
        self.player.video.installEventFilter(self)
        self.deaths = _Deaths(self.player.slider)
        left.addWidget(self.player, 1)
        self.tools = QWidget()
        tv = QVBoxLayout(self.tools)
        tv.setContentsMargins(0, 0, 0, 0)
        tv.setSpacing(T.S2)
        self.trim = TrimRow(self.player, self.make_range)
        self.trim.action_btn.hide()  # from the first kill to the last is nearly the whole match
        self.trim.export_btn.hide()  # exporting starts from a clip
        self.make_btn = KeyButton("Make clip", "C", self.make_range)
        K.set_variant(self.make_btn, "")
        own_keys(self.make_btn)
        self.trim.addWidget(self.make_btn)
        tv.addLayout(self.trim)
        self.legend = K.label(f'<span style="color:{T.TEXT}">◆</span> Kill &nbsp;&nbsp; '
                              f'<span style="color:{T.DANGER}">◆</span> Headshot &nbsp;&nbsp; '
                              f'<span style="color:{T.TEXT_2}">✕</span> Death', "caption", T.MUTED)
        tv.addWidget(self.legend)
        left.addWidget(self.tools)
        self.body.addLayout(left, 1)

        self.side, sv = K.card(T.S3, T.S2)
        top = QHBoxLayout()
        top.setSpacing(T.S2)
        top.addWidget(K.label("Best moments", "section"), 1)
        self.all_btn = K.button("Make all", self.make_all, "primary",
                                tip="Make a clip of every moment that isn't one yet")
        top.addWidget(self.all_btn)
        sv.addLayout(top)
        self.list = QListWidget()
        self.list.setAccessibleName("Best moments")
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list.itemClicked.connect(lambda i: self.watch(self.list.row(i)))
        sv.addWidget(self.list, 1)
        self.none = K.label("", "body", T.TEXT_2, wrap=True)
        self.none.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        sv.addWidget(self.none, 1)
        self.body.addWidget(self.side)

        self.player.slider.trimChanged.connect(self._trim_changed)
        K.no_wheel(self)
        own_keys(self)
        self.list.setFocusPolicy(Qt.StrongFocus)
        self.setFocusPolicy(Qt.StrongFocus)
        p = self.player
        once = (self.make_range, self.escape, self.toggle_fullscreen, p.toggle, p.toggle_mute)
        for keys, fn in ((("Space",), p.toggle), (("Left",), lambda: p.seek(-2000)), (("Right",), lambda: p.seek(2000)),
                         (("Up",), lambda: self.step(-1)), (("Down",), lambda: self.step(1)),
                         ((",",), lambda: p.jump_marker(-1)), ((".",), lambda: p.jump_marker(1)),
                         (("Home",), p.to_start), (("I",), p.mark_in), (("O",), p.mark_out),
                         (("C",), self.make_range), (("F",), self.toggle_fullscreen), (("M",), p.toggle_mute),
                         (("Escape",), self.escape)):
            for k in keys:
                QShortcut(QKeySequence(k), self, activated=fn, context=Qt.WidgetWithChildrenShortcut,
                          autoRepeat=fn not in once)
        self._trim_changed()

    # ---- layout
    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit()

    def _fit(self) -> None:
        w, low = self.width(), self.height() < 560
        look = (w < 860, w >= 1300, low)
        if look == self._look:
            return
        self._look = look
        self.side.setFixedWidth(272 if look[0] else 380 if look[1] else 320)
        self.v.setSpacing(T.S2 if low else T.S4)
        self.body.setSpacing(T.S3 if look[0] else T.S4)

    # ---- showing one
    def open(self, rec: ClipItem) -> None:
        self.unload()
        self.rec, self._draft, self._chosen = rec, None, None
        self.title.setText(day(rec))
        size, m = self.page.sizes.get(rec.path), rec.meta
        bits = [" and ".join(heroes(rec)[:2])] if heroes(rec) else []
        bits += [count(m.get("kills") or 0, "kill"), count(m.get("headshots") or 0, "headshot"),
                 count(len(m.get("deaths") or []), "death")]
        bits += [clock(seconds(rec))] if seconds(rec) else []
        bits += [fmt_size(size)] if size else []
        self.info.setText(" · ".join(bits))
        self.deaths.set_times([float(t) for t in m.get("deaths") or []])
        self.show_moments()
        self.load()

    def show_moments(self) -> None:
        """Fill Best moments; called again when they've been worked out."""
        found = self.page.moments_of(self.rec) if self.rec else []
        self.list.clear()
        self.list.setVisible(bool(found))
        self.none.setVisible(not found)
        self.none.setText("Looking for the best moments…" if found is None else
                          "No kills were seen in this recording. You can still watch it and make clips yourself with "
                          "Start and End." if not self.rec or not self.rec.meta.get("kills") else
                          "None of your plays here match your clip rules. Use , and . to jump between your kills, and "
                          "Start and End to make a clip yourself.")
        several = len(heroes(self.rec)) > 1 if self.rec else False
        for m in found or []:
            row, it = _Moment(m, several, self._make_one), QListWidgetItem()
            it.setData(Qt.AccessibleTextRole, f"{row.title.text()}, {row.facts}")
            it.setSizeHint(QSize(100, 60))
            self.list.addItem(it)
            self.list.setItemWidget(it, row)
        self.show_states()

    def rows(self) -> list[_Moment]:
        return [self.list.itemWidget(self.list.item(i)) for i in range(self.list.count())]

    def show_states(self) -> None:
        for r in self.rows():
            r.show_state(self.page.state_of(self.rec, r.moment), sessions.already_clip(self.rec, r.moment))
        left = self._left()
        self.all_btn.setVisible(self.list.count() > 1)
        self.all_btn.setEnabled(bool(left))
        self.all_btn.setText("Make all" if len(left) == self.list.count() or not left else f"Make {len(left)}")
        self._trim_changed()

    def _left(self) -> list[sessions.Moment]:
        """The moments that aren't a clip yet, nor waiting to be."""
        return [r.moment for r in self.rows()
                if not sessions.already_clip(self.rec, r.moment) and not self.page.state_of(self.rec, r.moment)]

    # ---- the player
    def load(self) -> None:
        """Load the recording unless you're in game or it isn't on screen."""
        if not self.rec or self.win.gaming or not self.isVisible() or self._loaded == self.rec.path:
            return
        self._loaded, draft, self._draft = self.rec.path, self._draft, None
        self.player.start_at_action = self.win.s["general"].get("start_at_action", True)
        self.player.load(self.rec.path, self.win.isActiveWindow(), self.rec.meta.get("markers"), trim=draft)

    def unload(self) -> None:
        if self._loaded and self.player.slider.has_trim():
            self._draft = self.player.trim_seconds()
        self.player.release()
        self._loaded = None

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.load()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.unload()
        if self._full:
            self.toggle_fullscreen()

    def watch(self, row: int) -> None:
        """Play a moment, over and over, with its range on the timeline."""
        if not 0 <= row < self.list.count():
            return
        self.list.setCurrentRow(row)
        self.load()
        m = self.list.itemWidget(self.list.item(row)).moment
        p = self.player
        if p.slider.max:
            p.slider.set_trim(int(m.start * 1000), min(p.slider.max, int(m.end * 1000)))
            p.player.setPosition(int(m.start * 1000))
        else:  # still opening
            p._pending_trim = (m.start, m.end)
        self._chosen = m
        self._trim_changed()
        p.player.play()

    def step(self, d: int) -> None:
        if n := self.list.count():
            if not self._chosen:  # Qt picks the first row by itself when the list gets the keyboard
                self.list.setCurrentRow(-1 if d > 0 else 1)
            self.watch(max(0, min(n - 1, self.list.currentRow() + d)))

    # ---- making clips
    def _range(self) -> Optional[sessions.Moment]:
        """What Make clip would make: the chosen moment, or what's between Start and End."""
        if not self.rec or not self.player.slider.has_trim():
            return None
        a, b = self.player.trim_seconds()
        m = self._chosen
        if m and abs(m.start - a) < 0.05 and (abs(m.end - b) < 0.05 or b * 1000 >= self.player.slider.max - 50):
            return m
        return sessions.moment_between(self.rec, a, b)

    def _trim_changed(self) -> None:
        m = self._range()
        long = bool(m) and m.end - m.start > LONGEST
        if m:  # minutes, where a clip's trim row says seconds
            n = m.end - m.start
            size = clock(n) if n >= 60 else f"{n:.1f} s"
            more = "too long for a clip" if long else f"{clock(m.start)} to {clock(m.end)}"
            self.trim.label.say(f"{size} · {more}", "Too long" if long else size)
        else:
            self.trim.label.say("Choose a moment, or mark Start and End", "Mark Start and End")
        self.make_btn.setEnabled(bool(m) and not long)
        self.make_btn.setToolTip(
            "Clips can be up to 5 minutes long. Move Start or End closer." if long else
            "Copies this part to Review (C). The recording stays as it is." if m else
            "Choose a moment, or mark Start and End first")

    def make_range(self) -> None:
        if not self.make_btn.isEnabled() or not (m := self._range()):
            return
        same = any(abs(a - m.start) < 0.5 and abs(b - m.end) < 0.5 for a, b in self.rec.meta.get("clips") or [])
        if not self.page.state_of(self.rec, m) and (
                same or (m is self._chosen and sessions.already_clip(self.rec, m))):
            self.page.say_made(self.rec, m)
            return
        self.page.make(self.rec, [m])

    def _make_one(self, m: sessions.Moment) -> None:
        self.page.make(self.rec, [m])

    def make_all(self) -> None:
        self.page.make(self.rec, self._left())

    # ---- the rest
    def show_in_folder(self) -> None:
        if self.rec:
            show_in_folder(self.rec.path)

    def escape(self) -> None:
        if self._full:
            self.toggle_fullscreen()
        elif self.player.slider.has_trim():
            self.player.clear_trim()
        else:
            self.page.close_match()

    def toggle_fullscreen(self) -> None:
        if not self._full and not self.rec:
            return
        self._full = not self._full
        for w in (self.head, self.side, self.tools):
            w.setVisible(not self._full)
        self.page.set_full(self._full)
        self.win.set_fullscreen(self._full)
        self.setFocus() if self._full or not self.list.count() else self.list.setFocus()

    def ignore_mouse(self, on: bool) -> None:
        self.setAttribute(Qt.WA_TransparentForMouseEvents, on)

    def eventFilter(self, obj, e) -> bool:
        if obj is self.player.video and self.testAttribute(Qt.WA_TransparentForMouseEvents) and e.type() in (
                QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick):
            return True  # the video is a window of its own to Windows, so it hears of the mouse all the same
        if obj is self.player.video and e.type() == QEvent.MouseButtonDblClick:
            self.toggle_fullscreen()
            return True
        return super().eventFilter(obj, e)


# =============================================================================== the page
class MatchesPage(QWidget):
    badge_changed = Signal(str)       # for the sidebar: "2 left" while clips are being made, else ""
    _listed = Signal(int, object)     # from the reading thread: (which read, [(recording, bytes)])
    _found = Signal(int, object, object)  # (which read, recording, its best moments)
    _cut = Signal(str, object)        # from the cutter's thread

    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.setObjectName("page")
        self.items: list[ClipItem] = []
        self.sizes: dict[Path, int] = {}
        self.dirty = True
        self._read = 0          # the newest read: results of older ones are dropped
        self._reading = False
        self._moments: dict[tuple, list] = {}
        self._pictures: dict[tuple, Optional[QPixmap]] = {}
        self._jobs: dict[tuple, str] = {}  # (file, start, end) -> "waiting" | "making"
        self._total, self._made, self._failed = 0, 0, ""
        self._held = self._recording = False
        self.cutter = sessions.Cutter(win.s, self._cut.emit)
        self._listed.connect(self._show_list)
        self._found.connect(self._show_found)
        self._cut.connect(self._cutting)

        self.v = QVBoxLayout(self)
        self.head = K.PageHeader("MATCHES")
        self.v.addWidget(self.head)
        self.views = QStackedWidget()
        self.v.addWidget(self.views, 1)
        self.notice = K.Notice()
        self.v.addWidget(self.notice)

        self.start = QStackedWidget()
        self.start.addWidget(K.EmptyState(text="Loading your matches…"))
        self.empty = K.EmptyState(big=True)
        self.start.addWidget(self.empty)
        self.list = QListWidget()
        self.list.setAccessibleName("Your recorded matches")
        self.list.setItemDelegate(_Row(self))
        self.list.setMouseTracking(True)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.verticalScrollBar().setSingleStep(24)
        self.list.viewport().setCursor(Qt.PointingHandCursor)
        self.list.itemClicked.connect(self._click_item)
        self.list.itemActivated.connect(self._open_item)
        self.start.addWidget(self.list)
        self.views.addWidget(self.start)
        self.match = MatchView(self)
        self.views.addWidget(self.match)
        self.setFocusPolicy(Qt.StrongFocus)
        self._look = None
        self._full = self._said = False
        self._second = QTimer(self, singleShot=True, timeout=lambda: self.match.ignore_mouse(False))
        self._fit()

    # ---- layout
    def _fit(self) -> None:
        look = (self._full, self.width() < 940, self.height() < 700)
        if look == self._look:
            return
        self._look = look
        full, narrow, low = look
        x, y = T.MARGIN_COMPACT if narrow else T.MARGIN, T.S3 if low else T.MARGIN
        self.v.setContentsMargins(*((0, 0, 0, T.S2) if full else (x, y, x, y)))
        self.v.setSpacing(0 if full else T.S2 if low else T.S4)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit()

    def focusInEvent(self, e) -> None:
        """The page itself has no keys. When a click or a closing message leaves it the keyboard, what you're looking
        at gets it."""
        super().focusInEvent(e)
        if e.reason() == Qt.BacktabFocusReason:
            self.focusPreviousChild()  # Shift+Tab from the list: on to what's before the page
        elif self.views.currentWidget() is self.match:
            (self.match.list if self.match.list.count() and self.match.list.isVisible() else self.match).setFocus()
        elif self.items:
            self.list.setFocus()

    def set_full(self, on: bool) -> None:
        if on:
            self._said = not self.notice.isHidden()
        self._full = on
        self.notice.setVisible(not on and self._said)
        self._fit()

    def toggle_fullscreen(self) -> None:
        self.match.toggle_fullscreen()

    # ---- reading the recordings
    def refresh(self) -> None:
        """Read them again: now if you're looking at the page, else when you next do."""
        self.dirty = True
        if self.isVisible() and not self.win.gaming:
            self._start_read()

    def _rules(self) -> str:
        return repr((self.win.s["combo"], self.win.s.get("profiles")))

    def _key(self, rec: ClipItem) -> tuple:
        return str(rec.path), rec.meta.get("kills"), rec.meta.get("duration"), self._rules()

    def moments_of(self, rec: ClipItem) -> Optional[list]:
        """None: not worked out yet."""
        return self._moments.get(self._key(rec))

    def _start_read(self) -> None:
        self.dirty, self._reading = False, True
        self._read += 1
        if not self.items:
            self.start.setCurrentIndex(LOADING)
        settings = {"combo": dict(self.win.s["combo"]), "detection": self.win.s["detection"],
                    "profiles": dict(self.win.s.get("profiles") or {})}
        threading.Thread(target=self._work, args=(self._read, settings, set(self._moments), self._rules()),
                         name="clipper-matches", daemon=True).start()

    def _work(self, read: int, settings: dict, known: set, rules: str) -> None:
        try:
            out = []
            for rec in sessions.list_recordings():
                try:
                    out.append((rec, rec.path.stat().st_size))
                except OSError:
                    pass  # it went away just now
            self._listed.emit(read, out)
            for rec, _ in out:
                if read != self._read:
                    return  # you went into a game, or there's a newer read
                if (str(rec.path), rec.meta.get("kills"), rec.meta.get("duration"), rules) not in known:
                    try:
                        found = sessions.best_moments(rec, settings, MOMENTS)
                    except Exception as e:  # noqa: BLE001 - one odd details file must not hide the others
                        sessions.log.warning("best moments of %s: %s", rec.path.name, e)
                        found = []
                    self._found.emit(read, rec, found)
        except RuntimeError:
            pass  # CLUTCH is closing

    def _show_list(self, read: int, found: list) -> None:
        if read != self._read:
            return
        self._reading = False
        row = self.list.currentRow()
        now = self.items[row].path if 0 <= row < len(self.items) else None
        self.items = [r for r, _ in found]
        self.sizes = {r.path: n for r, n in found}
        self.list.clear()
        for r in self.items:
            it = QListWidgetItem()
            it.setData(Qt.UserRole, r)
            it.setData(Qt.AccessibleTextRole, f"{day(r)}, {' and '.join(heroes(r))}, {clock(seconds(r))}, "
                                              f"{count(r.meta.get('kills') or 0, 'kill')}")
            it.setToolTip(r.path.name)
            self.list.addItem(it)
            if r.path == now:
                self.list.setCurrentItem(it)
        self._show_start()
        shown = self.match.rec
        if shown and self.views.currentWidget() is self.match:
            fresh = next((r for r in self.items if r.path == shown.path), None)
            if not fresh:
                self.close_match()  # you deleted or moved it
            elif fresh.meta != shown.meta:
                self.match.rec = fresh
                self.match.show_moments()

    def _show_start(self) -> None:
        total = sum(self.sizes.values())
        sub = "Recording now. It shows up here when you stop." if self._recording else ""
        if self.items:
            sub = sub or f"{count(len(self.items), 'recording')} · {fmt_size(total)}"
            self.start.setCurrentIndex(LIST)
            if self.hasFocus():  # it was given to the page while the list was loading
                self.list.setFocus(Qt.ShortcutFocusReason)
        elif not self._reading:
            self._say_empty()
            self.start.setCurrentIndex(EMPTY)
        self.head.set_sub(sub)

    def _say_empty(self) -> None:
        from .gui import key_name
        key = self.win.s["general"].get("record_hotkey", "").strip()
        if self.win.s["recorder"].get("backend") != "obs":
            text, action = "Recording whole matches needs OBS. Choose it in Settings.", "Recording settings"
        elif key:
            text = (f"Press {key_name(key)} in a match to record it, and again to stop. Clutch marks your kills, so "
                    "you can jump to your best plays and make clips of them.")
            action = "Recording settings"
        else:
            text, action = "Choose a key for full recordings in Settings. Clutch marks your kills in them.", "Settings"
        self.empty.set("matches", "RECORD A MATCH", text, (action, lambda: self.win.open_settings("Recording")))

    def _show_found(self, _read: int, rec: ClipItem, found: list) -> None:
        self._moments[self._key(rec)] = found
        self.list.viewport().update()
        if self.match.rec and self.match.rec.path == rec.path and self.views.currentWidget() is self.match:
            self.match.show_moments()

    # ---- pictures, asked for when a row is first drawn
    def picture(self, rec: ClipItem, w: int, h: int, dpr: float) -> Optional[QPixmap]:
        key = (str(rec.path), round(w * dpr))
        if key not in self._pictures:
            self._pictures[key] = None
            self.win.thumbs.request(rec.path, partial(self._got, key, round(w * dpr), round(h * dpr)))
        return self._pictures[key]

    def _got(self, key: tuple, w: int, h: int, jpg: str) -> None:
        pm = _cover(jpg, w, h)
        if not pm.isNull():
            self._pictures[key] = pm
            QTimer.singleShot(0, self.list.viewport(), self.list.viewport().update)

    # ---- opening and closing one
    def _click_item(self, it: QListWidgetItem) -> None:
        """One click opens a match. If you double-click, the second one must not press what's there now."""
        self.match.ignore_mouse(True)
        self._second.start(QApplication.doubleClickInterval())
        self._open_item(it)

    def _open_item(self, it: QListWidgetItem) -> None:
        self.list.setCurrentItem(it)
        self.open_match(it.data(Qt.UserRole))

    def open_match(self, rec: ClipItem) -> None:
        self.head.hide()
        self.views.setCurrentWidget(self.match)
        self.match.open(rec)
        (self.match.list if self.match.list.count() else self.match).setFocus()

    def close_match(self) -> None:
        self.match.unload()
        self.match.rec = None
        self.views.setCurrentWidget(self.start)
        self.head.show()
        self.list.setFocus()

    # ---- making clips
    @staticmethod
    def _job(path: Path | str, m: sessions.Moment) -> tuple:
        return str(path), round(m.start, 2), round(m.end, 2)

    def state_of(self, rec: ClipItem, m: sessions.Moment) -> str:
        return self._jobs.get(self._job(rec.path, m), "")

    @property
    def badge(self) -> str:
        return f"{len(self._jobs)} left" if self._jobs else ""

    def make(self, rec: ClipItem, moments: list) -> None:
        if not self._jobs:
            self._total, self._made, self._failed = 0, 0, ""
        self.cutter.s = self.win.s  # the folders may have been changed since
        for m in moments:
            if self.state_of(rec, m):
                continue
            self._jobs[self._job(rec.path, m)] = "waiting"
            self._total += 1
            self.cutter.add(rec, m)
        self._progress()

    def say_made(self, rec: ClipItem, m: sessions.Moment) -> None:
        """You asked for a clip you already have."""
        self.notice.show_message("That's already a clip.", "info", ("Make again", lambda: self.make(rec, [m])))
        if self._full:
            self._said = True
            self.notice.hide()

    def cancel(self) -> None:
        self.cutter.cancel()
        self._jobs.clear()
        self._total = self._made
        self._progress()

    def _cutting(self, kind: str, d: dict) -> None:
        key = self._job(d["recording"], d["moment"])
        if kind == "cutting":
            if key in self._jobs:
                self._held = d["held"]
                self._jobs[key] = "waiting" if d["held"] else "making"
        else:
            self._jobs.pop(key, None)
            self._held = False
            if d["path"]:
                self._made += 1
                for r in (*self.items, self.match.rec):  # the lists may have been read again since
                    if r and str(r.path) == d["recording"] and not sessions.already_clip(r, d["moment"]):
                        r.meta["clips"] = [*(r.meta.get("clips") or []), [d["moment"].start, d["moment"].end]]
                if not self.win.gaming:
                    self.win.review.refresh()
            else:
                self._failed = d["error"] or "Something went wrong."
        self._progress()

    def _progress(self) -> None:
        left = len(self._jobs)
        if left:
            if self._held:
                text = f"{count(left, 'clip')} waiting. Made when you leave the game."
            else:
                done = self._total - left
                text = "Making your clip…" if self._total == 1 else f"Making clip {done + 1} of {self._total}…"
            self.notice.show_message(text, "info", ("Cancel", self.cancel), closable=False)
        elif self._failed:
            text = f"{self._made} of {self._total} clips made. " if self._made else ""
            self.notice.show_message(f"{text}Couldn't make {'a' if self._made else 'the'} clip: {self._failed}", "error")
        elif self._made:
            self.notice.show_message("Your clip is in Review." if self._made == 1 else
                                     f"{self._made} clips are in Review.", "good", ("Open Review", self._open_review))
        else:
            self.notice.show_message("")
        if self._full:  # say it when you leave full screen
            self._said = not self.notice.isHidden()
            self.notice.hide()
        if self.match.rec:
            self.match.show_states()
        self.badge_changed.emit(self.badge)

    def _open_review(self) -> None:
        self.notice.dismiss()
        self._made = 0
        self.win._go(0)

    @property
    def running(self) -> bool:
        """Are clips still being made, or waiting? Quitting loses those."""
        return bool(self._jobs)

    def shutdown(self) -> None:
        self._read += 1
        self.cutter.cancel()

    # ---- what the window tells the page
    def on_event(self, kind: str, d: dict) -> None:
        """The runner's events, passed on by the window. Never shows anything outside this page."""
        if kind == "recording":  # its details are ready
            self.refresh()
        elif kind == "record":
            self._recording = bool(d.get("on"))
            if not self.win.gaming:
                self._show_start()

    def set_gaming(self, on: bool) -> None:
        if on:
            self.unload()
            if self._read:  # finish reading later
                self._read += 1
                self.dirty, self._reading = True, False
        else:
            self.load_current()

    def load_current(self) -> None:
        if not self.isVisible() or self.win.gaming:
            return
        if self.dirty:
            self._start_read()
        self._show_start()
        self.match.load()

    def unload(self) -> None:
        self.match.unload()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.dirty = True  # files may have been deleted in the folder
        self.load_current()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.unload()
