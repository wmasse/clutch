"""STATS page: lifetime numbers, a 14-day activity chart and your top heroes."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from . import theme as T
from .widgets import hero_color, lbl


class StatTile(QFrame):
    def __init__(self, label: str, color: str = T.ACCENT):
        super().__init__()
        self.setObjectName("card")
        self.setMinimumHeight(104)
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(2)
        self.num = lbl("0", font=T.Fonts.disp(40))
        self.num.setStyleSheet(f"color:{color};")
        v.addWidget(self.num)
        self.cap = lbl(label.upper(), "muted")
        self.cap.setStyleSheet(f"color:{T.MUTED}; font-size:11px; letter-spacing:1px;")
        v.addWidget(self.cap)
        self.sub = lbl("", "muted")
        v.addWidget(self.sub)

    def set(self, value: str, sub: str = "") -> None:
        self.num.setText(value)
        self.sub.setText(sub)
        self.sub.setVisible(bool(sub))


class DayChart(QWidget):
    """Bars per day: clips captured (orange) with kills as a thin line of dots above."""

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(190)
        self.clips: list[tuple] = []
        self.kills: list[tuple] = []

    def set(self, clips, kills) -> None:
        self.clips, self.kills = clips, kills
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(8, 10, -8, -26)
        n = max(1, len(self.clips))
        top = max([c for _, c in self.clips] + [1])
        ktop = max([k for _, k in self.kills] + [1])
        slot = r.width() / n
        bw = min(26.0, slot * 0.55)
        p.setPen(QColor(T.LINE))
        p.drawLine(r.bottomLeft(), r.bottomRight())
        small = QFont(T.Fonts.body, 8)
        # kills: a trend line across the days, behind the clip bars
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QPen
        pts = [QPointF(r.left() + slot * (i + 0.5), r.bottom() - (k / ktop) * (r.height() - 18))
               for i, (_, k) in enumerate(self.kills)]
        if any(k for _, k in self.kills):
            c2 = QColor(T.ACCENT_2)
            c2.setAlpha(150)
            p.setPen(QPen(c2, 2))
            for a, b in zip(pts, pts[1:]):
                p.drawLine(a, b)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(T.ACCENT_2))
            for pt, (_, k) in zip(pts, self.kills):
                if k:
                    p.drawEllipse(pt, 3.5, 3.5)
        for i, (day, c) in enumerate(self.clips):
            cx = r.left() + slot * (i + 0.5)
            h = (c / top) * (r.height() - 18)
            p.setPen(Qt.NoPen)
            bar = QColor(T.ACCENT)
            bar.setAlpha(215)
            p.setBrush(bar if c else QColor(T.RAISED))
            p.drawRoundedRect(QRectF(cx - bw / 2, r.bottom() - max(h, 3), bw, max(h, 3)), 3, 3)
            if c:
                p.setPen(QColor(T.TEXT))
                p.setFont(small)
                p.drawText(QRectF(cx - 20, r.bottom() - h - 16, 40, 14), Qt.AlignCenter, str(c))
            if i % 2 == (len(self.clips) - 1) % 2:  # label every other day, always today
                p.setPen(QColor(T.MUTED))
                p.setFont(small)
                txt = "Today" if i == len(self.clips) - 1 else day.strftime("%b %d")
                p.drawText(QRectF(cx - 30, r.bottom() + 6, 60, 16), Qt.AlignCenter, txt)


class HeroBars(QWidget):
    def __init__(self, settings: dict):
        super().__init__()
        self.s = settings
        self.rows: list[tuple[str, int]] = []
        self.setMinimumHeight(60)

    def set(self, rows) -> None:
        self.rows = rows
        self.setMinimumHeight(max(60, 30 * len(rows) + 10))
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.rows:
            p.setPen(QColor(T.MUTED))
            p.drawText(self.rect(), Qt.AlignCenter, "Play a few matches and your heroes show up here.")
            return
        top = max(v for _, v in self.rows)
        name_w, num_w = 130, 50
        bar_w = self.width() - name_w - num_w - 16
        for i, (hero, v) in enumerate(self.rows):
            y = 6 + i * 30
            p.setPen(QColor(T.TEXT))
            p.setFont(T.Fonts.disp(14))
            p.drawText(QRectF(0, y, name_w, 22), Qt.AlignLeft | Qt.AlignVCenter, hero.upper())
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(T.RAISED))
            p.drawRoundedRect(QRectF(name_w, y + 5, bar_w, 12), 6, 6)
            p.setBrush(QColor(hero_color(hero, self.s)))
            p.drawRoundedRect(QRectF(name_w, y + 5, max(12.0, bar_w * v / top), 12), 6, 6)
            p.setPen(QColor(T.MUTED))
            p.setFont(QFont(T.Fonts.body, 10))
            p.drawText(QRectF(name_w + bar_w + 8, y, num_w, 22), Qt.AlignLeft | Qt.AlignVCenter, str(v))


class StatsPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.setObjectName("page")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        body = QWidget()
        body.setObjectName("page")
        scroll.setWidget(body)
        v = QVBoxLayout(body)
        v.setContentsMargins(28, 24, 28, 24)
        v.setSpacing(16)
        head = QVBoxLayout()
        head.setSpacing(2)
        head.addWidget(lbl("STATS", "h1"))
        self.since = lbl("", "muted")
        head.addWidget(self.since)
        v.addLayout(head)

        grid = QGridLayout()
        grid.setSpacing(12)
        self.t_kills = StatTile("Kills tracked", T.TEXT)
        self.t_hs = StatTile("Lethal headshots", T.DANGER)
        self.t_clips = StatTile("Clips captured", T.ACCENT)
        self.t_keep = StatTile("Keep rate", T.GOOD)
        self.t_best = StatTile("Best combo", T.ACCENT_2)
        self.t_lib = StatTile("Clips in library", T.TEXT)
        for i, t in enumerate((self.t_kills, self.t_hs, self.t_clips, self.t_keep, self.t_best, self.t_lib)):
            grid.addWidget(t, i // 3, i % 3)
        v.addLayout(grid)

        for title, attr, widget in (("LAST 14 DAYS", "chart", DayChart()),
                                    ("TOP HEROES BY KILLS", "bars", HeroBars(win.s))):
            card = QFrame()
            card.setObjectName("card")
            cv = QVBoxLayout(card)
            cv.setContentsMargins(18, 14, 18, 14)
            row = QHBoxLayout()
            row.addWidget(lbl(title, "h2"))
            row.addStretch()
            if attr == "chart":
                row.addWidget(lbl("■ clips    ● kills", "muted"))
            cv.addLayout(row)
            cv.addWidget(widget)
            setattr(self, attr, widget)
            v.addWidget(card)
        v.addStretch()

    def showEvent(self, e) -> None:
        self.refresh()
        super().showEvent(e)

    def refresh(self) -> None:
        st = self.win.stats
        from datetime import date
        try:
            since = date.fromisoformat(st.d["since"]).strftime("%b %d, %Y")
        except ValueError:
            since = st.d["since"]
        self.since.setText(f"Everything CLUTCH has seen since {since}.")
        k, hs = st.total("kills"), st.total("headshots")
        self.t_kills.set(f"{k:,}", f"{st.last_days('kills', 1)[0][1]} today")
        rate = st.hs_rate()
        self.t_hs.set(f"{hs:,}", f"{rate:.0%} of kills" if rate is not None else "")
        self.t_clips.set(f"{st.total('clips'):,}", f"{st.last_days('clips', 1)[0][1]} today")
        kr = st.keep_rate()
        self.t_keep.set(f"{kr:.0%}" if kr is not None else "–",
                        f"{st.total('kept')} kept · {st.total('deleted')} binned" if kr is not None else "Nothing reviewed yet")
        b = st.d.get("best") or {}
        if b.get("kills"):
            self.t_best.set(f"{b['kills']}K", f"{b.get('hero', '')} · {b.get('headshots', 0)} lethal HS · "
                                               f"{b.get('when', '')[:10]}")
        else:
            self.t_best.set("–", "Your first multi-kill lands here")
        counts = self.win.store.hero_counts()
        top = max(counts.items(), key=lambda kv: kv[1]) if counts else None
        self.t_lib.set(f"{sum(counts.values()):,}", f"Most: {top[0]} ({top[1]})" if top else "")
        self.chart.set(st.last_days("clips", 14), st.last_days("kills", 14))
        self.bars.set(st.top_heroes("kills", 8))
