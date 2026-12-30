"""The Settings page. FIELDS lists every setting it can show; the file may hold more, which it leaves alone.

Saving starts from the file and writes only what you changed, so a value the page can't show exactly (0.755 in a box
with two decimals, a recorder it doesn't know) is never rounded or lost just because the page was open."""
from __future__ import annotations

import copy
import re
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout,
                               QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget)

from . import settings as S
from . import theme as T, whatsnew
from .backup_ui import BackupPanel
from .combo import ClipRequest
from .controls import Dropdown, EmptyState, PageHeader, button, card, label, no_wheel
from .recorder import format_name
from .settings import FROZEN, MANUAL_MAX, MANUAL_MIN, manual_seconds, save_settings
from .store import folder_problem

if TYPE_CHECKING:
    from .gui import MainWindow

Key = tuple[str, str]  # (section of the settings file, name in it)

# (page section, one line about it, rows). A row is (file section, name, label, kind, extra, caption), where extra is
# for numbers (lowest, highest, unit, word shown for 0) and for a choice or a length its (word, stored value) pairs.
# kind "head" is only a heading between rows.
FIELDS = [
    ("Clips", "What counts as a play worth saving.", [
        ("combo", "min_kills", "Kills needed", "int", (1, 6, "", ""), "This many kills close together make a clip."),
        ("combo", "window_seconds", "Time for those kills", "float", (1, 30, " s", ""),
         "A multi-kill the game is still counting may take longer."),
        ("combo", "count_assists", "Assists count too", "bool", None,
         "An assist can fill in for a kill, as long as 2 of the kills are yours."),
        ("combo", "min_headshots", "Headshot kills needed", "int", (0, 6, "", ""),
         "Works once CLUTCH knows your name: see Setup. 0 turns this off."),
        ("combo", "skip_bots", "Don't clip bots", "bool", None,
         "No clips by themselves in the Practice Range or against AI heroes. Kills are still counted, and Clip now "
         "still works, but clips of bots never count for your rank. Needs your name (see Setup) and the game in English."),
        ("combo", "post_roll_seconds", "Keep recording after the last kill", "float", (0, 15, " s", ""),
         "The clip is saved this long after your last kill."),
        ("", "", "Clips you save yourself", "head", None, "With the Clip now key, or by saying \"Clutch, clip that\"."),
        ("recorder", "manual_clip_seconds", "Manual clip length", "length",
         (("Whole replay", 0), ("15 seconds", 15), ("30 seconds", 30), ("1 minute", 60)),
         "Counted back from the moment you ask for it. Whole replay is everything OBS remembers, normally 30 seconds. "
         "For a longer clip CLUTCH makes OBS remember more, which uses more memory. Automatic clips stay as they are."),
        ("", "", "Extra clips by hero", "head", None, "Smaller plays that are saved as well, on top of the rule above."),
        ("profiles", "env", "Environmental kills", "bool", None,
         "Knocking someone off the map makes a clip on any hero, even a single kill."),
        ("profiles", "eat", "Eaten ultimates: D.Va, Sigma and Orisa", "bool", None,
         "Eating an enemy ultimate makes a clip, even without a kill. Needs your name: see Setup."),
        ("profiles", "sniper", "Ashe, Hanzo and Widowmaker", "bool", None,
         "2 kills in 8 seconds, at least 1 by headshot."),
        ("profiles", "precision", "Cassidy, Freja, Illari, Kiriko, Sojourn and Zenyatta", "bool", None,
         "2 headshot kills in 6 seconds."),
        ("profiles", "burst", "Genji, Tracer, Echo, Sombra and other divers", "bool", None, "2 kills in 2.5 seconds."),
        ("profiles", "support", "Ana, Mercy, Lúcio and other supports", "bool", None, "2 kills in 5 seconds."),
        ("profiles", "teamfight", "Tanks, Reaper, Pharah and other team fighters", "bool", None,
         "3 kills in 12 seconds."),
    ]),
    ("Recording", "What records your clips, and how.", [
        ("recorder", "backend", "Recorder", "choice", (("OBS", "obs"), ("Hotkey", "hotkey"), ("None", "none")),
         "OBS does everything. Hotkey presses the save key of another recorder, like ShadowPlay. "
         "With None, no clips are saved."),
        ("recorder", "hd_video", "Record in 1080p60", "bool", None,
         "Raises OBS to your screen's size, up to 1080p, at 60 fps. It never lowers OBS's quality, and turning this "
         "off doesn't change OBS back."),
        ("recorder", "split_audio", "Separate sound tracks", "bool", None,
         "Game, Discord, mic and Spotify each get their own track, so you can choose what to hear and export."),
        ("recorder", "replay_buffer_seconds", "OBS replay length", "int", (5, 300, " s", ""),
         "Set this to the same length as in OBS. CLUTCH saves a play before it gets too long to fit. If CLUTCH made OBS's "
         "longer for your manual clips, leave this as it is."),
        ("recorder", "launch_obs", "Open OBS when CLUTCH starts", "bool", None,
         "Opens it in the tray, and again if it gets closed. Only for OBS on this PC."),
        ("recorder", "auto_start_replay_buffer", "Start the replay buffer right away", "bool", None,
         "Clips come from it, so even with this off CLUTCH turns it on within a minute."),
        ("recorder", "obs_password", "OBS password", "password", None,
         "In OBS: Tools > WebSocket Server Settings > Show Connect Info."),
        ("recorder", "hotkey", "Your recorder's save key", "str", None,
         "CLUTCH presses this to save a clip. ShadowPlay uses alt+f10."),
        ("recorder", "import_dir", "Your recorder's clip folder", "dir", None,
         "New clips are moved from here into Review. Leave it empty and they stay where they are."),
    ]),
    ("Folders", "Where clips go, and how their files are made.", [
        ("recorder", "review_dir", "New clips", "dir", None,
         "They wait here until you keep or delete them. Clips you already have aren't moved when you change this."),
        ("recorder", "save_dir", "Saved clips", "dir", None,
         "Clips you keep, in a folder for each hero. Changing this doesn't move them either."),
        ("recorder", "export_dir", "Exports", "dir", None, "Trimmed, Discord and Shorts versions."),
        ("recorder", "filename", "File names", "wide", None,
         "You can use {date}, {time}, {label}, {kills}, {headshots}, {score} and {hero}."),
        ("recorder", "discord_mb", "Discord size limit", "int", (5, 500, " MB", ""),
         "Discord versions are made to fit under this. 20 works for everyone, Nitro Basic allows 50 and Nitro 500."),
    ]),
    ("Shortcuts", "They work inside the game too. Write them like alt+c, or leave one empty to turn it off.", [
        ("general", "manual_clip_hotkey", "Clip now", "str", None, "Saves what just happened, without waiting for kills. Clips has its length."),
        ("general", "voice_clip", "Say \"Clutch, clip that\"", "bool", None,
         "Does the same as Clip now. \"Metal, clip that\" and \"Hey Clutch\" work too. Your microphone is open as long as "
         "Overwatch is, also when you're in another window, unless CLUTCH is paused. Windows does the listening on this PC, for these words only: nothing you say is "
         "saved or sent. Needs English speech recognition in Windows."),
        ("general", "keep_last_hotkey", "Keep newest clip", "str", None, "Moves the newest clip in Review to your Library."),
        ("general", "delete_last_hotkey", "Delete newest clip", "str", None,
         "Moves the newest clip in Review to Recently deleted."),
        ("general", "record_hotkey", "Start or stop recording", "str", None,
         "A full recording, made by OBS in its own folder."),
        ("general", "toggle_hotkey", "Pause or resume", "str", None,
         "While paused CLUTCH doesn't look for kills. Clip now still works."),
    ]),
    ("Coach", "Reviews are made from your videos once you've left the game, at the lowest priority.", [
        ("coach", "auto_recordings", "Review full recordings", "bool", None,
         "Goes through each match you record and says what to work on. A long one takes a while."),
        ("coach", "auto_clips", "Review new clips", "bool", None,
         "Mostly to measure your aim. With this off you can still press Review on the Coach page."),
    ]),
    ("App", "How CLUTCH starts, tells you things and tidies up.", [
        ("general", "sound_on_clip", "Sounds", "bool", None,
         "Short beeps when a clip is saved and when you pause or resume. With this off CLUTCH makes no noise at all."),
        ("general", "start_with_windows", "Start with Windows", "bool", None, "Opens hidden in the tray when you sign in."),
        ("general", "start_watching_on_launch", "Start watching on launch", "bool", None,
         "With this off, CLUTCH starts paused."),
        ("general", "minimize_to_tray", "Keep running when I close the window", "bool", None,
         "CLUTCH stays in the tray and keeps clipping. With this off, closing the window quits it."),
        ("general", "toast_on_clip", "Show a pop-up when a clip is saved", "bool", None,
         "Appears at the right of the screen for a few seconds."),
        ("general", "check_updates", "Tell me when there's a new version", "bool", None,
         "Asks GitHub once a day. Nothing about you or your clips is sent, and nothing installs unless you press Update."),
        ("general", "start_at_action", "Start clips at the action", "bool", None,
         "Playback begins 3 seconds before the first kill. The clip itself isn't cut."),
        ("general", "bin_days", "Keep deleted clips for", "int", (0, 365, " days", ""),
         "You can restore them until then. After that they go to the Windows Recycle Bin. With 0 they go there at the "
         "next clean-up, about once an hour."),
        ("general", "review_cleanup_days", "Delete unreviewed clips after", "int", (0, 365, " days", "Never"),
         "Clips left in Review this long move to Recently deleted. 0 means never."),
    ]),
    ("Backups", "One a day by itself, so a damaged file or a new PC doesn't cost you your clip names and stats.", [
        ("", "backups", "Backups", "panel", None, "backup restore back up copy safety lost damaged"),
    ]),
    ("Advanced", "These are already set well for most people.", [
        ("general", "monitor", "Monitor", "int", (1, 6, "", ""), "The screen Overwatch is on. 1 is usually the main one."),
        ("general", "only_when_overwatch_focused", "Only watch while Overwatch is in front", "bool", None,
         "Best left on. With it off CLUTCH acts as if you're always playing, so clips won't play in this window."),
        ("", "", "Kill detection", "head", None, ""),
        ("general", "fps", "Checks per second", "int", (5, 30, "", ""),
         "How often CLUTCH looks at the screen while you play. More checks use more of your processor."),
        ("detection", "confirm_frames", "Checks to be sure", "int", (1, 5, "", ""),
         "A kill counts once it has been seen in this many checks in a row."),
        ("detection", "kill_min_saturation", "How red a kill banner must be", "int", (40, 230, "", ""),
         "Lower this if kills are missed. Raise it if kills are counted that didn't happen. Only matters while enemies are red."),
        ("detection", "headshot_threshold", "How closely the headshot icon must match", "float", (0.3, 0.99, "", ""),
         "Lower this if headshots are missed. Raise it if normal kills are counted as headshots."),
        ("", "", "Score", "head", None, "Another way for a play to become a clip. A kill is normally worth 1 point."),
        ("combo", "min_score", "Points that make a clip", "float", (0, 20, "", "Off"),
         "Reaching this makes a clip even with fewer kills than usual. 0 turns it off."),
        ("combo", "headshot_bonus", "Extra points for a headshot kill", "float", (0, 5, "", ""), "Added to the kill's own point."),
        ("combo", "max_combo_seconds", "Longest play", "float", (5, 120, " s", ""),
         "A clip is saved this long after the first kill, even if the kills keep coming. With OBS it's at most 6 s "
         "less than the replay length."),
        ("", "", "OBS connection", "head", None, ""),
        ("recorder", "obs_host", "Address", "str", None, "localhost means this PC."),
        ("recorder", "obs_port", "Port", "int", (1, 65535, "", ""), "The same number as in OBS's WebSocket settings."),
    ]),
]
ONLY_FOR = {  # rows that do nothing unless this recorder is chosen
    **{("recorder", k): "obs" for k in ("manual_clip_seconds", "hd_video", "split_audio", "replay_buffer_seconds", "launch_obs",
                                        "auto_start_replay_buffer", "obs_password", "obs_host", "obs_port")},
    ("recorder", "hotkey"): "hotkey", ("recorder", "import_dir"): "hotkey",
}
SHORTCUTS = [f[1] for title, _, rows in FIELDS if title == "Shortcuts" for f in rows if f[3] == "str"]
BACKEND = ("recorder", "backend")


class Decimal(QDoubleSpinBox):
    """Shows 8 and 3.5, not 8.00 and 3.50."""

    def textFromValue(self, v: float) -> str:
        text = super().textFromValue(v)
        return text.rstrip("0").rstrip(".,") if any(c in text for c in ".,") else text


class LengthPicker(QWidget):
    """A few lengths to choose from, and a box for any other. value() is in seconds; while the box holds something that
    isn't a length CLUTCH can use, it's the text itself, and length_problem says what's wrong with it."""
    changed = Signal()
    CUSTOM = -1

    def __init__(self, options):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(T.S2)
        self.menu = Dropdown()
        for word, seconds in options:
            self.menu.addItem(word, seconds)
        self.menu.insertSeparator(self.menu.count())
        self.menu.addItem("Custom…", self.CUSTOM)
        v.addWidget(self.menu)
        self.custom = QWidget()
        c = QVBoxLayout(self.custom)
        c.setContentsMargins(0, 0, 0, 0)
        c.setSpacing(T.S1)
        self.box = QLineEdit()
        self.box.setPlaceholderText("45 s or 1:30")
        self.box.setMaxLength(20)
        self.box.setAccessibleName("Custom length")
        c.addWidget(self.box)
        self.hint = label("", "caption", T.MUTED, wrap=True)
        c.addWidget(self.hint)
        v.addWidget(self.custom)
        self.custom.hide()
        self.setFocusProxy(self.menu)
        self._last = 0  # the last length that was fine, to begin a custom one with
        self.menu.currentIndexChanged.connect(self._show)
        self.menu.activated.connect(self._picked)
        self.box.textChanged.connect(self._show)
        self.box.editingFinished.connect(self._tidy)
        self._show()

    def setAccessibleName(self, name: str) -> None:
        super().setAccessibleName(name)
        self.menu.setAccessibleName(name)

    def setAccessibleDescription(self, words: str) -> None:
        super().setAccessibleDescription(words)
        self.menu.setAccessibleDescription(words)

    def value(self) -> int | str:
        if self.menu.currentData() != self.CUSTOM:
            return self.menu.currentData()
        text = self.box.text().strip()
        return text if length_problem(text) else read_length(text)

    def set_value(self, seconds: int | str) -> None:
        """Text is something you were still writing."""
        i = self.menu.findData(seconds) if isinstance(seconds, int) else -1
        if i < 0:
            self.box.setText(seconds if isinstance(seconds, str) else length_words(seconds))
            i = self.menu.findData(self.CUSTOM)
        self.menu.setCurrentIndex(i)

    def edit(self) -> None:
        """The keyboard goes to where the length is wrong."""
        self.box.setFocus()
        self.box.selectAll()

    def _picked(self, _i: int) -> None:
        if self.menu.currentData() == self.CUSTOM:
            if not self.box.text().strip():  # begin with what it was
                self.box.setText(length_words(self._last or 30))
            self.edit()

    def _tidy(self) -> None:
        if isinstance(self.value(), int):
            self.box.setText(length_words(self.value()))

    def _show(self, *_) -> None:
        on = self.menu.currentData() == self.CUSTOM
        self.custom.setVisible(on)
        now = self.value()
        if isinstance(now, int):
            self._last = now
        self.hint.setText(f"Saves the last {length_words(now, True)}." if on and isinstance(now, int) else
                          f"{length_words(MANUAL_MIN, True).capitalize()} to {length_words(MANUAL_MAX, True)}. "
                          "Write it like 45 s, 1:30 or 2 min.")
        self.changed.emit()


class Row(QWidget):
    """One setting: its name and caption, the control, and what's wrong with it, if anything."""

    def __init__(self, name: str, caption: str, kind: str, control: QWidget, value: QWidget):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(T.S1)
        self.caption = label(caption, "caption", T.MUTED, wrap=True)
        value.setAccessibleName(name)
        value.setAccessibleDescription(caption)
        if kind == "bool":
            v.addWidget(control, 0, Qt.AlignLeft)
            under = QHBoxLayout()
            under.setContentsMargins(29, 0, 0, 0)  # lines up with the words beside the box
            under.addWidget(self.caption)
            v.addLayout(under)
        else:
            title = label(name, wrap=True)
            title.setBuddy(value)
            words = QVBoxLayout()
            words.setSpacing(2)
            words.addWidget(title)
            words.addWidget(self.caption)
            words.addStretch()
            if kind in ("dir", "wide"):
                v.addLayout(words)
                v.addSpacing(T.S1)
                v.addWidget(control)
            else:
                h = QHBoxLayout()
                h.setSpacing(T.S5)
                h.addLayout(words, 1)
                control.setFixedWidth(240)
                h.addWidget(control, 0, Qt.AlignTop)
                v.addLayout(h)
        self.error = label("", "caption", T.DANGER, wrap=True)
        self.error.setTextFormat(Qt.PlainText)
        self.error.hide()
        (value.custom.layout() if kind == "length" else v).addWidget(self.error)
        self.value = value

    def set_error(self, why: str) -> None:
        self.error.setText(why)
        self.error.setVisible(bool(why))
        w = self.value
        if isinstance(w, LengthPicker):  # it's said right under the box, in place of the hint
            w.hint.setVisible(not why)
            w = w.box
        if bool(w.property("bad")) != bool(why):
            w.setProperty("bad", bool(why))
            w.style().unpolish(w)
            w.style().polish(w)


class SettingsPage(QWidget):
    COMPACT = 900  # narrower than this, the section list becomes a dropdown

    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.setObjectName("page")
        self.widgets: dict[Key, tuple[str, QWidget]] = {}
        self.rows: dict[Key, Row] = {}
        self._shown: dict[Key, object] = {}  # what each control says for the saved settings
        self._loading = False
        self._section = 0
        self._small: bool | None = None
        self._scores: dict = {}

        v = QVBoxLayout(self)
        gutter = T.S3  # the scroll bar runs in the page's own margin, so the cards line up with the header
        v.setContentsMargins(T.MARGIN, T.MARGIN, T.MARGIN - gutter, T.MARGIN)
        v.setSpacing(T.S4)
        head = PageHeader("SETTINGS", "What gets clipped, how it's recorded and where it goes.")
        head.add(button("Setup and test", lambda: self.win.open_setup(),
                        tip="Checks your kills, your name and OBS with you. You can also teach a hero here."))
        head.layout().setContentsMargins(0, 0, gutter, 0)
        v.addWidget(head)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search settings")
        self.search.setAccessibleName("Search settings")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda *_: self._refresh(top=True))
        self.picker = Dropdown()
        self.picker.setAccessibleName("Section")
        self.picker.addItems([title for title, _, _ in FIELDS])
        self.picker.activated.connect(self.open_section)
        self.narrow = QHBoxLayout()
        self.narrow.setSpacing(T.S2)
        self.narrow.setContentsMargins(0, 0, gutter, 0)
        self.narrow.addWidget(self.picker, 1)
        v.addLayout(self.narrow)

        main = QHBoxLayout()
        main.setSpacing(T.S5)
        self.side = QWidget()
        self.side.setFixedWidth(180)
        self.side_box = QVBoxLayout(self.side)
        self.side_box.setContentsMargins(0, 0, 0, 0)
        self.side_box.setSpacing(T.S1)
        self.side_box.addWidget(self.search)
        self.side_box.addSpacing(T.S2)
        self.side_box.addWidget(self._section_list())
        self.side_box.addStretch()
        main.addWidget(self.side)

        body = QWidget()
        body.setObjectName("page")
        b = QVBoxLayout(body)
        b.setContentsMargins(0, 0, T.S3, 0)
        b.setSpacing(T.S3)
        self.parts: list[tuple[QWidget, list[tuple[QWidget, str, object]]]] = [self._part(*f) for f in FIELDS]
        for panel, _ in self.parts:
            b.addWidget(panel)
        self.nothing = EmptyState("search", "No settings match", "", ("Clear search", self.search.clear))
        b.addWidget(self.nothing)
        b.addStretch(1)  # all of the room to spare, or the card would share it
        self.scroll, self.body = QScrollArea(), body
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFocusPolicy(Qt.NoFocus)
        self.scroll.setWidget(body)
        bar = self.scroll.verticalScrollBar()  # it takes its room from the margin, so the cards stay put
        bar.rangeChanged.connect(lambda _low, high: b.setContentsMargins(
            0, 0, max(0, T.S3 - bar.sizeHint().width()) if high else T.S3, 0))
        column = QVBoxLayout()
        column.setSpacing(T.S3)
        column.addWidget(self.scroll, 1)
        low = QHBoxLayout()
        low.setContentsMargins(0, 0, T.S3, 0)  # as wide as the cards above it
        low.addWidget(self._unsaved_bar())
        column.addLayout(low)
        holder = QWidget()
        holder.setMaximumWidth(860 + T.S3)
        holder.setLayout(column)
        column.setContentsMargins(0, 0, 0, 0)
        main.addWidget(holder, 1000)
        main.addStretch(1)
        v.addLayout(main, 1)

        no_wheel(self)
        self.widgets[BACKEND][1].currentIndexChanged.connect(lambda *_: self._refresh())
        self.widgets[("recorder", "filename")][1].textChanged.connect(self._name_example)
        self._refresh()

    # ---------------------------------------------------------------- building
    def _section_list(self) -> QWidget:
        box = QWidget()
        box.setStyleSheet(f"""
            QPushButton {{ text-align: left; padding: 9px 12px; background: transparent; border: none;
                border-left: 3px solid transparent; color: {T.TEXT_2}; }}
            QPushButton:hover {{ background: {T.HOVER}; color: {T.TEXT}; }}
            QPushButton:checked {{ background: {T.RAISED}; border-left-color: {T.ACCENT}; color: {T.TEXT}; }}
            QPushButton[ring="true"]:focus {{ border: 2px solid {T.ACCENT_2}; padding: 7px 10px 7px 13px; }}""")
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        self.nav = QButtonGroup(self)
        for i, (title, _, _) in enumerate(FIELDS):
            b = QPushButton(title)
            b.setCheckable(True)
            b.setFocusPolicy(Qt.TabFocus)
            self.nav.addButton(b, i)
            v.addWidget(b)
        self.nav.button(0).setChecked(True)
        self.nav.idClicked.connect(self.open_section)
        return box

    def _part(self, title: str, about: str, fields: list) -> tuple[QWidget, list]:
        panel, v = card(gap=T.S4)
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(label(title, "section"))
        words.addWidget(label(about, "body", T.TEXT_2, wrap=True))
        v.addLayout(words)
        rows = []  # (widget, words to search in, its key; for a heading, the text again)
        heading = ""
        for sec, key, name, kind, extra, caption in fields:
            if kind == "head":
                heading = f"{name} {caption}"
                w = QWidget()
                h = QVBoxLayout(w)
                h.setContentsMargins(0, 0, 0, 0)
                h.setSpacing(2)
                line = QFrame()
                line.setFixedHeight(1)
                line.setStyleSheet(f"background:{T.LINE};")
                h.addWidget(line)
                h.addSpacing(T.S3)
                h.addWidget(label(name, "strong"))
                if caption:
                    h.addWidget(label(caption, "caption", T.MUTED, wrap=True))
                v.addWidget(w)
                rows.append((w, heading, None))
                continue
            if kind == "panel":
                self.backups = BackupPanel(self.win)
                v.addWidget(self.backups)
                rows.append((self.backups, f"{title} {caption}".casefold(), (sec, key)))
                continue
            control, value = self._make(kind, extra, name)
            row = Row(name, caption, kind, control, value)
            self.widgets[(sec, key)], self.rows[(sec, key)] = (kind, value), row
            if key == "obs_password":
                self._add_test(row)
            elif key == "check_updates":
                self._add_update(row)
            elif key == "filename":
                self.example = label("", "caption", T.TEXT_2, wrap=True)
                row.layout().addWidget(self.example)
            elif key == "headshot_threshold":
                self.live = label("While you play, the latest check shows here.", "caption", T.TEXT_2, wrap=True)
                row.layout().addWidget(self.live)
            v.addWidget(row)
            rows.append((row, f"{title} {heading} {name} {caption}".casefold(), (sec, key)))
        return panel, rows

    def _add_test(self, row: Row) -> None:
        h = QHBoxLayout()
        h.setContentsMargins(0, T.S1, 0, 0)
        h.setSpacing(T.S3)
        self.obs_result = label("", "caption", T.TEXT_2, wrap=True)
        self.obs_result.setTextFormat(Qt.PlainText)
        self.obs_btn = button("Test OBS connection", self._test_obs)
        h.addWidget(self.obs_result, 1)
        h.addWidget(self.obs_btn, 0, Qt.AlignTop)
        row.layout().addLayout(h)

    def _add_update(self, row: Row) -> None:
        h = QHBoxLayout()
        h.setContentsMargins(29, T.S1, 0, 0)  # under the words, not under the tick box
        h.setSpacing(T.S3)
        self.update_result = label(f"You have CLUTCH {whatsnew.version()}.", "caption", T.TEXT_2, wrap=True)
        self.update_result.setTextFormat(Qt.PlainText)
        self.update_btn = button("Check for updates", self._check_updates)
        self._update_found = False
        h.addWidget(self.update_result, 1)
        h.addWidget(self.update_btn, 0, Qt.AlignTop)
        row.layout().addLayout(h)

    def _check_updates(self) -> None:
        if self._update_found:
            self.win.update_now()
            return
        self.update_btn.setEnabled(False)
        self._say_update("Looking…", T.TEXT_2)
        self.win.check_for_update()

    def _say_update(self, words: str, color: str) -> None:
        self.update_result.setText(words)
        self.update_result.setStyleSheet(f"color:{color};")

    def show_update(self, release, problem: str = "") -> None:
        """What came out of looking for a new version, whoever asked for it."""
        have = whatsnew.version()
        self.update_btn.setEnabled(True)
        self._update_found = bool(release) and FROZEN  # from source there's nothing to put in place
        self.update_btn.setText("Update" if self._update_found else "Check for updates")
        if release:
            self._say_update(f"CLUTCH {release.version} is out. You have {have}.", T.ACCENT_2)
        elif problem:
            self._say_update(problem, T.WARN)
        else:
            self._say_update(f"You have the newest version, {have}.", T.GOOD)

    def _unsaved_bar(self) -> QWidget:
        self.bar, v = card(pad=T.S3)
        h = QHBoxLayout()
        h.setSpacing(T.S2)
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(label("Unsaved changes", "strong"))
        self.where = label("", "caption", T.MUTED, wrap=True)
        words.addWidget(self.where)
        h.addLayout(words, 1)
        self.discard_btn = button("Discard", self.discard)
        h.addWidget(self.discard_btn)
        self.save_btn = T.SlantButton("Save changes", T.ACCENT)
        self.save_btn.clicked.connect(lambda *_: self.save())
        h.addWidget(self.save_btn)
        v.addLayout(h)
        self.bar.hide()
        return self.bar

    def _make(self, kind: str, extra, name: str) -> tuple[QWidget, QWidget]:
        """Returns (widget to put in the row, widget holding the value)."""
        if kind == "bool":
            w = QCheckBox(name)
            w.toggled.connect(self._changed)
            return w, w
        if kind in ("int", "float"):
            low, high, unit, zero = extra
            w = QSpinBox() if kind == "int" else Decimal()
            w.setRange(low, high)
            if kind == "float":
                w.setSingleStep(0.05 if high <= 1 else 0.5)
                w.setDecimals(2)
            w.setSuffix(unit)
            w.setSpecialValueText(zero)
            w.valueChanged.connect(self._changed)
            return w, w
        if kind == "choice":
            w = Dropdown()
            for word, value in extra:
                w.addItem(word, value)
            w.currentIndexChanged.connect(self._changed)
            return w, w
        if kind == "length":
            w = LengthPicker(extra)
            w.changed.connect(self._changed)
            w.box.editingFinished.connect(lambda: self._check_length(w))
            w.menu.activated.connect(lambda *_: self._see_length())
            return w, w
        w = QLineEdit()
        w.textChanged.connect(self._changed)
        if kind == "password":
            w.setEchoMode(QLineEdit.Password)
        if kind != "dir":
            return w, w
        holder = QWidget()
        h = QHBoxLayout(holder)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(T.S2)
        h.addWidget(w, 1)
        b = button("Browse…", lambda: self._browse(w))
        b.setAccessibleName(f"Browse for {name}")
        h.addWidget(b)
        return holder, w

    def _check_length(self, w: LengthPicker) -> None:
        """Say what's wrong as soon as you leave the box, not only when you save."""
        self.rows[("recorder", "manual_clip_seconds")].set_error(length_problem(w.value()))
        self._see_length()

    def _see_length(self) -> None:
        """The box, and the bar that says you haven't saved, may just have appeared."""
        row = self.rows[("recorder", "manual_clip_seconds")]
        QTimer.singleShot(0, self, lambda: self.scroll.ensureWidgetVisible(row, 0, T.S5))

    def _browse(self, w: QLineEdit) -> None:
        if d := QFileDialog.getExistingDirectory(self, "Choose folder", w.text()):
            w.setText(str(Path(d)))

    # ---------------------------------------------------------------- what's on screen
    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        small = self.width() < self.COMPACT
        if small == self._small:
            return
        self._small = small
        self.side.setVisible(not small)
        self.picker.setVisible(small)
        if small:
            self.narrow.addWidget(self.search, 1)
        else:
            self.side_box.insertWidget(0, self.search)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self._show_live()

    def open_section(self, i: int) -> None:
        self._section = i
        self.search.clear()
        self._refresh(top=True)

    def _refresh(self, top: bool = False) -> None:
        """Show the open section, or every row that matches the search."""
        terms = self.search.text().casefold().split()
        backend = self.widgets[BACKEND][1].currentData()
        found = False
        for i, (panel, rows) in enumerate(self.parts):
            any_row, heading, under = False, None, False
            for w, words, key in rows:
                if key is None:  # a heading shows if something under it does
                    if heading:
                        heading.setVisible(under)
                    heading, under = w, False
                    continue
                # a problem has to be seen, even where the setting does nothing now
                used = backend is None or ONLY_FOR.get(key, backend) == backend or bool(w.error.text())
                on = used and all(t in words for t in terms)
                w.setVisible(on)
                under |= on
                any_row |= on
            if heading:
                heading.setVisible(under)
            on = any_row if terms else i == self._section
            panel.setVisible(on)
            found |= on
        self.nothing.setVisible(not found)
        self.nothing.text.setVisible(True)
        self.nothing.text.setText(f"Nothing here is about “{self.search.text().strip()}”.")
        self.nav.setExclusive(False)  # while searching, no single section is open
        for i, b in enumerate(self.nav.buttons()):
            b.setChecked(not terms and i == self._section)
        self.nav.setExclusive(True)
        self.picker.setCurrentIndex(self._section)
        if top:
            self.scroll.verticalScrollBar().setValue(0)
        self._show_live()

    def _name_example(self) -> None:
        why = name_problem(text := self.widgets[("recorder", "filename")][1].text())
        self.example.setText("" if why else f"Example: {example_name(text)}.mp4")

    # ---------------------------------------------------------------- values
    def _get(self, key: Key):
        kind, w = self.widgets[key]
        if kind == "bool":
            return w.isChecked()
        if kind in ("int", "float", "length"):
            return w.value()
        return w.currentData() if kind == "choice" else w.text()

    def _set(self, key: Key, val) -> None:
        kind, w = self.widgets[key]
        if kind == "bool":
            w.setChecked(bool(val))
        elif kind in ("int", "float"):
            try:
                w.setValue(int(val) if kind == "int" else float(val))
            except (TypeError, ValueError, OverflowError):  # edited by hand into something odd
                sec, name = key
                w.setValue(S.DEFAULTS[sec][name])
        elif kind == "length":
            w.set_value(val)
        elif kind == "choice":
            w.setCurrentIndex(w.findData(val))
        elif w.text() != str(val):
            w.setText(str(val))
            w.setCursorPosition(0)  # a long path shows its start

    def changed(self) -> list[Key]:
        """The settings you've changed and not saved."""
        return [k for k, was in self._shown.items() if self._get(k) != was]

    def load(self, keep_edits: bool = True) -> None:
        """Show the saved settings. Changes you haven't saved stay, unless keep_edits is False."""
        edits = {k: self._get(k) for k in self.changed()} if keep_edits else {}
        self._loading = True
        for key in self.widgets:
            was = self.win.s[key[0]].get(key[1], S.DEFAULTS[key[0]][key[1]])
            self._set(key, manual_seconds({key[1]: was}) if self.widgets[key][0] == "length" else was)
            self._shown[key] = self._get(key)
            if key in edits:
                self._set(key, edits[key])
            else:
                self.rows[key].set_error("")
        self._loading = False
        self._name_example()
        self._refresh()
        self._show_bar()

    def discard(self) -> None:
        self.load(keep_edits=False)

    def _changed(self, *_) -> None:
        if self._loading or not self._shown:
            return
        for key, (_, w) in self.widgets.items():
            if w is self.sender():
                self.rows[key].set_error("")
        self._show_bar()

    def _show_bar(self) -> None:
        keys = set(self.changed())
        self.where.setText("In " + ", ".join(
            title for title, _, rows in FIELDS if any((r[0], r[1]) in keys for r in rows)))
        self.bar.setVisible(bool(keys))

    def collect(self) -> dict:
        """The settings file as it is now, with your changes in it. OSError if it can't be read now."""
        return self._with_changes(self.win.raw_settings())

    def _with_changes(self, s: dict) -> dict:
        for key in self.changed():
            sec, name = key
            new = self._get(key)
            if isinstance(new, float) and new.is_integer() and type(s[sec].get(name)) is int:
                new = int(new)
            s[sec][name] = new
        return s

    # ---------------------------------------------------------------- saving
    def problems(self, s: dict) -> dict[Key, str]:
        """What stands in the way of saving s, by setting."""
        rec, edited, out = s["recorder"], set(self.changed()), {}
        for name in ("review_dir", "save_dir"):  # always: without them no clip can be saved
            out[("recorder", name)] = dir_problem(rec[name])
        if ("recorder", "export_dir") in edited and rec["export_dir"]:
            out[("recorder", "export_dir")] = dir_problem(rec["export_dir"])
        if ("recorder", "import_dir") in edited and rec["import_dir"] and not Path(rec["import_dir"]).is_dir():
            out[("recorder", "import_dir")] = "There's no such folder. Choose the one your recorder saves to."
        if ("recorder", "manual_clip_seconds") in edited:
            out[("recorder", "manual_clip_seconds")] = length_problem(rec["manual_clip_seconds"])
        if ("recorder", "filename") in edited:
            out[("recorder", "filename")] = name_problem(rec["filename"])
        if ("recorder", "hotkey") in edited:
            out[("recorder", "hotkey")] = keys_problem(rec["hotkey"])
        names = {f[1]: f[2] for _, _, rows in FIELDS for f in rows}
        for k in SHORTCUTS:
            if ("general", k) not in edited or not (keys := _plain(s["general"][k])):
                continue
            twin = next((o for o in SHORTCUTS if o != k and _plain(s["general"][o]) == keys), "")
            out[("general", k)] = f"“{names[twin]}” already uses this." if twin else keys_problem(s["general"][k])
        return {k: why for k, why in out.items() if why}

    def save(self) -> None:
        try:
            if file_state() == "locked":
                raise OSError
            s = self.collect()
        except OSError:  # saving now would lose everything that isn't on this page
            QMessageBox.warning(self, "Settings not saved", "Windows won't let CLUTCH read its settings file right "
                                "now. Nothing was changed. Try again in a moment.")
            return
        bad = self.problems(s)
        for key, row in self.rows.items():
            row.set_error(bad.get(key, ""))
        if bad:
            first = next(k for k in self.rows if k in bad)
            self.open_section(next(i for i, (_, rows) in enumerate(self.parts) if any(r[2] == first for r in rows)))
            w = self.widgets[first][1]
            w.edit() if isinstance(w, LengthPicker) else w.setFocus()
            QTimer.singleShot(0, self, lambda: self.scroll.ensureWidgetVisible(self.rows[first], 0, T.S5))
            QMessageBox.warning(self, "Settings not saved", bad[first])
            return
        try:
            save_settings(s)
        except OSError as e:
            QMessageBox.warning(self, "Settings not saved", f"Couldn't write the settings file: {e.strerror or e}. "
                                "Your changes are still on this page.")
            return
        self.win.apply_settings()
        self.win.toast.pop("Settings saved", "CLUTCH is using them now.", T.GOOD, 1800)

    # ---------------------------------------------------------------- OBS and detection
    def _test_obs(self) -> None:
        """Tries what's in the boxes now, saved or not."""
        from .recorder import OBSRecorder, RecorderError, friendly_obs_error
        cfg = {**self._with_changes(copy.deepcopy(self.win.s))["recorder"], "auto_start_replay_buffer": False}
        self.obs_btn.setText("Testing…")
        self.obs_btn.setEnabled(False)
        self.obs_btn.repaint()
        r = None
        try:
            r = OBSRecorder(cfg)
            on = r.cl.get_replay_buffer_status().output_active
            color, text = T.GOOD, f"Connected. The replay buffer is {'running' if on else 'stopped'}."
        except RecorderError as e:
            color, text = T.DANGER, str(e)
        except Exception as e:  # noqa: BLE001 - obsws raises a few different types
            color, text = T.DANGER, friendly_obs_error(e)
        finally:
            if r:
                r.close()
            self.obs_btn.setText("Test OBS connection")
            self.obs_btn.setEnabled(True)
        self.obs_result.setStyleSheet(f"color:{color};")
        self.obs_result.setText(text)

    def show_scores(self, d: dict) -> None:
        self._scores = d
        self._show_live()

    def _show_live(self) -> None:
        d = self._scores
        if not d or not self.live.isVisible():
            return
        text = "Latest check: " + ("kill banner found" if d.get("kill_banner", 0) > 0 else "no kill banner")
        if "headshot" in d:
            text += f", headshot match {d['headshot']:.2f} (needs {self.win.s['detection']['headshot_threshold']:.2f})"
        self.live.setText(text + ".")


# =============================================================================== checks
def file_state() -> str:
    """The settings file: "" fine or not there yet, "locked" can't be read now, "broken" isn't settings any more."""
    try:
        S.read_json(S.SETTINGS_PATH)
    except FileNotFoundError:
        return ""
    except OSError:
        return "locked"
    except S.Damaged:
        return "broken"
    return ""


def dir_problem(text: str) -> str:
    if not Path(text).is_absolute():  # it would land wherever CLUTCH happened to be started from
        return "Choose a folder, or write its whole path, like D:\\Clips."
    return folder_problem(Path(text))


def read_length(text: str) -> int | None:
    """Seconds in "45", "45 s", "1:30", "2 min", "1.5 min" or "1 min 30 s". None if it says anything else."""
    text = text.strip().casefold().replace(",", ".")
    if m := re.fullmatch(r"([0-9]{1,3}):([0-5][0-9])", text):
        return int(m[1]) * 60 + int(m[2])
    number = r"([0-9]{1,6}(?:\.[0-9]{1,3})?)\s*"
    m = re.fullmatch(rf"(?:{number}(?:m|mins?|minutes?))?\s*(?:{number}(?:s|secs?|seconds?)?)?", text)
    if not m or m[1] is m[2] is None:
        return None
    return round(float(m[1] or 0) * 60 + float(m[2] or 0))


def length_words(seconds: int, full: bool = False) -> str:
    """"1 min 30 s", or in full "1 minute 30 seconds"."""
    def part(n: int, short: str, long: str) -> str:
        return f"{n} {long if n == 1 else long + 's'}" if full else f"{n} {short}"
    m, s = divmod(int(seconds), 60)
    return " ".join([part(m, "min", "minute")] * bool(m) + [part(s, "s", "second")] * bool(s or not m))


def length_problem(value: int | str) -> str:
    """value: seconds from the list, or what's written in the box for a custom length."""
    if isinstance(value, int):
        return ""
    if not value.strip():
        return "Write how long your clips should be, like 45 s or 1:30."
    seconds = read_length(value)
    if seconds is None:
        return "CLUTCH can't read this as a length. Write it like 45 s, 1:30 or 2 min."
    if not MANUAL_MIN <= seconds <= MANUAL_MAX:
        return (f"That's too {'short' if seconds < MANUAL_MIN else 'long'}: choose between "
                f"{length_words(MANUAL_MIN, True)} and {length_words(MANUAL_MAX, True)}.")
    return ""


def example_name(pattern: str) -> str:
    return format_name(pattern, ClipRequest(0, 6, 3, 1, 3.75), "Hanzo", datetime(2026, 12, 24, 21, 30, 5))


def name_problem(pattern: str) -> str:
    """A pattern that can't be filled in would make saving every clip fail."""
    if not pattern.strip():
        return "File names can't be empty."
    try:
        example_name(pattern)
    except (LookupError, ValueError, AttributeError, TypeError):
        return "CLUTCH can't fill this in. Use only the words listed above, each between { and }."
    return ""


def _plain(keys: str) -> str:
    return "".join(keys.split()).casefold()


def keys_problem(keys: str) -> str:
    if not keys.strip():
        return ""
    try:
        import keyboard
    except Exception:  # noqa: BLE001 - the main window already says shortcuts don't work
        return ""
    try:
        keyboard.parse_hotkey(keys.strip())
        return ""
    except Exception:  # noqa: BLE001
        return "CLUTCH doesn't know this key. Write it like alt+c or ctrl+shift+f9."
