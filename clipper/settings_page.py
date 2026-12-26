"""The Settings page. FIELDS lists every setting it can show; the file may hold more, which it leaves alone."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGridLayout, QGroupBox,
                               QHBoxLayout, QLineEdit, QMessageBox, QPushButton, QScrollArea, QSpinBox, QVBoxLayout,
                               QWidget)

from . import theme as T
from .common import page_header as _page_header
from .settings import save_settings
from .widgets import lbl

if TYPE_CHECKING:
    from .gui import MainWindow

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
