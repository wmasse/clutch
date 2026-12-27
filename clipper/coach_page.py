"""The Coach page: reviews of your recordings and clips, and what they say about your aim.

Everything comes from videos, after the game. Nothing here is shown, measured or worked out while you play: the
reviews are made by coach.line.Line, which waits for you to leave the game."""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QBoxLayout, QDoubleSpinBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QToolTip, QVBoxLayout, QWidget)

from . import controls as K, icons, looks, sessions, theme as T
from .coach import reports, sens
from .coach.line import SETTLE, Line
from .coach_board import Board, Say, clock, count, say, when_of
from .matches_page import _Deaths
from .settings import save_settings
from .store import VIDEO_EXT, ClipItem
from .widgets import Player, hero_color, own_keys

if TYPE_CHECKING:
    from .gui import MainWindow

log = logging.getLogger("clutch.coach")
GAMES, REVIEW, AIM, PATTERNS = 0, 1, 2, 3
MOST_CLIPS = 150          # clips in the list
FEW_CLIPS = 10            # more than fit in the one line of them under your matches
KINDS = {"recording": "Match", "clip": "Clip", "video": "Video"}
AIM_COLORS = {"clean": T.GOOD, "over": T.DANGER, "under": T.ACCENT_2}
AIM_WORDS = {"clean": "One movement", "over": "Went past", "under": "Stopped short"}
SHORT = "What to work on, from your recorded matches, after the game."
HONEST = ("Worked out from your videos after the game. Nothing is shown or measured while you play. "
          "Blizzard hasn't approved this or any tool like it.")


def killer_name(key: str, n: int):
    """The kill cam's picture of a killer's name, to find the same hero in other games."""
    from .detect import imread
    p = reports.folder() / f"{key}-{n}.png"
    return imread(p, 1) if p.exists() else None


def patterns_in(found: list[dict], hero: str = "") -> dict:
    """What coach/habits.py sees across these reviews. One odd review must not take the page down."""
    try:
        from .coach import habits
        return habits.habits(found, hero, killer_name)
    except ImportError:
        need = "Patterns appear here once a few of your matches are reviewed."
    except Exception:  # noqa: BLE001
        log.exception("patterns across %d reviews", len(found))
        need = "Your patterns couldn't be worked out this time. The log says why."
    return {"matches": sum(r.get("kind") != "clip" for r in found), "clips": sum(r.get("kind") == "clip" for r in found),
            "need": need, "items": []}


def matches(n: int) -> str:
    return f"{n} match" if n == 1 else f"{n} matches"


def _clear(box) -> None:
    while box.count():
        it = box.takeAt(0)
        if w := it.widget():
            w.hide()
            w.deleteLater()
        elif it.layout():
            _clear(it.layout())


def _scroll() -> tuple[QScrollArea, QVBoxLayout]:
    s = QScrollArea()
    s.setWidgetResizable(True)
    s.setFrameShape(QScrollArea.NoFrame)
    s.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    inner = QWidget()
    inner.setObjectName("page")
    v = QVBoxLayout(inner)
    v.setContentsMargins(0, 0, T.S2, 0)
    v.setSpacing(T.S3)
    s.setWidget(inner)
    return s, v


class Entry:
    """A video you can review, with its review if there is one."""

    def __init__(self, path: Optional[Path], meta: dict, kind: str, when: str, key: str = "", report: dict | None = None):
        self.path, self.meta, self.kind, self.when, self.key, self.report = path, meta, kind, when, key, report or {}

    @property
    def hero(self) -> str:
        return self.report.get("hero") or self.meta.get("hero") or "Unknown"

    @property
    def title(self) -> str:
        name = self.meta.get("title") or ""
        return f"{KINDS[self.kind]} · {name or when_of(self.when)}"


# =============================================================================== small parts
class Tag(QLabel):
    """A few words on a quiet plate, with a sign in front."""

    def __init__(self, text: str, icon: str = "", color: str = T.TEXT_2):
        super().__init__(text)
        self.icon, self.color = icon, color
        self.setFont(T.Fonts.role("caption"))
        fm = QFontMetrics(self.font())
        self.setFixedSize(fm.horizontalAdvance(text) + 16 + (17 if icon else 0), fm.height() + 6)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(T.RAISED))
        p.drawRoundedRect(QRectF(self.rect()), 4, 4)
        x = 8
        if self.icon:
            p.drawPixmap(QPointF(x, (self.height() - 12) / 2), icons.pixmap(self.icon, self.color, 12, self.devicePixelRatioF()))
            x += 17
        p.setPen(QColor(self.color))
        p.setFont(self.font())
        p.drawText(self.rect().adjusted(x, 0, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, self.text())


class Number(QWidget):
    """1, 2, 3 in a ring; 0 is a tick: something you do well."""

    def __init__(self, n: int):
        super().__init__()
        self.n = n
        self.setFixedSize(24, 24)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = QColor(T.ACCENT if self.n else T.GOOD)
        fill = QColor(c)
        fill.setAlpha(30)
        p.setPen(QPen(c, 1.5))
        p.setBrush(fill)
        p.drawEllipse(QRectF(1, 1, 22, 22))
        if self.n:
            p.setFont(T.Fonts.role("strong"))
            p.drawText(self.rect().adjusted(0, -1, 0, -1), Qt.AlignCenter, str(self.n))
        else:
            p.drawPixmap(QPointF(6, 6), icons.pixmap("tick", T.GOOD, 12, self.devicePixelRatioF()))


class Bars(QWidget):
    """How often something happened, oldest at the left: a bar for each stretch of games, the last one bright."""

    def __init__(self, trend: list, words: str = ""):
        super().__init__()
        self.trend = [(str(a), min(1.0, max(0.0, float(v)))) for a, v in trend][-12:]
        self.setFixedHeight(66)
        self.setMouseTracking(True)
        self.setAccessibleName(words + ": " + ", ".join(f"{a} {100 * v:.0f}%" for a, v in self.trend))

    def _bars(self) -> list[QRectF]:
        n, h = len(self.trend), self.height() - 20
        step = min(34.0, self.width() / max(1, n))
        return [QRectF(i * step, h - max(3.0, v * (h - 2)), max(3.0, step - 5), max(3.0, v * (h - 2)))
                for i, (_, v) in enumerate(self.trend)]

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rects = self._bars()
        base = self.height() - 20
        p.setPen(QPen(QColor(T.LINE), 1))
        p.drawLine(QPointF(0, base + .5), QPointF(rects[-1].right() if rects else 0, base + .5))
        p.setPen(Qt.NoPen)
        for i, r in enumerate(rects):
            p.setBrush(QColor(T.ACCENT if i == len(rects) - 1 else T.CONTROL))
            p.drawRoundedRect(r, 2, 2)
        if rects:
            p.setFont(T.Fonts.role("caption"))
            p.setPen(QColor(T.MUTED))
            fm, last = p.fontMetrics(), self.trend[-1][0]
            wide = max(rects[-1].right(), fm.horizontalAdvance(self.trend[0][0] + last) + 14)
            p.drawText(QRectF(0, base + 3, wide, 17), Qt.AlignLeft, self.trend[0][0])
            if len(rects) > 1:
                p.drawText(QRectF(0, base + 3, wide, 17), Qt.AlignRight, last)

    def mouseMoveEvent(self, e) -> None:
        i = next((i for i, r in enumerate(self._bars()) if r.left() <= e.position().x() <= r.right() + 5), -1)
        QToolTip.showText(e.globalPosition().toPoint(), f"{self.trend[i][0]}: {100 * self.trend[i][1]:.0f}%" if i >= 0 else "", self)


def after(source: str) -> str:
    """Where advice comes from: a coach whose public reviews teach it, or figures over many matches."""
    figures = " Figures are averages of other players, not a promise." if "Counterwatch" in source else ""
    return f"Learned from: {source}. They have nothing to do with CLUTCH.{figures}"


class NextTime(QFrame):
    """The part to remember: what to do instead."""

    def __init__(self, text: str, title: str = "Next time", color: str = T.ACCENT):
        super().__init__()
        self.setObjectName("next")
        self.setStyleSheet(f"#next{{border:none;border-left:3px solid {color};}}")
        v = QVBoxLayout(self)
        v.setContentsMargins(T.S3, 0, 0, 0)
        v.setSpacing(2)
        v.addWidget(K.label(title, "strong", color))
        v.addWidget(K.label(text, "body", wrap=True))
        v.addStretch()


def evidence(x: dict) -> QVBoxLayout:
    """How often it was seen, and how that went over time."""
    v = QVBoxLayout()
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(2)
    n = f"{x['count']} of {x['of']}" if x.get("of") else count(x.get("count") or 0, "time")
    v.addWidget(K.label(n, "stat"))
    v.addWidget(K.label(x.get("change") or (f"of your {x['unit']}" if x.get("unit") and x.get("of") else "times seen"), "caption", T.TEXT_2, wrap=True))
    if len(x.get("trend") or []) > 1:
        v.addSpacing(T.S2)
        v.addWidget(Bars(x["trend"], x["title"]))
    v.addStretch()
    return v


def moment_buttons(page: "CoachPage", x: dict, most: int) -> QGridLayout:
    grid = QGridLayout()
    grid.setSpacing(T.S2)
    for i, (key, t, words, *_) in enumerate((x.get("moments") or [])[:most]):
        e = page.entry(key)
        text = " · ".join(b for b in (when_of(e.when, False) if e else "", f"{clock(t)} in") if b)
        b = K.button(text, lambda key=key, t=t: page.open_moment(key, t), icon="play", tip=words)
        b.setAccessibleName(f"Open {text}: {words}")
        grid.addWidget(b, i // 4, i % 4)
    grid.setColumnStretch(4, 1)
    return grid


# =============================================================================== what to work on, on top of the list
class _Also(QPushButton):
    """Another pattern, in one line."""

    def __init__(self, n: int, x: dict, go):
        super().__init__()
        self.setObjectName("also")
        self.setStyleSheet(f"#also{{background:{T.RAISED};border:1px solid transparent;border-radius:{T.R_CONTROL}px;}}"
                           f"#also:hover{{background:{T.HOVER};}}#also[ring=\"true\"]:focus{{border:2px solid {T.ACCENT_2};}}")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setMinimumHeight(T.H_ROW)
        self.clicked.connect(lambda *_: go())
        h = QHBoxLayout(self)
        h.setContentsMargins(T.S3, T.S1, T.S3, T.S1)
        h.setSpacing(T.S3)
        h.addWidget(Number(0 if x.get("good") else n))
        h.addWidget(K.Elided(x["title"], "strong"), 1)
        seen = f"{x['count']} of {x['of']}" if x.get("of") else ""
        h.addWidget(K.label(seen, "caption", T.TEXT_2))
        for w in self.findChildren(QWidget):
            w.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAccessibleName(f"{x['title']}, {seen}")


class FocusPanel(QFrame):
    """The pattern that costs you most across your games, or what's missing before one can be named."""

    def __init__(self, page: "CoachPage"):
        super().__init__()
        self.page = page
        self.setObjectName("card")
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(T.S5, T.S4, T.S5, T.S4)
        self.v.setSpacing(T.S3)
        self._shown, self._wide, self._mid = None, False, None
        self.rest: Optional[QWidget] = None    # the next two patterns, when the window is high enough

    def set(self, h: dict) -> bool:
        """False if there's nothing to say at all."""
        items = [x for x in h.get("items") or [] if not x.get("good")] or h.get("items") or []
        if (h, len(self.page.entries)) != self._shown:
            self._shown = h, len(self.page.entries)
            _clear(self.v)
            self._mid = self.rest = None
            (self._items(items[0], h["items"], h.get("need") or "") if items else self._need(h.get("need") or ""))
        return bool(items or h.get("need"))

    def _need(self, need: str) -> None:
        row = QHBoxLayout()
        row.setSpacing(T.S4)
        sign = QLabel()
        sign.setPixmap(icons.pixmap("coach", T.ACCENT, 28, self.devicePixelRatioF()))
        row.addWidget(sign)
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(K.label("Patterns across your games", "section"))
        words.addWidget(K.label(need, "body", T.TEXT_2, wrap=True))
        row.addLayout(words, 1)
        self.v.addLayout(row)

    def _items(self, x: dict, every: list, need: str = "") -> None:
        row = QHBoxLayout()
        row.setSpacing(T.S5)
        left = QVBoxLayout()
        left.setSpacing(T.S2)
        top = QHBoxLayout()
        top.setSpacing(T.S3)
        top.addWidget(K.label("Keep doing this" if x.get("good") else "A first look at your games" if need else "Your focus, across all your games", "strong",
                              T.GOOD if x.get("good") else T.ACCENT))
        if x.get("position"):
            top.addWidget(Tag("Where you stand", "place"))
        top.addStretch()
        left.addLayout(top)
        left.addWidget(K.label(x["title"], "title", wrap=True))
        self._mid = QBoxLayout(QBoxLayout.LeftToRight if self._wide else QBoxLayout.TopToBottom)
        self._mid.setSpacing(T.S5 if self._wide else T.S3)
        seen = K.label(x["seen"], "body", T.TEXT_2, wrap=True)
        seen.setAlignment(Qt.AlignTop)
        self._mid.addWidget(seen, 1)
        if x.get("do"):
            self._mid.addWidget(NextTime(x.get("drill") or x["do"]), 1)  # the whole advice is one click further
        left.addLayout(self._mid)
        if x.get("picture") and (pic := killer_picture(reports.folder(), *x["picture"])):
            left.addWidget(pic)
        if need:  # too few games to be sure
            left.addWidget(K.label(need, "caption", T.MUTED, wrap=True))
        left.addSpacing(T.S1)
        acts = moment_buttons(self.page, x, 3)
        if len(every) > 1:
            acts.addWidget(K.button(f"All {len(every)} patterns", self.page.show_patterns, "quiet"), 0, 3)
        left.addLayout(acts)
        row.addLayout(left, 1)
        side = QWidget()
        side.setFixedWidth(190)
        side.setLayout(evidence(x))
        row.addWidget(side)
        self.v.addLayout(row)
        rest = [(i, y) for i, y in enumerate(every, 1) if y is not x]
        if rest:
            self.rest = QWidget()
            more = QHBoxLayout(self.rest)
            more.setContentsMargins(0, 0, 0, 0)
            more.setSpacing(T.S2)
            for i, y in rest[:2]:
                more.addWidget(_Also(i, y, self.page.show_patterns), 1)
            self.v.addWidget(self.rest)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self.fit(self.width())

    def fit(self, width: int) -> None:
        if (wide := width >= 1250) != self._wide:
            self._wide = wide
            if self._mid:
                self._mid.setDirection(QBoxLayout.LeftToRight if wide else QBoxLayout.TopToBottom)
                self._mid.setSpacing(T.S5 if wide else T.S3)

    def heightForWidth(self, w: int) -> int:
        self.fit(w)
        if self.rest:  # your matches have to be in sight as well
            self.rest.setVisible(self.parentWidget().height() >= 600)
        return super().heightForWidth(w)


class Heading(QWidget):
    """Matches, Clips: a word, how many there are, and a way to all of them."""

    def __init__(self, title: str, go=None):
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, T.S1, 0, 0)
        h.setSpacing(T.S2)
        self.title, self.n = K.label(title, "play"), K.label("", "body", T.MUTED)
        h.addWidget(self.title)
        h.addWidget(self.n)
        h.addStretch()
        self.all = K.button("", go, "quiet")
        h.addWidget(self.all)

    def set(self, n: int, every: str = "") -> "Heading":
        self.n.setText(str(n))
        self.all.setText(every)
        self.all.setVisible(bool(every))
        return self


class Start(QWidget):
    """No matches yet: what the coach does with one, in three steps."""

    def __init__(self, page: "CoachPage"):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, T.S5, 0, T.S5)
        v.setSpacing(T.S3)
        v.addStretch()
        sign = QLabel()
        sign.setAlignment(Qt.AlignCenter)
        sign.setPixmap(icons.pixmap("coach", T.ACCENT, 40, self.devicePixelRatioF()))
        v.addWidget(sign)
        for text, role, color in (("RECORD A MATCH, FIND OUT WHAT TO WORK ON", "title", ""),
                                  ("The coach goes through the whole recording after you play.", "body", T.TEXT_2)):
            w = K.label(text, role, color, wrap=True)
            w.setAlignment(Qt.AlignCenter)
            v.addWidget(w)
        v.addSpacing(T.S2)
        row = QHBoxLayout()
        row.setSpacing(T.S3)
        row.addStretch(1)
        self.steps = []
        for i, title in enumerate(("Record a full match", "Leave the game", "See what to work on"), 1):
            frame, cv = K.card(T.S4, T.S2)
            top = QHBoxLayout()
            top.setSpacing(T.S2)
            top.addWidget(Number(i))
            top.addWidget(K.label(title, "section"), 1)
            cv.addLayout(top)
            text = K.label("", "body", T.TEXT_2, wrap=True)
            text.setAlignment(Qt.AlignTop)
            cv.addWidget(text, 1)
            frame.setFixedWidth(256)
            row.addWidget(frame)
            self.steps.append(text)
        self.steps[1].setText("The coach watches the recording by itself. It never works while you play.")
        self.steps[2].setText("Your deaths, fights, ultimates and aim, with the moments to look back at.")
        row.addStretch(1)
        v.addLayout(row)
        v.addSpacing(T.S1)
        v.addWidget(K.button("Open a video…", page.choose, icon="folder"), 0, Qt.AlignHCenter)
        v.addStretch()

    def say(self, press: str) -> None:
        self.steps[0].setText(press)


# =============================================================================== patterns across your games
class PatternCard(QFrame):
    def __init__(self, page: "CoachPage", x: dict, n: int):
        super().__init__()
        self.setObjectName("card")
        h = QHBoxLayout(self)
        h.setContentsMargins(T.S5, T.S4, T.S5, T.S4)
        h.setSpacing(T.S5)
        v = QVBoxLayout()
        v.setSpacing(T.S2)
        top = QHBoxLayout()
        top.setSpacing(T.S3)
        top.addWidget(Number(0 if x.get("good") else n), 0, Qt.AlignTop)
        top.addWidget(K.label(x["title"], "play", wrap=True), 1)
        if x.get("position"):
            top.addWidget(Tag("Where you stand", "place"), 0, Qt.AlignTop)
        v.addLayout(top)
        v.addWidget(K.label(x["seen"], "body", wrap=True))
        if x.get("why"):
            v.addWidget(K.label(x["why"], "body", T.TEXT_2, wrap=True))
        if x.get("picture") and (pic := killer_picture(reports.folder(), *x["picture"])):
            v.addWidget(pic)
        self.mid = None
        parts = [NextTime(x[k], t, c) for k, t, c in (("do", "Next time", T.ACCENT), ("drill", "Practise", T.ACCENT_2)) if x.get(k)]
        if parts:
            v.addSpacing(T.S1)
            self.mid = QBoxLayout(QBoxLayout.TopToBottom)
            self.mid.setSpacing(T.S3)
            for w in parts:
                self.mid.addWidget(w, 1)
            v.addLayout(self.mid)
        if x.get("moments"):
            v.addSpacing(T.S1)
            v.addLayout(moment_buttons(page, x, 8))
        if x.get("source"):
            v.addWidget(K.label(after(x["source"]), "caption", T.MUTED, wrap=True))
        v.addStretch()
        h.addLayout(v, 1)
        side = QWidget()
        side.setFixedWidth(180)
        side.setLayout(evidence(x))
        h.addWidget(side)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        if self.mid:
            self.mid.setDirection(QBoxLayout.LeftToRight if self.width() >= 760 else QBoxLayout.TopToBottom)


class PatternsView(QWidget):
    def __init__(self, page: "CoachPage"):
        super().__init__()
        self.page = page
        self._shown = None
        self._filling = False
        out = QVBoxLayout(self)
        out.setContentsMargins(0, 0, 0, 0)
        out.setSpacing(T.S3)
        top = QHBoxLayout()
        top.setSpacing(T.S3)
        self.hero = K.Dropdown()
        self.hero.setAccessibleName("Hero")
        self.hero.currentIndexChanged.connect(lambda *_: self._filling or self.show_all())
        top.addWidget(self.hero)
        self.from_ = K.Elided("", "body")
        self.from_.setObjectName("sub")
        top.addWidget(self.from_, 1)
        out.addLayout(top)
        self.scroll, self.cards = _scroll()
        out.addWidget(self.scroll, 1)
        self.none = K.EmptyState(big=True)
        out.addWidget(self.none, 1)
        K.no_wheel(self)

    def show_all(self) -> None:
        self._filling = True
        fill_heroes(self.hero, (r.get("hero") for r in self.page.reports))
        self._filling = False
        hero = self.hero.currentText() if self.hero.currentIndex() > 0 else ""
        h = self.page.patterns(hero)
        self.from_.setText(f"From {matches(h['matches'])} and {count(h['clips'], 'clip')} the coach has been through")
        items = h.get("items") or []
        self.scroll.setVisible(bool(items))
        self.none.setVisible(not items)
        if not items:
            self.none.set("coach", "NO PATTERNS YET", h.get("need") or "Nothing comes back often enough to call it a pattern.",
                          ("Show your games", self.page.show_games))
        if h == self._shown:
            return
        self._shown = h
        _clear(self.cards)
        if h.get("need") and items:
            self.cards.addWidget(K.label(h["need"], "body", T.TEXT_2, wrap=True))
        for part, title in (([x for x in items if not x.get("good")], ""), ([x for x in items if x.get("good")], "What you do well")):
            if part and title:
                self.cards.addWidget(K.label(title, "play"))
            for n, x in enumerate(part, 1):
                self.cards.addWidget(PatternCard(self.page, x, n))
        self.cards.addWidget(K.label("Clutch sees your screen, not the whole map, so watch a moment before you believe the pattern.",
                                     "caption", T.MUTED, wrap=True))
        self.cards.addStretch()


def fill_heroes(box: K.Dropdown, names) -> None:
    """All heroes, then these; the chosen one stays."""
    want = ["All heroes", *sorted({n for n in names if n and n != "Unknown"})]
    if [box.itemText(i) for i in range(box.count())] != want:
        now = box.currentText()
        box.clear()
        box.addItems(want)
        box.setCurrentIndex(max(0, box.findText(now)))


# =============================================================================== one review
class Strip(QWidget):
    """The game at a glance, under the player: who was ahead, the fights, your deaths and kills. Click to go there."""
    went = Signal(float)
    H = 58

    def __init__(self):
        super().__init__()
        self.r: dict = {}
        self.at = 0.0
        self.setFixedHeight(self.H)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("The course of the game")

    def set(self, report: dict) -> None:
        self.r = report
        self.update()

    def set_at(self, seconds: float) -> None:
        if abs(seconds - self.at) >= .2:
            self.at = seconds
            self.update()

    def _x(self, t: float) -> float:
        return 8 + (self.width() - 16) * min(1.0, max(0.0, t / max(.1, self.r.get("seconds") or .1)))

    def _t(self, x: float) -> float:
        return min(1.0, max(0.0, (x - 8) / max(1, self.width() - 16))) * (self.r.get("seconds") or 0)

    def paintEvent(self, _e) -> None:
        if not self.r:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        m, mid = self.r["match"], 22.0
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(T.PANEL))
        p.drawRoundedRect(QRectF(self.rect()), T.R_CARD, T.R_CARD)
        lines = m["lines"]
        for (t, us, them), nxt in zip(lines, [*(x[0] for x in lines[1:]), self.r["seconds"]]):
            if us is None or them is None or us == them:
                continue
            c = QColor(T.GOOD if us > them else T.DANGER)
            c.setAlpha(190)
            p.setBrush(c)
            h = min(4, abs(us - them)) * 4.0
            p.drawRect(QRectF(self._x(t), mid - h if us > them else mid, max(1.0, self._x(nxt) - self._x(t)), h))
        p.setPen(QPen(QColor(T.CONTROL), 1))
        p.drawLine(QPointF(8, mid), QPointF(self.width() - 8, mid))
        for t in m["kills"]:
            x = self._x(t)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(T.TEXT))
            p.drawEllipse(QPointF(x, 48), 3, 3)
        p.setPen(QPen(QColor(T.WARN), 2))
        for u in m["ults"]:
            if u["used"] is not None:
                x = self._x(u["used"])
                p.drawLine(QPointF(x, 43), QPointF(x, 53))
        p.setPen(QPen(QColor(T.DANGER), 2))
        for d in m["deaths"]:
            x = self._x(d["t"])
            p.drawLine(QPointF(x - 3, 45), QPointF(x + 3, 51))
            p.drawLine(QPointF(x - 3, 51), QPointF(x + 3, 45))
        p.setPen(QPen(QColor(T.ACCENT_2), 1.5))
        p.drawLine(QPointF(self._x(self.at), 2), QPointF(self._x(self.at), self.H - 2))

    def words(self, t: float) -> str:
        m = self.r.get("match") or {}
        bits = [clock(t)]
        now = next((x for x in reversed(m.get("lines") or []) if x[0] <= t), None)
        if now and now[1] is not None and now[2] is not None:
            bits.append(f"{now[1]} of yours alive, {now[2]} of theirs")
        f = next((f for f in m.get("fights") or [] if f["start"] <= t <= f["end"] and f["lost"] + f["won_"] >= 2), None)
        if f:
            bits.append({"won": "a fight you won", "lost": "a fight you lost"}.get(f["result"], "an even fight"))
        return " · ".join(bits)

    def mouseMoveEvent(self, e) -> None:
        QToolTip.showText(e.globalPosition().toPoint(), self.words(self._t(e.position().x())), self)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton and self.r:
            self.went.emit(self._t(e.position().x()))


def decision(f: dict) -> Optional[float]:
    """When it could still have gone another way, in seconds: the finding's own, or its first moment's."""
    every = [f.get("fix_at"), *(m[2] for m in f.get("moments") or [] if len(m) > 2)]
    return next((float(x) for x in every if isinstance(x, (int, float))), None)


def killer_picture(folder: Path, key: str, killer) -> Optional[QLabel]:
    """The name of the hero that killed you, cut from the kill cam."""
    if not isinstance(killer, int) or killer < 0:
        return None
    pm = QPixmap(str(folder / f"{key}-{killer}.png"))
    if pm.isNull():
        return None
    w = QLabel()
    w.setPixmap(pm.scaledToHeight(20, Qt.SmoothTransformation))
    w.setAccessibleName("The hero's name, as the kill cam showed it")
    return w


class FindingCard(QFrame):
    """One thing to work on, or one that went well: what happened, where to see it, and what to do instead. main: the
    one thing to change, bigger, with its rule for the next game in sight. The reasons are one click further."""
    BEFORE = 2.0    # seconds before the decision

    def __init__(self, f: dict, number: int, jump, picture: Optional[QLabel] = None, main: bool = False):
        super().__init__()
        self.setObjectName("card")
        if main:
            self.setStyleSheet(f"#card{{border:1px solid {T.ACCENT};}}")
        self.jump = jump
        v = QVBoxLayout(self)
        v.setContentsMargins(T.S4, T.S4, T.S4, T.S4)
        v.setSpacing(T.S3)
        if main:
            v.addWidget(K.label("The main thing to change", "strong", T.ACCENT))
            v.addWidget(K.label(f["title"], "title", wrap=True))
        else:
            top = QHBoxLayout()
            top.setSpacing(T.S3)
            top.addWidget(Number(0 if f.get("good") else number), 0, Qt.AlignTop)
            top.addWidget(K.label(f["title"], "section", wrap=True), 1)
            v.addLayout(top)
        if picture:
            v.addWidget(picture)
        v.addWidget(K.label(f["seen"], "body", wrap=True))
        self.fix = None
        if (fix := decision(f)) is not None:
            self.fix = K.button(f"The decision, {clock(fix)}", lambda: jump(fix, self.BEFORE), "primary" if main else "", "play",
                                "Where it could still have gone another way")
            v.addWidget(self.fix, 0, Qt.AlignLeft)
        self.times: list[QPushButton] = []
        self._moments(v, f.get("moments") or [])
        if f.get("do"):
            v.addWidget(NextTime(f["do"]))
        if f.get("drill") and main:
            v.addWidget(NextTime(f["drill"], "One rule for your next game", T.ACCENT_2))
        more = QWidget(self)
        mv = QVBoxLayout(more)
        mv.setContentsMargins(0, 0, 0, 0)
        mv.setSpacing(T.S3)
        drill = "" if main else f.get("drill")
        if f.get("why"):
            mv.addWidget(K.label(f["why"], "body", T.TEXT_2, wrap=True))
        if drill:
            mv.addWidget(NextTime(drill, "Practise", T.ACCENT_2))
        if f.get("source"):
            mv.addWidget(K.label(after(f["source"]), "caption", T.MUTED, wrap=True))
        self.more, self.toggle = more, None
        more.hide()
        if mv.count():
            words = " and ".join(w for w, on in (("why it matters", f.get("why")), ("how to practise", drill)) if on) or "source"
            self._words = words[0].upper() + words[1:]
            self.toggle = K.button(self._words, self._turn, "quiet")
            self.toggle.setStyleSheet("text-align:left; padding:4px 8px 4px 0;")
            v.addWidget(self.toggle, 0, Qt.AlignLeft)
            v.addWidget(more)
            self._show_more(False)

    def _moments(self, v, moments: list) -> None:
        if len(moments) <= 4 and len({m[1] for m in moments}) == len(moments):  # each says something of its own
            for m in moments:
                row = QHBoxLayout()
                row.setSpacing(T.S3)
                row.addWidget(self._time(*m[:3]))
                said = K.Elided(m[1], "body")
                said.setObjectName("sub")
                row.addWidget(said, 1)
                v.addLayout(row)
            return
        grid = QGridLayout()
        grid.setSpacing(T.S1)
        for i, m in enumerate(moments[:12]):
            grid.addWidget(self._time(*m[:3]), i // 4, i % 4)
        grid.setColumnStretch(4, 1)
        v.addLayout(grid)

    def _time(self, t: float, words: str, fix: Optional[float] = None) -> QPushButton:
        tip = words if fix is None else f"{words}. Plays from the decision, {clock(fix)}"
        b = K.button(clock(t), (lambda: self.jump(t)) if fix is None else lambda: self.jump(fix, self.BEFORE), tip=tip)
        b.setAccessibleName(f"{clock(t)}: {tip}")
        self.times.append(b)
        return b

    def _turn(self) -> None:
        self._show_more(self.more.isHidden())

    def _show_more(self, on: bool) -> None:
        self.more.setVisible(on)
        self.toggle.setIcon(icons.icon("chevron-up" if on else "chevron-down", T.TEXT_2, 12, 5))
        self.toggle.setIconSize(QSize(17, 12))
        self.toggle.setAccessibleName(f"{self._words}, {'shown' if on else 'hidden'}")


class CallRow(QWidget):
    """One death: when, how many were left, what happened and what to do instead."""

    def __init__(self, c: dict, jump, picture: Optional[QLabel] = None):
        super().__init__()
        good, t, fix = bool(c.get("good")), c["t"], c.get("fix_at")
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(T.S3)
        sign = QLabel()
        sign.setPixmap(icons.pixmap("tick" if good else "close", T.GOOD if good else T.TEXT_2, 14, self.devicePixelRatioF()))
        sign.setFixedSize(16, 22)
        h.addWidget(sign, 0, Qt.AlignTop)
        v = QVBoxLayout()
        v.setSpacing(T.S1)
        top = QHBoxLayout()
        top.setSpacing(T.S2)
        top.addWidget(K.label(clock(t), "strong"))
        if c.get("score"):
            top.addWidget(Tag(c["score"]))
        if good:
            top.addWidget(Tag("Nothing to fix", "", T.GOOD))
        top.addStretch()
        if picture:
            top.addWidget(picture)
        v.addLayout(top)
        v.addWidget(K.label(c["title"], "section", wrap=True))
        if c.get("seen"):
            v.addWidget(K.label(c["seen"], "body", T.TEXT_2, wrap=True))
        if c.get("do"):
            v.addWidget(K.label(c["do"], "body", wrap=True))
        known = isinstance(fix, (int, float))
        self.btn = K.button("Watch the decision" if known and not good else "Watch it",
                            (lambda: jump(fix, FindingCard.BEFORE)) if known else lambda: jump(t), "quiet" if good else "", "play",
                            f"Plays from {clock(fix if known else max(0, t - ReviewView.LEAD))}")
        self.btn.setAccessibleName(f"{self.btn.text()}: {c['title']}, {clock(t)}")
        v.addSpacing(T.S1)
        v.addWidget(self.btn, 0, Qt.AlignLeft)
        h.addLayout(v, 1)


class DeathsCard(QFrame):
    """Every death of the match, in order. A long list starts with the first few."""
    FIRST = 8

    def __init__(self, calls: list[dict], jump, picture=lambda c: None):
        super().__init__()
        self.setObjectName("card")
        v = QVBoxLayout(self)
        v.setContentsMargins(T.S4, T.S4, T.S4, T.S4)
        v.setSpacing(T.S4)
        self.rows, self.lines = [], []
        for c in calls:
            if self.rows:
                line = QFrame()
                line.setFixedHeight(1)
                line.setStyleSheet(f"background:{T.LINE};")
                self.lines.append(line)
                v.addWidget(line)
            self.rows.append(CallRow(c, jump, picture(c)))
            v.addWidget(self.rows[-1])
        self.all = None
        if len(calls) > self.FIRST + 2:
            for w in self.rows[self.FIRST:] + self.lines[self.FIRST - 1:]:
                w.hide()
            self.all = K.button(f"Show all {len(calls)} deaths", self._all)
            v.addWidget(self.all, 0, Qt.AlignLeft)

    def _all(self) -> None:
        for w in self.rows + self.lines:
            w.show()
        self.all.hide()


class ReviewView(QWidget):
    LEAD = 6.0      # seconds before the moment, so you see how it came about

    def __init__(self, page: "CoachPage"):
        super().__init__()
        self.page, self.win = page, page.win
        self.e: Optional[Entry] = None
        self._loaded = False
        self._at: Optional[float] = None
        self._look = None
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(T.S4)
        self.head = QHBoxLayout()
        self.head.setSpacing(T.S3)
        self.head.addWidget(K.button("Back", page.go_back, icon="back", tip="Go back (Esc)"))
        words = QVBoxLayout()
        words.setSpacing(2)
        self.title = K.Elided("", "play")
        self.info = K.Elided("", "body")
        self.info.setObjectName("sub")
        words.addWidget(self.title)
        words.addWidget(self.info)
        self.head.addLayout(words, 1)
        self.chip = T.HeroChip()
        self.head.addWidget(self.chip)
        self.again = K.button("Review again", self._again, "quiet", "refresh")
        self.head.addWidget(self.again)
        self.gone = K.button("Delete review", self._forget, "quiet", "delete", "The video itself stays")
        self.head.addWidget(self.gone)
        v.addLayout(self.head)

        body = QHBoxLayout()
        body.setSpacing(T.S4)
        v.addLayout(body, 1)
        left = QVBoxLayout()
        left.setSpacing(T.S2)
        self.player = Player()
        self.player.start_at_action = False
        self.deaths = _Deaths(self.player.slider)
        left.addWidget(self.player, 1)
        self.missing = K.label("The video isn't there any more, so the times can't be opened.", "body", T.MUTED, wrap=True)
        left.addWidget(self.missing)
        self.strip = Strip()
        self.strip.went.connect(lambda t: self.jump(t, 0))
        left.addWidget(self.strip)
        self.legend = K.label(f'<span style="color:{T.GOOD}">■</span> Your team ahead &nbsp; '
                              f'<span style="color:{T.DANGER}">■</span> Behind &nbsp; '
                              f'<span style="color:{T.TEXT}">●</span> Kill &nbsp; '
                              f'<span style="color:{T.DANGER}">✕</span> Death &nbsp; '
                              f'<span style="color:{T.WARN}">┃</span> Ultimate used', "caption", T.MUTED)
        left.addWidget(self.legend)
        body.addLayout(left, 1)
        self.side, self.notes = _scroll()
        body.addWidget(self.side)
        self.player.player.positionChanged.connect(lambda ms: self.strip.set_at(ms / 1000))
        self.player.player.mediaStatusChanged.connect(self._ready)
        K.no_wheel(self)
        own_keys(self)
        self.setFocusPolicy(Qt.StrongFocus)
        p = self.player
        for key, fn in (("Space", p.toggle), ("Left", lambda: p.seek(-2000)), ("Right", lambda: p.seek(2000)),
                        (",", lambda: p.jump_marker(-1)), (".", lambda: p.jump_marker(1)), ("M", p.toggle_mute),
                        ("Escape", page.go_back)):
            QShortcut(QKeySequence(key), self, activated=fn, context=Qt.WidgetWithChildrenShortcut)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        w = self.width()
        self.side.setFixedWidth(330 if w < 900 else 390 if w < 1250 else 460)

    def open(self, e: Entry) -> None:
        self.unload()
        self.e, r = e, e.report
        self._at = None
        self.title.setText(e.title)
        bits = [clock(r["seconds"])] + ([when_of(e.when)] if e.meta.get("title") else []) + [f"reviewed {when_of(r['made_at'])}"]
        self.chip.setVisible(e.hero != "Unknown")
        self.chip.set(e.hero, hero_color(e.hero, self.win.s))
        self.info.setText(" · ".join(bits))
        there = bool(e.path)
        self.missing.setVisible(not there)
        self.again.setVisible(there)
        self.strip.set(r)
        self.deaths.set_times([d["t"] for d in r["match"]["deaths"]])
        self._fill(r)
        self.side.verticalScrollBar().setValue(0)
        self.load()

    def _fill(self, r: dict) -> None:
        v = self.notes
        _clear(v)
        frame, box = K.card(T.S4, T.S3)
        box.addWidget(K.label(r["verdict"], "section", wrap=True))
        self._figures(box, r)
        v.addWidget(frame)
        pictures = reports.folder()
        for i, f in enumerate(r["work"], 1):
            if i == 2:
                v.addWidget(K.label("After that", "play"))
            v.addWidget(FindingCard(f, i, self.jump, killer_picture(pictures, r["key"], f.get("killer")), main=i == 1))
        calls = r.get("calls") if r["kind"] != "clip" else None
        if calls:
            v.addWidget(K.label("Death by death", "play"))
            v.addWidget(DeathsCard(calls, self.jump, lambda c: killer_picture(pictures, r["key"], c.get("killer"))))
        if r["good"]:
            v.addWidget(K.label("Went well", "play"))
            for f in r["good"]:
                v.addWidget(FindingCard(f, 0, self.jump))
        self._aim(v, r)
        v.addWidget(K.label("Clutch sees your screen, not the whole map. It can't tell where people stood or what your "
                            "team said, so watch the moment before you believe the advice.", "caption", T.MUTED, wrap=True))
        v.addStretch()
        own_keys(self.side)

    def _figures(self, box, r: dict) -> None:
        f, usual = r["figures"], self.page.usual(r["key"]) if r["kind"] != "clip" else {}
        top = [(str(f["kills"]), "Final blows"), (str(f["deaths"]), "Deaths")]
        fights = f.get("fights") if r["kind"] != "clip" else 0
        if fights:
            top.append((f"{f['won']}–{f['lost']}", "Fights"))
        if f["ults"]:
            top.append((str(f["ults"]), "Ultimates" if f["ults"] != 1 else "Ultimate"))
        row = QHBoxLayout()
        row.setSpacing(T.S2)
        for n, word in top:
            col = QVBoxLayout()
            col.setSpacing(0)
            col.addWidget(K.label(n, "title"))
            name = K.Elided(word, "caption")
            name.setObjectName("sub")
            col.addWidget(name)
            row.addLayout(col, 1)
        for _ in range(4 - len(top)):
            row.addStretch(1)
        box.addLayout(row)
        lines = []
        if f["alive"] >= 150:
            lines.append(f"{f['kills10']} final blows and {f['deaths10']} deaths per 10 minutes alive"
                         + (f". You usually have {usual['kills10']} and {usual['deaths10']}." if usual else "."))
        if fights:
            even = fights - f["won"] - f["lost"]
            lines.append(f"Your team won {count(f['won'], 'fight')} and lost {f['lost']}" + (f", {even} ended even." if even else "."))
            lines.append(f"You got the first kill in {f['first_kills']} and were first to fall in {f['first_deaths']}.")
        if f["ults"]:
            lines.append(f"{count(f['ult_kills'], 'final blow')} with your ultimate.")
        if lines:
            box.addWidget(K.label("\n".join(lines), "caption", T.TEXT_2, wrap=True))

    def _aim(self, v, r: dict) -> None:
        flicks = [s for s in r["aim"] if s["kind"] in AIM_COLORS]
        if not flicks:
            return
        frame, box = K.card(T.S4, T.S2)
        box.addWidget(K.label("Your flicks", "section"))
        bar = SplitBar()
        bar.set({k: sum(s["kind"] == k for s in flicks) for k in AIM_COLORS})
        box.addWidget(bar)
        for kind in ("over", "under", "clean"):
            some = sorted((s for s in flicks if s["kind"] == kind), key=lambda s: s["t"])
            if not some:
                continue
            box.addWidget(K.label(AIM_WORDS[kind], "strong", AIM_COLORS[kind]))
            grid = QGridLayout()
            grid.setSpacing(T.S1)
            for i, s in enumerate(some[:8]):
                off = f", {abs(s['off']):.1f}°" if kind != "clean" else ""
                b = K.button(clock(s["t"]), lambda t=s["t"]: self.jump(t, 1.5),
                             tip=f"{AIM_WORDS[kind]}{off}. A {s['size']:.0f}° flick" + (", and it killed" if s["kill"] else ""))
                b.setAccessibleName(f"{clock(s['t'])}: {b.toolTip()}")
                grid.addWidget(b, i // 4, i % 4)
            grid.setColumnStretch(4, 1)
            box.addLayout(grid)
        box.addWidget(K.label("One video says little about aim. All of them together are under Aim.", "caption", T.MUTED,
                              wrap=True))
        v.addWidget(frame)

    # ---- the player
    def load(self) -> None:
        if not self.e or not self.e.path or self._loaded or self.win.gaming or not self.isVisible():
            return
        self._loaded = True
        r = self.e.report
        marks = [{"t_from_end": t - r["seconds"], "hs": False} for t in r["match"]["kills"]]
        self.player.load(self.e.path, False, marks)

    def unload(self) -> None:
        self.player.release()
        self._loaded = False

    def _ready(self, status) -> None:
        from PySide6.QtMultimedia import QMediaPlayer
        if self._at is not None and status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
            at, self._at = self._at, None
            self.player.player.setPosition(int(at * 1000))
            self.player.player.play()

    def jump(self, t: float, lead: float = LEAD) -> None:
        if not self.e or not self.e.path:
            return
        at = max(0.0, t - lead)
        if self.player.player.duration() > 0:
            self.player.player.setPosition(int(at * 1000))
            self.player.player.play()
        else:
            self._at = at  # as soon as it's open
            self.load()

    def _again(self) -> None:
        e = self.e
        self.page.show_games()
        self.page.line.add(e.path, first=True)

    def _forget(self) -> None:
        if K.confirm(self, "Delete this review?", "The numbers of this video no longer count for your aim either. The "
                     "video itself stays.", "Delete", danger=True):
            reports.forget(self.e.report["key"])
            self.page.go_back()
            self.page.refresh()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        QTimer.singleShot(0, self, self.load)

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.unload()


# =============================================================================== aim
class SplitBar(QWidget):
    """Went past, one movement, stopped short: as one bar, with the words under it."""

    def __init__(self):
        super().__init__()
        self.n: dict = {}
        self.setFixedHeight(46)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set(self, n: dict) -> None:
        self.n = {k: n.get(k, 0) for k in ("over", "clean", "under")}
        total = sum(self.n.values())
        self.setAccessibleName(", ".join(f"{AIM_WORDS[k]} {round(100 * v / total)}%" for k, v in self.n.items())
                               if total else "No flicks yet")
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        total, w = sum(self.n.values()), self.width()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(T.RAISED))
        p.drawRoundedRect(QRectF(0, 0, w, 14), 4, 4)
        f = T.Fonts.role("caption")
        p.setFont(f)
        x, fm = 0.0, QFontMetrics(f)
        for i, (k, n) in enumerate(self.n.items()):
            part = w * n / total if total else 0
            if part:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(AIM_COLORS[k]))
                p.drawRoundedRect(QRectF(x, 0, max(2.0, part - 2), 14), 3, 3)
            x += part
            p.setPen(QColor(AIM_COLORS[k]))
            words = f"{AIM_WORDS[k]} {round(100 * n / total) if total else 0}%"
            box = QRectF(0, 20, w, 22)
            p.drawText(box, (Qt.AlignLeft, Qt.AlignHCenter, Qt.AlignRight)[i] | Qt.AlignVCenter,
                       fm.elidedText(words, Qt.ElideRight, w // 3))


class Sizes(QWidget):
    """The same three, for small, medium and large flicks: where it goes wrong."""
    ROW = 24
    NAMES = (("small", "Under 8°"), ("medium", "8 to 25°"), ("large", "Over 25°"))

    def __init__(self):
        super().__init__()
        self.bins: dict = {}
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set(self, bins: dict) -> None:
        self.bins = {name: bins[k] for k, name in self.NAMES if bins[k]["n"]}
        self.setFixedHeight(max(1, self.ROW * len(self.bins)))
        self.setVisible(bool(self.bins))
        self.setAccessibleName(". ".join(f"{name}: {x['over']} past, {x['under']} short of {x['n']}" for name, x in self.bins.items()))
        self.setToolTip("\n".join(f"{name}: {x['over']} went past, {x['under']} stopped short, of {x['n']}"
                                  for name, x in self.bins.items()))
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setFont(T.Fonts.role("caption"))
        fm = p.fontMetrics()
        left, right = fm.horizontalAdvance("Over 25° ") + 8, fm.horizontalAdvance("9999 flicks") + 8
        w = self.width() - left - right
        for i, (name, x) in enumerate(self.bins.items()):
            y = i * self.ROW
            p.setPen(QColor(T.TEXT_2))
            p.drawText(QRectF(0, y, left, self.ROW), Qt.AlignLeft | Qt.AlignVCenter, name)
            p.drawText(QRectF(left + w, y, right, self.ROW), Qt.AlignRight | Qt.AlignVCenter, count(x["n"], "flick"))
            p.setPen(Qt.NoPen)
            at = float(left)
            for k, n in (("over", x["over"]), ("clean", x["n"] - x["over"] - x["under"]), ("under", x["under"])):
                part = w * n / x["n"]
                if part:
                    p.setBrush(QColor(AIM_COLORS[k]))
                    p.drawRoundedRect(QRectF(at, y + 8, max(2.0, part - 2), 8), 2, 2)
                at += part


class Trend(QWidget):
    """Flicks in one clean movement, a point for every 40 of them, oldest at the left."""
    EACH = 40

    def __init__(self):
        super().__init__()
        self.points: list[tuple[float, str]] = []
        self.setFixedHeight(150)

    def set(self, shots: list[dict]) -> None:
        some = sorted((s for s in shots if s["kind"] in AIM_COLORS), key=lambda s: (s["when"], s["t"]))
        groups = [some[i:i + self.EACH] for i in range(0, len(some), self.EACH)]
        self.points = [(sum(s["kind"] == "clean" for s in g) / len(g), when_of(g[-1]["when"]).split(",")[0])
                       for g in groups if len(g) >= self.EACH * .75]
        self.setAccessibleName("One clean movement: " + ", ".join(f"{100 * v:.0f}%" for v, _ in self.points))
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setFont(T.Fonts.role("caption"))
        left, top, w, h = 40.0, 10.0, self.width() - 56.0, self.height() - 40.0
        if len(self.points) < 2:
            p.setPen(QColor(T.MUTED))
            p.drawText(self.rect(), Qt.AlignCenter | Qt.TextWordWrap,
                       f"A line appears here after {2 * self.EACH} flicks.")
            return
        for v in (0, .5, 1):
            y = top + h * (1 - v)
            p.setPen(QPen(QColor(T.LINE), 1))
            p.drawLine(QPointF(left, y), QPointF(left + w, y))
            p.setPen(QColor(T.MUTED))
            p.drawText(QRectF(0, y - 9, left - 6, 18), Qt.AlignRight | Qt.AlignVCenter, f"{100 * v:.0f}%")
        pts = [QPointF(left + w * i / (len(self.points) - 1), top + h * (1 - v)) for i, (v, _) in enumerate(self.points)]
        p.setPen(QPen(QColor(T.GOOD), 2))
        p.drawPolyline(pts)
        p.setBrush(QColor(T.GOOD))
        for q in pts:
            p.drawEllipse(q, 3, 3)
        p.setPen(QColor(T.MUTED))
        p.drawText(QRectF(left, top + h + 8, 140, 18), Qt.AlignLeft, self.points[0][1])
        p.drawText(QRectF(left + w - 140, top + h + 8, 140, 18), Qt.AlignRight, self.points[-1][1])


class AimCard(QWidget):
    """Hip fire, or looking through a scope: what your flicks do, and what that means for your sensitivity."""
    COLORS = {"wait": T.TEXT_2, "keep": T.GOOD, "lower": T.WARN, "higher": T.WARN, "slow down": T.ACCENT_2}

    def __init__(self, title: str, scoped: bool):
        super().__init__()
        self.scoped = scoped
        out = QVBoxLayout(self)
        out.setContentsMargins(0, 0, 0, 0)
        frame, v = K.card(T.S4, T.S3)
        out.addWidget(frame)
        top = QHBoxLayout()
        top.addWidget(K.label(title, "section"), 1)
        self.n = K.label("", "caption", T.MUTED)
        top.addWidget(self.n)
        v.addLayout(top)
        self.bar = SplitBar()
        v.addWidget(self.bar)
        self.say = K.label("", "play", wrap=True)
        self.why = K.label("", "body", T.TEXT_2, wrap=True)
        self.new = K.label("", "strong", wrap=True)
        self.sizes, self.settle = Sizes(), K.label("", "caption", T.MUTED, wrap=True)
        for w in (self.say, self.why, self.new, self.sizes, self.settle):
            v.addWidget(w)
        v.addStretch()

    def set(self, shots: list[dict], c: dict, before: list[dict]) -> None:
        a = sens.advise(shots, c["dpi"], c["sens"], self.scoped, c["scope"])
        t = a["tendency"]
        self.advice = a
        self.n.setText(f"{count(t['flicks'], 'flick')}, {count(t['games'], 'video')}")
        self.bar.set(t)
        self.say.setText(a["title"])
        self.say.setStyleSheet(f"color:{self.COLORS[a['say']]};")
        self.why.setText(a["text"])
        now = c["scope"] if self.scoped else c["sens"]
        unit = "%" if self.scoped else ""
        lines = [f"From {now:g}{unit} to {a['new']:g}{unit}. Give it 200 flicks, then compare."] if a["new"] else []
        if a["say"] in ("lower", "higher") and not a["new"]:
            lines = ["Fill in your settings above to see which number to try."]
        if done := sens.compare(before, shots) if before else None:
            lines.append(f"Since your last change: {done}")
        self.new.setText("\n".join(lines))
        self.new.setVisible(bool(lines))
        self.sizes.set(t["bins"])
        self.settle.setText(f"Middle time from fastest point to shot: {1000 * t['settle']:.0f} ms" if t.get("settle") else "")
        self.settle.setVisible(bool(t.get("settle")))


class AimView(QWidget):
    def __init__(self, page: "CoachPage"):
        super().__init__()
        self.page, self.win = page, page.win
        self._filling = False
        out = QVBoxLayout(self)
        out.setContentsMargins(0, 0, 0, 0)
        self.scroll, v = _scroll()
        out.addWidget(self.scroll)

        frame, box = K.card(T.S4, T.S3)
        top = QHBoxLayout()
        top.addWidget(K.label("Your mouse settings", "section"), 1)
        self.cm = K.label("", "strong", T.TEXT_2)
        top.addWidget(self.cm)
        box.addLayout(top)
        row = QGridLayout()
        row.setHorizontalSpacing(T.S4)
        row.setVerticalSpacing(T.S1)
        self.fields: dict[str, QDoubleSpinBox] = {}
        for i, (key, name, most, step, digits, tip) in enumerate((
                ("dpi", "Mouse DPI", 32000, 50, 0, "Set in your mouse's own program"),
                ("sens", "Sensitivity", 100, .1, 2, "Overwatch: Options, Controls, Mouse"),
                ("scope", "Scoped sensitivity, %", 100, .5, 2, "Relative aim sensitivity while zoomed, for the hero you snipe with"),
                ("fov", "Field of view", 103, 1, 0, "Overwatch: Options, Video"))):
            f = QDoubleSpinBox()
            f.setRange(80 if key == "fov" else 0, most)
            f.setDecimals(digits)
            f.setSingleStep(step)
            if key != "fov":
                f.setSpecialValueText("Not set")
            f.setToolTip(tip)
            f.setAccessibleName(name)
            f.setKeyboardTracking(False)
            f.valueChanged.connect(self._typed)
            row.addWidget(K.label(name, "caption", T.TEXT_2), 0, i)
            row.addWidget(f, 1, i)
            row.setColumnStretch(i, 1)
            self.fields[key] = f
        box.addLayout(row)
        box.addWidget(K.label("When you change these in the game, change them here too. Clutch then compares your aim "
                              "before and after.", "caption", T.MUTED, wrap=True))
        v.addWidget(frame)

        pick = QHBoxLayout()
        pick.addWidget(K.label("Hero", "strong", T.TEXT_2))
        self.hero = K.Dropdown()
        self.hero.setAccessibleName("Hero")
        self.hero.currentIndexChanged.connect(lambda *_: self._filling or self.show_all())
        pick.addWidget(self.hero)
        pick.addStretch()
        v.addLayout(pick)
        self.cards = QGridLayout()
        self.cards.setSpacing(T.S3)
        self.hip, self.scoped = AimCard("Without a scope", False), AimCard("Through a scope", True)
        v.addLayout(self.cards)
        self._wide = None

        frame, box = K.card(T.S4, T.S2)
        box.addWidget(K.label("One clean movement, over time", "section"))
        self.trend = Trend()
        box.addWidget(self.trend)
        v.addWidget(frame)
        frame, box = K.card(T.S4, T.S2)
        box.addWidget(K.label("How to read this", "section"))
        for text in (HONEST, "Clutch follows how the picture turns in your videos. For each first shot after a pause, it looks at "
                     "the last movement before it: straight to where you fired, past it and back, or short of it and "
                     "then a second movement. It can't see the enemy's exact spot, so this is about how you move, not "
                     "whether you hit.",
                     "Stopping a little short and finishing with a small second movement is normal, also for very good "
                     "players. In a 2022 study experienced players aimed equally well anywhere from 20 to 80 cm for a "
                     "full turn, so there is no perfect number, and advice to change yours comes rarely on purpose.",
                     "Drills that fit: past the target, practise arriving slowly on small targets that stand still. "
                     "Second movements on long turns, practise wide flicks. Ten minutes before you play is enough."):
            box.addWidget(K.label(text, "body", T.TEXT_2, wrap=True))
        v.addWidget(frame)
        v.addStretch()
        K.no_wheel(self)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        wide = self.width() >= 820
        if wide != self._wide:
            self._wide = wide
            self.cards.removeWidget(self.hip)
            self.cards.removeWidget(self.scoped)
            self.cards.addWidget(self.hip, 0, 0)
            self.cards.addWidget(self.scoped, 0 if wide else 1, 1 if wide else 0)
            self.cards.setColumnStretch(1, 1 if wide else 0)
            self.cards.setColumnStretch(0, 1)

    def _typed(self, *_a) -> None:
        if self._filling:
            return
        c = self.win.s.setdefault("coach", {})
        for k, f in self.fields.items():
            c[k] = int(f.value()) if f.decimals() == 0 else round(f.value(), 2)
        save_settings(self.win.s)
        if c["dpi"] and c["sens"]:
            reports.set_sens(c["dpi"], c["sens"], c["scope"])
        self.show_all()

    def settings(self) -> dict:
        c = self.win.s.get("coach") or {}
        return {"dpi": c.get("dpi") or 0, "sens": c.get("sens") or 0, "scope": c.get("scope") or 0, "fov": c.get("fov") or 103}

    def show_all(self) -> None:
        c = self.settings()
        self._filling = True
        for k, f in self.fields.items():
            f.setValue(c[k])
        every = reports.shots(self.page.reports)
        fill_heroes(self.hero, (s.get("hero") for s in every))
        self._filling = False
        cm = sens.cm360(c["dpi"], c["sens"])
        self.cm.setText(f"{cm:g} cm of mouse for a full turn" if cm else "")
        if self.hero.currentIndex() > 0:
            every = [s for s in every if s["hero"] == self.hero.currentText()]
        past = reports.sens_history()
        eras: dict[int, list] = {}
        for s in every:
            eras.setdefault(reports.era(s["when"], past) if past else 0, []).append(s)
        last = len(past) - 1 if past else 0
        for w in (self.hip, self.scoped):
            w.set([s for s in eras.get(last, []) if s["scoped"] == w.scoped], c,
                  [s for s in eras.get(last - 1, []) if s["scoped"] == w.scoped])
        self.trend.set(every)


# =============================================================================== the page
class CoachPage(QWidget):
    badge_changed = Signal(object)
    watched = Signal()                   # something new for the score of your clips
    _read = Signal(int, object, object, object)

    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.setObjectName("page")
        self.reports: list[dict] = []
        self.entries: list[Entry] = []
        self._by_key: dict[str, Entry] = {}
        self._renewed: set[str] = set()        # reviews of an older version that were put in the line
        self._patterns: dict[str, dict] = {}   # hero ("" = all): what habits.py said
        self._came = GAMES                     # where Back in a review goes to
        self.problems: dict[str, str] = {}
        self._keys: dict[tuple, str] = {}
        self._reading, self.dirty, self._known = 0, True, False  # known: the videos have been read once
        self._read.connect(self._show)
        reports.tidy_up()
        self.line = Line(lambda: self.win.s, self)
        self.line.changed.connect(self._line_changed)
        self.line.done.connect(self._made)
        self.line.failed.connect(self._failed)

        v = QVBoxLayout(self)
        v.setContentsMargins(T.S5, T.S5, T.S5, T.S4)
        v.setSpacing(T.S4)
        self.head = K.PageHeader("COACH", SHORT)
        self.head.sub.setToolTip(HONEST)
        self.tabs = K.Segmented([("Games", GAMES), ("Patterns", PATTERNS), ("Aim", AIM)])
        self.tabs.changed.connect(lambda i: (self.show_games, self.show_patterns, self.show_aim)[i]())
        self.head.add(self.tabs)
        self.file_btn = self.head.add(K.button("Open a video…", self.choose, icon="folder"))
        v.addWidget(self.head)
        self.notice = K.Notice()
        v.addWidget(self.notice)
        self.views = QStackedWidget()
        v.addWidget(self.views, 1)

        games = QWidget()
        g = QVBoxLayout(games)
        g.setContentsMargins(0, 0, 0, 0)
        g.setSpacing(T.S3)
        top = QHBoxLayout()
        self.filter = K.Segmented([("Matches", "recording"), ("Clips", "clip")])
        self.filter.changed.connect(lambda *_: self._fill())
        top.addWidget(self.filter)
        top.addStretch()
        self.all_btn = K.button("", self.review_all)
        top.addWidget(self.all_btn)
        g.addLayout(top)
        self.list = Board(win.thumbs, lambda hero: hero_color(hero, win.s), self.describe)
        self.list.opened.connect(self.open)
        self.list.pressed_button.connect(self.press)
        self.panel = FocusPanel(self)
        self.heads = Heading("Matches"), Heading("Clips", lambda: self.filter.set_index(1))
        self.empty, self.start = K.EmptyState(text="Looking for your matches…"), Start(self)
        self.shelf = QStackedWidget()
        for w in (self.empty, self.list):
            self.shelf.addWidget(w)
        g.addWidget(self.shelf, 1)
        g.addWidget(K.label(HONEST, "caption", T.MUTED, wrap=True))
        self.view = ReviewView(self)
        self.aim = AimView(self)
        self.habits = PatternsView(self)
        for w in (games, self.view, self.aim, self.habits):
            self.views.addWidget(w)
        self._fill()

    # ---- what's there
    def refresh(self) -> None:
        self.dirty = True
        if self.isVisible() and not self.win.gaming:
            self._start_read()

    def _start_read(self) -> None:
        self.dirty = False
        self._reading += 1
        n = self._reading
        clips = [*self.win.store.review_clips(), *self.win.store.saved_clips()]
        threading.Thread(target=self._work, args=(n, clips), name="clutch-coach", daemon=True).start()

    def _work(self, n: int, clips: list[ClipItem]) -> None:
        try:
            done = {r["key"]: r for r in reports.every()}
            out, had = [], set()
            recs = [(r, "recording") for r in sessions.list_recordings()]
            for item, kind in recs + [(c, "clip") for c in sorted(clips, key=lambda c: c.when, reverse=True)[:MOST_CLIPS]]:
                k = self._key(item.path)
                if k in had:
                    continue
                had.add(k)
                out.append(Entry(item.path, item.meta, kind, item.when.isoformat(timespec="seconds"), k, done.get(k)))
            for k, r in done.items():
                if k not in had:  # another video, or one that's gone
                    p = Path(r.get("video") or "")
                    out.append(Entry(p if r.get("video") and p.exists() else None, {}, r["kind"], r["captured_at"], k, r))
            out.sort(key=lambda e: e.when, reverse=True)
            self._read.emit(n, out, list(done.values()), patterns_in(list(done.values())))
            looks.shared().add(done.values())  # last: it writes, and the list needn't wait for that
        except RuntimeError:
            pass  # CLUTCH is closing

    def _key(self, p: Path) -> str:
        try:
            st = p.stat()
            at = (str(p), st.st_size, st.st_mtime)
            if at not in self._keys:
                self._keys[at] = reports.key(p)
            return self._keys[at]
        except OSError:
            return str(p)

    def _show(self, n: int, entries: list, found: list, patterns: dict) -> None:
        if n != self._reading:
            return
        self.entries, self.reports, self._patterns = entries, found, {"": patterns}
        self._by_key, self._known = {e.key: e for e in entries}, True
        self._renew()
        self._fill()
        if self.views.currentIndex() == AIM:
            self.aim.show_all()
        elif self.views.currentIndex() == PATTERNS:
            self.habits.show_all()

    def _renew(self) -> None:
        """Reviews made by an older coach are made again, once, your matches first. The old one stays until then."""
        c = self.win.s.get("coach") or {}
        for kind, on in (("recording", "auto_recordings"), ("clip", "auto_clips")):
            for e in self.entries:
                if e.report and e.path and (e.kind == "clip") == (kind == "clip") and c.get(on, True) \
                        and e.report.get("v", 1) < reports.VERSION and e.key not in self._renewed:
                    self._renewed.add(e.key)
                    self.line.add(e.path)

    def usual(self, but: str) -> dict:
        return reports.usual(self.reports, but)

    def entry(self, key: str) -> Optional[Entry]:
        return self._by_key.get(key)

    def patterns(self, hero: str = "") -> dict:
        if hero not in self._patterns:
            self._patterns[hero] = patterns_in(self.reports, hero)
        return self._patterns[hero]

    def describe(self, e: Entry) -> Say:
        """What a card says about this video now."""
        line = self.line
        return say(e, line.state(e.path) if e.path else "", line.stage, line.pct, line.held, self.problems.get(str(e.path), ""))

    def _fill(self) -> None:
        """Your matches, what comes back across them, and one line of clips; or all your clips."""
        self._show_all_btn()
        games, clips = ([e for e in self.entries if (e.kind == "clip") == on] for on in (False, True))
        if self.filter.value() == "clip":
            if not clips:
                self.empty.set("review", "No clips yet", "Clips show up here too. Your matches say more.")
                self.shelf.setCurrentWidget(self.empty)
                return
            blocks = [(clips, "tile")]
        elif not self._known:
            return  # still looking
        else:
            blocks = []
            if games:
                if self.panel.set(self.patterns()):
                    blocks.append(self.panel)
                blocks += [self.heads[0].set(len(games)), (games, "match")]
            else:
                self.start.say(self._press())
                blocks.append(self.start)
            if clips:
                blocks += [self.heads[1].set(len(clips), f"All {count(len(clips), 'clip')}"), (clips[:FEW_CLIPS], "line")]
        self.list.set_blocks(blocks)
        self.shelf.setCurrentWidget(self.list)

    def _press(self) -> str:
        from .gui import key_name
        key = self.win.s["general"].get("record_hotkey", "").strip()
        return f"Press {key_name(key)} in a match to record it, and again to stop." if key else \
            "Choose a key for full recordings in Settings."

    def _todo(self) -> list[Entry]:
        clips = self.filter.value() == "clip"
        return [e for e in self.entries if e.path and not e.report and not self.line.state(e.path)
                and str(e.path) not in self.problems and (e.kind == "clip") == clips]

    def _show_all_btn(self) -> None:
        n = len(self._todo())
        self.all_btn.setVisible(n > 1 or self.line.left > 1)
        self.all_btn.setText(f"Stop all {self.line.left}" if self.line.left > 1 else f"Review all {count(n, 'clip') if self.filter.value() == 'clip' else matches(n)}")

    def review_all(self) -> None:
        if self.line.left > 1:
            self.line.drop()
            return
        for e in self._todo():
            self.line.add(e.path)

    def press(self, e: Entry) -> None:
        if e.report:
            self.open(e)
        elif e.path and self.line.state(e.path):
            self.line.drop(e.path)
        elif e.path:
            self.problems.pop(str(e.path), None)
            self.line.add(e.path, first=True)

    def choose(self) -> None:
        kinds = " ".join(f"*{x}" for x in sorted(VIDEO_EXT))
        path, _ = QFileDialog.getOpenFileName(self, "Choose a video of a match", "", f"Videos ({kinds})")
        if path:
            self.show_games()
            self.problems.pop(str(Path(path)), None)
            self.line.add(Path(path), first=True)
            self.notice.show_message(f"Reviewing {Path(path).name}. It appears in the list when it's done.", "info", ms=8000)

    # ---- getting around
    def open(self, e: Entry) -> None:
        if self.views.currentIndex() != REVIEW:
            self._came = self.views.currentIndex()
        self.notice.dismiss()
        self.head.hide()
        self.views.setCurrentIndex(REVIEW)
        self.view.open(e)
        self.view.setFocus()
        self.view.setAttribute(Qt.WA_TransparentForMouseEvents)  # a double-click must not press what's there now
        QTimer.singleShot(QApplication.doubleClickInterval(), self.view,
                          lambda: self.view.setAttribute(Qt.WA_TransparentForMouseEvents, False))

    def open_moment(self, key: str, t: float) -> None:
        """From a pattern: that review, at that time."""
        if e := self.entry(key):
            self.open(e)
            self.view.jump(t, FindingCard.BEFORE)
        else:
            self.notice.show_message("That review isn't there any more.", "info", ms=6000)

    def go_back(self) -> None:
        """Out of a review, to where you opened it from."""
        self.show_patterns() if self._came == PATTERNS else self.show_games()

    def open_video(self, path: Path) -> None:
        """From another page: its review, or make one."""
        self.show_games()
        k = self._key(path)
        r = reports.load(k)
        if r:
            meta = next((e.meta for e in self.entries if e.key == k), {})
            if not self.reports:
                self.refresh()
            self.open(Entry(path, meta, r["kind"], r["captured_at"], k, r))
        else:
            self.problems.pop(str(path), None)
            self.line.add(path, first=True)

    def show_games(self) -> None:
        self.view.unload()
        self.head.show()
        self.tabs.set_index(0)
        self.views.setCurrentIndex(GAMES)
        self.list.setFocus()

    def show_patterns(self) -> None:
        self.view.unload()
        self.head.show()
        self.tabs.set_index(1)
        self.views.setCurrentIndex(PATTERNS)
        self.habits.show_all()
        self.habits.scroll.setFocus()  # the arrows scroll; Qt would choose the hero

    def show_aim(self) -> None:
        self.head.show()
        self.tabs.set_index(2)
        self.views.setCurrentIndex(AIM)
        self.aim.show_all()
        self.aim.scroll.setFocus()

    # ---- the line of videos
    def _line_changed(self) -> None:
        self.badge_changed.emit(f"{self.line.left} left" if self.line.left else "")
        if self.isVisible():
            self.list.refresh()
            self._show_all_btn()

    def _made(self, video: str, key: str) -> None:
        self.problems.pop(video, None)
        r = reports.load(key)
        if r and r["kind"] == "clip":
            looks.shared().add([r])
        self.watched.emit()
        if self.isVisible() and not self.win.gaming:
            if r and r["kind"] != "clip" and self.views.currentIndex() == GAMES:
                e = Entry(Path(video), {}, r["kind"], r["captured_at"], key, r)
                self.notice.show_message("Your match is reviewed.", "good", ("Open it", lambda: self.open(e)))
        self.refresh()

    def _failed(self, video: str, why: str) -> None:
        self.problems[video] = why
        if self.isVisible() and not any(e.path and str(e.path) == video for e in self.entries):
            self.notice.show_message(f"{Path(video).name}: {why}", "error")

    # ---- what the window tells the page
    def on_event(self, kind: str, d: dict) -> None:
        c = self.win.s.get("coach") or {}
        if kind == "recording" and d.get("path") and c.get("auto_recordings", True):
            self.line.add(d["path"], first=True)
        elif kind == "clip" and d.get("path") and c.get("auto_clips", True):
            self.line.add(d["path"], wait=SETTLE)
        if kind in ("recording", "clip"):
            self.refresh()

    def set_gaming(self, on: bool) -> None:
        self.line.set_gaming(on)
        if on:
            self.view.unload()
            self.list.release()
        else:
            self.load_current()

    def load_current(self) -> None:
        if not self.isVisible() or self.win.gaming:
            return
        if self.dirty:
            self._start_read()
        self.view.load()

    def unload(self) -> None:
        self.view.unload()

    def shutdown(self) -> None:
        self._reading += 1
        self.line.shutdown()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.dirty = True
        self.load_current()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.unload()
