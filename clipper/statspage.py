"""The Stats page: lifetime figures, the last 14 days and your top heroes. Never on screen during a game."""
from __future__ import annotations

from datetime import date, datetime

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QScrollArea, QSizePolicy, QToolTip, QVBoxLayout, QWidget

from . import theme as T
from .controls import Elided, PageHeader, card, label
from .widgets import hero_color

BESIDE = 1240        # from this width your heroes go beside the tiles instead of under the chart
TWO_COLUMNS = 700    # under this the tiles go two across
FROM_NOW = "Counted from now on"


def plural(n: int, word: str) -> str:
    return f"{n:,} {word}" if n == 1 else f"{n:,} {word}s"


def kills_per_death(stats) -> float | None:
    """Only days after the first one with a death: that day may hold kills from before CLUTCH counted deaths."""
    days = stats.d["days"]
    first = min((d for d, v in days.items() if v.get("deaths")), default=None)
    if first is None:
        return None
    after = [v for d, v in days.items() if d > first]
    deaths = sum(v.get("deaths", 0) for v in after)
    return sum(v.get("kills", 0) for v in after) / deaths if deaths else None


def day_of(when: str) -> str:
    try:
        d = datetime.fromisoformat(when)
        return f"{d:%b} {d.day}, {d.year}"
    except (TypeError, ValueError):
        return ""


class StatTile(QWidget):
    """A figure with its name above and one quiet line below. As tall as its text."""

    def __init__(self, name: str, color: str = T.TEXT):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        frame, v = card(T.S4, T.S1)
        outer.addWidget(frame)
        self.name = Elided(name, "strong")
        self.name.setStyleSheet(f"color:{T.TEXT_2};")
        self.num = label("0", "stat", color)
        self.sub = Elided(" ", "caption")
        self.sub.setStyleSheet(f"color:{T.MUTED};")
        for w in (self.name, self.num, self.sub):
            v.addWidget(w)

    def set(self, value: str, sub: str = "") -> None:
        self.num.setText(value)
        self.sub.setText(sub or " ")  # keeps its line, so tiles in a row stay level
        self.setAccessibleName(f"{self.name.text()}: {value}. {sub}")


class DayChart(QWidget):
    """Clips and kills per day: two charts over one row of dates, each with its own scale."""
    TITLE, VALUE, GAP, DATES = 20, 18, 16, 22  # heights
    PLOT, PLOT_MOST = 84, 190

    def __init__(self):
        super().__init__()
        self.clips: list[tuple] = []
        self.kills: list[tuple] = []
        self._hover = -1
        self.plot = 0
        self.setMouseTracking(True)
        self.use_height(0)

    def use_height(self, room: int) -> None:
        """Taller bars if there's room to spare."""
        around = 2 * (self.TITLE + self.VALUE) + self.GAP + self.DATES
        plot = max(self.PLOT, min(self.PLOT_MOST, (room - around) // 2))
        if plot != self.plot:
            self.plot = plot
            self.setFixedHeight(around + 2 * plot)

    def set(self, clips, kills) -> None:
        self.clips, self.kills = clips, kills
        self.setAccessibleName("Last 14 days: " + ", ".join(
            f"{d:%b %d} {plural(c, 'clip')} {plural(k, 'kill')}" for (d, c), (_, k) in zip(clips, kills)))
        self.update()

    def day_at(self, x: float) -> int:
        n = len(self.clips)
        return int(x * n / max(1, self.width())) if n and 0 <= x < self.width() else -1

    def tip(self, i: int) -> str:
        day, clips = self.clips[i]
        when = "Today" if i == len(self.clips) - 1 else f"{day:%a %b} {day.day}"
        return f"{when}: {plural(clips, 'clip')}, {plural(self.kills[i][1], 'kill')}"

    def mouseMoveEvent(self, e) -> None:
        i = self.day_at(e.position().x())
        if i != self._hover:
            self._hover = i
            self.update()
            if i >= 0:
                QToolTip.showText(e.globalPosition().toPoint(), self.tip(i), self)

    def leaveEvent(self, _e) -> None:
        self._hover = -1
        self.update()

    def paintEvent(self, _e) -> None:
        if not self.clips:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        slot = self.width() / len(self.clips)
        if self._hover >= 0:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(T.RAISED))
            p.drawRoundedRect(QRectF(self._hover * slot, self.TITLE, slot, self.height() - self.TITLE), 4, 4)
        y = 0
        for name, rows in (("Clips", self.clips), ("Kills", self.kills)):
            p.setFont(T.Fonts.role("strong"))
            p.setPen(QColor(T.TEXT_2))
            p.drawText(QRectF(0, y, self.width(), self.TITLE), Qt.AlignLeft | Qt.AlignVCenter, name)
            y += self.TITLE + self.VALUE
            self._bars(p, y, slot, rows)
            y += self.plot + self.GAP
        y -= self.GAP
        p.setFont(T.Fonts.role("caption"))
        last = len(self.clips) - 1
        every = max(1, -(-p.fontMetrics().horizontalAdvance("Dec 88  ") // int(max(1, slot))))
        for i, (day, _) in enumerate(self.clips):
            if (last - i) % every:  # as many dates as fit, always today
                continue
            p.setPen(QColor(T.TEXT if i == last else T.MUTED))
            p.drawText(QRectF(i * slot - 30, y + 4, slot + 60, self.DATES - 4), Qt.AlignCenter,
                       "Today" if i == last else f"{day:%b} {day.day}")

    def _bars(self, p: QPainter, top: int, slot: float, rows) -> None:
        most = max([v for _, v in rows] + [1])
        base, bw, last = top + self.plot, min(48.0, slot * 0.6), len(rows) - 1
        p.setFont(T.Fonts.role("caption"))
        for i, (_, v) in enumerate(rows):
            x = i * slot + (slot - bw) / 2
            if v:
                h = max(3.0, v / most * self.plot)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(T.ACCENT if i == last else T.CONTROL))
                p.drawRoundedRect(QRectF(x, base - h, bw, h), 3, 3)
                p.setPen(QColor(T.TEXT if i in (last, self._hover) else T.TEXT_2))
                p.drawText(QRectF(i * slot - 10, base - h - 17, slot + 20, 16), Qt.AlignCenter, f"{v:,}")
        p.fillRect(QRectF(0, base, self.width(), 1), QColor(T.LINE))


class HeroBars(QWidget):
    """Kills per hero. The dot is the hero's role."""
    ROW = 30

    def __init__(self, settings: dict):
        super().__init__()
        self.s = settings
        self.rows: list[tuple[str, int]] = []

    def set(self, rows) -> None:
        self.rows = rows
        self.setFixedHeight(max(1, self.ROW * len(rows)))
        self.setAccessibleName(", ".join(f"{h}: {plural(v, 'kill')}" for h, v in rows))
        self.update()

    def paintEvent(self, _e) -> None:
        if not self.rows:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setFont(T.Fonts.role("body"))
        fm = p.fontMetrics()
        name_w = min(160, max(fm.horizontalAdvance(h) for h, _ in self.rows) + 2)
        num_w = max(fm.horizontalAdvance(f"{v:,}") for _, v in self.rows) + 8
        left = 20 + name_w + T.S3
        room, top = max(10, self.width() - left - num_w), self.rows[0][1]
        for i, (hero, v) in enumerate(self.rows):
            y, h = i * self.ROW, self.ROW
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(hero_color(hero, self.s)))
            p.drawEllipse(QRectF(2, y + h / 2 - 4, 8, 8))
            p.setPen(QColor(T.TEXT))
            p.drawText(QRectF(20, y, name_w, h), Qt.AlignLeft | Qt.AlignVCenter,
                       fm.elidedText(hero, Qt.ElideRight, name_w))
            w = max(4.0, room * v / top)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(T.CONTROL))
            p.drawRoundedRect(QRectF(left, y + h / 2 - 6, w, 12), 3, 3)
            p.setPen(QColor(T.TEXT_2))
            p.drawText(QRectF(left + w + 8, y, num_w, h), Qt.AlignLeft | Qt.AlignVCenter, f"{v:,}")


class StatsPage(QWidget):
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
        v = self.v = QVBoxLayout(back)
        v.setContentsMargins(T.MARGIN, T.MARGIN, T.MARGIN, T.MARGIN)
        v.setSpacing(T.S3)
        bar = self.scroll.verticalScrollBar()  # it takes its room from the margin, so the cards stay put
        bar.rangeChanged.connect(lambda _low, high: v.setContentsMargins(
            T.MARGIN, T.MARGIN, T.MARGIN - (bar.sizeHint().width() if high else 0), T.MARGIN))
        self.head = PageHeader("STATS", " ")
        v.addWidget(self.head)
        v.addSpacing(T.S1)

        self.grid = QGridLayout()
        self.grid.setSpacing(T.S3)
        self.t_kills = StatTile("Kills")
        self.t_hs = StatTile("Headshot kills")
        self.t_clips = StatTile("Clips captured", T.ACCENT)
        self.t_best = StatTile("Best combo")
        self.t_life = StatTile("Best life")
        self.t_ult = StatTile("Ultimate kills")
        self.t_deaths = StatTile("Deaths")
        self.t_keep = StatTile("Keep rate")
        self.t_lib = StatTile("Clips in library")
        self.tiles = (self.t_kills, self.t_hs, self.t_clips, self.t_best, self.t_life, self.t_ult, self.t_deaths,
                      self.t_keep, self.t_lib)
        self.columns = 0
        self._place(3)
        self.top = QHBoxLayout()
        self.top.setSpacing(T.S3)
        self.top.addLayout(self.grid, 5)
        v.addLayout(self.top)
        self.beside = False

        for title, attr, widget, none in (
                ("Last 14 days", "chart", DayChart(), "Nothing in the last 14 days. Clips and kills show up here "
                                                      "after you play."),
                ("Top heroes by kills", "bars", HeroBars(win.s), "Play a few matches and your heroes show up here.")):
            frame, cv = card()
            cv.addWidget(label(title, "section"))
            cv.addWidget(widget)
            empty = label(none, "body", T.TEXT_2, wrap=True)
            cv.addWidget(empty)
            setattr(self, attr, widget)
            cv.addStretch()
            setattr(self, attr + "_card", frame)
            setattr(self, f"no_{attr}", empty)
            v.addWidget(frame)
        v.addStretch()

    def _place(self, columns: int) -> None:
        if columns == self.columns:
            return
        for t in self.tiles:
            self.grid.removeWidget(t)
        for i, t in enumerate(self.tiles):
            self.grid.addWidget(t, i // columns, i % columns)
        for c in range(3):
            self.grid.setColumnStretch(c, 1 if c < columns else 0)
        self.columns = columns

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._place(2 if self.width() < TWO_COLUMNS else 3)
        beside = self.width() >= BESIDE
        if beside != self.beside:
            self.beside = beside
            (self.v if beside else self.top).removeWidget(self.bars_card)
            if beside:
                self.top.addWidget(self.bars_card, 2)
            else:
                self.v.insertWidget(self.v.count() - 1, self.bars_card)
        self._fit_chart()

    def _fit_chart(self) -> None:
        """With the heroes out of the way, the chart gets the height that's left."""
        above = self.head.sizeHint().height() + max(self.grid.sizeHint().height(), self.bars_card.sizeHint().height())
        words = self.chart_card.sizeHint().height() - self.chart.height()
        self.chart.use_height(self.height() - 2 * T.MARGIN - T.S1 - 3 * T.S3 - above - words if self.beside else 0)

    def showEvent(self, e) -> None:
        self.refresh()
        super().showEvent(e)

    def refresh(self) -> None:
        st = self.win.stats
        try:
            d = date.fromisoformat(st.d["since"])
            since = f"{d:%b} {d.day}, {d.year}"
        except (TypeError, ValueError):
            since = st.d["since"]
        self.head.set_sub(f"Everything CLUTCH has seen since {since}")
        today = lambda field: f"{st.last_days(field, 1)[0][1]:,} today"  # noqa: E731
        self.t_kills.set(f"{st.total('kills'):,}", today("kills"))
        rate = st.hs_rate()
        self.t_hs.set(f"{st.total('headshots'):,}", f"{rate:.0%} of kills" if rate is not None else "")
        self.t_clips.set(f"{st.total('clips'):,}", today("clips"))
        kr = st.keep_rate()
        self.t_keep.set("–" if kr is None else f"{kr:.0%}", "Nothing reviewed yet" if kr is None else
                        f"{st.total('kept'):,} kept, {st.total('deleted'):,} deleted")

        b = st.d.get("best") or {}
        if b.get("kills"):
            hs = b.get("headshots", 0)
            self.t_best.set(plural(b["kills"], "kill"), " · ".join(x for x in (
                b.get("hero", ""), plural(hs, "headshot") if hs else "", day_of(b.get("when", ""))) if x))
        else:
            self.t_best.set("–", "Your first multi-kill lands here")

        # these three are newer than the rest: nothing yet means not counted yet, not zero
        b = st.d.get("best_life") or {}
        if b.get("kills"):
            self.t_life.set(plural(b["kills"], "kill"),
                            " · ".join(x for x in (b.get("hero", ""), day_of(b.get("when", ""))) if x))
        else:
            self.t_life.set("–", FROM_NOW)
        n = st.total("ult_kills")
        self.t_ult.set(f"{n:,}" if n else "–", today("ult_kills") if n else FROM_NOW)
        n = st.total("deaths")
        ratio = kills_per_death(st)
        self.t_deaths.set(f"{n:,}" if n else "–", FROM_NOW if not n else "Kills per death: from your next day on"
                          if ratio is None else f"{ratio:.1f} kills per death")

        counts = self.win.store.hero_counts()
        top = max(counts.items(), key=lambda kv: kv[1]) if counts else None
        self.t_lib.set(f"{sum(counts.values()):,}", f"Most: {top[0]} ({top[1]:,})" if top else "")
        clips, kills = st.last_days("clips", 14), st.last_days("kills", 14)
        heroes = st.top_heroes("kills", 8)
        self.chart.set(clips, kills)
        self.bars.set(heroes)
        for w, none, some in ((self.chart, self.no_chart, any(n for _, n in clips + kills)),
                              (self.bars, self.no_bars, bool(heroes))):
            w.setVisible(some)
            none.setVisible(not some)
        self._fit_chart()
