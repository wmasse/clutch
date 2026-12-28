"""First-run Setup: two short steps, each skippable. Heroes and the headshot icon come with CLUTCH; two more pages,
reached from the first step, are there to teach one again."""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import cv2
import numpy as np
from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFontMetrics, QGuiApplication, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget)

from . import icons, names, obs_setup
from . import theme as T
from .controls import Dropdown, Menu, button, card, label, no_wheel
from .detect import imread
from .settings import DATA_DIR, TEMPLATES_DIR, load_calibration, save_calibration
from .widgets import fill_hero_combo

if TYPE_CHECKING:
    from .gui import MainWindow

log = logging.getLogger("clutch.setup")


def to_pixmap(bgr: np.ndarray) -> QPixmap:
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    return QPixmap.fromImage(QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888).copy())


def para(text: str, color: str = "") -> QLabel:
    w = label(text, "body", color, wrap=True)
    w.setTextFormat(Qt.RichText)
    return w


def steps_list(items: list[str]) -> QLabel:
    return para("<table>" + "".join(f'<tr><td style="color:{T.TEXT_2}; font-weight:600; padding:3px 12px 3px 0;">{i}</td>'
                                    f'<td style="padding:3px 0;">{t}</td></tr>' for i, t in enumerate(items, 1))
                + "</table>")


class BoxPicker(QLabel):
    """Shows an image enlarged; drag to draw a box. box() returns it in image pixels."""
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.setMinimumSize(320, 170)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)  # a picture never stretches the page
        self.setAlignment(Qt.AlignCenter)
        self.setStyleSheet(f"background:{T.PANEL}; border:1px solid {T.LINE}; border-radius:{T.R_CARD}px;"
                           f"color:{T.MUTED};")
        self.setCursor(Qt.CrossCursor)
        self.img: np.ndarray | None = None
        self.scale = 1.0
        self.offset = QPoint()
        self.a: QPoint | None = None
        self.b: QPoint | None = None

    def set_image(self, bgr: np.ndarray) -> None:
        self.img = bgr
        self.a = self.b = None
        self._render()
        self.changed.emit()

    def resizeEvent(self, e) -> None:
        self._render()
        super().resizeEvent(e)

    def _render(self) -> None:
        if self.img is None:
            return
        h, w = self.img.shape[:2]
        self.scale = min((self.width() - 4) / w, (self.height() - 4) / h, 4.0)
        pm = to_pixmap(self.img).scaled(int(w * self.scale), int(h * self.scale), Qt.KeepAspectRatio,
                                        Qt.SmoothTransformation)
        self.offset = QPoint((self.width() - pm.width()) // 2, (self.height() - pm.height()) // 2)
        self.setPixmap(pm)

    def mousePressEvent(self, e) -> None:
        self.a = self.b = e.position().toPoint()
        self.update()

    def mouseMoveEvent(self, e) -> None:
        if self.a is not None:
            self.b = e.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, e) -> None:
        self.b = e.position().toPoint()
        self.update()
        self.changed.emit()

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        if self.a is None or self.b is None:
            return
        p = QPainter(self)
        p.setPen(QPen(QColor(T.ACCENT), 2, Qt.DashLine))
        p.drawRect(QRect(self.a, self.b).normalized())

    def box(self) -> tuple[int, int, int, int] | None:
        if self.img is None or self.a is None or self.b is None:
            return None
        r = QRect(self.a, self.b).normalized().translated(-self.offset)
        h, w = self.img.shape[:2]
        x1, y1 = max(0, int(r.left() / self.scale)), max(0, int(r.top() / self.scale))
        x2, y2 = min(w, int(r.right() / self.scale)), min(h, int(r.bottom() / self.scale))
        return (x1, y1, x2, y2) if x2 - x1 >= 4 and y2 - y1 >= 4 else None


class _Steps(QWidget):
    """The steps along the top: a tick for the ones that are done, orange for the one you're on."""

    def __init__(self, names: list[str]):
        super().__init__()
        self.names, self.at, self.finished = names, 0, set()
        self.setFixedHeight(28)

    def show_step(self, at: int, finished: set[int]) -> None:
        self.at, self.finished = at, set(finished)
        self.setAccessibleName(f"Step {at + 1} of {len(self.names)}: {self.names[at]}")
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        strong = T.Fonts.role("strong")
        fm, mid = QFontMetrics(strong), self.height() / 2
        words = [22 + 8 + fm.horizontalAdvance(n) for n in self.names]
        gap = (self.width() - sum(words) - 2) / max(1, len(words) - 1)
        x = 1.0
        for i, name in enumerate(self.names):
            now, ok = i == self.at, i in self.finished
            r = QRectF(x, mid - 11, 22, 22)
            p.setPen(QPen(QColor(T.ACCENT if now else T.GOOD if ok else T.CONTROL), 1.5))
            p.setBrush(QColor(T.ACCENT) if now else Qt.NoBrush)
            p.drawEllipse(r)
            if ok and not now:
                pm = icons.pixmap("tick", T.GOOD, 12, self.devicePixelRatioF())
                p.drawPixmap(QPoint(int(r.center().x() - 6), int(mid - 6)), pm)
            else:
                p.setFont(strong)
                p.setPen(QColor(T.BG if now else T.MUTED))
                p.drawText(r, Qt.AlignCenter, str(i + 1))
            p.setFont(strong)
            p.setPen(QColor(T.TEXT if now else T.TEXT_2 if ok else T.MUTED))
            p.drawText(QRectF(x + 30, 0, words[i], self.height()), Qt.AlignLeft | Qt.AlignVCenter, name)
            x += words[i]
            if i < len(words) - 1:
                p.setPen(QPen(QColor(T.LINE), 2))
                p.drawLine(QPointF(x + 12, mid), QPointF(x + gap - 12, mid))
            x += gap


def _say(w: QLabel, text: str, color: str = T.TEXT_2) -> None:
    w.setText(text)
    w.setStyleSheet(f"color:{color};")


def bar_fits(w: int, h: int) -> bool:
    """The ability bar is only where CLUTCH looks for it on a 16:9 screen."""
    return h > 0 and abs(w / h - 16 / 9) < 0.02


READY = ("CLUTCH already knows every hero and the headshot icon, so there's nothing to teach. If one is tagged wrong, "
         "you can show it your own.")
OTHER_SHAPE = ("CLUTCH can only recognise your hero on a 16:9 screen, and yours has another shape. Clips are still saved, "
               "but as Unknown: lock your hero in the Library, or pick it in Review.")


class SetupWizard(QDialog):
    TITLES = ["Your kills", "Recording with OBS"]
    HEADSHOTS, HEROES = 2, 3  # pages after the steps
    taught = Signal(str, str)
    obs_result = Signal(bool, str)
    obs_step = Signal(str)
    obs_ready = Signal(dict, str, bool)  # what to change in the settings, or why it didn't work, and if OBS is missing

    def __init__(self, win: "MainWindow"):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("CLUTCH Setup")
        self.setMinimumSize(760, 560)
        self.kills_seen = 0
        self.snaps: list[tuple[np.ndarray, int]] = []
        self.changed_detection = False
        self.passed: set[int] = set()  # steps you went through with Next, not Skip

        v = QVBoxLayout(self)
        v.setContentsMargins(T.S5, T.S5, T.S5, T.S5)
        v.setSpacing(T.S4)
        self.steps = _Steps(self.TITLES)
        v.addWidget(self.steps)

        self.pages = QStackedWidget()
        for build in (self._page_kills, self._page_obs, self._page_headshots, self._page_heroes):
            self.pages.addWidget(build())
        v.addWidget(self.pages, 1)

        nav = QHBoxLayout()
        nav.setSpacing(T.S2)
        self.back = button("Back", lambda: self._go(-1), icon="back")
        self.skip = button("Skip this step", lambda: self._go(1), "quiet")
        self.next = T.SlantButton("Next", T.ACCENT)
        self.next.setMinimumWidth(180)
        self.next.clicked.connect(self._next)
        nav.addWidget(self.back)
        nav.addStretch()
        nav.addWidget(self.skip)
        nav.addWidget(self.next)
        v.addLayout(nav)
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)  # Enter presses the one chosen in _go, whatever has the keyboard
        no_wheel(self)

        self.win.bridge.event.connect(self._on_event)
        self.taught.connect(self._taught)
        self.obs_result.connect(self._obs_done)
        self.obs_step.connect(lambda text: _say(self.obs_status, text))
        self.obs_ready.connect(self._obs_set_up)
        if self.win.runner:
            self.win.runner.set_snapshots(True)
        self._go(0)

    # ------------------------------------------------------------------ pages
    def _page(self, title: str, sub: str) -> tuple[QWidget, QVBoxLayout]:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(T.S3)
        v.addWidget(label(title.upper(), "title"))
        v.addWidget(para(sub, T.TEXT_2))
        return w, v

    def _page_kills(self) -> QWidget:
        w, v = self._page(self.TITLES[0],
                          "Get a few kills, so CLUTCH can check that it sees them and find <b>your name</b> in the "
                          "kill feed. With your name it knows your kills from your team's.")
        v.addWidget(steps_list([
            "In Overwatch, set <b>Display Mode</b> to <b>Borderless Windowed</b> (Options, then Video).",
            "Go to the <b>Practice Range</b> and kill 2 or 3 bots, a few seconds apart.",
            "Come back here and say whether the name below is yours.",
        ]))
        row = QHBoxLayout()
        row.setSpacing(T.S3)
        box, col = card(gap=0)
        box.setFixedWidth(216)
        col.addStretch()
        self.kill_count = label("0", "hero_num")
        self.kill_count.setAlignment(Qt.AlignCenter)
        col.addWidget(self.kill_count)
        words = label("Kills seen", "section")
        words.setAlignment(Qt.AlignCenter)
        col.addWidget(words)
        col.addSpacing(T.S2)
        self.kill_status = label("Waiting for you to get a kill…", "body", T.TEXT_2, wrap=True)
        self.kill_status.setAlignment(Qt.AlignCenter)
        col.addWidget(self.kill_status)
        col.addStretch()
        row.addWidget(box)
        self.kill_preview = QLabel("The last kill CLUTCH saw shows up here,\nwith a green box around each banner.")
        self.kill_preview.setAlignment(Qt.AlignCenter)
        self.kill_preview.setMinimumSize(320, 100)
        self.kill_preview.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)  # a picture never stretches the page
        self.kill_preview.setStyleSheet(f"background:{T.PANEL}; border:1px solid {T.LINE};"
                                        f"border-radius:{T.R_CARD}px; color:{T.MUTED};")
        row.addWidget(self.kill_preview, 1)
        v.addLayout(row, 1)
        name = QHBoxLayout()
        name.setSpacing(T.S3)
        self.name_pic = QLabel()
        self.name_pic.setFixedHeight(36)
        name.addWidget(self.name_pic)
        self.name_status = label("", "body", T.TEXT_2, wrap=True)
        name.addWidget(self.name_status, 1)
        self.name_yes = button("Yes, that's me", self._name_right)
        self.name_no = button("No", self._name_wrong, "quiet")
        self.name_new = button("Add another name", self._name_changed, "quiet",
                               tip="For another account, or when you changed your name. The names you have are kept.")
        self.name_stop = button("Stop looking", self._stop_looking, "quiet")
        for b in (self.name_yes, self.name_no, self.name_new, self.name_stop):
            name.addWidget(b)
        v.addLayout(name)
        self.names_box = QScrollArea()  # one name is enough for most, and many still fit
        self.names_box.setFrameShape(QScrollArea.NoFrame)
        self.names_box.setWidgetResizable(True)
        self.names_box.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.names_box.setFixedHeight(T.H_SMALL)
        self.names_box.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        v.addWidget(self.names_box)
        self.name_img: np.ndarray | None = None
        size = QGuiApplication.primaryScreen().size()
        fits = bar_fits(size.width(), size.height())
        links = QHBoxLayout()
        links.setSpacing(T.S2)
        links.addWidget(label(READY if fits else OTHER_SHAPE, "caption", T.TEXT_2 if fits else T.WARN, wrap=True), 1)
        links.addWidget(button("Teach a hero", lambda: self._open(self.HEROES), "quiet"))
        links.addWidget(button("Teach the headshot icon", lambda: self._open(self.HEADSHOTS), "quiet"))
        v.addLayout(links)
        if self.win.name_guess is not None:
            self._ask_name(self.win.name_guess)
        else:
            self._known_names()
        self._list_names()
        return w

    def _page_headshots(self) -> QWidget:
        w, v = self._page("Teach the headshot icon",
                          "Only needed if your headshots aren't counted, for example with other colors in the game. Get a "
                          "headshot kill in the Practice Range and a picture of your <b>kill feed</b> (top right) appears "
                          "here. Then <b>drag a box around just the icon</b>.")
        row = QHBoxLayout()
        row.setSpacing(T.S3)
        self.snap_list = QListWidget()
        self.snap_list.setFixedWidth(180)
        self.snap_list.setIconSize(QSize(156, 88))
        self.snap_list.setAccessibleName("Pictures of your kill feed")
        self.snap_list.setStyleSheet(f"QListWidget {{ background:{T.PANEL}; border:1px solid {T.LINE};"
                                     f"border-radius:{T.R_CARD}px; }}")
        self.snap_list.currentRowChanged.connect(self._pick_snap)
        self.snap_list.hide()  # until there is one
        row.addWidget(self.snap_list)
        self.picker = BoxPicker()
        self.picker.setText("Pictures of your kill feed appear here\nafter you get a kill in the game.")
        self.picker.changed.connect(self._box_changed)
        row.addWidget(self.picker, 1)
        v.addLayout(row, 1)
        prow = QHBoxLayout()
        prow.setSpacing(T.S3)
        self.hs_preview = QLabel()
        self.hs_preview.setFixedSize(72, 48)
        self.hs_preview.setStyleSheet(f"background:{T.PANEL}; border:1px solid {T.LINE}; border-radius:6px;")
        self.hs_preview.setAlignment(Qt.AlignCenter)
        prow.addWidget(self.hs_preview)
        self.hs_status = label("No icon picked yet.", "body", T.TEXT_2, wrap=True)
        prow.addWidget(self.hs_status, 1)
        self.hs_save = button("Use this icon", self._save_headshot)
        self.hs_save.setEnabled(False)
        prow.addWidget(self.hs_save)
        v.addLayout(prow)
        return w

    def _page_heroes(self) -> QWidget:
        w, v = self._page("Teach a hero",
                          "Only needed for a hero that CLUTCH tags wrong, or a new one it doesn't know. It looks at your "
                          "<b>ability bar</b> (bottom right of your screen), and your picture replaces its own.")
        v.addWidget(steps_list([
            "Pick the hero you're about to play.",
            "Press <b>Teach</b>, then switch to Overwatch within 5 seconds, in a match or the Practice Range.",
            "That's it. Clips are tagged with your picture from now on.",
        ]))
        v.addSpacing(T.S2)
        row = QHBoxLayout()
        row.setSpacing(T.S2)
        self.hero_pick = Dropdown()
        self.hero_pick.setMinimumWidth(240)
        self.hero_pick.setMaxVisibleItems(18)
        self.hero_pick.setAccessibleName("Hero")
        fill_hero_combo(self.hero_pick, self.win.s, first="Choose a hero…")
        row.addWidget(self.hero_pick)
        self.teach = button("Teach", self._teach)
        self.teach.setMinimumWidth(170)
        row.addWidget(self.teach)
        row.addStretch()
        v.addLayout(row)
        self.teach_status = label("", "body", T.TEXT_2, wrap=True)
        v.addWidget(self.teach_status)
        v.addStretch()
        return w

    def _page_obs(self) -> QWidget:
        w, v = self._page(self.TITLES[1],
                          "OBS Studio does the actual recording. CLUTCH can set it up for you: it opens OBS, makes a "
                          "<b>CLUTCH</b> scene with Overwatch in it, and switches on what it needs. Scenes you already "
                          "have stay as they are.")
        v.addSpacing(T.S2)
        row = QHBoxLayout()
        row.setSpacing(T.S2)
        self.auto = button("Set up OBS", self._set_up_obs)
        self.auto.setMinimumWidth(160)
        self.get_obs = button("Get OBS", lambda: QDesktopServices.openUrl(QUrl(obs_setup.DOWNLOAD)),
                              tip="Opens OBS's own download page in your browser")
        self.get_obs.hide()
        self.by_hand = button("Do it myself", self._by_hand, "quiet")
        for b in (self.auto, self.get_obs, self.by_hand):
            row.addWidget(b)
        row.addStretch()
        v.addLayout(row)
        self.obs_status = label("", "body", T.TEXT_2, wrap=True)
        v.addWidget(self.obs_status)
        self.hand = QWidget()
        h = QVBoxLayout(self.hand)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(T.S2)
        h.addWidget(steps_list([
            "<b>Settings, Output, Replay Buffer</b>: tick <b>Enable Replay Buffer</b> and set it to 30 seconds.",
            "<b>Tools, WebSocket Server Settings</b>: tick <b>Enable WebSocket server</b>. "
            "Press <b>Show Connect Info</b> and copy the password.",
            "Paste the password here and press <b>Test</b>.",
        ]))
        row = QHBoxLayout()
        row.setSpacing(T.S2)
        self.obs_pw = QLineEdit(self.win.s["recorder"]["obs_password"])
        self.obs_pw.setEchoMode(QLineEdit.Password)
        self.obs_pw.setPlaceholderText("OBS WebSocket password")
        self.obs_pw.setAccessibleName("OBS WebSocket password")
        row.addWidget(self.obs_pw, 1)
        self.test = button("Test", self._test_obs)
        self.test.setMinimumWidth(110)
        row.addWidget(self.test)
        h.addLayout(row)
        self.hand.hide()
        v.addWidget(self.hand)
        v.addStretch()
        self.obs_new: dict = {}   # what setting OBS up changed in CLUTCH's own settings
        self.obs_busy = False
        # the first time, the big button does it; after that Setup is only for a look
        self.obs_todo = not self.win.s["general"].get("setup_done")
        return w

    # ------------------------------------------------------------------ navigation
    def _next(self) -> None:
        if self.pages.currentIndex() >= len(self.TITLES):  # done teaching
            self._go(-1)
            return
        if self.pages.currentIndex() == len(self.TITLES) - 1 and self.obs_todo:
            self._set_up_obs()
            return
        self.passed.add(self.pages.currentIndex())
        self._go(1)

    def _open(self, page: int) -> None:
        """One of the teaching pages. Back and Done both return to the first step."""
        self.pages.setCurrentIndex(page)
        self.back.setEnabled(True)
        self.skip.hide()
        self.next.setText("Done")
        self.next.setDefault(True)

    def _go(self, d: int) -> None:
        i = self.pages.currentIndex() + d
        if self.pages.currentIndex() >= len(self.TITLES):
            i = 0
        if i >= len(self.TITLES):
            self._finish()
            return
        i = max(0, i)
        self.pages.setCurrentIndex(i)
        self.steps.show_step(i, self.passed)
        self.back.setEnabled(i > 0)
        self._name_buttons()
        self.next.setDefault(True)
        self.next.setFocus()

    def _name_buttons(self) -> None:
        last = self.pages.currentIndex() == len(self.TITLES) - 1
        todo = last and self.obs_todo
        self.next.setText("Set up OBS" if todo else "Finish" if last else "Next")
        self.next.setEnabled(not (last and self.obs_busy))
        self.auto.setVisible(not self.obs_todo)  # else the big button does the same
        self.auto.setEnabled(not self.obs_busy)
        self.skip.setText("Do this later" if todo else "Skip this step")
        self.skip.setVisible(not last or todo and not self.obs_busy)

    def _finish(self) -> None:
        def change(raw: dict) -> None:
            raw["general"]["setup_done"] = True
            raw["recorder"].update(self.obs_new)
            raw["recorder"]["obs_password"] = self.obs_pw.text()

        if not self.win.save_raw(change):  # it has said why
            _say(self.obs_status, "Not saved yet. Press Finish again in a moment.", T.WARN)
            return
        self.accept()

    def done(self, r: int) -> None:  # noqa: D401 - Qt override, runs on Finish, Esc or close
        try:
            self.win.bridge.event.disconnect(self._on_event)
        except (RuntimeError, TypeError):
            pass
        if self.win.runner:
            self.win.runner.set_snapshots(False)
        super().done(r)
        if not self.win._quitting:
            self.win.apply_settings()

    # ------------------------------------------------------------------ live events
    def _on_event(self, kind: str, d: dict) -> None:
        if kind == "kill":
            self.kills_seen += 1
            self.kill_count.setText(str(self.kills_seen))
            self.kill_count.setStyleSheet(f"color:{T.GOOD};")
            _say(self.kill_status, "It works. CLUTCH sees your kills.", T.GOOD)
        elif kind == "kill_preview":
            pm = to_pixmap(d["img"])
            self.kill_preview.setPixmap(pm.scaled(self.kill_preview.size(), Qt.KeepAspectRatio,
                                                  Qt.SmoothTransformation))
        elif kind == "name_guess":
            if self.name_new.isHidden():  # it isn't known yet, or you changed it
                self._ask_name(d["img"])
        elif kind == "account":
            self._list_names()
        elif kind == "killfeed_snap":
            self.snaps.insert(0, (d["img"], d["screen_h"]))
            self.snaps = self.snaps[:8]
            self.snap_list.blockSignals(True)
            self.snap_list.clear()
            for img, _ in self.snaps:
                it = QListWidgetItem()
                it.setIcon(to_pixmap(img).scaled(156, 88, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                self.snap_list.addItem(it)
            self.snap_list.blockSignals(False)
            self.snap_list.show()
            self.snap_list.setCurrentRow(0)
        elif kind == "state" and d["state"] == "waiting" and not self.kills_seen:
            self.kill_status.setText("Waiting for you to get a kill in Overwatch…")

    # ------------------------------------------------------------------ your name
    def _show_name(self, img: np.ndarray | None, words: str, color: str = T.TEXT_2) -> None:
        self.name_img = img
        if img is not None:
            self.name_pic.setPixmap(to_pixmap(cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)).scaledToHeight(
                36, Qt.SmoothTransformation))
        self.name_pic.setVisible(img is not None)
        _say(self.name_status, words, color)
        self.name_yes.setVisible(img is not None)
        self.name_no.setVisible(img is not None)
        self.name_new.hide()
        self.name_stop.hide()

    def _ask_name(self, img: np.ndarray) -> None:
        self._show_name(img, "Is this your name?", T.TEXT)

    def _name_right(self) -> None:
        try:
            names.add(DATA_DIR, self.name_img)
        except OSError as e:
            _say(self.name_status, f"Not saved: {e}. Try again.", T.DANGER)
            return
        if self.win.runner:
            self.win.runner.stop_finding()
        self.win.name_guess = None
        self._show_name(None, "Got it. Once you finish Setup, only your own final blows count.", T.GOOD)
        self.name_new.show()
        self._list_names()

    def _looking(self, words: str = "") -> None:
        self._show_name(None, words + "Get a kill on that account, in the Practice Range or a match. You can close this "
                                      "window: CLUTCH asks about the name when you're out of the game.")
        self.name_stop.show()

    def _stop_looking(self) -> None:
        self.win.runner.stop_finding()
        self._known_names()

    def _known_names(self) -> None:
        if self.win.runner and self.win.runner.search:
            self._looking()
            return
        n = len(names.known(DATA_DIR))
        if not n:
            self._show_name(None, "Your name shows up here after a kill.")
            return
        self._show_name(None, "CLUTCH knows your name." if n == 1 else
                        f"CLUTCH knows {n} names and sees by itself which one you're playing under.", T.GOOD)
        self.name_new.show()

    def _list_names(self) -> None:
        """The names as they look in the game, to drop one or choose one by hand."""
        row, there = QWidget(), names.known(DATA_DIR)
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(T.S2)
        self.name_chips = []
        for i, path in enumerate(there):
            img = imread(path)
            if img is None:
                continue
            pm = to_pixmap(img).scaledToHeight(18, Qt.SmoothTransformation)
            b = button("In use" if i == 0 else "", None, "small", tip="In use now" if i == 0 else "Another account")
            b.setIcon(pm)
            b.setIconSize(pm.size())
            b.setFixedHeight(T.H_SMALL)
            b.setStyleSheet("padding: 0 8px;")
            b.setAccessibleName("Name in use" if i == 0 else f"Other name {i}")
            b.clicked.connect(lambda _=False, b=b, p=path, now=i == 0: self._name_menu(b, p, now))
            h.addWidget(b)
            self.name_chips.append(b)
        h.addStretch()
        self.names_box.setWidget(row)
        self.names_box.setVisible(bool(self.name_chips))

    def _name_menu(self, at: QPushButton, path: Path, now: bool) -> None:
        m = Menu(self)
        m.setAttribute(Qt.WA_DeleteOnClose)
        if not now:
            m.addAction("I'm playing under this name", lambda: self._change_names(names.use, path))
        m.addAction("Forget this name", lambda: self._change_names(names.forget, path))
        m.popup(at.mapToGlobal(QPoint(0, at.height() + 4)))

    def _change_names(self, do, path: Path) -> None:
        try:
            do(DATA_DIR, path)
        except OSError as e:
            _say(self.name_status, f"Not saved: {e}. Try again.", T.DANGER)
            return
        if self.name_img is None:
            self._known_names()
        self._list_names()

    def _name_wrong(self) -> None:
        r = self.win.runner
        self.win.name_guess = r.not_my_name(self.name_img) if r else None
        if self.win.name_guess is not None:
            self._ask_name(self.win.name_guess)
        elif r and r.search:
            self._looking("OK. ")
        else:
            self._show_name(None, "OK. Get another kill and CLUTCH looks again.")

    def _name_changed(self) -> None:
        if self.win.runner:
            self.win.runner.find_name()
            self._looking()

    # ------------------------------------------------------------------ headshots
    def _pick_snap(self, row: int) -> None:
        if 0 <= row < len(self.snaps):
            self.picker.setText("")
            self.picker.set_image(self.snaps[row][0])

    def _box_changed(self) -> None:
        b = self.picker.box()
        self.hs_save.setEnabled(b is not None)
        _say(self.hs_status, "Is this just the headshot icon?" if b else "Drag a box around the headshot icon.")
        if b and self.picker.img is not None:
            x1, y1, x2, y2 = b
            pm = to_pixmap(np.ascontiguousarray(self.picker.img[y1:y2, x1:x2]))
            self.hs_preview.setPixmap(pm.scaled(self.hs_preview.size(), Qt.KeepAspectRatio,
                                                Qt.SmoothTransformation))

    def _save_headshot(self) -> None:
        b = self.picker.box()
        row = self.snap_list.currentRow()
        if not b or not (0 <= row < len(self.snaps)):
            return
        img, screen_h = self.snaps[row]
        x1, y1, x2, y2 = b
        TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(TEMPLATES_DIR / "headshot.png"), cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY))
        cal = load_calibration()
        cal["screen_height"] = screen_h
        save_calibration(cal)
        self.changed_detection = True
        _say(self.hs_status, "Saved. CLUTCH looks for this icon from now on.", T.GOOD)

    # ------------------------------------------------------------------ heroes
    def _teach(self) -> None:
        if self.hero_pick.currentIndex() <= 0:
            _say(self.teach_status, "Pick a hero first.", T.WARN)
            return
        self._count = 5
        self.teach.setEnabled(False)
        self._tick()

    def _tick(self) -> None:
        if self._count > 0:
            self.teach.setText(f"Switch to the game… {self._count}")
            self._count -= 1
            QTimer.singleShot(1000, self._tick)
            return
        hero = self.hero_pick.currentText()
        from .engine import teach_hero_from_screen

        def work():
            try:
                self.taught.emit(hero, teach_hero_from_screen(self.win.s, hero))
            except Exception as e:  # noqa: BLE001
                self.taught.emit(hero, f"ERROR {e}")
        threading.Thread(target=work, daemon=True).start()

    def _taught(self, hero: str, result: str) -> None:
        self.teach.setEnabled(True)
        self.teach.setText("Teach")
        if result.startswith("ERROR"):
            _say(self.teach_status, f"That didn't work: {result[6:]}", T.DANGER)
            return
        self.win.runner_reload_heroes()
        _say(self.teach_status, f"Learned {hero}. Pick another hero, or press Done.", T.GOOD)

    # ------------------------------------------------------------------ OBS
    def _by_hand(self) -> None:
        self.obs_todo = False
        self.by_hand.hide()
        self.hand.show()
        self._name_buttons()
        self.test.setDefault(True)  # Enter after pasting the password tests it
        self.obs_pw.setFocus()

    def _set_up_obs(self) -> None:
        if self.obs_busy:
            return
        self.obs_busy = True
        self._name_buttons()
        self.get_obs.hide()
        _say(self.obs_status, "Looking for OBS…")
        cfg = dict(self.win.s["recorder"])

        def tell(signal, *args) -> None:
            try:
                signal.emit(*args)
            except RuntimeError:  # Setup was closed meanwhile
                pass

        def work():
            try:
                new = obs_setup.set_up(cfg, lambda text: tell(self.obs_step, text))
                tell(self.obs_ready, new, "", False)
            except obs_setup.CantSetUp as e:
                tell(self.obs_ready, {}, str(e), isinstance(e, obs_setup.NoOBS))
            except Exception as e:  # noqa: BLE001
                log.exception("setting up OBS")
                tell(self.obs_ready, {}, f"That didn't work: {e}. You can also press Do it myself.", False)
        threading.Thread(target=work, name="clutch-obs-setup", daemon=True).start()

    def _obs_set_up(self, new: dict, why: str, missing: bool) -> None:
        self.obs_busy = False
        self.get_obs.setVisible(missing)
        if why:
            _say(self.obs_status, why, T.WARN)
        else:
            self.obs_todo, self.obs_new = False, new
            self.by_hand.hide()
            self.obs_pw.setText(new["obs_password"])
            _say(self.obs_status, f"OBS is ready. It shows its new CLUTCH scene and remembers the last "
                                  f"{new['replay_buffer_seconds']} seconds. You don't need to open it again: CLUTCH starts "
                                  "it by itself.", T.GOOD)
        self._name_buttons()
        self.next.setFocus()

    def _test_obs(self) -> None:
        self.test.setEnabled(False)
        _say(self.obs_status, "Connecting…")
        cfg = dict(self.win.s["recorder"], obs_password=self.obs_pw.text(), auto_start_replay_buffer=False)

        def work():
            from .recorder import OBSRecorder
            try:
                r = OBSRecorder(cfg)
                on = r.cl.get_replay_buffer_status().output_active
                r.close()
                self.obs_result.emit(True, "Connected to OBS. The replay buffer is "
                                     + ("running." if on else "off; CLUTCH starts it for you."))
            except Exception as e:  # noqa: BLE001
                from .recorder import RecorderError, friendly_obs_error
                self.obs_result.emit(False, str(e) if isinstance(e, RecorderError) else friendly_obs_error(e))
        threading.Thread(target=work, daemon=True).start()

    def _obs_done(self, ok: bool, msg: str) -> None:
        self.test.setEnabled(True)
        _say(self.obs_status, msg, T.GOOD if ok else T.DANGER)
