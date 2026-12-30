"""CLUTCH: main window, pages, tray, hotkeys."""
from __future__ import annotations

import copy
import ctypes
import io
import logging
import os
import shutil
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QEvent, QItemSelectionModel, QObject, QProcess, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QDialog, QGridLayout, QHBoxLayout,
                               QLabel, QMainWindow, QMenu, QMessageBox, QScrollArea, QStackedWidget, QSystemTrayIcon,
                               QVBoxLayout, QWidget)

from . import __version__, backup, common, icons, rank, stats, update, whatsnew
from . import theme as T
from .backup_ui import tell, when
from .common import bin_clip, retry as _retry
from .controls import Elided, KeyCap, Menu, NavButton, Notice, button, card, confirm, label
from .engine import LiveRunner
from .library import HeroTile, LibraryPage
from .matches_page import MatchesPage
from .montage_page import MontagePage
from .recordcheck import BLACK, FROZEN as FROZEN_PICTURE
from .review_page import ReviewPage
from .settings import (APP_DIR, DATA_DIR, DEFAULTS, FROZEN, _merge, load_settings, read_raw, save_settings)
from .settings_page import FIELDS, SettingsPage, file_state
from .store import ClipItem, ClipStore, details, fmt_size
from .voice import Voice
from .winutil import process_running
from .widgets import ThumbHub, hero_color

log = logging.getLogger("clutch.gui")
CLIP_NAMES = {"Double": "Double kill", "Triple": "Triple kill", "Quad": "Quad kill", "Penta": "Penta kill",
              "TeamWipe": "Team wipe", "Manual": "Clipped", "EnvKill": "Environmental kill",
              "UltEat": "Ate an ultimate"}
NAME_FOUND = {  # does CLUTCH know a name already?
    False: "CLUTCH may have found your name in the kill feed. Once you confirm it, only your own final blows count, "
           "and deaths and headshots too.",
    True: "Your name wasn't in the kill feed. On another account? CLUTCH may have found its name. Your other name is "
          "kept."}
NOT_SAVED = "Saving clip failed"  # how the message about a lost clip starts (engine.py)
SAVE_WAIT = 25.0            # seconds to let a clip finish when you quit
LOW_SPACE = 5 * 1024 ** 3   # warn when the clip drive has less than this free
SIDE, RAIL = 216, 64        # the sidebar's width, and what's left of it in a narrow window
COMPACT_UNDER = 1120
FIGURES_FROM = 720          # a lower window drops the sidebar's three figures first


class Bridge(QObject):
    """Thread-safe hop from capture/keyboard threads onto the UI thread."""
    event = Signal(str, object)
    filing = Signal(object)


def free_space(folders) -> tuple[str, int] | None:
    """The fullest drive the folders are on, and its free bytes. A sleeping disk can take seconds to answer, so
    never on the UI thread."""
    found = []
    for d in folders:
        d = Path(d)
        while not d.exists() and d != d.parent:
            d = d.parent
        try:
            found.append((d.anchor.rstrip("\\/") or str(d), shutil.disk_usage(d).free))
        except OSError:
            pass
    return min(found, key=lambda f: f[1], default=None)


class NoticeArea(QWidget):
    """Holds the messages above the page, and takes no room while there are none."""

    def __init__(self, *notices: Notice):
        super().__init__()
        self.notices, self.quiet = notices, False  # quiet: full screen
        v = QVBoxLayout(self)
        v.setContentsMargins(T.MARGIN, T.S3, T.MARGIN, 0)
        v.setSpacing(T.S2)
        for n in notices:
            v.addWidget(n)
            n.installEventFilter(self)
        self.sync()

    def sync(self) -> None:
        self.setVisible(not self.quiet and any(not n.isHidden() for n in self.notices))

    def set_quiet(self, on: bool) -> None:
        self.quiet = on
        self.sync()

    def eventFilter(self, obj, e) -> bool:
        if e.type() in (QEvent.ShowToParent, QEvent.HideToParent):
            self.sync()
        return super().eventFilter(obj, e)


class SavingNote(QDialog):
    """Shown when quitting has to wait for a clip."""

    def __init__(self):
        super().__init__(None, Qt.Dialog | Qt.CustomizeWindowHint | Qt.WindowTitleHint | Qt.WindowStaysOnTopHint)
        self.setWindowTitle("CLUTCH")
        v = QVBoxLayout(self)
        v.setContentsMargins(T.S5, T.S5, T.S5, T.S5)
        v.setSpacing(T.S1)
        v.addWidget(label("Saving your clip…", "strong"))
        v.addWidget(label("CLUTCH closes when it's done.", "caption", T.TEXT_2))
        self.setMinimumWidth(300)


class ShortcutsDialog(QDialog):
    """Every key CLUTCH listens to. The ones that work in the game come from your settings."""
    WINDOW = [("Ctrl+1, 2, 3…", "Change page"), ("Ctrl+F", "Search your clips"), ("Ctrl+Z", "Undo delete"),
              ("?", "This list")]
    WATCH = [("Space", "Play or pause"), ("← →", "Back or forward 2 seconds"), (", .", "Previous or next kill"),
             ("[ ]", "One picture back or forward"), ("Home", "Back to the start"),
             ("I", "Trim: start here"), ("O", "Trim: end here"), ("F", "Full screen"), ("M", "Mute")]
    CLIP = [("A", "Trim to the action"), ("S", "Save the trim, in the Library"), ("D", "Copy for Discord"),
            ("E", "Export"), ("F2", "Rename"), ("H", "Change hero"), ("B", "Favorite"),
            ("T", "Add a tag, in the Library"), ("N", "Write a note, in the Library")]
    MATCH = [("↑ ↓", "Previous or next moment"), ("I O", "Start and end of your clip"), ("C", "Make a clip"),
             ("Esc", "Back to your matches")]
    REVIEW = [("K", "Keep"), ("U", "Keep and upload"), ("X", "Delete"), ("↑ ↓", "Previous or next clip")]
    GAME = {"clip": "Save a clip now", "record": "Start or stop a full recording", "keep": "Keep the newest clip",
            "delete": "Delete the newest clip", "toggle": "Pause or resume"}

    def __init__(self, win: "MainWindow"):
        super().__init__(win)
        self.setWindowTitle("Shortcuts")
        g = win.s["general"]
        game = [(key_name(g[k]), self.GAME[a]) for k, a in win.HOTKEYS if g.get(k, "").strip()]
        v = QVBoxLayout(self)
        v.setContentsMargins(T.S5, T.S5, T.S5, T.S4)
        v.setSpacing(T.S4)
        v.addWidget(label("SHORTCUTS", "title"))
        cols = QHBoxLayout()
        cols.setSpacing(T.S7)
        v.addLayout(cols)
        for groups in ((("While you play", game), ("Anywhere in this window", self.WINDOW), ("In Review", self.REVIEW),
                        ("In Matches", self.MATCH)),
                       (("Watching a clip or a match", self.WATCH), ("Only for clips", self.CLIP))):
            grid = QGridLayout()
            grid.setHorizontalSpacing(T.S3)
            grid.setVerticalSpacing(6)
            row = 0
            for title, keys in groups:
                if not keys:
                    continue
                if row:
                    grid.setRowMinimumHeight(row, T.S2)
                    row += 1
                grid.addWidget(label(title, "section"), row, 0, 1, 2)
                for key, what in keys:
                    row += 1
                    grid.addWidget(KeyCap(key), row, 0, Qt.AlignLeft)
                    grid.addWidget(label(what, "body", T.TEXT_2), row, 1)
                row += 1
            grid.setRowStretch(row, 1)
            grid.setColumnStretch(1, 1)
            cols.addLayout(grid)
        foot = QHBoxLayout()
        foot.addWidget(label(f"You can change the keys for while you play in Settings. CLUTCH {whatsnew.version()}",
                             "caption", T.MUTED, wrap=True), 1)
        close = button("Close", self.accept, "primary")
        close.setDefault(True)
        foot.addWidget(close)
        v.addLayout(foot)
        QShortcut(QKeySequence("?"), self, activated=self.accept)


def key_name(combo: str) -> str:
    """"alt+f9" as it's written on a key: "Alt+F9"."""
    return "+".join(k.strip().capitalize() for k in combo.split("+"))


# =============================================================================== Main window
class MainWindow(QMainWindow):
    tells_news = False  # main() turns this on, so no test or tool ever gets the What's new screen by itself

    def __init__(self):
        super().__init__()
        self.s = self._load_settings()
        self.store = ClipStore(self.s)
        from .stats import Stats
        self.stats = Stats()
        # batch stat writes: nothing touches the disk mid-fight
        self._stats_timer = QTimer(self, interval=15000, timeout=self.stats.flush)
        self._stats_timer.start()
        self.bridge = Bridge()
        self.bridge.event.connect(self.on_event)
        self.bridge.filing.connect(self._file_now)
        self.thumbs = ThumbHub()
        self.toast = T.Toast()
        self.runner: LiveRunner | None = None
        self.voice = Voice(self._may_listen, lambda: self._emit("hotkey", {"a": "clip"}),
                           lambda msg: self._emit("voice_trouble", {"msg": msg}))
        self._paused: bool | None = None  # outlives the runner: each save in Settings starts a new one
        self.gaming = False
        self.name_guess = None      # picture of a name that is probably yours; you're asked after the game
        self._quitting = False
        self._ending = False        # closing down: files are being finished
        self._session_end = -1e9    # when Windows last said it's shutting down
        self._binned: list[list[ClipItem]] = []  # what you deleted since CLUTCH started, one list per undo
        self._session = {"kills": 0, "headshots": 0, "clips": 0}

        self.setWindowTitle("CLUTCH · Overwatch Auto-Clipper")
        self.setWindowIcon(T.app_icon())
        self.setMinimumSize(960, 600)  # fixed, so no page or message can make the window grow
        room = QApplication.primaryScreen().availableGeometry()
        self.resize(max(960, min(1380, room.width() - 40)), max(600, min(860, room.height() - 60)))
        self._state = "starting"
        self._space_at = -1e9       # when the drive was last looked at
        self._space_due = False     # a clip came in during a game: look afterwards
        self._space_free = 0
        self._found: list[backup.Backup] | None = None  # backups to offer, because the settings are lost
        self._space_closed = 0      # free bytes when you closed the warning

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
        self.banner = Notice("error")
        self.space = Notice("warn")
        self.space.closed.connect(self._space_dismissed)
        self.away = Notice("warn")  # a clip drive that isn't connected
        self.newer = Notice("info")  # there's a newer CLUTCH
        self.newer.closed.connect(self._update_dismissed)
        self.notices = NoticeArea(self.banner, self.away, self.space, self.newer)
        right.addWidget(self.notices)
        self.pages = QStackedWidget()
        self.review = ReviewPage(self)
        self.library = LibraryPage(self)
        self.montage_page = MontagePage(self)
        self.settings_page = SettingsPage(self)
        from .statspage import StatsPage
        self.stats_page = StatsPage(self)
        self.matches = MatchesPage(self)
        from .rank_page import RankPage
        self.rank_page = RankPage(self)
        from .coach_page import CoachPage
        self.coach = CoachPage(self)
        self.coach.badge_changed.connect(self.nav_btns[self.page_at("coach")].set_badge)
        self.coach.watched.connect(lambda: self.rank_page.isVisible() and not self.gaming and self.rank_page.refresh())
        self.matches.badge_changed.connect(self.nav_btns[self.page_at("matches")].set_badge)
        for p in (self.review, self.library, self.montage_page, self.stats_page, self.settings_page, self.matches,
                  self.rank_page, self.coach):
            self.pages.addWidget(p)
        right.addWidget(self.pages, 1)
        h.addLayout(right, 1)

        self._tray()
        self._keys()
        self._fit_sidebar()
        self.settings_page.load()
        self.review.refresh()
        self._dark_titlebar()
        self.start_runner()
        self._show_away()
        if self.store.problem and not self.away.text():
            self.show_banner(self.store.problem)
        self.register_hotkeys()
        # pick up clips saved by other tools / while the app was closed
        self._poll = QTimer(self, interval=5000, timeout=self._poll_review)
        self._poll.start()
        self.wizard = None
        self._news_timer = QTimer(self, interval=1500, singleShot=True, timeout=self._offer_news)
        self._sync_startup()
        self._cleanup_timer = QTimer(self, interval=3600_000, timeout=self.cleanup_review)
        self._cleanup_timer.start()
        QTimer.singleShot(20000, self.cleanup_review)
        self.backup_problem, self._backups_failed, self._told_backup = "", 0, False
        self._asking = self._lost in ("broken", "missing")  # until we know there's no backup, or you've chosen
        QTimer.singleShot(500, self._after_start)
        self._update: update.Release | None = None
        self._update_closed = ""    # the version you don't want to hear about until CLUTCH starts again
        self._update_at = -1e9
        self._bots_told = False
        self._update_timer = QTimer(self, interval=1800_000, timeout=self.look_for_update)
        self._update_timer.start()
        QTimer.singleShot(8000, self.look_for_update)

    # ---------------------------------------------------------------- layout bits
    PAGES = (("REVIEW", "review"), ("LIBRARY", "library"), ("MONTAGE", "montage"), ("STATS", "stats"),
             ("SETTINGS", "settings"), ("MATCHES", "matches"), ("RANK", "rank"), ("COACH", "coach"))
    ORDER = (0, 1, 5, 7, 2, 3, 6, 4)  # how the sidebar shows them; the numbers themselves stay as they are

    def _sidebar(self) -> QWidget:
        side = QWidget()
        side.setObjectName("sidebar")
        side.setFixedWidth(SIDE)
        v = QVBoxLayout(side)
        v.setContentsMargins(0, T.S5, 0, T.S3)
        v.setSpacing(2)
        self.logo = label("CLUTCH", "title", T.ACCENT)
        self.logo.setContentsMargins(20, 0, 0, 0)
        v.addWidget(self.logo)
        self.mark = QLabel()  # the logo of the narrow sidebar
        self.mark.setAlignment(Qt.AlignCenter)
        self.mark.setPixmap(T.app_icon().pixmap(32, 32))
        v.addWidget(self.mark)
        v.addSpacing(T.S4)

        self.nav = QButtonGroup(self)
        self.nav_btns = []
        for i, (name, icon) in enumerate(self.PAGES):
            b = NavButton(name, icon)
            self.nav.addButton(b, i)
            self.nav_btns.append(b)
        for i in self.ORDER:
            if self.PAGES[i][1] == "settings":
                v.addStretch()
            v.addWidget(self.nav_btns[i])
        self.nav_btns[0].setChecked(True)
        self.nav.idClicked.connect(self._go)
        v.addSpacing(T.S2)

        self.card, cv = card(T.S3, T.S2)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.dot = T.StatusDot()
        row.addWidget(self.dot)
        self.state_lbl = Elided("", "strong")
        row.addWidget(self.state_lbl, 1)
        cv.addLayout(row)
        row = QHBoxLayout()
        self.hero_chip = T.HeroChip("UNKNOWN", T.MUTED)
        row.addWidget(self.hero_chip)
        row.addStretch()
        self.reset_btn = button("", self.reset_counters, "quiet", "refresh",
                                "Set kills and headshots back to 0. Your totals on the Stats page stay.")
        self.reset_btn.setFixedSize(T.H_SMALL, T.H_SMALL)
        row.addWidget(self.reset_btn)
        cv.addLayout(row)
        self.figures = QWidget()
        stats = QHBoxLayout(self.figures)
        stats.setContentsMargins(0, 0, 0, 0)
        stats.setSpacing(0)
        self.stat_lbls = {}
        for key, name in (("kills", "Kills"), ("headshots", "Headshots"), ("clips", "Clips")):
            col = QVBoxLayout()
            col.setSpacing(0)
            n = label("0", "play")
            n.setAlignment(Qt.AlignCenter)
            c = label(name, "caption", T.MUTED)
            c.setAlignment(Qt.AlignCenter)
            col.addWidget(n)
            col.addWidget(c)
            if stats.count():
                stats.addStretch()
            stats.addLayout(col)
            self.stat_lbls[key] = n
        cv.addWidget(self.figures)
        self.check_lbl = Elided("", "caption")
        self.check_lbl.setStyleSheet(f"color:{T.MUTED};")
        self.check_lbl.hide()
        cv.addWidget(self.check_lbl)
        btns = QHBoxLayout()
        btns.setSpacing(T.S2)
        self.pause_btn = button("Pause", self.toggle_pause)
        self.clip_btn = button("Clip now", self.clip_now)
        for b in (self.pause_btn, self.clip_btn):
            b.setStyleSheet("padding-left:6px; padding-right:6px;")
            btns.addWidget(b, 1)
        cv.addLayout(btns)
        wrap = QHBoxLayout()
        wrap.setContentsMargins(T.S3, 0, T.S3, 0)
        wrap.addWidget(self.card)
        v.addLayout(wrap)

        self.rail = QWidget()  # what the card becomes in a narrow window
        rv = QVBoxLayout(self.rail)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(T.S2)
        self.rail_dot = T.StatusDot()
        self.rail_pause = button("", self.toggle_pause, "quiet", "pause", "Pause")
        self.rail_clip = button("", self.clip_now, "", "video", "Clip now")
        for w in (self.rail_dot, self.rail_pause, self.rail_clip):
            rv.addWidget(w, 0, Qt.AlignHCenter)
        v.addWidget(self.rail)

        tip = "Shortcuts (?)"
        self.keys_btn = button("Shortcuts", self.show_shortcuts, "quiet", "keyboard", tip)
        self.rail_keys = button("", self.show_shortcuts, "quiet", "keyboard", tip)
        self.news_btn = button("What's new", self.show_news, "quiet", "info")
        self.rail_news = button("", self.show_news, "quiet", "info", "What's new")
        for w in (self.news_btn, self.keys_btn):  # in line with the pages above
            w.setStyleSheet("text-align:left; padding-left:11px;")
            w.setIcon(icons.icon("info" if w is self.news_btn else "keyboard", T.TEXT_2, 16, 9))
            w.setIconSize(QSize(25, 16))
            row = QHBoxLayout()
            row.setContentsMargins(T.S2, 0, T.S2, 0)
            row.addWidget(w)
            v.addLayout(row)
        for w in (self.rail_news, self.rail_keys):
            v.addWidget(w, 0, Qt.AlignHCenter)
        self.compact = None
        self._show_state("starting")
        return side

    def _fit_sidebar(self) -> None:
        """Icons only in a narrow window; a low one drops the figures."""
        compact = self.width() < COMPACT_UNDER
        if compact != self.compact:
            self.compact = compact
            self.side.setFixedWidth(RAIL if compact else SIDE)
            for b in self.nav_btns:
                b.set_compact(compact)
            for w in (self.logo, self.card, self.keys_btn, self.news_btn):
                w.setVisible(not compact)
            for w in (self.mark, self.rail, self.rail_keys, self.rail_news):
                w.setVisible(compact)
        for w in (self.figures, self.reset_btn):
            w.setVisible(self.height() >= FIGURES_FROM)
        for b in self.nav_btns:  # 8 pages and all the buttons under them just fit in the lowest window
            b.setFixedHeight(40 if self.height() >= 660 else 35)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit_sidebar()

    STATES = {"watching": "Watching", "waiting": "Waiting for Overwatch", "paused": "Paused", "combo": "Combo!",
              "error": "Needs setup", "starting": "Starting…"}

    def _show_state(self, state: str) -> None:
        if state != "combo":
            self._state = state
        for d in (self.dot, self.rail_dot):
            d.set_state(state)
        self.state_lbl.setText(self.STATES[state])
        self.rail_dot.setToolTip(self.STATES[state])

    def _show_check(self) -> None:
        """When the recording was last seen working. Read when you look at the window, never during a game."""
        at = getattr(self.runner, "recording_ok_at", 0.0) or 0.0
        if at and not self.gaming:
            t = time.localtime(at)
            when = time.strftime("%H:%M" if t[:3] == time.localtime()[:3] else "%b %d, %H:%M", t)
            self.check_lbl.setText(f"Recording fine at {when}")
            self.check_lbl.setToolTip(f"While you play, CLUTCH checks that OBS records a real, moving picture. "
                                      f"The last good check was at {when}.")
        self.check_lbl.setVisible(bool(at))

    # ---------------------------------------------------------------- keys
    def _keys(self) -> None:
        """Work on every page. A text field keeps the keys it needs: Ctrl+Z there undoes typing."""
        for n, i in enumerate(self.ORDER, 1):  # as you see them in the sidebar
            QShortcut(QKeySequence(f"Ctrl+{n}"), self, activated=lambda i=i: self._go(i, Qt.ShortcutFocusReason))
        for key, fn in (("Ctrl+Z", self._undo_key), ("Ctrl+F", self.search), ("?", self.show_shortcuts)):
            QShortcut(QKeySequence(key), self, activated=fn, autoRepeat=False)

    def _undo_key(self) -> None:
        if self.review._busy:
            return
        if not self._binned:
            self.toast.pop("Nothing to undo", "Older clips are in Library > Recently deleted.", T.MUTED, 2000)
            return
        self.undo_delete()

    def search(self) -> None:
        """Ctrl+F: the search box in Settings when you're there, else the Library's."""
        if self.pages.currentWidget() is self.settings_page:
            self.settings_page.search.setFocus(Qt.ShortcutFocusReason)
            self.settings_page.search.selectAll()
            return
        self._leave_fullscreen()
        if self.pages.currentWidget() is not self.library:
            self._go(self.page_at("library"))
        self.library.focus_search()

    def open_coach(self, path) -> None:
        """The review of this video; if there is none yet, it's made now."""
        self._go(self.page_at("coach"))
        self.coach.open_video(path)

    # ---- for the Rank page
    def saved_clips(self) -> list:
        return self.store.saved_clips()

    def show_play(self, p) -> None:
        """This play's clip, in the Library."""
        if it := next((c for c in self.store.saved_clips() if c.meta.get("captured_at") == p.at), None):
            self._go(self.page_at("library"))
            self.library.open_clip([it], 0)

    def watch_clips(self, paths: list) -> None:
        for p in paths:
            self.coach.line.add(p)

    def coach_state(self, path) -> str:
        return self.coach.line.state(path) or ("failed" if str(path) in self.coach.problems else "")

    def page_at(self, name: str) -> int:
        """A page's number, by its name in PAGES."""
        return [page.lower() for page, _ in self.PAGES].index(name)

    def open_settings(self, section: str) -> None:
        self._go(self.page_at("settings"))
        self.settings_page.open_section([f[0] for f in FIELDS].index(section))

    def show_shortcuts(self) -> None:
        d = ShortcutsDialog(self)
        d.setAttribute(Qt.WA_DeleteOnClose)
        d.open()

    # ---------------------------------------------------------------- what's new
    def _news_soon(self) -> None:
        if (self.tells_news or self._found) and self.isVisible():
            self._news_timer.start()

    def _offer_news(self) -> None:
        """Once per version, when you're looking at this window and nothing else is going on. If this isn't the
        moment, the next time you come back to the window is."""
        if (self._playing() or not self.isVisible() or not self.isActiveWindow() or self.is_full
                or QApplication.activeModalWidget() or QApplication.activePopupWidget()
                or (self.wizard and self.wizard.isVisible())):
            return
        if self._found:
            self._offer_restore()
            return
        if not self.tells_news or self._lost:
            return
        self.tells_news = False
        if not self.s["general"].get("setup_done"):
            whatsnew.mark_seen()  # everything is new to you
        elif not whatsnew.is_seen():
            self.show_news()

    def show_news(self) -> None:
        release = whatsnew.latest()
        if not release:
            self.toast.pop("What's new", "The list couldn't be read.", T.MUTED, 2000)
            return
        whatsnew.mark_seen()
        d = whatsnew.WhatsNew(self, release, self.show_place)
        d.setAttribute(Qt.WA_DeleteOnClose)
        d.open()

    def show_place(self, where: str) -> None:
        """Go where a What's new card points; whatsnew.py lists the names."""
        page, _, section = where.partition(":")
        if page == "settings":
            self.open_settings(section) if section else self._go(self.page_at("settings"))
        elif page == "shortcuts":
            self.show_shortcuts()
        elif page == "deleted":
            self._go(self.page_at("library"))
            self.library.show_deleted()
        else:
            self._go(self.page_at(page))

    def _tray(self) -> None:
        self.tray = QSystemTrayIcon(T.app_icon(), self)
        self.tray.setToolTip("CLUTCH: Overwatch Auto-Clipper")
        m = Menu()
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
        """Settings without calibration-derived regions merged in (what we write back). OSError if the file can't be
        read now: then don't save, or everything in it would go back to its default."""
        if getattr(self, "_lost", "") == "locked":  # what's in memory are only the defaults
            raise OSError("CLUTCH couldn't read its settings file when it started")
        if getattr(self, "_asking", False):  # a restore fills in what's missing, so nothing may be saved before it
            raise OSError("You haven't chosen yet whether to restore your settings")
        data = read_raw()
        if file_state() == "broken":  # what's in memory is all there is; saving keeps a copy of the damaged file
            return copy.deepcopy(self.s)
        s = _merge(DEFAULTS, data)
        s["heroes"] = copy.deepcopy(self.s["heroes"])
        return s

    def save_raw(self, change=lambda s: None) -> bool:
        """Save one thing without the Settings page: change(s) gets the whole file as a dict. If that can't be done
        now it says so, returns False, and the file stays as it was."""
        try:
            s = self.raw_settings()
            change(s)
            save_settings(s)
            return True
        except OSError:
            self.toast.pop("Not saved", "CLUTCH can't use its settings file right now, so it forgets this when you "
                           "quit. Try again in a moment.", T.WARN, 5000)
            return False

    def _load_settings(self) -> dict:
        """_lost says why these are only the defaults: "locked", "broken" or "missing"."""
        self._lost = ""
        try:
            read_raw()
        except OSError:
            self._lost = "locked"
        s = load_settings()
        if not self._lost and not s["general"].get("setup_done"):
            from . import settings
            self._lost = file_state() or ("" if settings.SETTINGS_PATH.exists() else "missing")
        return s

    # ---------------------------------------------------------------- after starting: finish, repair, set up
    def _after_start(self) -> None:
        if self._quitting:
            return
        threading.Thread(target=self._recover, args=(self.store,), name="clutch-recover", daemon=True).start()
        if self._lost == "locked":
            self._say_locked()
        elif self._lost:  # damaged, gone, or this is the first start
            threading.Thread(target=lambda: self._emit("settings_lost", {"backups": backup.backups()}),
                             name="clutch-backups", daemon=True).start()
        elif not self.s["general"].get("setup_done"):
            self.open_setup()
        if why := update.last_result():
            self.show_banner(f"The update didn't work. {why}")

    # ---------------------------------------------------------------- a newer CLUTCH
    def look_for_update(self) -> None:
        """At the start and then once a day, never during a game. Only the CLUTCH.exe people download updates itself."""
        now = time.monotonic()
        if (not FROZEN or self._quitting or self._lost or self._playing() or now - self._update_at < 86400
                or not self.s["general"].get("check_updates", True)):
            return
        self._update_at = now

        def look():
            if found := update.newer(whatsnew.version()):
                self._emit("newer", {"release": found})
        threading.Thread(target=look, name="clutch-update", daemon=True).start()

    def check_for_update(self) -> None:
        """You pressed Check for updates: always look, and always answer."""
        def look():
            found, problem = None, ""
            try:
                found = update.check(whatsnew.version())
            except update.UpdateError as e:
                problem = str(e)
            self._emit("update_checked", {"release": found, "problem": problem})
        threading.Thread(target=look, name="clutch-update-asked", daemon=True).start()

    def _show_update(self, release) -> None:
        self._update = release
        self.settings_page.show_update(release)
        if release.version != self._update_closed:
            self.newer.show_message(f"CLUTCH {release.version} is out. You have {whatsnew.version()}.", "info",
                                    ("Update", self.update_now))

    def _update_dismissed(self) -> None:
        self._update_closed = self._update.version if self._update else ""

    def update_now(self) -> None:
        rel = self._update
        if not rel or self._ending:
            return
        if backup.game_running(self.s):
            QMessageBox.information(self, "Update CLUTCH", "Close Overwatch first, so the update can't slow your game down "
                                    "or miss a clip.")
            return
        if not self._ok_to_quit() or not confirm(
                self, f"Update to CLUTCH {rel.version}?", f"It downloads {rel.size / 1e6:.0f} MB, then CLUTCH closes and "
                "opens again by itself. Your clips, settings, heroes and stats stay as they are.", "Update"):
            return
        try:
            new = common.run_with_progress(self, f"Downloading CLUTCH {rel.version}…",
                                           lambda progress: update.fetch(rel, APP_DIR, progress))
            if self._ending or backup.game_running(self.s):  # you started a game meanwhile
                shutil.rmtree(new.parent, ignore_errors=True)
                self.toast.pop("Not updated", "Overwatch was started. Try again after your game.", T.MUTED, 3500)
                return
            update.install_after_exit(new, APP_DIR)
        except (update.UpdateError, OSError, RuntimeError) as e:
            if not self._quitting:
                QMessageBox.warning(self, "Couldn't update", f"{e}\n\nThe version you have still works.")
            return
        self._quitting = True
        self._shutdown()
        QApplication.quit()

    def _recover(self, store: ClipStore) -> None:
        """On a worker: finish what a crash interrupted."""
        try:
            n = store.recover()
        except OSError:
            return
        if n:
            self._emit("recovered", {"count": n})

    def _say_locked(self) -> None:
        self.show_banner("CLUTCH couldn't read its settings, so it's using the standard ones for now. Yours are still "
                         "in the file.", ("Try again", self.apply_settings))

    def _settings_lost(self, found: list[backup.Backup]) -> None:
        if found:
            self._found = found
            self._news_soon()  # ask as soon as you're looking at this window
            return
        self._asking = False
        if self._lost == "broken":
            self.show_banner("Your settings file is damaged and there's no backup yet, so CLUTCH uses the standard "
                             "settings. A copy of the damaged file is kept next to it.", kind="warn")
        self.open_setup()

    def _offer_restore(self) -> None:
        found, self._found, self._asking = self._found, None, False
        b = next((b for b in found if not b.before_restore), found[0])
        why = ("Your settings file is damaged. CLUTCH kept a copy of it." if self._lost == "broken" else
               "CLUTCH can't find your settings.")
        if confirm(self, "Restore your settings?", f"{why} The last backup is from {when(b.made_at)}. Restoring it "
                   "only fills in what's missing. Your videos aren't touched.", "Restore", "Not now"):
            self.restore_backup(b.path)
        if not self.s["general"].get("setup_done"):
            self.open_setup()

    def restore_backup(self, path: Path, overwrite: bool = False) -> backup.Restored | None:
        """Put a backup back and read everything again. None if it didn't happen; the reason is then on screen."""
        if not self.stats.flush():
            QMessageBox.warning(self, "Couldn't restore", "CLUTCH can't write in its data folder right now. Nothing "
                                "was changed.")
            return None
        settings = copy.deepcopy(self.s)
        self._stats_timer.stop()  # it would write today's numbers over the restored ones
        try:
            r = common.run_with_progress(self, "Restoring…",
                                         lambda progress: backup.restore(path, settings, overwrite, progress=progress))
        except Exception as e:  # noqa: BLE001 - BackupError, or CLUTCH is closing
            if not self._quitting:
                QMessageBox.warning(self, "Couldn't restore", str(e))
            return None
        finally:
            self._stats_timer.start()
        self.stats.reload()
        self.apply_settings()
        for page in (self.library, self.stats_page, self.rank_page):
            if page.isVisible():
                page.refresh()
        tell(self, r)
        if r.need_obs_password:
            self.open_settings("Recording")
            self.settings_page.widgets[("recorder", "obs_password")][1].setFocus()
        return r

    def _playing(self) -> bool:
        """With "only watch while Overwatch is in front" off, gaming is always on and says nothing."""
        return self.gaming and self.s["general"]["only_when_overwatch_focused"]

    def _back_up(self) -> None:
        """Today's backup, if there isn't one yet."""
        self.stats.flush()
        settings = self.s
        backup.start_daily(settings, busy=lambda: self._playing() or backup.game_running(settings),
                           done=lambda path, problem: self._emit("backup", {"made": bool(path), "problem": problem}))

    def _backed_up(self, made: bool, problem: str) -> None:
        if made:
            self.backup_problem, self._backups_failed = "", 0
        elif problem:  # it's tried every hour; once can be a file in use
            self.backup_problem = problem
            self._backups_failed += 1
            if self._backups_failed >= 3 and self.banner.isHidden() and not self._told_backup:
                self._told_backup = True
                self.show_banner(f"CLUTCH can't make its daily backup. {problem}",
                                 ("Open Backups", lambda: self.open_settings("Backups")), "warn")
        if (made or problem) and self.settings_page.backups.isVisible():
            self.settings_page.backups.look()

    def _show_away(self) -> None:
        """Say it when a clip drive isn't connected, and bring the lists back when it is again."""
        why = self.store.offline()
        if why == self.away.text():
            return
        self.away.show_message(why, "warn")
        if not why:
            self._refresh_lists()

    def _refresh_lists(self) -> None:
        self.library.dirty = True
        if self.gaming:
            return  # the lists are read again after the game
        self.review.refresh()
        if self.library.isVisible():
            self.library.refresh()

    def _emit(self, kind: str, data: dict) -> None:
        """Called from worker threads; harmless no-op once the window is gone."""
        if self._shut:
            return  # one that's still busy after CLUTCH closed must not touch the window
        try:
            self.bridge.event.emit(kind, data)
        except RuntimeError:
            pass

    def start_runner(self) -> None:
        search = self.runner.search if self.runner else None
        self.runner = LiveRunner(self.s, self._emit)
        self.runner.search = search  # closing Setup starts a new runner, and you do that to go and get the kill
        self.runner.file_clip = self.file_clip
        self._screen_msg = ""  # a new start may say again that it can't see the game
        launch = not self.s["general"]["start_watching_on_launch"]
        self.runner.paused = launch if self._paused is None else self._paused  # saving a setting doesn't change it
        if not self._lost:  # else these are the defaults, not what you chose
            self._paused = self.runner.paused
        self._show_paused()
        if getattr(self, "wizard", None) and self.wizard.isVisible():
            self.runner.set_snapshots(True)  # Setup shows your kills; a setting was saved meanwhile
        self.runner.start()
        self.voice.start()

    def _show_paused(self) -> None:
        words = "Resume" if self.runner and self.runner.paused else "Pause"
        self.pause_btn.setText(words)
        self.tray_pause.setText(words)
        self.rail_pause.setIcon(icons.icon("play" if words == "Resume" else "pause", T.TEXT_2))
        self.rail_pause.setAccessibleName(words)
        self._hotkey_tips()

    def _hotkey_tips(self) -> None:
        g = self.s["general"]

        def tip(words: str, key: str) -> str:
            return f"{words} ({key_name(g[key])})" if g.get(key, "").strip() else words
        for b in (self.pause_btn, self.rail_pause):
            b.setToolTip(tip(self.pause_btn.text(), "toggle_hotkey"))
        for b in (self.clip_btn, self.rail_clip):
            b.setToolTip(tip("Clip now", "manual_clip_hotkey"))

    def apply_settings(self) -> None:
        if self.runner:
            self.runner.stop()
        self.s = self._load_settings()
        self.store.update(self.s)
        self._sync_startup()
        self.banner.hide()
        self._show_away()
        self.settings_page.load()
        self.start_runner()
        self.register_hotkeys()
        self.voice.retry()
        if self._lost == "locked":
            self._say_locked()
        self.review.refresh()
        self.library.dirty = True

    def _sync_startup(self) -> None:
        if not FROZEN or getattr(self, "_lost", ""):  # only the installed app registers itself, never a dev run
            return
        from . import winutil
        want = bool(self.s["general"].get("start_with_windows"))
        try:
            if want != winutil.starts_with_windows():
                winutil.set_start_with_windows(want, sys.executable)
        except OSError as e:
            self.show_banner(f"Couldn't change Start with Windows: {e}")

    # ---- the hero scan files a clip under its hero
    def file_clip(self, path: Path, hero: str) -> Path | None:
        """Called from the hero scan's thread. The window's own thread looks whether you're using the clip and moves
        it in one go, so you can't open it in between. Returns where the clip is now, or None: not now."""
        job = SimpleNamespace(path=Path(path), hero=hero, new=None, begun=False, off=False, lock=threading.Lock(),
                              done=threading.Event())
        if self._ending or self._shut:
            return None
        try:
            self.bridge.filing.emit(job)
        except RuntimeError:  # the window is gone
            return None
        if not job.done.wait(5):
            with job.lock:
                job.off = not job.begun
            if job.off or not job.done.wait(20):
                return None
        return job.new

    def _file_now(self, job) -> None:
        with job.lock:
            if job.off:
                return
            job.begun = True
        try:
            if not self._in_use(job.path):
                job.new = self.store.file_hero(job.path, job.hero)
                if job.new and job.new != job.path:
                    self._clip_moved(job.path, job.new)
        except OSError as e:  # another program has it, or its drive is away
            log.info("not filed yet: %s", e)
        except Exception:  # noqa: BLE001
            log.exception("filing a clip")
        finally:
            job.done.set()

    def _in_use(self, path: Path) -> bool:
        """Are you, or is CLUTCH, doing something this clip has to stay put for? In doubt: yes.
        Not whether you're playing: the scan looks at that itself, and hears of it before this window does."""
        app = QApplication
        if (self._ending or self._shut or self._lost
                or common.working or common.retrying or self.review._busy or self.library.clip._busy
                or app.activeModalWidget() or app.activePopupWidget() or app.mouseButtons() != Qt.NoButton):
            return True  # a dialog, an open menu, or a job: any of them may be about this clip
        if path in self.store.in_montage:
            return True
        if path.parent == self.store.review_dir:
            return False  # it stays where it is and only gets its hero
        page = self.library.clip
        open_ = page.current() if self.library.currentWidget() is page else None
        if open_ and open_.path == path:
            return True  # you may be typing its name or a note, also while the video is unloaded
        if any(p.source().isLocalFile() and Path(p.source().toLocalFile()) == path
               for p in self.findChildren(QMediaPlayer)):
            return True
        copied = app.clipboard().mimeData()  # copied, not pasted yet
        return bool(copied and any(u.isLocalFile() and Path(u.toLocalFile()) == path for u in copied.urls()))

    def _clip_moved(self, old: Path, new: Path) -> None:
        """Show a clip in its new folder. What's selected, where you scrolled to and what you're typing stay."""
        lib, grid = self.library, self.library.grid.list
        for i, it in enumerate(lib.clip.items):  # the ones before and after the clip you're watching
            if it.path == old:
                lib.clip.items[i] = ClipItem(new, details(new, {}))
        picked = [new if p == old else p for p in grid.selected_paths()]
        row, bar = grid.current_row(), grid.verticalScrollBar()
        cur, top = grid.item(row), bar.value()
        was = QApplication.focusWidget()
        hero = getattr(was, "hero", None) if lib.currentWidget() is lib.heroes else None
        lib._dirty = True  # not `dirty`: that would show it all again a moment later
        lib.grid.populate()
        grid.select_paths(picked, emit=True)
        if cur and (row := grid.row_of(new if cur.path == old else cur.path)) >= 0:
            grid.selectionModel().setCurrentIndex(grid.model().index(row, 0), QItemSelectionModel.NoUpdate)
        bar.setValue(top)
        if lib.currentWidget() is lib.heroes:
            lib.heroes.build()
            for tile in lib.heroes.findChildren(HeroTile):
                if hero and tile.hero == hero and not tile.isHidden():
                    tile.setFocus()
        elif lib.currentWidget() is lib.storage:
            at = lib.storage.scroll.verticalScrollBar().value()
            lib.storage.populate()
            QTimer.singleShot(0, lib.storage, lambda: lib.storage.scroll.verticalScrollBar().setValue(at))
        self.montage_page.clip_moved(old, new)

    @staticmethod
    def _clip_key(path: str) -> str:
        """What a clip keeps wherever it goes, or "" if it isn't there any more."""
        try:
            return str(details(Path(path), {}).get("captured_at") or "")
        except OSError:
            return ""

    def _named(self) -> None:
        """Heroes were found: write it down now, since a clip is only looked at once, and show it."""
        self.stats.flush()
        if self.stats_page.isVisible() and not self.gaming:
            self.stats_page.refresh()

    def _name_stats(self) -> None:
        """Clips that got their hero while nobody was listening: you chose it, or CLUTCH was closing."""
        if not self.stats.d.get("unnamed"):
            return
        found = [self.stats.name(self.stats.waiting_for(str(it.path), it.meta.get("captured_at", "")), it.hero)
                 for clips in (self.store.review_clips, self.store.saved_clips, self.store.binned_clips) for it in clips()]
        if any(found):
            self._named()

    _plays_read = False

    def read_plays(self) -> None:
        """Your saved clips, for your rank: also the ones from before there was one, and heroes you corrected."""
        for it in self.store.saved_clips():
            self.stats.play(rank.play_of(it.meta))
        self._plays_read = True

    def rank_kept(self, path: Path) -> str:
        """After a clip was kept: "" or what it did for your rank, in words."""
        if not self._plays_read:
            self.read_plays()
        try:
            play = rank.play_of(details(path, {}))
        except OSError:
            play = None  # it's read when you open the Rank page
        if not play:
            return ""
        before = rank.rank(p for p in self.stats.plays() if p.at != play.at).sr
        self.stats.play(play)
        now = rank.rank(self.stats.plays()).sr
        if now is None or before is not None and rank.steps(now) <= rank.steps(before):
            return ""
        return f"{'Rank up' if before is not None else 'Your first rank'}: {rank.name(now)}"

    def cleanup_review(self) -> None:
        """Clips that have been in Recently deleted for bin_days move on to the Windows Recycle Bin, and
        long-forgotten review clips go to Recently deleted (only if you turned that on)."""
        from .store import old_review_clips
        if self._quitting or self._playing() or self._lost:  # the defaults don't know your folders or how long you keep clips
            return
        self._back_up()
        if self.gaming:
            return
        self._name_stats()
        try:
            self.store.purge_binned(float(self.s["general"].get("bin_days", 7)))
        except OSError:
            pass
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
            self.toast.pop("Tidied up", f"{n} old unreviewed clip{'s' if n != 1 else ''} moved to Recently deleted",
                           T.MUTED, 3500)

    def runner_reload_heroes(self) -> None:
        if self.runner:
            self.runner.reload_heroes()

    def set_manual_hero(self, hero: str) -> None:
        self.s["heroes"]["manual_hero"] = hero
        self.save_raw(lambda s: s["heroes"].update(manual_hero=hero))
        if self.runner:
            self.runner.set_manual_hero(hero)
        self.hero_chip.set((hero or "AUTO").upper(), hero_color(hero, self.s) if hero else T.MUTED)
        self.library.update_mode()

    HOTKEYS = [  # (settings key, action)
        ("manual_clip_hotkey", "clip"),
        ("record_hotkey", "record"),
        ("keep_last_hotkey", "keep"),
        ("delete_last_hotkey", "delete"),
        ("toggle_hotkey", "toggle"),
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
        self._hotkey_tips()
        try:
            import keyboard
        except Exception as e:  # noqa: BLE001
            self.show_banner(f"Shortcuts don't work while you play: {e}")
            return
        self._unhook_hotkeys()
        bad = []
        for key, action in self.HOTKEYS:
            combo = g.get(key, "").strip()
            if not combo:
                continue
            try:
                self._hk_handles.append(
                    keyboard.add_hotkey(combo, lambda a=action: self._emit("hotkey", {"a": a})))
            except Exception:  # noqa: BLE001 - unknown key name
                bad.append(combo)
        if bad:
            self.show_banner(f"These shortcuts don't work: {', '.join(bad)}. Choose others in "
                             "Settings > Shortcuts.", ("Open Shortcuts", lambda: self.open_settings("Shortcuts")))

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
        up = self.rank_kept(dst)
        self.toast.pop(up or "Kept", f"{it.hero}  ·  {dst.name}", T.GOOD, 3500 if up else 2000)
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
            self.note_binned(bin_clip(self.store, it))
        except OSError as e:
            self.toast.pop("Couldn't delete clip", str(e), T.DANGER)
            return
        finally:
            self.review._busy = False
        self.toast.pop("Deleted", f"{it.title}  ·  get it back in Library > Recently deleted", T.DANGER, 2000)
        if not self.gaming:
            self.review.refresh()
        else:
            self.set_review_count(len(items) - 1)

    def note_binned(self, gone: ClipItem | list[ClipItem | None] | None) -> None:
        """Call with what bin_clip returned, or with a list of those. Each call is one step for undo."""
        items = [it for it in (gone if isinstance(gone, list) else [gone]) if it]
        if items:
            self.stats.add("deleted", n=len(items))
            self._binned.append(items)

    def undo_delete(self) -> Path | None:
        """Bring back what you deleted last, one clip or several. Returns where the first one is now, or None if
        there's nothing to undo."""
        while self._binned:
            items = [it for it in self._binned.pop() if it.path.exists()]
            if items:
                done = self._restore(items)
                if len(done) < len(items):  # one was in use: the next undo tries again
                    self._binned.append(items[len(done):])
                return done[0] if done else None
        return None

    def restore_clip(self, item: ClipItem) -> Path | None:
        """Bring back any recently deleted clip."""
        return next(iter(self._restore([item])), None)

    def _restore(self, items: list[ClipItem]) -> list[Path]:
        """Stops at the first clip that can't be moved, and says why."""
        done, problem = [], ""
        for item in items:
            try:
                done.append(_retry(lambda: self.store.restore(item)))
            except OSError as e:
                problem = str(e)
                break
            if (item.meta.get("binned") or {}).get("reason") == "deleted":
                self.stats.add("deleted", n=-1)
        if done:
            self.library.dirty = True
            if self.library.isVisible():
                self.library.refresh()
                self._back_among(done)
            self.review.refresh()
            self.toast.pop("Restored", done[0].stem if len(done) == 1 else f"{len(done)} clips", T.GOOD, 1800)
        if problem:
            QMessageBox.warning(self, "Couldn't restore clip", problem)
        return done

    def _back_among(self, paths: list[Path]) -> None:
        """You're watching a clip in the Library: the restored ones are before or after it again, as in the list
        behind it. The clip itself stays, with what you're typing."""
        page, grid = self.library.clip, self.library.grid
        cur = page.current()
        if self.library.currentWidget() is not page or not cur:
            return
        grid.populate()
        shown = grid.shown()
        for n in reversed(range(len(shown))):
            if shown[n].path in paths:
                after = {c.path for c in shown[n + 1:]}
                at = next((i for i, c in enumerate(page.items) if c.path in after), len(page.items))
                page.items.insert(at, shown[n])
        page.i = next(i for i, c in enumerate(page.items) if c is cur)
        page.pos.setText(f"{page.i + 1} of {len(page.items)}")
        page.prev.setEnabled(page.i > 0)
        page.next.setEnabled(page.i < len(page.items) - 1)

    def toggle_record(self) -> None:
        if self.runner:
            self.runner.toggle_record()

    # ---------------------------------------------------------------- actions
    def toggle_pause(self) -> None:
        if not self.runner:
            return
        self._paused = self.runner.paused = not self.runner.paused
        self._show_paused()
        if self.s["general"]["sound_on_clip"]:
            from .winutil import beep
            threading.Thread(target=beep, args=("off" if self.runner.paused else "on",), daemon=True).start()

    def clip_now(self) -> None:
        if self.runner:
            self.runner.clip_now()

    def _may_listen(self) -> bool:
        """For voice clips, asked every second from their own thread: may the microphone be open right now?
        While Overwatch is open, also when you're on another screen: that's where you were when it missed you."""
        r, g = self.runner, self.s["general"]
        return bool(g.get("voice_clip") and r and not r.paused and not self._ending
                    and any(process_running(n) for n in g["process_names"]))

    def reset_counters(self) -> None:
        """Zero the sidebar's kills and headshots. All-time stats aren't touched."""
        for key in ("kills", "headshots"):
            self._session[key] = 0
            self.stat_lbls[key].setText("0")

    def set_review_count(self, n: int) -> None:
        self.nav_btns[self.page_at("review")].set_badge(n)

    def set_montage_progress(self, pct: int | None) -> None:
        self.nav_btns[self.page_at("montage")].set_badge(None if pct is None else f"{pct}%")

    def show_banner(self, msg: str, action=None, kind: str = "error") -> None:
        """A message above the page. In full screen it waits until you leave. action is (words, function)."""
        self.banner.show_message(msg, kind, action)

    # ---------------------------------------------------------------- room on the clip drive
    def _check_space(self, new_clip: bool = False) -> None:
        """Only looks and warns; never deletes anything. Never during a game."""
        if self.gaming:
            self._space_due = self._space_due or new_clip
            return
        now = time.monotonic()
        if not new_clip and now - self._space_at < 600:
            return
        self._space_at, self._space_due = now, False
        folders = (self.store.review_dir, self.store.save_dir)

        def look():
            if found := free_space(folders):
                self._emit("space", {"drive": found[0], "free": found[1]})
        threading.Thread(target=look, name="clutch-space", daemon=True).start()

    def _show_space(self, drive: str, free: int) -> None:
        self._space_free = free
        if free >= LOW_SPACE:
            self._space_closed = 0
            self.space.hide()
        elif not self._space_closed or free < self._space_closed / 2:  # closed: only again when it's much worse
            where = f"drive {drive[0]}" if drive[1:] == ":" else drive
            self.space.show_message(f"Only {fmt_size(free)} free on {where}. When it's full, new clips can't be saved.",
                                    "warn", ("Open Library", lambda: self._go(self.page_at("library"))))

    def _space_dismissed(self) -> None:
        self._space_closed = max(1, self._space_free)

    def set_gaming(self, on: bool) -> None:
        """While Overwatch has focus the window does as little as possible."""
        if on == self.gaming:
            return
        self.gaming = on
        self.thumbs.set_paused(on)
        if on:
            self.review.unload()
            self.library.unload()
            self.montage_page.unload()
            self.rank_page.unload()
            self.matches.set_gaming(True)
            self.coach.set_gaming(True)
        else:  # back from the game: pick up clips saved meanwhile and load the one you're on
            self.review.refresh()
            self.review.load_current()
            self.library.load_current()
            self.montage_page.load_current()
            self.matches.set_gaming(False)
            self.coach.set_gaming(False)
            self._fresh_stats()
            self._show_check()
            self._offer_name()
            if self._space_due:
                self._check_space(new_clip=True)

    def _offer_name(self) -> None:
        """CLUTCH doesn't know your name yet, and one name was on most of your kills. Never during a game."""
        if (self.name_guess is None or self._playing() or not self.banner.isHidden()
                or (self.wizard and self.wizard.isVisible())):
            return
        self.show_banner(NAME_FOUND[(DATA_DIR / "player_name.png").exists()], ("Is this me?", self._check_name), "info")

    def _check_name(self) -> None:
        self.banner.hide()
        self.open_setup()

    def _fresh_stats(self) -> None:
        if self.stats_page.isVisible():  # else it's drawn when you open it
            self.stats_page.refresh()

    def changeEvent(self, e) -> None:
        super().changeEvent(e)
        if e.type() == QEvent.ActivationChange and self.isActiveWindow():
            self._news_soon()
            self.review.load_current()
            self.library.load_current()
            self.montage_page.load_current()
            self.matches.load_current()
            self.coach.load_current()
            self._fresh_stats()  # it may be a new day
            self._show_check()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self._news_soon()
        self._show_check()
        self._check_space()

    def _go(self, i: int, why=Qt.OtherFocusReason) -> None:
        """Show a page and give its main list the keyboard."""
        self._leave_fullscreen()
        if self.pages.widget(i) is self.library is self.pages.currentWidget():
            self.library.home()  # LIBRARY again: back to its first screen
        self.nav_btns[i].setChecked(True)
        self.pages.setCurrentIndex(i)
        page = self.pages.currentWidget()
        for kind in (QAbstractItemView, QScrollArea):
            if w := next((w for w in page.findChildren(kind) if w.isVisibleTo(page)), None):
                w.setFocus(why)
                return
        page.setFocus(why)

    def _leave_fullscreen(self) -> None:
        if not self.is_full:
            return
        now = self.pages.currentWidget()
        page = now if now in (self.review, self.matches) else self.library.clip
        getattr(page, "toggle_fullscreen", lambda: None)()
        if self.is_full:
            self.set_fullscreen(False)

    is_full = False

    def set_fullscreen(self, on: bool) -> None:
        """Full screen for the clip you're watching: this same window, without the sidebar."""
        if on == self.is_full:
            return
        self.is_full = on
        self.side.setVisible(not on)
        self.notices.set_quiet(on)
        if on:
            self._was_max = self.isMaximized()
            self.showFullScreen()
        else:
            self.showMaximized() if self._was_max else self.showNormal()

    def _poll_review(self) -> None:
        if self.gaming:
            return
        self._show_away()
        n = len(self.store.review_clips())
        if n != len(self.review.items):
            self.review.refresh()

    def _no_file(self, req, hero: str) -> None:
        """A play worth a clip, but CLUTCH has no file of it, so it isn't one of its clips."""
        self._show_state(self._state)  # the combo is over
        title = sub = ""
        if self.s["recorder"].get("backend") == "hotkey":
            title = "Clip key pressed" if req.label == "Manual" else CLIP_NAMES.get(req.label, req.label)
            sub = "CLUTCH asked your recorder to save it" + (
                ", but found no new video in its folder." if self.s["recorder"].get("import_dir") else ".")
        elif req.label == "Manual":  # you asked for it yourself
            title, sub = "No clip saved", "The recorder is set to None. Choose one in Settings > Recording."
        if title:
            self._pop_clip(title, sub, hero_color(hero, self.s))

    def _pop_clip(self, title: str, sub: str, color: str) -> None:
        """Say a clip was saved, right away: if it came later, you'd think it was missed and press Clip now."""
        if self.s["general"]["toast_on_clip"]:
            self.toast.pop(title, sub, color)

    # ---------------------------------------------------------------- events
    def on_event(self, kind: str, d: dict) -> None:
        self.matches.on_event(kind, d)
        self.coach.on_event(kind, d)
        if kind == "state":
            st = d["state"]
            self._show_state(st)
            self.set_gaming(st == "watching")
        elif kind in ("kill", "headshot"):
            key = "kills" if kind == "kill" else "headshots"
            self._session[key] += 1
            self.stats.add(key, self.runner.engine.hero if self.runner and self.runner.engine else "",
                           t=d.get("t"))
            self.stat_lbls[key].setText(str(self._session[key]))
        elif kind in ("death", "ult_kill"):  # for the Stats page afterwards
            hero = self.runner.engine.hero if self.runner and self.runner.engine else ""
            if kind == "death":
                self.stats.death(hero, d["kills"], t=d.get("t"))
            else:
                self.stats.add("ult_kills", hero, t=d.get("t"))
        elif kind == "combo":
            self._show_state("combo")
        elif kind == "bots":  # it saw the play and leaves it: say so once, or testing on bots looks broken
            self._show_state(self._state)
            if not self._bots_told and self.s["general"]["toast_on_clip"]:
                self._bots_told = True
                self.toast.pop("Not clipped: bots", "CLUTCH sees your kills. Clip now still saves one.", T.MUTED, 4000)
        elif kind == "hero":
            hero = d["hero"]
            self.hero_chip.set(hero.upper(), hero_color(hero, self.s))
        elif kind == "clip":
            if not d.get("path") and self.s["recorder"].get("backend") == "obs":  # there is no file: don't say there is
                self._show_state(self._state)
                self.on_event("error", {"msg": f"{NOT_SAVED}: OBS didn't give CLUTCH a file for this one."})
                return
            if not d.get("path"):
                self._no_file(d["req"], d["hero"])
                return
            req, hero = d["req"], d["hero"]
            self._session["clips"] += 1
            self.stats.clip(hero, req.kills, req.headshots, req.label)
            if not stats.known(hero):  # it may be found later: "relabeled"
                self.stats.unnamed_clip(self._clip_key(d["path"]) or d["path"], d["path"], req)
            if self.banner.text().startswith(NOT_SAVED):
                self.banner.hide()  # clips save again
            self.stat_lbls["clips"].setText(str(self._session["clips"]))
            self._show_state(self._state)  # the combo is over
            self._check_space(new_clip=True)
            title = CLIP_NAMES.get(req.label, req.label)
            hs = f", {req.headshots} headshot{'' if req.headshots == 1 else 's'}" if req.headshots else ""
            eats = getattr(req, "eats", None)
            ate = "  ·  ate an ultimate" if eats and req.label != "UltEat" else ""
            count = f"  ·  {req.kills} kill{'s' * (req.kills != 1)}{hs}" if req.kills or not eats else ""
            sub = f"{hero}{count}{ate}  ·  ready to review"
            self._pop_clip(title, sub, hero_color(hero, self.s))
            if self.s["general"]["sound_on_clip"]:
                from .winutil import beep
                threading.Thread(target=beep, daemon=True).start()
            if not self.gaming:
                self.review.refresh()
        elif kind == "recorder":
            if not d["ok"]:
                self._recorder_msg = d["msg"]
                picture = d["msg"] in (BLACK, FROZEN_PICTURE) or "skipping frames" in d["msg"]  # OBS does answer
                self.show_banner(d["msg"], None if picture else ("Test connection", self._test_obs))
            else:  # it comes every 15 s, so a clip that failed for another reason, like a full drive, stays on screen
                was, self._recorder_msg = getattr(self, "_recorder_msg", None), None
                said = self.banner.text()
                if said and (said == was or said.startswith(NOT_SAVED) and (was or "Can't reach OBS" in said)):
                    self.banner.hide()  # OBS problem fixed itself (e.g. you opened OBS)
        elif kind == "screen":  # the picture of the game can't be read, or (ok) it can again
            was, self._screen_msg = getattr(self, "_screen_msg", ""), "" if d["ok"] else d["msg"]
            if not d["ok"]:
                self.show_banner(d["msg"])
                if not was:
                    self.toast.pop("CLUTCH can't see the game", "No clips are saved until it can.", T.DANGER, 6000)
            elif was and self.banner.text() == was:
                self.banner.hide()
        elif kind == "name_guess":
            if d["sure"] or (self.runner and self.runner.search):  # you asked, so one kill is enough
                self.name_guess = d["img"]
                self._offer_name()
        elif kind == "name_seen":  # the name CLUTCH knows is back, so the other one was somebody else's
            self.name_guess = None
            if self.banner.text() in NAME_FOUND.values():
                self.banner.hide()
        elif kind == "space":
            self._show_space(d["drive"], d["free"])
        elif kind == "backup":
            self._backed_up(d["made"], d["problem"])
        elif kind == "newer":
            self._show_update(d["release"])
        elif kind == "update_checked":
            if d["release"]:
                self._update_closed = ""  # you asked, so say it, also if you closed the message before
                self._show_update(d["release"])
            else:
                self.settings_page.show_update(None, d["problem"])
        elif kind == "recovered":
            self._refresh_lists()
        elif kind == "settings_lost":
            self._settings_lost(d["backups"])
        elif kind == "error":
            if d.get("fatal"):
                self._show_state("error")
            self.show_banner(d["msg"])
            if d["msg"].startswith(NOT_SAVED):
                # you're probably in game: say so on screen, not just in the app window
                self.toast.pop("Clip not saved", d["msg"].split(": ", 1)[-1], T.DANGER, 6000)
        elif kind == "relabeled":
            for c in d.get("clips", ()):
                key = self.stats.waiting_for(c["path"], self._clip_key(c["path"]))
                self.stats.name(key, c["hero"])
            self._named()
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
        elif kind == "voice_trouble":
            self.show_banner(d["msg"], ("Open Shortcuts", lambda: self.open_settings("Shortcuts")))
        elif kind == "hotkey":
            {"clip": self.clip_now, "toggle": self.toggle_pause, "record": self.toggle_record,
             "keep": self.keep_last, "delete": self.delete_last}[d["a"]]()

    def _test_obs(self) -> None:
        self.open_settings("Recording")
        self.settings_page._test_obs()

    # ---------------------------------------------------------------- window
    def show_normal(self) -> None:
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized | Qt.WindowActive)
        self.raise_()
        self.activateWindow()
        self.review.refresh()
        self.library.load_current()

    def closeEvent(self, e) -> None:
        if self._ending:
            e.ignore()  # it closes by itself in a moment
            return
        if self.s["general"]["minimize_to_tray"] and not self._quitting:
            e.ignore()
            self._leave_fullscreen()
            self.review.unload()
            self.library.unload()
            self.montage_page.unload()
            self.rank_page.unload()
            self.matches.unload()
            self.coach.unload()
            self.hide()
            said = "CLUTCH is still clipping", "Right-click the tray icon to quit."
            if self.s["general"]["sound_on_clip"]:
                self.tray.showMessage(*said, QSystemTrayIcon.Information, 2500)
            else:  # Windows plays its own sound with that one
                self.toast.pop(*said, T.ACCENT, 2500)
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
        if self.matches.running and QMessageBox.question(
                self, "Quit CLUTCH", "Clips are still being made from a match. Quit without them?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return False
        return not self.montage_page.running or QMessageBox.question(
            self, "Quit CLUTCH", "A montage is still being made. Quit and lose it?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def quit(self) -> None:
        if self._ending or not self._ok_to_quit():
            return
        self._quitting = True
        self._shutdown()
        QApplication.quit()

    def windows_ends(self, *_a) -> None:
        """Windows asks whether it may shut down. Another program can still stop that, so CLUTCH goes on."""
        self._session_end = time.monotonic()
        try:
            self.stats.flush()
        except OSError:
            log.exception("writing the stats")

    def about_to_quit(self) -> None:
        """Also when Windows ends the program without asking the window to close. It allows about 5 s."""
        if not self._shut:
            self._quitting = True
            self._shutdown()

    _shut = False

    def _shutdown(self) -> None:
        if self._ending or self._shut:
            return
        self._ending = True
        try:
            self._close_down()
        finally:
            self._ending, self._shut = False, True

    def _close_down(self) -> None:
        hurry = time.monotonic() - self._session_end < 60
        clip = self.library.clip  # a name or tag you're still typing. Not in a hurry: a problem would wait for a click
        typed = () if hurry else (clip._save_name, clip.details.finish)
        for step in (self.stats.flush, *typed, self._unhook_hotkeys, self.voice.stop, self.matches.shutdown,
                     self.coach.shutdown,
                     lambda: self._finish_saves(2.5 if hurry else SAVE_WAIT, quiet=hurry),
                     self.stats.flush,  # that clip counts too
                     self.montage_page.shutdown, lambda: self.runner and self.runner.stop(), self.tray.hide):
            try:
                step()
            except Exception:  # noqa: BLE001 - an error that leaves closeEvent can crash Qt, and the rest must be done
                log.exception("closing")

    def _finish_saves(self, most: float, quiet: bool = False) -> bool:
        """Let a clip that is being saved arrive in Review. False if it took longer than `most` seconds: OBS's own
        file is then still in its folder."""
        if not self.runner:
            return True
        out, done = [], threading.Event()

        def work() -> None:
            try:
                out.append(self.runner.finish_saves(most))
            except Exception:  # noqa: BLE001 - never a reason not to close
                log.exception("waiting for the last clip")
            done.set()
        threading.Thread(target=work, name="clutch-last-clip", daemon=True).start()
        began, note = time.monotonic(), None
        while not done.wait(0.02) and (waited := time.monotonic() - began) < most + 0.5:
            if waited > 0.5 and not note and not quiet:
                self.hide()
                note = SavingNote()
                note.show()
            QApplication.processEvents()
        if note:
            note.close()
            note.deleteLater()
        QApplication.processEvents()  # its "clip" message, for the stats
        ok = bool(out and out[0])
        if not ok:
            log.warning("closed before the last clip was saved; OBS's own file is still in its folder")
        return ok


INSTANCE_KEY = "clutch-ow-clipper-single-instance"


class LogFile(io.TextIOBase):
    """clutch.log, for everything that's printed or logged. When it's full it becomes clutch.log.1, in place of the
    one before. (logging's own rotating handler can't rename a file that sys.stderr has open on Windows.)"""
    FULL = 2_000_000

    def __init__(self, path: Path):
        self.path, self._lock = path, threading.RLock()
        self._open()

    def _open(self) -> None:
        self._f = open(self.path, "a", encoding="utf-8", errors="replace", buffering=1)  # noqa: SIM115
        self._size = self.path.stat().st_size
        self._next = self.FULL

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        with self._lock:
            if self._size >= self._next:
                self._turn()
            self._f.write(text)
            self._size += len(text.encode("utf-8", "replace")) + text.count("\n") * (os.linesep != "\n")
        return len(text)

    def _turn(self) -> None:
        self._f.close()
        try:
            os.replace(self.path, self.path.with_name(self.path.name + ".1"))
        except OSError:  # open in another program: go on with this one and try again later
            self._open()
            self._next = self._size + self.FULL // 10
            return
        self._open()

    def flush(self) -> None:
        with self._lock:
            self._f.flush()

    def close(self) -> None:
        """It stays open as long as CLUTCH runs."""


def _setup_logging() -> Path:
    """No console in the installed app: send output and crashes to data/clutch.log."""
    import traceback
    log = DATA_DIR / "clutch.log"
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        open(log, "a").close()
    except OSError:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, f"CLUTCH keeps its settings next to CLUTCH.exe, but can't write to\n"
                                         f"{DATA_DIR.parent}\n\nMove the CLUTCH folder somewhere else, such as your "
                                         "Documents, and open it there.", "CLUTCH", 0x30)
        sys.exit(1)
    if sys.stdout is None or sys.stderr is None or FROZEN:
        sys.stdout = sys.stderr = LogFile(log)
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


def _update_the_one_you_use() -> bool:
    """You unpacked a newer CLUTCH and opened it: offer to update the one you already have. True if it's on its way,
    and this one has to close. Asked once: if you'd rather keep both, this copy starts like a new one."""
    app = update.one_you_use(APP_DIR, __version__)
    if not app:
        return False
    if not confirm(None, f"Update your CLUTCH to {__version__}?", f"You already use CLUTCH in {app}. This puts the new "
                   "version there. Your clips, settings, heroes and stats stay as they are.", "Update", "Keep both"):
        return False
    while True:
        if backup.game_running(DEFAULTS):
            say, title = "Close Overwatch first, so nothing gets in the way of your game.", "Close Overwatch"
        elif update.in_use(app):
            say = ("Your old CLUTCH is still open. Right-click its icon by the clock (it may be behind the small arrow) "
                   "and choose Quit. Then press Continue.")
            title = "Quit the old CLUTCH"
        else:
            break
        if not confirm(None, title, say, "Continue", "Not now"):
            return True  # nothing was changed; opening this one again asks again
    try:
        update.take_place_of(app, APP_DIR)
    except OSError as e:
        QMessageBox.warning(None, "Couldn't update", f"{e}\n\nThe version you have still works.")
    return True


def main() -> int:
    from PySide6.QtNetwork import QLocalServer, QLocalSocket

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
    T.Fonts.init()
    app.setFont(T.Fonts.role("body"))
    T.use_dark(app)
    app.setStyleSheet(T.stylesheet())
    if FROZEN and "--tray" not in sys.argv and _update_the_one_you_use():  # before this copy gets a data folder
        return 0
    _setup_logging()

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
    w = MainWindow()
    w.tells_news = True
    app.commitDataRequest.connect(w.windows_ends, Qt.DirectConnection)
    app.aboutToQuit.connect(w.about_to_quit, Qt.DirectConnection)
    server.newConnection.connect(lambda: (server.nextPendingConnection(), w.show_normal()))
    if "--tray" not in sys.argv:
        w.show()
    return app.exec()
