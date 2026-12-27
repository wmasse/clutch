"""The Rank page: your clip rank, one per role, and the plays behind it. The sums are in rank.py."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QHBoxLayout, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from . import rank as R
from . import theme as T
from .controls import Elided, PageHeader, card, label
from .heroes import role_of

COLORS = {"Bronze": "#C98450", "Silver": "#B9C3D0", "Gold": "#F2C14E", "Platinum": "#6FD6C8", "Diamond": "#8FB4FF",
          "Master": "#C58CFF", "Grandmaster": "#FF7FB5", "Champion": T.ACCENT}
ROLES = ("Tank", "Damage", "Support")
HOW = (f"Every clip with 2 or more kills gets a score: how many kills, how close together, and how many were headshots "
       f"for that hero. Ultimate kills count half. Your rank is the best third of your last {R.LAST} kept clips, so an "
       "ordinary clip hardly hurts and keeping more of them doesn't raise it. A clip you delete later still counts.",
       "Your rank in Overwatch isn't used. The scale you're compared with is built in and modelled on an average player. "
       "It isn't made from other players' clips, so read it as a yardstick, not a leaderboard. Nothing is sent anywhere.")


def color(sr: int | None) -> str:
    return COLORS[R.tier(sr)[0]] if sr is not None else T.CONTROL


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def about(p: R.Play) -> str:
    bits = [f"{plural(p.kills, 'kill')} in {p.seconds:.1f} s"]
    if p.headshots:
        bits.append(plural(p.headshots, "headshot"))
    if p.ult_kills:
        bits.append(f"{p.ult_kills} with ultimate")
    try:
        d = datetime.fromisoformat(p.at)
        bits.append(f"{d:%b} {d.day}")
    except ValueError:
        pass
    return "  ·  ".join(bits)


class Badge(QWidget):
    """A six-sided badge in the tier's colour, with the division in it. None: no rank yet."""

    def __init__(self, px: int, sr: int | None = None):
        super().__init__()
        self.sr = sr
        self.setFixedSize(px, px)

    def set(self, sr: int | None) -> None:
        self.sr = sr
        self.setAccessibleName(R.name(sr) if sr is not None else "No rank yet")
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        px = self.width()
        c, edge = QColor(color(self.sr)), max(1.5, px / 22)

        def shape(r: float) -> QPolygonF:
            m = px / 2
            return QPolygonF([QPointF(m + x * r, m + y * r) for x, y in
                              ((0, -1), (.87, -.5), (.87, .5), (0, 1), (-.87, .5), (-.87, -.5))])
        fill = QColor(c)
        fill.setAlpha(45)
        p.setPen(QPen(c, edge, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(fill)
        p.drawPolygon(shape(px / 2 - edge))
        f = T.Fonts.role("hero_num")
        f.setPixelSize(round(px * .46))
        # Centred by what you see: a font's line has room for tails below, and these digits lean to the right.
        digit = QPainterPath()
        digit.setFillRule(Qt.WindingFill)  # the strokes of the 4 cross each other
        digit.addText(0, 0, f, str(R.tier(self.sr)[1]) if self.sr is not None else "?")
        p.translate(QPointF(px / 2, px / 2) - digit.boundingRect().center())
        p.fillPath(digit, c if self.sr is not None else QColor(T.MUTED))


class Bar(QWidget):
    """How far along you are: to the next division, or through your placements."""

    def __init__(self):
        super().__init__()
        self.part, self.color = 0.0, T.CONTROL
        self.setFixedHeight(8)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set(self, part: float, color: str) -> None:
        self.part, self.color = min(1.0, max(0.0, part)), color
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(T.RAISED))
        p.drawRoundedRect(QRectF(self.rect()), 4, 4)
        if self.part:
            p.setBrush(QColor(self.color))
            p.drawRoundedRect(QRectF(0, 0, max(8.0, self.width() * self.part), 8), 4, 4)


class PlayRow(QWidget):
    def __init__(self, p: R.Play):
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 2, 0, 2)
        h.setSpacing(T.S3)
        h.addWidget(Badge(34, p.sr))
        words = QVBoxLayout()
        words.setSpacing(0)
        words.addWidget(Elided(p.hero, "strong"))
        sub = Elided(about(p), "caption")
        sub.setStyleSheet(f"color:{T.TEXT_2};")
        words.addWidget(sub)
        h.addLayout(words, 1)
        right = QVBoxLayout()
        right.setSpacing(0)
        beats = f"Harder than {min(99, int(100 * p.beats))}% of plays"
        for text, role, c in ((R.name(p.sr), "strong", color(p.sr)), (beats, "caption", T.MUTED)):
            w = label(text, role, c)
            w.setAlignment(Qt.AlignRight)
            right.addWidget(w)
        h.addLayout(right)
        self.setAccessibleName(f"{p.hero}, {about(p)}: {R.name(p.sr)}. {beats}")


class RankPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.setObjectName("page")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)
        back = QWidget()
        back.setObjectName("page")
        self.scroll.setWidget(back)
        v = QVBoxLayout(back)
        v.setContentsMargins(T.MARGIN, T.MARGIN, T.MARGIN, T.MARGIN)
        v.setSpacing(T.S3)
        v.addWidget(PageHeader("RANK", "How hard your best clips are. Your rank in Overwatch plays no part in it."))
        v.addSpacing(T.S1)

        frame, cv = card(T.S5)
        row = QHBoxLayout()
        row.setSpacing(T.S5)
        self.badge = Badge(112)
        row.addWidget(self.badge)
        words = QVBoxLayout()
        words.setSpacing(T.S1)
        words.addStretch()
        self.name = label("", "hero_num")
        self.sub = label("", "body", T.TEXT_2, wrap=True)
        self.bar = Bar()
        self.next = label("", "caption", T.MUTED, wrap=True)
        for w in (self.name, self.sub):
            words.addWidget(w)
        words.addSpacing(T.S2)
        for w in (self.bar, self.next):
            words.addWidget(w)
        words.addStretch()
        row.addLayout(words, 1)
        cv.addLayout(row)
        v.addWidget(frame)

        row = QHBoxLayout()
        row.setSpacing(T.S3)
        self.roles = {}
        for role in ROLES:
            frame, cv = card(T.S4)
            line = QHBoxLayout()
            line.setSpacing(T.S3)
            badge = Badge(48)
            line.addWidget(badge)
            words = QVBoxLayout()
            words.setSpacing(0)
            top = Elided(role, "strong")
            top.setStyleSheet(f"color:{T.TEXT_2};")
            words.addWidget(top)
            name, sub = Elided("", "play"), Elided("", "caption")
            sub.setStyleSheet(f"color:{T.MUTED};")
            words.addWidget(name)
            words.addWidget(sub)
            line.addLayout(words, 1)
            cv.addLayout(line)
            row.addWidget(frame, 1)
            self.roles[role] = badge, name, sub
        v.addLayout(row)

        self.lists = {}
        for key, title in (("counted", "Clips your rank comes from"), ("other", "Your other recent clips")):
            frame, cv = card(gap=T.S1)
            cv.addWidget(label(title, "section"))
            rows = QVBoxLayout()
            rows.setSpacing(0)
            cv.addLayout(rows)
            self.lists[key] = frame, rows
            v.addWidget(frame)

        frame, cv = card(gap=T.S2)
        cv.addWidget(label("How it works", "section"))
        for text in HOW:
            cv.addWidget(label(text, "body", T.TEXT_2, wrap=True))
        v.addWidget(frame)
        v.addStretch()

    def showEvent(self, e) -> None:
        self.refresh()
        super().showEvent(e)

    def refresh(self) -> None:
        self.win.read_plays()
        plays, extra = self.win.stats.plays(), self.win.s["heroes"].get("extra")
        r = R.rank(plays)
        self.badge.set(r.sr)
        if r.sr is None:
            self.name.setText("Not placed yet")
            self.sub.setText(f"Keep {plural(r.to_place, 'more clip')} with 2 or more kills to get your first rank.")
            self.bar.set(len(r.plays) / R.PLACEMENTS, T.ACCENT)
            self.next.setText(f"{len(r.plays)} of {R.PLACEMENTS} placement clips")
        else:
            self.name.setText(R.name(r.sr))
            self.sub.setText(f"{r.sr:,} SR, from the best {len(r.counted)} of your last {plural(len(r.plays), 'clip')}")
            goal = R.LOWEST + 100 * (R.steps(r.sr) + 1)
            top = goal >= R.HIGHEST
            self.bar.set(1.0 if top else (r.sr - goal + 100) / 100, color(r.sr))
            self.next.setText("The highest rank there is" if top else f"{goal - r.sr} SR to {R.name(goal)}")
        self.name.setStyleSheet(f"color:{color(r.sr) if r.sr is not None else T.TEXT};")
        for role, (badge, name, sub) in self.roles.items():
            mine = R.rank(p for p in plays if role_of(p.hero, extra) == role)
            badge.set(mine.sr)
            name.setText("Not placed" if mine.sr is None else R.name(mine.sr))
            sub.setText(f"{len(mine.plays)} of {R.PLACEMENTS} clips" if mine.sr is None else
                        f"{mine.sr:,} SR, {plural(len(mine.plays), 'clip')}")
        rest = [p for p in r.plays if p not in r.counted]
        for key, rows in (("counted", r.counted), ("other", rest)):
            frame, box = self.lists[key]
            while box.count():
                box.takeAt(0).widget().deleteLater()
            for p in rows:
                box.addWidget(PlayRow(p))
            frame.setVisible(bool(rows))
