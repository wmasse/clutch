"""CLUTCH: main window, pages, tray, hotkeys."""
from __future__ import annotations

import copy
import ctypes
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QProcess, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel,
                               QLineEdit, QListView, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox,
                               QPushButton, QScrollArea, QSpinBox, QStackedWidget, QSystemTrayIcon, QVBoxLayout,
                               QWidget)

from . import theme as T
from . import common
from .common import bin_clip, page_header as _page_header, retry as _retry, run_with_progress
from .engine import LiveRunner
from .library import LibraryPage
from .montage_page import MontagePage
from .settings import APP_DIR, DATA_DIR, FROZEN, load_settings, save_settings
from .store import ClipItem, ClipStore
from .widgets import ClipCard, Player, ThumbHub, TrimRow, UploadDialog, fill_hero_combo, hero_color, lbl


class Bridge(QObject):
    """Thread-safe hop from capture/keyboard threads onto the UI thread."""
    event = Signal(str, object)


# =============================================================================== Review
class _Queue(QListWidget):
    """Review queue: prefers 370px, but gives way (to 300) before the player's buttons do."""

    def sizeHint(self) -> QSize:
        return QSize(370, 400)


class ReviewPage(QWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.setObjectName("page")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)
        outer.addLayout(_page_header("REVIEW", "Keep the bangers. Bin the rest."))
        root = QHBoxLayout()
        root.setSpacing(24)
        outer.addLayout(root, 1)

        self.list = _Queue()  # 370 wide when there's room, down to 300 in a small window
        self.list.setMinimumWidth(300)
        self.list.setMaximumWidth(370)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.currentRowChanged.connect(self._select)
        root.addWidget(self.list)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        empty = QWidget()
        ev = QVBoxLayout(empty)
        ev.addStretch()
        big = lbl("ALL CAUGHT UP", font=T.Fonts.disp(44))
        big.setAlignment(Qt.AlignCenter)
        ev.addWidget(big)
        sub = lbl("New clips land here the moment they're captured. Go frag.", "muted")
        sub.setAlignment(Qt.AlignCenter)
        ev.addWidget(sub)
        ev.addStretch()
        self.stack.addWidget(empty)

        content = QWidget()
        cv = QVBoxLayout(content)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(12)
        top = QHBoxLayout()
        self.title = lbl("", font=T.Fonts.disp(36))
        top.addWidget(self.title)
        top.addStretch()
        self.chip = T.HeroChip("", T.MUTED)
        top.addWidget(self.chip)
        cv.addLayout(top)
        self.meta = lbl("", "muted")
        self.meta.setWordWrap(True)  # wraps in a narrow window instead of forcing it wider
        cv.addWidget(self.meta)
        self.player = Player()
        cv.addWidget(self.player, 1)

        cv.addLayout(TrimRow(self.player, self.export))
        self.player.slider.trimChanged.connect(self._trim_changed)

        edit = QHBoxLayout()
        edit.addWidget(lbl("HERO", "h2"))
        self.hero = QComboBox()
        self.hero.setMinimumWidth(180)
        self.hero.setMaxVisibleItems(18)
        edit.addWidget(self.hero)
        edit.addSpacing(12)
        edit.addWidget(lbl("NAME", "h2"))
        self.rename = QLineEdit()
        self.rename.setPlaceholderText("Optional, e.g. 'Nano blade 5k on Lijiang'")
        edit.addWidget(self.rename, 1)
        cv.addLayout(edit)

        actions = QHBoxLayout()
        actions.setSpacing(14)
        self.del_btn = T.SlantButton("Delete", T.DANGER, filled=False, hint="X  ·  Del")
        self.up_btn = T.SlantButton("Keep + Upload", T.ACCENT_2, filled=False, hint="U")
        self.keep_btn = T.SlantButton("Keep", T.ACCENT, hint="K  ·  Enter")
        for b in (self.del_btn, self.up_btn, self.keep_btn):
            b.setMinimumHeight(58)
            actions.addWidget(b, 1)
        self.del_btn.clicked.connect(self.discard)
        self.up_btn.clicked.connect(lambda: self.keep(upload=True))
        self.keep_btn.clicked.connect(self.keep)
        cv.addLayout(actions)
        self.stack.addWidget(content)

        # QLineEdit claims plain letters/Delete while typing, so these never fire mid-rename.
        for keys, fn in ((("K", "Return", "Enter"), self.keep), (("X", "Delete"), self.discard),
                         (("U",), lambda: self.keep(upload=True)), (("Space",), self.player.toggle),
                         (("Left",), lambda: self.player.seek(-2000)), (("Right",), lambda: self.player.seek(2000)),
                         (("I",), self.player.mark_in), (("O",), self.player.mark_out),
                         (("Escape",), self.player.clear_trim), (("E",), self.export),
                         (("Period",), lambda: self.player.jump_marker(1)),
                         (("Comma",), lambda: self.player.jump_marker(-1))):
            for k in keys:
                QShortcut(QKeySequence(k), self, activated=fn, context=Qt.WidgetWithChildrenShortcut,
                          autoRepeat=fn not in (self.keep, self.discard))  # holding X mustn't bin them all
        QShortcut(QKeySequence("Down"), self, activated=lambda: self._step(1), context=Qt.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence("Up"), self, activated=lambda: self._step(-1), context=Qt.WidgetWithChildrenShortcut)

        self.items: list[ClipItem] = []
        self._loaded = None
        self._draft = None  # (clip, trim) while the player is closed because you went into the game
        self._busy = False  # trimming/moving: don't let anything reopen (and lock) the file

    def _step(self, d: int) -> None:
        if self.items:
            self.list.setCurrentRow(max(0, min(len(self.items) - 1, self.list.currentRow() + d)))

    def refresh(self, keep_row: int | None = None) -> None:
        cur = self.current()
        cur_path = cur.path if cur else None
        self.items = self.win.store.review_clips()
        self.list.blockSignals(True)
        self.list.clear()
        row_to_select = 0
        for i, it in enumerate(self.items):
            card = ClipCard(it, self.win.s)
            li = QListWidgetItem()
            li.setSizeHint(card.sizeHint())
            self.list.addItem(li)
            self.list.setItemWidget(li, card)
            self.win.thumbs.request(it.path, card.set_thumb)
            if it.path == cur_path:
                row_to_select = i
        self.list.blockSignals(False)
        if keep_row is not None:
            row_to_select = min(keep_row, len(self.items) - 1)
        self.win.set_review_count(len(self.items))
        if cur_path and keep_row is None and self.items and self.items[row_to_select].path == cur_path:
            # still on the same clip: leave the name, hero and trim you're working on alone
            self.list.blockSignals(True)
            self.list.setCurrentRow(row_to_select)
            self.list.blockSignals(False)
            it = self.items[row_to_select]
            if it.hero != cur.hero:  # found out who you were playing meanwhile
                self.chip.set(it.hero, hero_color(it.hero, self.win.s))
                if self.hero.currentText() == cur.hero:
                    self.hero.setCurrentText(it.hero)
            self.load_current()
            return
        if not self.items:
            self.unload()
            self.list.hide()  # empty state uses the full width so it sits centred
            self.stack.setCurrentIndex(0)
            return
        self.list.show()
        self.stack.setCurrentIndex(1)
        if self.list.currentRow() != row_to_select:
            self.list.setCurrentRow(row_to_select)
        else:
            self._select(row_to_select)

    def current(self) -> ClipItem | None:
        r = self.list.currentRow()
        return self.items[r] if 0 <= r < len(self.items) else None

    def _select(self, row: int) -> None:
        it = self.current()
        if not it:
            return
        self.title.setText(it.title)
        self.chip.set(it.hero, hero_color(it.hero, self.win.s))
        m = it.meta
        parts = []
        if m.get("kills"):
            parts.append(f"{m['kills']} kills in {m.get('combo_seconds', 0):.1f}s")
        if m.get("headshots"):
            parts.append(f"{m['headshots']} lethal headshot{'s' if m['headshots'] != 1 else ''}")
        parts.append(it.when.strftime("%a %b %d, %H:%M"))
        if m.get("markers"):
            parts.append("◆ press , and . to jump between kills")
        self.meta.setText("   ·   ".join(parts))
        fill_hero_combo(self.hero, self.win.s)
        self.hero.setCurrentText(it.hero)
        self.rename.clear()
        self._loaded = self._draft = None
        self.load_current()
        self._trim_changed()
        self.list.setFocus()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.load_current()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.player.player.pause()  # no sound from a page you can't see

    def load_current(self) -> None:
        """Load the selected clip into the player, unless you're in game (saves memory) or the
        window is hidden. Called again when you come back to CLUTCH, so it never stays black."""
        it = self.current()
        if self._busy or not it or self.win.gaming or not self.isVisible() or self._loaded == it.path:
            return
        self._loaded = it.path
        draft, self._draft = self._draft, None
        self.player.start_at_action = self.win.s["general"].get("start_at_action", True)
        self.player.load(it.path, autoplay=self.win.isActiveWindow(), markers=it.meta.get("markers"),
                         sounds=it.meta.get("audio_tracks"),
                         trim=draft[1] if draft and draft[0] == it.path else None)

    def unload(self) -> None:
        if self._loaded and self.player.slider.has_trim():  # put back when the clip is shown again
            self._draft = (self._loaded, self.player.trim_seconds())
        self.player.release()
        self._loaded = None

    def _trim_changed(self) -> None:
        self.keep_btn.hint = "K  ·  trimmed" if self.player.slider.has_trim() else "K  ·  Enter"
        self.keep_btn.updateGeometry()
        self.keep_btn.update()

    def export(self) -> None:
        from .widgets import ExportDialog
        it = self.current()
        if it:
            ExportDialog(it, self.win.s, self.player.trim_seconds(), self.win).exec()

    def keep(self, upload: bool = False) -> None:
        if self._busy:
            return
        self._busy = True
        try:
            dst = self._keep()
        finally:
            self._busy = False
        self.load_current()
        if dst and upload:
            from .recorder import read_sidecar
            UploadDialog(ClipItem(dst, read_sidecar(dst)), self.win.s, self.win).exec()

    def _keep(self) -> Path | None:
        it = self.current()
        if not it:
            return None
        row = self.list.currentRow()
        a, b = self.player.trim_seconds()
        duration = self.player.player.duration() / 1000
        hero, name = self.hero.currentText(), self.rename.text()  # now: new clips may arrive while it trims
        trimmed = None
        self.unload()
        if b is not None or a > 0:
            from . import editing as E
            tmp_dir = DATA_DIR / "tmp"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            tmp = tmp_dir / f"{it.path.stem}.mp4"
            try:
                trimmed = run_with_progress(self, "Trimming…", lambda cb: E.export_trim(it.path, tmp, a, b, cb,
                                                                                            all_tracks=True))
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "Couldn't trim clip", f"{e}\n\nThe clip is still in Review, untouched.")
                return None
        try:
            dst = _retry(lambda: self.win.store.keep(it, hero, name))
            self.win.stats.add("kept")
            if trimmed:
                dst = self.win.store.swap_in_trim(dst, trimmed, duration, a, b if b is not None else duration)
        except OSError as e:
            QMessageBox.warning(self, "Couldn't keep clip", str(e))
            return None
        self.win.toast.pop("Saved", f"{hero}  ·  {dst.name}", T.GOOD, 1800)
        self.refresh(keep_row=row)
        self.win.library.dirty = True
        return dst

    def discard(self) -> None:
        it = self.current()
        if self._busy or not it:  # X again while this clip is still being deleted
            return
        row = self.list.currentRow()
        self._busy = True
        try:
            self.unload()
            if bin_clip(self.win.store, it):
                self.win.stats.add("deleted")
        except OSError as e:
            QMessageBox.warning(self, "Couldn't delete clip", str(e))
            return
        finally:
            self._busy = False
        self.refresh(keep_row=row)


# =============================================================================== Settings
FIELDS = [
    ("COMBO RULES", [
        ("combo", "min_kills", "Kills needed", "int", (1, 6)),
        ("combo", "window_seconds", "…within seconds", "float", (1, 30)),
        ("combo", "count_assists", "Assists count too (2 kills must be yours)", "bool", None),
        ("combo", "min_headshots", "Lethal headshots required", "int", (0, 6)),
        ("combo", "min_score", "Or score at least (0 = off)", "float", (0, 20)),
        ("combo", "headshot_bonus", "Points per lethal headshot", "float", (0, 5)),
        ("combo", "post_roll_seconds", "Keep recording after last kill (s)", "float", (0, 15)),
        ("combo", "max_combo_seconds", "Max combo length (s)", "float", (5, 120)),
    ]),
    ("EXTRA CLIPS BY HERO", [
        ("profiles", "env", "Environmental kills, any hero", "bool", None),
        ("profiles", "sniper", "Widowmaker, Hanzo, Ashe: 2 kills, 1 headshot", "bool", None),
        ("profiles", "precision", "Cassidy, Kiriko, Sojourn…: 2 headshots", "bool", None),
        ("profiles", "burst", "Genji, Tracer, Echo…: 2 fast kills", "bool", None),
        ("profiles", "support", "Ana, Mercy, Lúcio…: 2 kills", "bool", None),
        ("profiles", "teamfight", "Tanks, Reaper, Pharah…: 3 kills in 12 s", "bool", None),
    ]),
    ("DETECTION", [
        ("detection", "kill_min_saturation", "Kill banner color strictness", "int", (40, 230)),
        ("detection", "headshot_threshold", "Headshot icon threshold", "float", (0.3, 0.99)),
        ("general", "fps", "Checks per second", "int", (5, 30)),
        ("detection", "confirm_frames", "Frames to confirm", "int", (1, 5)),
        ("general", "only_when_overwatch_focused", "Only while Overwatch is focused", "bool", None),
        ("general", "monitor", "Monitor (1 = primary)", "int", (1, 6)),
    ]),
    ("RECORDING", [
        ("recorder", "backend", "Recorder", "choice", ["obs", "hotkey", "none"]),
        ("recorder", "obs_host", "OBS host", "str", None),
        ("recorder", "obs_port", "OBS WebSocket port", "int", (1, 65535)),
        ("recorder", "obs_password", "OBS WebSocket password", "password", None),
        ("recorder", "launch_obs", "Open OBS in the tray when CLUTCH starts", "bool", None),
        ("recorder", "auto_start_replay_buffer", "Start OBS replay buffer automatically", "bool", None),
        ("recorder", "hd_video", "Record in 1080p60", "bool", None),
        ("recorder", "split_audio", "Separate sound tracks", "bool", None),
        ("recorder", "replay_buffer_seconds", "OBS replay buffer length (s)", "int", (5, 300)),
        ("recorder", "hotkey", "Hotkey backend: key to press", "str", None),
        ("recorder", "import_dir", "Hotkey backend: its clip folder", "dir", None),
        ("recorder", "review_dir", "Review folder", "dir", None),
        ("recorder", "save_dir", "Save folder (hero subfolders)", "dir", None),
        ("recorder", "export_dir", "Exports folder (Discord, Shorts, trims)", "dir", None),
        ("recorder", "filename", "File name pattern", "str", None),
    ]),
    ("APP", [
        ("general", "manual_clip_hotkey", "Clip now", "str", None),
        ("general", "record_hotkey", "Start/stop recording", "str", None),
        ("general", "keep_last_hotkey", "Keep newest clip", "str", None),
        ("general", "delete_last_hotkey", "Bin newest clip", "str", None),
        ("general", "toggle_hotkey", "Pause/resume", "str", None),
        ("general", "sound_on_clip", "Sound when a clip is saved", "bool", None),
        ("general", "toast_on_clip", "Pop-up when a clip is saved", "bool", None),
        ("general", "start_watching_on_launch", "Start watching on launch", "bool", None),
        ("general", "minimize_to_tray", "Close button minimizes to tray", "bool", None),
        ("general", "start_with_windows", "Start with Windows (hidden in the tray)", "bool", None),
        ("general", "review_cleanup_days", "Bin unreviewed clips after (days, 0 = never)", "int", (0, 365)),
    ]),
]


class SettingsPage(QWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.setObjectName("page")
        v = QVBoxLayout(self)
        v.setContentsMargins(28, 24, 28, 24)
        head = QHBoxLayout()
        head.addLayout(_page_header("SETTINGS", "Tune what counts as clip-worthy."))
        head.addStretch()
        cal = T.SlantButton("Setup & test", T.ACCENT_2, filled=False, hint="guided, ~2 minutes")
        cal.setMinimumWidth(220)
        cal.clicked.connect(self.win.open_setup)
        save = T.SlantButton("Save", T.ACCENT)
        save.clicked.connect(self.save)
        head.addWidget(cal)
        head.addWidget(save)
        v.addLayout(head)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName("page")
        grid = QGridLayout(body)
        grid.setSpacing(16)
        self.widgets: dict[tuple[str, str], tuple[str, QWidget]] = {}
        for i, (title, fields) in enumerate(FIELDS):
            box = QGroupBox(title)
            form = QFormLayout(box)
            form.setSpacing(10)
            form.setLabelAlignment(Qt.AlignRight)
            form.setRowWrapPolicy(QFormLayout.WrapLongRows)  # narrow window: field goes under its label
            for sec, key, label, kind, extra in fields:
                row_w, w = self._make(kind, extra)
                self.widgets[(sec, key)] = (kind, w)
                form.addRow(label, row_w)
            if title == "DETECTION":
                self.live = lbl("Live match scores appear here while you play.", "muted")
                self.live.setWordWrap(True)
                form.addRow("", self.live)
            if title == "RECORDING":
                test = QPushButton("Test OBS connection")
                test.setObjectName("ghost")
                test.clicked.connect(self._test_obs)
                form.addRow("", test)
            grid.addWidget(box, i // 2, i % 2, Qt.AlignTop)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        for _, w in self.widgets.values():
            if not isinstance(w, QCheckBox):
                w.setMinimumWidth(110)
        scroll.setWidget(body)
        self.scroll, self.body = scroll, body
        v.addWidget(scroll, 1)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.scroll.setMinimumWidth(self.body.minimumSizeHint().width() + 16)  # both columns always fit

    def _make(self, kind: str, extra) -> tuple[QWidget, QWidget]:
        """Returns (widget to put in the form, widget holding the value)."""
        if kind == "bool":
            w = QCheckBox()
            return w, w
        if kind == "int":
            w = QSpinBox()
            w.setRange(*extra)
            return w, w
        if kind == "float":
            w = QDoubleSpinBox()
            w.setRange(*extra)
            w.setSingleStep(0.05 if extra[1] <= 1 else 0.5)
            w.setDecimals(2)
            return w, w
        if kind == "choice":
            w = QComboBox()
            w.addItems(extra)
            return w, w
        if kind == "dir":
            holder = QWidget()
            h = QHBoxLayout(holder)
            h.setContentsMargins(0, 0, 0, 0)
            w = QLineEdit()
            b = QPushButton("…")
            b.setObjectName("ghost")
            b.setFixedWidth(42)
            b.clicked.connect(lambda: (d := QFileDialog.getExistingDirectory(self, "Choose folder", w.text()))
                              and w.setText(d))
            h.addWidget(w, 1)
            h.addWidget(b)
            return holder, w
        w = QLineEdit()
        if kind == "password":
            w.setEchoMode(QLineEdit.Password)
        return w, w

    def load(self) -> None:
        s = self.win.s
        for (sec, key), (kind, w) in self.widgets.items():
            val = s[sec][key]
            if kind == "bool":
                w.setChecked(bool(val))
            elif kind in ("int", "float"):
                w.setValue(val)
            elif kind == "choice":
                w.setCurrentText(str(val))
            else:
                w.setText(str(val))

    def collect(self) -> dict:
        s = self.win.raw_settings()
        for (sec, key), (kind, w) in self.widgets.items():
            if kind == "bool":
                s[sec][key] = w.isChecked()
            elif kind in ("int", "float"):
                s[sec][key] = w.value()
            elif kind == "choice":
                s[sec][key] = w.currentText()
            else:
                s[sec][key] = w.text()
        return s

    def save(self) -> None:
        s = self.collect()
        from .store import folder_problem
        why = next((w for k in ("review_dir", "save_dir") if (w := folder_problem(Path(s["recorder"][k])))), "")
        if why:
            QMessageBox.warning(self, "Settings not saved", why)
            return
        save_settings(s)
        self.win.apply_settings()
        self.win.toast.pop("Settings saved", "Clipper restarted with the new rules.", T.GOOD, 1800)

    def _test_obs(self) -> None:
        from .recorder import OBSRecorder, RecorderError
        cfg = self.collect()["recorder"]
        cfg["auto_start_replay_buffer"] = False
        try:
            r = OBSRecorder(cfg)
            on = r.cl.get_replay_buffer_status().output_active
            r.close()
            QMessageBox.information(self, "OBS", f"Connected. Replay buffer is {'running' if on else 'stopped'}.")
        except (RecorderError, Exception) as e:  # noqa: BLE001
            from .recorder import friendly_obs_error
            QMessageBox.warning(self, "OBS", friendly_obs_error(e) if not isinstance(e, RecorderError) else str(e))

    def show_scores(self, d: dict) -> None:
        det = self.win.s["detection"]
        kb = d.get("kill_banner", 0)
        parts = ["Kill banner visible right now" if kb > 0 else "No kill banner on screen"]
        if "headshot" in d:
            parts.append(f"headshot {d['headshot']:.2f} (needs {det['headshot_threshold']:.2f})")
        self.live.setText("   ·   ".join(parts))


# =============================================================================== Main window
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.s = load_settings()
        self.store = ClipStore(self.s)
        from .stats import Stats
        self.stats = Stats()
        # batch stat writes: nothing touches the disk mid-fight
        self._stats_timer = QTimer(self, interval=15000, timeout=self.stats.flush)
        self._stats_timer.start()
        self.bridge = Bridge()
        self.bridge.event.connect(self.on_event)
        self.thumbs = ThumbHub()
        self.toast = T.Toast()
        self.runner: LiveRunner | None = None
        self.gaming = False
        self._quitting = False
        self._session = {"kills": 0, "headshots": 0, "clips": 0}

        self.setWindowTitle("CLUTCH · Overwatch Auto-Clipper")
        self.setWindowIcon(T.app_icon())
        self.resize(1380, 860)
        # no fixed minimum: the layouts set it, so the window can't shrink past what its buttons need

        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        self.side = self._sidebar()
        h.addWidget(self.side)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        self.banner = QLabel()
        self.banner.setWordWrap(True)
        self.banner.setStyleSheet(f"background:rgba(255,77,94,0.14); color:{T.TEXT}; border-bottom:1px solid {T.DANGER};"
                                  "padding:10px 28px;")
        self.banner.hide()
        right.addWidget(self.banner)
        self.pages = QStackedWidget()
        self.review = ReviewPage(self)
        self.library = LibraryPage(self)
        self.montage_page = MontagePage(self)
        self.settings_page = SettingsPage(self)
        from .statspage import StatsPage
        self.stats_page = StatsPage(self)
        for p in (self.review, self.library, self.montage_page, self.stats_page, self.settings_page):
            self.pages.addWidget(p)
        right.addWidget(self.pages, 1)
        h.addLayout(right, 1)

        self._tray()
        self.settings_page.load()
        self.review.refresh()
        self._dark_titlebar()
        self.start_runner()
        if self.store.problem:
            self.show_banner(self.store.problem)
        self.register_hotkeys()
        # pick up clips saved by other tools / while the app was closed
        self._poll = QTimer(self, interval=5000, timeout=self._poll_review)
        self._poll.start()
        self.wizard = None
        self._sync_startup()
        self._cleanup_timer = QTimer(self, interval=3600_000, timeout=self.cleanup_review)
        self._cleanup_timer.start()
        QTimer.singleShot(20000, self.cleanup_review)
        if not self.s["general"].get("setup_done"):
            QTimer.singleShot(500, self.open_setup)

    # ---------------------------------------------------------------- layout bits
    def _sidebar(self) -> QWidget:
        side = QWidget()
        side.setObjectName("sidebar")
        side.setFixedWidth(250)
        v = QVBoxLayout(side)
        v.setContentsMargins(0, 26, 0, 18)
        v.setSpacing(2)
        logo = lbl("CLUTCH", font=T.Fonts.disp(38))
        logo.setStyleSheet(f"color:{T.ACCENT}; padding-left:22px;")
        v.addWidget(logo)
        tag = lbl("OVERWATCH AUTO-CLIPPER", "muted")
        tag.setStyleSheet(f"color:{T.MUTED}; padding-left:24px; font-size:10px; letter-spacing:2px;")
        v.addWidget(tag)
        v.addSpacing(26)

        self.nav = QButtonGroup(self)
        self.nav_btns = []
        for i, name in enumerate(["REVIEW", "LIBRARY", "MONTAGE", "STATS", "SETTINGS"]):
            b = QPushButton(name)
            b.setObjectName("nav")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            self.nav.addButton(b, i)
            self.nav_btns.append(b)
            v.addWidget(b)
        self.nav_btns[0].setChecked(True)
        self.nav.idClicked.connect(self._go)
        v.addStretch()

        card = QFrame()
        card.setObjectName("card")
        cv = QVBoxLayout(card)
        cv.setContentsMargins(14, 14, 14, 14)
        cv.setSpacing(10)
        row = QHBoxLayout()
        self.dot = T.StatusDot()
        row.addWidget(self.dot)
        self.state_lbl = lbl("STARTING", font=T.Fonts.disp(16))
        row.addWidget(self.state_lbl, 1)
        cv.addLayout(row)
        hr = QHBoxLayout()
        hr.addWidget(lbl("PLAYING", "muted"))
        hr.addStretch()
        self.hero_chip = T.HeroChip("UNKNOWN", T.MUTED)
        hr.addWidget(self.hero_chip)
        cv.addLayout(hr)
        stats = QHBoxLayout()
        self.stat_lbls = {}
        for key, name in (("kills", "KILLS"), ("headshots", "LETHAL HS"), ("clips", "CLIPS")):
            col = QVBoxLayout()
            col.setSpacing(0)
            n = lbl("0", font=T.Fonts.disp(24))
            n.setAlignment(Qt.AlignCenter)
            c = lbl(name, "muted")
            c.setAlignment(Qt.AlignCenter)
            c.setStyleSheet(f"color:{T.MUTED}; font-size:9px; letter-spacing:1px;")
            col.addWidget(n)
            col.addWidget(c)
            stats.addLayout(col)
            self.stat_lbls[key] = n
        cv.addLayout(stats)
        self.reset_btn = QPushButton("Reset kills and HS")
        self.reset_btn.setObjectName("mini")
        self.reset_btn.setCursor(Qt.PointingHandCursor)
        self.reset_btn.setToolTip("Sets these two back to 0. Your totals on the Stats page stay.")
        self.reset_btn.clicked.connect(self.reset_counters)
        cv.addWidget(self.reset_btn, 0, Qt.AlignCenter)
        btns = QHBoxLayout()
        self.pause_btn = QPushButton("Pause")
        self.pause_btn.setObjectName("ghost")
        self.pause_btn.clicked.connect(self.toggle_pause)
        clip = QPushButton("Clip now")
        clip.setObjectName("ghost")
        clip.clicked.connect(self.clip_now)
        btns.addWidget(self.pause_btn)
        btns.addWidget(clip)
        cv.addLayout(btns)
        self.hk_lbl = lbl("", "muted")
        self.hk_lbl.setAlignment(Qt.AlignCenter)
        self.hk_lbl.setWordWrap(True)
        self.hk_lbl.setStyleSheet(f"color:{T.MUTED}; font-size:10px;")
        cv.addWidget(self.hk_lbl)
        wrap = QHBoxLayout()
        wrap.setContentsMargins(14, 0, 14, 0)
        wrap.addWidget(card)
        v.addLayout(wrap)
        return side

    def _tray(self) -> None:
        self.tray = QSystemTrayIcon(T.app_icon(), self)
        self.tray.setToolTip("CLUTCH: Overwatch Auto-Clipper")
        m = QMenu()
        m.addAction("Open CLUTCH", self.show_normal)
        self.tray_pause = m.addAction("Pause", self.toggle_pause)
        m.addAction("Clip now", self.clip_now)
        m.addSeparator()
        m.addAction("Quit", self.quit)
        self.tray.setContextMenu(m)
        self.tray.activated.connect(lambda r: self.show_normal() if r == QSystemTrayIcon.Trigger else None)
        self.tray.show()

    def _dark_titlebar(self) -> None:
        if sys.platform != "win32":
            return
        try:
            val = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(int(self.winId()), 20, ctypes.byref(val), 4)
        except (AttributeError, OSError):
            pass

    # ---------------------------------------------------------------- settings / runner
    def raw_settings(self) -> dict:
        """Settings without calibration-derived regions merged in (what we write back)."""
        import json
        from .settings import DEFAULTS, SETTINGS_PATH, _merge
        data = {}
        if SETTINGS_PATH.exists():
            try:
                data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        s = _merge(DEFAULTS, data)
        s["heroes"] = copy.deepcopy(self.s["heroes"])
        return s

    def _emit(self, kind: str, data: dict) -> None:
        """Called from worker threads; harmless no-op once the window is gone."""
        try:
            self.bridge.event.emit(kind, data)
        except RuntimeError:
            pass

    def start_runner(self) -> None:
        self.runner = LiveRunner(self.s, self._emit)
        self.runner.paused = not self.s["general"]["start_watching_on_launch"]
        self.pause_btn.setText("Resume" if self.runner.paused else "Pause")
        self.runner.start()

    def apply_settings(self) -> None:
        if self.runner:
            self.runner.stop()
        self.s = load_settings()
        self.store.update(self.s)
        self._sync_startup()
        self.banner.hide()
        self.settings_page.load()
        self.start_runner()
        self.register_hotkeys()
        self.review.refresh()
        self.library.dirty = True

    def _sync_startup(self) -> None:
        if not FROZEN:  # only the installed app registers itself, never a dev run
            return
        from . import winutil
        want = bool(self.s["general"].get("start_with_windows"))
        try:
            if want != winutil.starts_with_windows():
                winutil.set_start_with_windows(want, sys.executable)
        except OSError as e:
            self.show_banner(f"Couldn't change Start with Windows: {e}")

    def cleanup_review(self) -> None:
        """Send long-forgotten review clips to the Recycle Bin (only if you turned this on)."""
        from .store import old_review_clips
        if self.gaming:
            return
        cur = self.review.current()
        n = 0
        for it in old_review_clips(self.store, int(self.s["general"].get("review_cleanup_days", 0))):
            if cur and cur.path == it.path:
                continue  # never pull the clip you're looking at
            try:
                self.store.discard(it)
                n += 1
            except OSError:
                pass
        if n:
            self.review.refresh()
            self.toast.pop("Tidied up", f"{n} old unreviewed clip{'s' if n != 1 else ''} moved to the Recycle Bin",
                           T.MUTED, 3500)

    def runner_reload_heroes(self) -> None:
        if self.runner:
            self.runner.reload_heroes()

    def set_manual_hero(self, hero: str) -> None:
        self.s["heroes"]["manual_hero"] = hero
        s = self.raw_settings()
        s["heroes"]["manual_hero"] = hero
        save_settings(s)
        if self.runner:
            self.runner.set_manual_hero(hero)
        self.hero_chip.set((hero or "AUTO").upper(), hero_color(hero, self.s) if hero else T.MUTED)
        self.library.update_mode()

    HOTKEYS = [  # (settings key, action, short label for the sidebar)
        ("manual_clip_hotkey", "clip", "clip"),
        ("record_hotkey", "record", "record"),
        ("keep_last_hotkey", "keep", "keep last"),
        ("delete_last_hotkey", "delete", "bin last"),
        ("toggle_hotkey", "toggle", "pause"),
    ]

    def _unhook_hotkeys(self) -> None:
        # remove only what we added: keyboard.unhook_all_hotkeys() crashes if none were ever registered
        import keyboard
        for h in getattr(self, "_hk_handles", []):
            try:
                keyboard.remove_hotkey(h)
            except (KeyError, ValueError, AttributeError):
                pass
        self._hk_handles = []

    def register_hotkeys(self) -> None:
        g = self.s["general"]
        self.hk_lbl.setText("\n".join(f"{g[k].upper():>7}   {lab}" for k, _, lab in self.HOTKEYS if g.get(k)))
        try:
            import keyboard
        except Exception as e:  # noqa: BLE001
            self.show_banner(f"Hotkeys unavailable: {e}")
            return
        self._unhook_hotkeys()
        bad = []
        for key, action, _ in self.HOTKEYS:
            combo = g.get(key, "").strip()
            if not combo:
                continue
            try:
                self._hk_handles.append(
                    keyboard.add_hotkey(combo, lambda a=action: self._emit("hotkey", {"a": a})))
            except Exception:  # noqa: BLE001 - unknown key name
                bad.append(combo)
        if bad:
            self.show_banner(f"Couldn't register hotkey(s): {', '.join(bad)}. Fix them in Settings > App.")

    def open_setup(self) -> None:
        from .setup_wizard import SetupWizard
        if self.wizard and self.wizard.isVisible():
            self.wizard.raise_()
            return
        self.wizard = SetupWizard(self)
        self.wizard.show()  # non-modal: you alt-tab into the game while it's open

    def calibrate(self) -> None:
        if self.runner:
            self.runner.stop()
            self.runner = None
        self.toast.pop("Calibration", "Switch to Overwatch: screenshot in 5 seconds.", T.ACCENT_2, 4000)
        self.cal = QProcess(self)
        self.cal.finished.connect(lambda *_: self.apply_settings())
        args = ["--calibrate", "--delay", "5"]
        if FROZEN:
            self.cal.start(sys.executable, args)
        else:
            self.cal.start(sys.executable, [str(APP_DIR / "app.py")] + args)

    def keep_last(self) -> None:
        """Keep the newest review clip from inside the game (hero as detected)."""
        if self.review._busy:
            return
        items = self.store.review_clips()
        if not items:
            self.toast.pop("Nothing to keep", "No clips waiting in Review.", T.MUTED, 1800)
            return
        it = items[0]
        if self.review.current() and self.review.current().path == it.path:
            self.review.unload()
        self.review._busy = True
        try:
            dst = _retry(lambda: self.store.keep(it, it.hero))
            self.stats.add("kept")
        except OSError as e:
            self.toast.pop("Couldn't keep clip", str(e), T.DANGER)
            return
        finally:
            self.review._busy = False
        self.toast.pop("Kept", f"{it.hero}  ·  {dst.name}", T.GOOD, 2000)
        self.library.dirty = True
        if not self.gaming:
            self.review.refresh()
        else:
            self.set_review_count(len(items) - 1)

    def delete_last(self) -> None:
        if self.review._busy:  # still working on the last press
            return
        items = self.store.review_clips()
        if not items:
            self.toast.pop("Nothing to delete", "No clips waiting in Review.", T.MUTED, 1800)
            return
        it = items[0]
        if self.review.current() and self.review.current().path == it.path:
            self.review.unload()
        self.review._busy = True
        try:
            if bin_clip(self.store, it):
                self.stats.add("deleted")
        except OSError as e:
            self.toast.pop("Couldn't delete clip", str(e), T.DANGER)
            return
        finally:
            self.review._busy = False
        self.toast.pop("Binned", f"{it.title}  ·  moved to Recycle Bin", T.DANGER, 2000)
        if not self.gaming:
            self.review.refresh()
        else:
            self.set_review_count(len(items) - 1)

    def toggle_record(self) -> None:
        if self.runner:
            self.runner.toggle_record()

    # ---------------------------------------------------------------- actions
    def toggle_pause(self) -> None:
        if not self.runner:
            return
        self.runner.paused = not self.runner.paused
        self.pause_btn.setText("Resume" if self.runner.paused else "Pause")
        self.tray_pause.setText("Resume" if self.runner.paused else "Pause")
        if self.s["general"]["sound_on_clip"]:
            from .winutil import beep
            threading.Thread(target=beep, args=("off" if self.runner.paused else "on",), daemon=True).start()

    def clip_now(self) -> None:
        if self.runner:
            self.runner.clip_now()

    def reset_counters(self) -> None:
        """Zero the sidebar's kills and lethal headshots. All-time stats aren't touched."""
        for key in ("kills", "headshots"):
            self._session[key] = 0
            self.stat_lbls[key].setText("0")

    def set_review_count(self, n: int) -> None:
        self.nav_btns[0].setText(f"REVIEW   ({n})" if n else "REVIEW")

    def set_montage_progress(self, pct: int | None) -> None:
        self.nav_btns[2].setText("MONTAGE" if pct is None else f"MONTAGE   ({pct}%)")

    def show_banner(self, msg: str) -> None:
        self.banner.setText(msg)
        if self.is_full:
            self._had_banner = True  # shown once you leave full screen
        else:
            self.banner.show()

    def set_gaming(self, on: bool) -> None:
        """While Overwatch has focus the window does as little as possible."""
        if on == self.gaming:
            return
        self.gaming = on
        self.thumbs.set_paused(on)
        self.dot.set_animating(not on)
        if on:
            self.review.unload()
            self.library.unload()
            self.montage_page.unload()
        else:  # back from the game: pick up clips saved meanwhile and load the one you're on
            self.review.refresh()
            self.review.load_current()
            self.library.load_current()
            self.montage_page.load_current()

    def changeEvent(self, e) -> None:
        super().changeEvent(e)
        if e.type() == QEvent.ActivationChange and self.isActiveWindow():
            self.review.load_current()
            self.library.load_current()
            self.montage_page.load_current()

    def _go(self, i: int) -> None:
        if i == 1 and self.pages.currentIndex() == 1:
            self.library.show_heroes()  # LIBRARY again: back to the hero list
        self.pages.setCurrentIndex(i)

    is_full = False

    def set_fullscreen(self, on: bool) -> None:
        """Full screen for the clip you're watching: this same window, without the sidebar."""
        if on == self.is_full:
            return
        self.is_full = on
        self.side.setVisible(not on)
        if on:
            self._was_max = self.isMaximized()
            self._had_banner = not self.banner.isHidden()
            self.banner.hide()
            self.showFullScreen()
        else:
            self.showMaximized() if self._was_max else self.showNormal()
            self.banner.setVisible(self._had_banner)

    def _poll_review(self) -> None:
        if self.gaming:
            return
        n = len(self.store.review_clips())
        if n != len(self.review.items):
            self.review.refresh()

    # ---------------------------------------------------------------- events
    def on_event(self, kind: str, d: dict) -> None:
        if kind == "state":
            st = d["state"]
            self.dot.set_state(st)
            self.state_lbl.setText({"watching": "WATCHING", "waiting": "WAITING",
                                    "paused": "PAUSED"}[st])
            self.set_gaming(st == "watching")
        elif kind in ("kill", "headshot"):
            key = "kills" if kind == "kill" else "headshots"
            self._session[key] += 1
            self.stats.add(key, self.runner.engine.hero if self.runner and self.runner.engine else "")
            self.stat_lbls[key].setText(str(self._session[key]))
        elif kind in ("death", "ult_kill"):  # for the Stats page afterwards; nothing shows while you play
            hero = self.runner.engine.hero if self.runner and self.runner.engine else ""
            self.stats.death(hero, d["kills"]) if kind == "death" else self.stats.add("ult_kills", hero)
        elif kind == "combo":
            self.dot.set_state("combo")
            self.state_lbl.setText("COMBO!")
        elif kind == "hero":
            hero = d["hero"]
            self.hero_chip.set(hero.upper(), hero_color(hero, self.s))
        elif kind == "clip":
            req, hero = d["req"], d["hero"]
            self._session["clips"] += 1
            if d.get("path"):
                self.stats.clip(hero, req.kills, req.headshots, req.label)
            self.stat_lbls["clips"].setText(str(self._session["clips"]))
            self.dot.set_state("watching" if self.gaming else "waiting")
            self.state_lbl.setText("WATCHING" if self.gaming else "WAITING")
            title = {"Double": "Double kill", "Triple": "Triple kill", "Quad": "Quad kill", "Penta": "Penta kill",
                     "TeamWipe": "Team wipe", "Manual": "Clipped", "EnvKill": "Environmental kill"}.get(req.label, req.label)
            hs = f", {req.headshots} lethal HS" if req.headshots else ""
            sub = f"{hero}  ·  {req.kills} kill{'s' * (req.kills != 1)}{hs}  ·  ready to review"
            if self.s["general"]["toast_on_clip"]:
                self.toast.pop(title, sub, hero_color(hero, self.s))
            if self.s["general"]["sound_on_clip"]:
                from .winutil import beep
                threading.Thread(target=beep, daemon=True).start()
            if not self.gaming:
                self.review.refresh()
        elif kind == "recorder":
            if not d["ok"]:
                self._recorder_msg = d["msg"]
                self.show_banner(d["msg"])
            elif getattr(self, "_recorder_msg", None) and self.banner.text() == self._recorder_msg:
                self._recorder_msg = None
                self.banner.hide()  # OBS problem fixed itself (e.g. you opened OBS)
        elif kind == "error":
            if d.get("fatal"):
                self.dot.set_state("error")
                self.state_lbl.setText("SETUP NEEDED")
            self.show_banner(d["msg"])
            if d["msg"].startswith("Saving clip failed"):
                # you're probably in game: say so on screen, not just in the app window
                self.toast.pop("Clip not saved", d["msg"].split(": ", 1)[-1], T.DANGER, 6000)
        elif kind == "relabeled":
            if not self.gaming:
                self.review.refresh()
        elif kind == "warn":
            self.toast.pop("Heads up", d["msg"], T.ACCENT, 5000)
        elif kind == "scores":
            if not self.gaming or self.isVisible():
                self.settings_page.show_scores(d)
        elif kind == "record":
            if d["on"]:
                self.toast.pop("● Recording", "Full OBS recording started. Same key stops it.", T.DANGER, 2500)
            else:
                self.toast.pop("Recording saved", d.get("path") or "Saved to your OBS recordings folder.", T.GOOD)
        elif kind == "hotkey":
            {"clip": self.clip_now, "toggle": self.toggle_pause, "record": self.toggle_record,
             "keep": self.keep_last, "delete": self.delete_last}[d["a"]]()

    # ---------------------------------------------------------------- window
    def show_normal(self) -> None:
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized | Qt.WindowActive)
        self.raise_()
        self.activateWindow()
        self.review.refresh()
        self.library.load_current()

    def closeEvent(self, e) -> None:
        if self.s["general"]["minimize_to_tray"] and not self._quitting:
            e.ignore()
            if self.is_full:
                self.library.clip.toggle_fullscreen()
            self.review.unload()
            self.library.unload()
            self.montage_page.unload()
            self.hide()
            self.tray.showMessage("CLUTCH is still clipping", "Right-click the tray icon to quit.",
                                  QSystemTrayIcon.Information, 2500)
            return
        if not self._quitting and not self._ok_to_quit():
            e.ignore()
            return
        self._shutdown()
        e.accept()
        QApplication.quit()  # the app outlives its window on purpose, so say it's over

    def _ok_to_quit(self) -> bool:
        """Quitting stops a montage that's being made, so ask first."""
        if common.working:
            QMessageBox.information(self, "Quit CLUTCH", "CLUTCH is still finishing a video. Quit when it's done.")
            return False
        return not self.montage_page.running or QMessageBox.question(
            self, "Quit CLUTCH", "A montage is still being made. Quit and lose it?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def quit(self) -> None:
        if not self._ok_to_quit():
            return
        self._quitting = True
        self._shutdown()
        QApplication.quit()

    def _shutdown(self) -> None:
        try:
            self.stats.flush()
        except OSError:
            pass
        self.montage_page.shutdown()
        if self.runner:
            self.runner.stop()
        try:
            self._unhook_hotkeys()
        except Exception:  # noqa: BLE001
            pass
        self.tray.hide()


INSTANCE_KEY = "clutch-ow-clipper-single-instance"


def _setup_logging() -> Path:
    """No console in the installed app: send output and crashes to data/clutch.log."""
    import logging
    import traceback
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    log = DATA_DIR / "clutch.log"
    if sys.stdout is None or sys.stderr is None or FROZEN:
        f = open(log, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - lives for the process
        sys.stdout = sys.stderr = f
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # obsws-python logs connection parameters, including the password, at INFO: keep those out of the log
    logging.getLogger("obsws_python").setLevel(logging.ERROR)

    def hook(tp, val, tb):
        text = "".join(traceback.format_exception(tp, val, tb))
        print(text, file=sys.stderr)
        try:
            QMessageBox.critical(None, "CLUTCH hit an error", f"{val}\n\nDetails were written to:\n{log}")
        except Exception:  # noqa: BLE001
            pass
    sys.excepthook = hook
    return log


def main() -> int:
    from PySide6.QtNetwork import QLocalServer, QLocalSocket

    _setup_logging()
    if sys.platform == "win32" and not FROZEN:
        # running from source via pythonw: give the taskbar our own identity/icon instead of Python's
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("clutch.owclipper")
        except (AttributeError, OSError):
            pass
    app = QApplication(sys.argv)
    app.setApplicationName("CLUTCH")
    app.setWindowIcon(T.app_icon())
    app.setQuitOnLastWindowClosed(False)

    # Single instance: launching again just brings the running window to the front.
    sock = QLocalSocket()
    sock.connectToServer(INSTANCE_KEY)
    if sock.waitForConnected(300):
        sock.write(b"show")
        sock.waitForBytesWritten(300)
        return 0
    QLocalServer.removeServer(INSTANCE_KEY)
    server = QLocalServer()
    server.listen(INSTANCE_KEY)

    if FROZEN:
        from .winutil import ensure_shortcuts
        threading.Thread(target=ensure_shortcuts, args=(sys.executable, DATA_DIR / ".shortcuts"),
                         daemon=True).start()
    T.Fonts.init()
    app.setFont(QFont(T.Fonts.body, 10))
    app.setStyleSheet(T.stylesheet())
    w = MainWindow()
    server.newConnection.connect(lambda: (server.nextPendingConnection(), w.show_normal()))
    if "--tray" not in sys.argv:
        w.show()
    return app.exec()
