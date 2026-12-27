"""The Rank page: your clip rank, one per role, and the plays behind it. The sums are in rank.py."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QDialog, QHBoxLayout, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from . import looks
from . import rank as R
from . import theme as T
from .controls import Elided, PageHeader, Segmented, button, card, confirm, label
from .heroes import role_of
from .widgets import Player

COLORS = {"Bronze": "#C98450", "Silver": "#B9C3D0", "Gold": "#F2C14E", "Platinum": "#6FD6C8", "Diamond": "#8FB4FF",
          "Master": "#C58CFF", "Grandmaster": "#FF7FB5", "Champion": T.ACCENT}
ROLES = ("Tank", "Damage", "Support")
HOW = ("Kills count most, and each one more than the last. Being outnumbered, headshots, opening the fight, speed, low "
       "health and big flicks add to it. Kills with your ultimate, and tidying up when your team is already ahead, count "
       "for less.",
       "The number of kills, headshots and the speed are known at once. The rest is there once the coach has watched the "
       "clip. It also leaves out bots, the Practice Range, a Play of the Match that repeats a clip, and kills from a kill cam.",
       f"Your rank is the best third of your last {R.LAST} kept clips, so an ordinary clip hardly hurts and keeping more "
       "of them doesn't raise it. A clip you delete later still counts.",
       "Your rank in Overwatch isn't used. The plays you're compared with are modelled on an average player, not other "
       "players' clips, so read it as a yardstick, not a leaderboard. Nothing is sent anywhere.")


def color(sr: int | None) -> str:
    return COLORS[R.tier(sr)[0]] if sr is not None else T.CONTROL


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def day(p: R.Play) -> str:
    try:
        d = datetime.fromisoformat(p.at)
        return f"{d:%b} {d.day}"
    except ValueError:
        return ""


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


class PlayRow(QPushButton):
    """A play: what it is, why it's good or not, and how it compares. Click to see it."""

    def __init__(self, p: R.Play, open_it=None, why: str = ""):
        super().__init__()
        self.setObjectName("playrow")
        self.setStyleSheet(f"QPushButton#playrow{{background:transparent;border:none;border-radius:{T.R_CONTROL}px;}}"
                           + (f"QPushButton#playrow:hover{{background:{T.HOVER};}}"
                              f"QPushButton#playrow:focus{{border:1px solid {T.ACCENT};}}" if open_it else ""))
        if open_it:
            self.setCursor(Qt.PointingHandCursor)
            self.setToolTip("Open this clip in the Library")
            self.clicked.connect(lambda: open_it(p))
        else:
            self.setFocusPolicy(Qt.NoFocus)
            self.setAttribute(Qt.WA_TransparentForMouseEvents)
        h = QHBoxLayout(self)
        h.setContentsMargins(T.S2, T.S2, T.S2, T.S2)
        h.setSpacing(T.S3)
        if not why:
            h.addWidget(Badge(34, p.sr))
        good, bad = p.reasons
        words = QVBoxLayout()
        words.setSpacing(0)
        words.addWidget(Elided(p.hero, "strong"))
        line = "  ·  ".join(good)
        if bad and not why:
            line += "  ·  but " + ", ".join(bad)
        sub = Elided(line, "caption")
        sub.setStyleSheet(f"color:{T.TEXT_2};")
        words.addWidget(sub)
        h.addLayout(words, 1)
        right = QVBoxLayout()
        right.setSpacing(0)
        beats = why or f"Better than {min(99, max(1, int(100 * p.beats)))}% of plays"
        rows = [(beats, T.MUTED), (day(p), T.MUTED)] if why else \
            [(f"{R.name(p.sr)}", color(p.sr)), (f"{beats}  ·  {day(p)}", T.MUTED)]
        for text, c in rows:
            w = label(text, "caption", c)
            w.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            right.addWidget(w)
        h.addLayout(right)
        for w in self.findChildren(QWidget):
            w.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setMinimumHeight(self.layout().sizeHint().height())
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAccessibleName(f"{p.hero}, {line}. {beats}" + ("" if why else f": {R.name(p.sr)}"))

    def sizeHint(self) -> QSize:
        return self.layout().sizeHint()


class Compare(QDialog):
    """Two clips; you say which is better. Goes on with the next two until you've had enough."""

    def __init__(self, page: "RankPage"):
        super().__init__(page.window())
        self.page, self.two, self.said = page, None, 0
        self.skipped: list = []
        self.setWindowTitle("Which clip is better?")
        self.resize(860, 640)
        v = QVBoxLayout(self)
        v.setContentsMargins(T.S5, T.S5, T.S5, T.S5)
        v.setSpacing(T.S3)
        top = QHBoxLayout()
        self.tabs = Segmented([("Clip 1", 0), ("Clip 2", 1)])
        self.tabs.changed.connect(self._show)
        top.addWidget(label("Which clip is better?", "section"))
        top.addStretch()
        top.addWidget(self.tabs)
        v.addLayout(top)
        self.what = Elided("", "body")
        self.what.setStyleSheet(f"color:{T.TEXT_2};")
        v.addWidget(self.what)
        self.player = Player()
        v.addWidget(self.player, 1)
        row = QHBoxLayout()
        row.setSpacing(T.S2)
        self.count = label("", "caption", T.MUTED)
        row.addWidget(self.count)
        row.addStretch()
        self.skip = button("Can't say", self._skip, "quiet")
        self.first = button("Clip 1 is better", lambda: self._say(0))
        self.second = button("Clip 2 is better", lambda: self._say(1))
        self.done_btn = button("Done", self.accept)
        for w in (self.skip, self.first, self.second, self.done_btn):
            w.setAutoDefault(False)
            row.addWidget(w)
        v.addLayout(row)
        self.finished.connect(lambda _r: self.player.release())

    def next(self) -> bool:
        """The next two. False when there are none left."""
        asked = [r[:2] for r in self.page.win.stats.answers()] + self.skipped
        self.two = R.pair([p for p in self.page.shown if p.at in self.page.paths], asked)
        if not self.two:
            self.player.release()
            return False
        self.tabs.set_index(0)
        self._show(0)
        return True

    def _show(self, i: int) -> None:
        if not self.two:
            return
        p = self.two[i]
        it = self.page.paths[p.at]
        good, bad = p.reasons
        self.what.setText(f"{p.hero}:  " + "  ·  ".join(good + bad))
        self.player.load(it.path, markers=it.meta.get("markers"), sounds=it.meta.get("audio_tracks"))

    def _after(self) -> None:
        self.count.setText(f"{plural(self.said, 'answer')} this time" if self.said else "")
        if not self.next():
            self.what.setText("You've compared every pair there is for now.")
            for w in (self.skip, self.first, self.second, self.tabs):
                w.setEnabled(False)

    def _skip(self) -> None:
        self.skipped.append([p.at for p in self.two])
        self._after()

    def _say(self, i: int) -> None:
        self.page.answer(self.two[i], self.two[1 - i])
        self.said += 1
        self._after()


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
        v.addWidget(PageHeader("RANK", "How good your best clips are, and why. Your rank in Overwatch plays no part in it."))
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

        self.dialog: Compare | None = None
        self.shown: list[R.Play] = []
        self.paths: dict = {}          # captured_at -> the clip, for those still in the Library
        self.watch, cv = card(gap=T.S2)
        cv.addWidget(label("Let the coach watch your clips", "section"))
        self.watch_text = label("", "body", T.TEXT_2, wrap=True)
        cv.addWidget(self.watch_text)
        self.watch_btn = button("Watch them", self.watch_all)
        cv.addWidget(self.watch_btn, alignment=Qt.AlignLeft)
        v.addWidget(self.watch)

        self.teach, cv = card(gap=T.S2)
        cv.addWidget(label("Which clip is better?", "section"))
        self.teach_text = label("", "body", T.TEXT_2, wrap=True)
        cv.addWidget(self.teach_text)
        row = QHBoxLayout()
        row.setSpacing(T.S2)
        self.teach_btn = button("Compare two clips", self.compare)
        self.forget_btn = button("Forget my answers", self.forget, "quiet")
        row.addWidget(self.teach_btn)
        row.addWidget(self.forget_btn)
        row.addStretch()
        cv.addLayout(row)
        v.addWidget(self.teach)

        self.lists = {}
        for key, title in (("counted", "Clips your rank comes from"), ("other", "Your other recent clips"),
                           ("out", "Left out")):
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
        self.shown = list(r.plays)
        self.paths = {it.meta["captured_at"]: it for it in self.win.saved_clips() if it.meta.get("captured_at")}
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
        rest.sort(key=lambda p: -p.beats)
        self._cards()
        out = [(p, why) for p, why in r.left_out]
        for key, rows in (("counted", [(p, "") for p in r.counted]), ("other", [(p, "") for p in rest]), ("out", out)):
            frame, box = self.lists[key]
            while box.count():
                box.takeAt(0).widget().deleteLater()
            for p, why in rows:
                box.addWidget(PlayRow(p, self.win.show_play if p.at in self.paths else None, why))
            frame.setVisible(bool(rows))

    # ---- what the coach hasn't seen yet
    def unwatched(self) -> list:
        return [it for p in self.shown if not p.look and (it := self.paths.get(p.at)) and self.win.coach_state(it.path) != "failed"]

    def _cards(self) -> None:
        todo, waiting = self.unwatched(), 0
        for it in todo:
            waiting += bool(self.win.coach_state(it.path))
        self.watch.setVisible(bool(todo))
        self.watch_text.setText(
            f"The coach is watching {plural(waiting, 'clip')}. This page updates as it goes. It waits while you play."
            if waiting else f"{plural(len(todo), 'clip')} below {'is' if len(todo) == 1 else 'are'} scored by kills, "
            "headshots and speed alone. The coach can also see if you were outnumbered, your health and your flicks. "
            "It takes about half a minute for each clip and waits while you play.")
        self.watch_btn.setVisible(waiting < len(todo))
        n = len(self.win.stats.answers())
        seen = sum(bool(p.look) and p.at in self.paths for p in self.shown)
        self.teach.setVisible(seen >= 2 or n > 0)
        self.teach_btn.setEnabled(seen >= 2)
        self.teach_text.setText(
            "Does the order look wrong to you? Compare two clips a few times and CLUTCH learns what you think makes one "
            'good. That changes your rank, "Best plays" in the Library and what a montage picks.'
            + (f" You've given {plural(n, 'answer')} so far." if n else ""))
        self.forget_btn.setVisible(n > 0)

    def watch_all(self) -> None:
        self.win.watch_clips([it.path for it in self.unwatched()])
        self._cards()

    # ---- your answers
    def compare(self) -> None:
        d = self.dialog = Compare(self)
        d.setAttribute(Qt.WA_DeleteOnClose)
        d.finished.connect(lambda _r: self._compared())
        if d.next():
            d.open()
        else:
            d.deleteLater()
            self.dialog = None
            self.teach_text.setText("You've compared every pair there is for now. Keep more clips and there will be new ones.")

    def _compared(self) -> None:
        self.dialog = None
        self.win.stats.flush()
        self.refresh()

    def answer(self, better: R.Play, other: R.Play) -> None:
        self.win.stats.answer(better, other)
        self._learn()

    def _learn(self) -> None:
        looks.shared().learn([r[2:] for r in self.win.stats.answers()])

    def forget(self) -> None:
        if confirm(self, "Forget your answers?", "Clips are scored the way they were before you compared any.", "Forget them"):
            self.win.stats.forget_answers()
            self.win.stats.flush()
            self._learn()
            self.refresh()

    def unload(self) -> None:
        if self.dialog:
            self.dialog.reject()
