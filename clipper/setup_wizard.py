"""First-run Setup: four short steps, each skippable. No screenshots to box except one optional icon."""
from __future__ import annotations

import threading
from typing import TYPE_CHECKING

import cv2
import numpy as np
from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPushButton, QStackedWidget, QVBoxLayout, QWidget)

from . import theme as T
from .settings import TEMPLATES_DIR, load_calibration, save_calibration, save_settings
from .widgets import fill_hero_combo, lbl

if TYPE_CHECKING:
    from .gui import MainWindow


def to_pixmap(bgr: np.ndarray) -> QPixmap:
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    return QPixmap.fromImage(QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888).copy())


def para(text: str) -> QLabel:
    w = QLabel(text)
    w.setWordWrap(True)
    w.setTextFormat(Qt.RichText)
    w.setStyleSheet(f"color:{T.TEXT}; font-size:14px; line-height:150%;")
    return w


def steps_list(items: list[str]) -> QLabel:
    html = "".join(f'<tr><td style="color:{T.ACCENT}; font-weight:700; padding:4px 12px 4px 0;">{i}</td>'
                   f'<td style="padding:4px 0;">{t}</td></tr>' for i, t in enumerate(items, 1))
    w = QLabel(f"<table>{html}</table>")
    w.setTextFormat(Qt.RichText)
    w.setWordWrap(True)
    w.setStyleSheet("font-size:14px;")
    return w


class BoxPicker(QLabel):
    """Shows an image enlarged; drag to draw a box. box() returns it in image pixels."""
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.setMinimumSize(560, 240)
        self.setAlignment(Qt.AlignCenter)
        self.setStyleSheet(f"background:#000; border:1px solid {T.LINE}; border-radius:8px;")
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


class SetupWizard(QDialog):
    TITLES = ["KILLS", "HEADSHOTS", "HEROES", "OBS"]
    taught = Signal(str, str)
    obs_result = Signal(bool, str)

    def __init__(self, win: "MainWindow"):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("CLUTCH Setup")
        self.setMinimumSize(860, 640)
        self.setStyleSheet(f"QDialog {{ background:{T.BG}; }}")
        self.kills_seen = 0
        self.snaps: list[tuple[np.ndarray, int]] = []
        self.changed_detection = False

        v = QVBoxLayout(self)
        v.setContentsMargins(30, 24, 30, 22)
        v.setSpacing(14)
        self.crumbs = QHBoxLayout()
        self.crumb_lbls = []
        for i, t in enumerate(self.TITLES):
            c = lbl(f"{i + 1}  {t}", font=T.Fonts.disp(15))
            self.crumb_lbls.append(c)
            self.crumbs.addWidget(c)
            if i < len(self.TITLES) - 1:
                line = QFrame()
                line.setFixedHeight(2)
                line.setStyleSheet(f"background:{T.LINE};")
                self.crumbs.addWidget(line, 1)
        v.addLayout(self.crumbs)

        self.pages = QStackedWidget()
        for build in (self._page_kills, self._page_headshots, self._page_heroes, self._page_obs):
            self.pages.addWidget(build())
        v.addWidget(self.pages, 1)

        nav = QHBoxLayout()
        self.back = QPushButton("← Back")
        self.back.setObjectName("ghost")
        self.back.clicked.connect(lambda: self._go(-1))
        self.skip = QPushButton("Skip this step")
        self.skip.setObjectName("ghost")
        self.skip.clicked.connect(lambda: self._go(1))
        self.next = T.SlantButton("Next", T.ACCENT)
        self.next.setMinimumWidth(200)
        self.next.clicked.connect(lambda: self._go(1))
        nav.addWidget(self.back)
        nav.addStretch()
        nav.addWidget(self.skip)
        nav.addWidget(self.next)
        v.addLayout(nav)

        self.win.bridge.event.connect(self._on_event)
        self.taught.connect(self._taught)
        self.obs_result.connect(self._obs_done)
        if self.win.runner:
            self.win.runner.set_snapshots(True)
        self._go(0)

    # ------------------------------------------------------------------ pages
    def _page(self, title: str, sub: str) -> tuple[QWidget, QVBoxLayout]:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 8, 0, 0)
        v.setSpacing(12)
        v.addWidget(lbl(title, "h1"))
        s = para(sub)
        s.setStyleSheet(f"color:{T.MUTED}; font-size:14px;")
        v.addWidget(s)
        return w, v

    def _page_kills(self) -> QWidget:
        w, v = self._page("KILL DETECTION",
                          "Nothing to set up here. CLUTCH watches for the <b>red banners</b> that pop up under "
                          "your crosshair every time you get a kill. Let's make sure it can see them:")
        v.addWidget(steps_list([
            "In Overwatch, set <b>Display Mode</b> to <b>Borderless Windowed</b> (Options → Video).",
            "Go to the <b>Practice Range</b> and kill 2 or 3 bots.",
            "Come back here: the counter below should go up.",
        ]))
        row = QHBoxLayout()
        col = QVBoxLayout()
        self.kill_count = lbl("0", font=T.Fonts.disp(64))
        self.kill_count.setStyleSheet(f"color:{T.ACCENT};")
        col.addWidget(self.kill_count, 0, Qt.AlignCenter)
        col.addWidget(lbl("KILLS SEEN", "h2"), 0, Qt.AlignCenter)
        self.kill_status = lbl("Waiting for you to get a kill…", "muted")
        self.kill_status.setWordWrap(True)
        self.kill_status.setAlignment(Qt.AlignCenter)
        col.addWidget(self.kill_status)
        row.addLayout(col, 1)
        self.kill_preview = QLabel("The last kill CLUTCH saw shows up here,\nwith a green box on each banner.")
        self.kill_preview.setAlignment(Qt.AlignCenter)
        self.kill_preview.setMinimumSize(420, 230)
        self.kill_preview.setStyleSheet(f"background:{T.PANEL}; border:1px solid {T.LINE}; border-radius:8px;"
                                        f"color:{T.MUTED};")
        row.addWidget(self.kill_preview, 2)
        v.addLayout(row, 1)
        return w

    def _page_headshots(self) -> QWidget:
        w, v = self._page("HEADSHOTS  (optional)",
                          "Want your lethal headshots (headshots that kill) counted? CLUTCH needs to know what the little headshot icon in your "
                          "<b>kill feed</b> (top-right) looks like. Get a headshot kill in the Practice Range "
                          "(aim for a bot's head); a snapshot of your kill feed appears below.")
        row = QHBoxLayout()
        self.snap_list = QListWidget()
        self.snap_list.setFixedWidth(200)
        self.snap_list.setIconSize(QSize(180, 100))
        self.snap_list.currentRowChanged.connect(self._pick_snap)
        row.addWidget(self.snap_list)
        right = QVBoxLayout()
        right.addWidget(para("<b>Drag a box around just the headshot icon</b> in the picture:"))
        self.picker = BoxPicker()
        self.picker.setText("Kill-feed snapshots appear here after you get a kill in game.")
        self.picker.setStyleSheet(self.picker.styleSheet() + f" color:{T.MUTED};")
        self.picker.changed.connect(self._box_changed)
        right.addWidget(self.picker, 1)
        prow = QHBoxLayout()
        prow.addWidget(lbl("You picked:", "muted"))
        self.hs_preview = QLabel()
        self.hs_preview.setFixedSize(96, 64)
        self.hs_preview.setStyleSheet(f"background:{T.PANEL}; border:1px solid {T.LINE}; border-radius:6px;")
        self.hs_preview.setAlignment(Qt.AlignCenter)
        prow.addWidget(self.hs_preview)
        prow.addStretch()
        self.hs_save = T.SlantButton("Use this icon", T.GOOD)
        self.hs_save.setEnabled(False)
        self.hs_save.clicked.connect(self._save_headshot)
        prow.addWidget(self.hs_save)
        right.addLayout(prow)
        self.hs_status = lbl("", "muted")
        right.addWidget(self.hs_status)
        row.addLayout(right, 1)
        v.addLayout(row, 1)
        return w

    def _page_heroes(self) -> QWidget:
        w, v = self._page("HEROES",
                          "So clips get filed by hero, CLUTCH learns each hero's <b>ability bar</b> "
                          "(bottom-right of your screen) once. Do this for the heroes you play; you can add "
                          "more any time: open a hero in the Library and press Teach.")
        v.addWidget(steps_list([
            "Pick the hero you're about to play below.",
            "Press <b>Teach</b>, then switch to Overwatch within 5 seconds (in a match or the Practice Range).",
            "Done. Repeat for your other heroes whenever you swap.",
        ]))
        row = QHBoxLayout()
        self.hero_pick = QComboBox()
        self.hero_pick.setMinimumWidth(220)
        self.hero_pick.setMaxVisibleItems(18)
        fill_hero_combo(self.hero_pick, self.win.s, first="Choose a hero…")
        row.addWidget(self.hero_pick)
        self.teach = T.SlantButton("Teach", T.ACCENT)
        self.teach.setMinimumWidth(180)
        self.teach.clicked.connect(self._teach)
        row.addWidget(self.teach)
        row.addStretch()
        v.addLayout(row)
        self.teach_status = lbl("", "muted")
        v.addWidget(self.teach_status)
        v.addStretch()
        return w

    def _page_obs(self) -> QWidget:
        w, v = self._page("OBS (does the actual recording)",
                          "CLUTCH tells OBS to save the last ~30 seconds whenever you pop off. In OBS Studio:")
        v.addWidget(steps_list([
            "<b>Settings → Output → Replay Buffer</b>: tick <i>Enable Replay Buffer</i>, set it to 30 seconds.",
            "<b>Tools → WebSocket Server Settings</b>: tick <i>Enable WebSocket server</i>. "
            "Click <i>Show Connect Info</i> and copy the password.",
            "Paste the password here and press Test.",
        ]))
        row = QHBoxLayout()
        self.obs_pw = QLineEdit(self.win.s["recorder"]["obs_password"])
        self.obs_pw.setEchoMode(QLineEdit.Password)
        self.obs_pw.setPlaceholderText("OBS WebSocket password")
        row.addWidget(self.obs_pw, 1)
        test = T.SlantButton("Test", T.ACCENT_2, filled=False)
        test.setMinimumWidth(150)
        test.clicked.connect(self._test_obs)
        row.addWidget(test)
        v.addLayout(row)
        self.obs_status = lbl("", "muted")
        self.obs_status.setWordWrap(True)
        v.addWidget(self.obs_status)
        v.addStretch()
        return w

    # ------------------------------------------------------------------ navigation
    def _go(self, d: int) -> None:
        i = self.pages.currentIndex() + d
        if i >= self.pages.count():
            self._finish()
            return
        i = max(0, i)
        self.pages.setCurrentIndex(i)
        for j, c in enumerate(self.crumb_lbls):
            c.setStyleSheet(f"color:{T.ACCENT if j == i else (T.TEXT if j < i else T.MUTED)};")
        self.back.setEnabled(i > 0)
        last = i == self.pages.count() - 1
        self.next.setText("Finish" if last else "Next")
        self.skip.setVisible(not last)

    def _finish(self) -> None:
        s = self.win.raw_settings()
        s["general"]["setup_done"] = True
        s["recorder"]["obs_password"] = self.obs_pw.text()
        save_settings(s)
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
            self.kill_status.setText("✔  It works! CLUTCH is seeing your kills." if self.kills_seen else "")
            self.kill_status.setStyleSheet(f"color:{T.GOOD}; font-size:14px;")
        elif kind == "kill_preview":
            pm = to_pixmap(d["img"])
            self.kill_preview.setPixmap(pm.scaled(self.kill_preview.size(), Qt.KeepAspectRatio,
                                                  Qt.SmoothTransformation))
        elif kind == "killfeed_snap":
            self.snaps.insert(0, (d["img"], d["screen_h"]))
            self.snaps = self.snaps[:8]
            self.snap_list.blockSignals(True)
            self.snap_list.clear()
            for img, _ in self.snaps:
                it = QListWidgetItem()
                it.setIcon(to_pixmap(img).scaled(180, 100, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                self.snap_list.addItem(it)
            self.snap_list.blockSignals(False)
            self.snap_list.setCurrentRow(0)
        elif kind == "state" and d["state"] == "waiting" and not self.kills_seen:
            self.kill_status.setText("Waiting for you to get a kill in Overwatch…")

    # ------------------------------------------------------------------ headshots
    def _pick_snap(self, row: int) -> None:
        if 0 <= row < len(self.snaps):
            self.picker.setText("")
            self.picker.set_image(self.snaps[row][0])

    def _box_changed(self) -> None:
        b = self.picker.box()
        self.hs_save.setEnabled(b is not None)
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
        self.hs_status.setText("✔  Saved. Lethal headshots will be counted from now on.")
        self.hs_status.setStyleSheet(f"color:{T.GOOD};")

    # ------------------------------------------------------------------ heroes
    def _teach(self) -> None:
        if self.hero_pick.currentIndex() <= 0:
            self.teach_status.setText("Pick a hero first.")
            return
        self._count = 5
        self.teach.setEnabled(False)
        self._tick()

    def _tick(self) -> None:
        if self._count > 0:
            self.teach.setText(f"Switch to game… {self._count}")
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
            self.teach_status.setText(f"Couldn't capture: {result[6:]}")
            return
        self.win.runner_reload_heroes()
        self.teach_status.setText(f"✔  Learned {hero}. Pick another hero to teach, or press Next.")
        self.teach_status.setStyleSheet(f"color:{T.GOOD};")

    # ------------------------------------------------------------------ OBS
    def _test_obs(self) -> None:
        self.obs_status.setText("Connecting…")
        cfg = dict(self.win.s["recorder"], obs_password=self.obs_pw.text(), auto_start_replay_buffer=False)

        def work():
            from .recorder import OBSRecorder
            try:
                r = OBSRecorder(cfg)
                on = r.cl.get_replay_buffer_status().output_active
                r.close()
                self.obs_result.emit(True, "✔  Connected to OBS. Replay buffer is "
                                     + ("running." if on else "off: CLUTCH will start it for you."))
            except Exception as e:  # noqa: BLE001
                from .recorder import RecorderError, friendly_obs_error
                self.obs_result.emit(False, str(e) if isinstance(e, RecorderError) else friendly_obs_error(e))
        threading.Thread(target=work, daemon=True).start()

    def _obs_done(self, ok: bool, msg: str) -> None:
        self.obs_status.setText(msg)
        self.obs_status.setStyleSheet(f"color:{T.GOOD if ok else T.DANGER};")
