"""MONTAGE page: pick a song and some clips, press one button.

The montage maker (clipper/maker) runs in its own process at low priority, so recording is never
affected, and it reports back on lines that start with @@ (see _line)."""
from __future__ import annotations

import ctypes
import filecmp
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from PySide6.QtCore import QEvent, QPointF, QProcess, QProcessEnvironment, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtMultimedia import QMediaMetaData, QMediaPlayer
from PySide6.QtWidgets import (QAbstractButton, QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel,
                               QLineEdit, QListView, QListWidget, QListWidgetItem, QMenu, QMessageBox, QProgressBar,
                               QPushButton, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget)

from . import icons, looks, montages
from . import theme as T
from .audioout import audio_output
from .cards import ClipView
from .common import retry
from .controls import (Dropdown, Elided, EmptyState, Menu, Notice, PageHeader, Segmented, button, card, confirm, label, no_wheel)
from .detect import safe_name
from .recorder import set_montages
from .settings import FROZEN
from .shelf import Shelf
from .store import ClipItem
from .widgets import Player, Timeline, UploadDialog, _cover, copy_file_to_clipboard, fmt_ms

if TYPE_CHECKING:
    from .gui import MainWindow

PYTHON = Path(sys.executable)
ENGINE = PYTHON if FROZEN else Path(__file__).resolve().parent.parent / "make_montage.py"
MONTAGES = Path.home() / "Videos" / "Montages"  # the montage maker writes here: <name>/<name> (1080p60).mp4

AUDIO = (".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac")
LENGTHS = (30, 45, 60, 90)
EFFECTS = (("Soft", 0.6), ("Normal", 1.0), ("Strong", 1.3))
MOST = 12  # clips picked for you: more than fit in a montage, so the weakest can be left out

SETUP, WORKING, DONE, MISSING, SHELF = 0, 1, 2, 3, 4  # the views


# =============================================================================== songs
def music_dir() -> Path:
    return MONTAGES / "Music"


def songs() -> list[Path]:
    """Songs added before, newest first."""
    try:
        found = [(p.stat().st_mtime, p) for p in music_dir().iterdir() if p.suffix.lower() in AUDIO and p.is_file()]
    except OSError:
        return []
    return [p for _, p in sorted(found, reverse=True)]


def add_song(src: Path) -> Path:
    """Copy a song into the Music folder. The same song is never copied twice, and a different song with the
    same file name gets a number instead of replacing the first."""
    folder = music_dir()
    folder.mkdir(parents=True, exist_ok=True)
    dst, n = folder / src.name, 1
    while dst.exists():
        if dst.samefile(src) or filecmp.cmp(src, dst, shallow=False):
            os.utime(dst)  # back to the top of the list
            return dst
        dst = folder / f"{src.stem} ({n}){src.suffix}"
        n += 1
    part = dst.with_name(dst.name + ".part")  # a half-copied song never shows up in the list
    try:
        shutil.copyfile(src, part)
        part.replace(dst)
    finally:
        part.unlink(missing_ok=True)
    return dst


def song_title(name: str) -> str:
    """'03 - Artist - Song (Official Video)' -> 'Artist - Song'"""
    return re.sub(r"\s*[(\[].*", "", re.sub(r"^\d+[ .-]+(?=\S)", "", name)).strip() or name


def free_name(name: str, places=()) -> str:
    """The name, or the name with a number when a finished montage or one of your folders already has it."""
    name = safe_name(name).strip(" .-") or "Montage"

    def taken(n: str) -> bool:
        return any((MONTAGES / n).glob("*.mp4")) or montages.taken(MONTAGES, n, places)
    out, n = name, 2
    while taken(out):
        out = f"{name} {n}"
        n += 1
    return out


def _when(item: ClipItem) -> float:
    try:
        return item.when.timestamp()
    except (OSError, ValueError, TypeError):  # it has just been moved, or its date makes no sense
        return 0.0


# =============================================================================== running the montage maker
def _environment() -> QProcessEnvironment:
    """CLUTCH may have started before ffmpeg was installed, so PATH is read fresh from Windows."""
    env = QProcessEnvironment.systemEnvironment()
    for k in env.keys():
        if k.upper().startswith(("_PYI", "_MEI", "PYTHON", "QT_")):  # belongs to CLUTCH.exe, not to this Python
            env.remove(k)
    env.insert("PYTHONUTF8", "1")
    if sys.platform == "win32":
        import winreg
        parts = []
        for root, key in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                          (winreg.HKEY_CURRENT_USER, "Environment")):
            try:
                with winreg.OpenKey(root, key) as k:
                    parts.append(os.path.expandvars(winreg.QueryValueEx(k, "Path")[0]).strip(";"))
            except OSError:
                pass
        if parts:
            env.insert("PATH", ";".join(parts))
    return env


def _start_low(proc: QProcess, program: str, args: list[str]) -> None:
    """Start at low priority. A new process copies the priority of the one that starts it when that is low, so
    CLUTCH lowers its own for the instant this takes; that way everything the montage maker starts is low too."""
    if sys.platform != "win32":
        proc.start(program, args)
        return
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32")
    k.GetCurrentProcess.restype = w.HANDLE
    k.GetPriorityClass.argtypes = [w.HANDLE]
    k.SetPriorityClass.argtypes = [w.HANDLE, w.DWORD]
    k.SetDllDirectoryW.argtypes = [w.LPCWSTR]
    me = k.GetCurrentProcess()
    before = k.GetPriorityClass(me)
    k.SetPriorityClass(me, 0x4000)  # BELOW_NORMAL_PRIORITY_CLASS
    if FROZEN:
        k.SetDllDirectoryW(None)  # or the other Python would load CLUTCH.exe's DLLs
    try:
        proc.start(program, args)
    finally:
        k.SetPriorityClass(me, before or 0x20)
        if FROZEN:
            k.SetDllDirectoryW(getattr(sys, "_MEIPASS", None))


def kill_tree(pid: int) -> None:
    """Stop this process and everything it started, nothing else."""
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=15,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


# =============================================================================== small widgets
class DropArea(QPushButton):
    """The page takes the actual drop, so a song can land anywhere; this is the part you see and click."""

    def __init__(self):
        super().__init__("Drop a song here, or click to choose")
        self.setAccessibleName("Add a song")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setAttribute(Qt.WA_Hover)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.over = False

    def set_over(self, on: bool) -> None:
        self.over = on
        self.update()

    def set_small(self, small: bool) -> None:
        """It has the whole card until there's a song."""
        self.setMaximumHeight(72 if small else 16777215)

    def minimumSizeHint(self) -> QSize:
        return QSize(200, 72)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        lit = self.over or self.underMouse()
        r = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        p.setBrush(QColor(T.HOVER if lit else T.RAISED))
        p.setPen(QPen(QColor(T.ACCENT if self.over else T.MUTED if lit else T.CONTROL), 2 if self.over else 1.5,
                      Qt.SolidLine if self.over else Qt.DashLine))
        p.drawRoundedRect(r, T.R_CARD, T.R_CARD)
        words, mid = "Drop it" if self.over else "Add a song", self.height() / 2
        p.setFont(T.Fonts.role("section"))
        w = p.fontMetrics().horizontalAdvance(words)
        x = (self.width() - w - 24) / 2
        p.drawPixmap(QPointF(x, mid - 19), icons.pixmap("music", T.ACCENT if self.over else T.TEXT, 16,
                                                        self.devicePixelRatioF()))
        p.setPen(QColor(T.TEXT))
        p.drawText(QRectF(x + 24, mid - 22, w + 4, 22), Qt.AlignLeft | Qt.AlignVCenter, words)
        p.setPen(QColor(T.TEXT_2))
        p.setFont(T.Fonts.role("caption"))
        p.drawText(QRectF(8, mid + 2, self.width() - 16, 18), Qt.AlignCenter,
                   p.fontMetrics().elidedText(self.text(), Qt.ElideRight, self.width() - 16))
        if T.shows_focus(self):
            T.focus_ring(p, r)


class SongRow(QWidget):
    def __init__(self, song: Path, play, remove):
        super().__init__()
        self.song, self.playing = song, False
        h = QHBoxLayout(self)
        h.setContentsMargins(T.S1, 0, T.S1, 0)
        h.setSpacing(T.S2)
        self.play = button("", lambda: play(song), "quiet", "play", "Listen")
        gone = button("", lambda: remove(song), "quiet", "delete",
                      "Delete this song (Del). CLUTCH's copy goes to the Recycle Bin; your own file stays.")
        for b, name in ((self.play, "Listen to"), (gone, "Delete")):
            b.setFixedSize(30, 30)
            b.setAccessibleName(f"{name} {song.stem}")
        h.addWidget(self.play)
        h.addWidget(Elided(song.stem, "body"), 1)
        h.addWidget(gone)

    def set_playing(self, on: bool) -> None:
        if on != self.playing:
            self.playing = on
            self.play.setIcon(icons.icon("pause" if on else "play", T.TEXT_2, 16))
            self.play.setToolTip("Pause" if on else "Listen")


class SongList(QListWidget):
    delete = Signal(object)  # the song

    def keyPressEvent(self, e) -> None:
        li = self.currentItem()
        if e.key() == Qt.Key_Delete and li:
            self.delete.emit(li.data(Qt.UserRole))
            return
        super().keyPressEvent(e)

    def focusInEvent(self, e) -> None:
        """Getting the keyboard doesn't choose a song; Qt would make the first one current."""
        none = self.currentRow() < 0
        if none:
            self.blockSignals(True)
        super().focusInEvent(e)
        if none:
            self.setCurrentRow(-1)
            self.blockSignals(False)


class Picker(ClipView):
    """The clips to choose from. Pointing at one shows a small play button, for a look before you choose."""
    peek = Signal(int)

    def __init__(self, settings: dict, thumbs):
        super().__init__("pick", settings, thumbs)
        self._over = -1
        self.peek_btn = button("", lambda: self.peek.emit(self._over), "", "play", "Watch this clip first (P)")
        self.peek_btn.setParent(self.viewport())
        self.peek_btn.setFocusPolicy(Qt.NoFocus)  # P and the right-click menu do the same from the keyboard
        self.peek_btn.setCursor(Qt.PointingHandCursor)
        self.peek_btn.setFixedSize(30, 30)
        self.peek_btn.hide()
        self.verticalScrollBar().valueChanged.connect(lambda _v: self._point(-1))
        self.clips.modelReset.connect(lambda: self._point(-1))

    def _point(self, row: int) -> None:
        self._over = row
        if row < 0:
            self.peek_btn.hide()
            return
        r = self.card_rect(row)
        high = round((r.width() - 2 * T.S2) * 9 / 16)
        self.peek_btn.move(r.left() + T.S2 + 6, r.top() + T.S2 + high - 36)
        self.peek_btn.show()

    def mouseMoveEvent(self, e) -> None:
        super().mouseMoveEvent(e)
        self._point(self.indexAt(e.position().toPoint()).row())

    def viewportEvent(self, e) -> bool:
        if e.type() == QEvent.Leave:
            self._point(-1)
        return super().viewportEvent(e)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._point(-1)

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key_P and not e.modifiers() and self.current_row() >= 0:
            self.peek.emit(self.current_row())
            return
        super().keyPressEvent(e)


class ClipPreview(QDialog):
    """One clip, playing. The player exists only while this is open."""

    def __init__(self, item: ClipItem, chosen: bool, settings: dict, parent=None):
        super().__init__(parent)
        self.item = item
        self.setWindowTitle("Preview")
        self.setFocusPolicy(Qt.StrongFocus)
        v = QVBoxLayout(self)
        v.setContentsMargins(T.S5, T.S4, T.S5, T.S4)
        v.setSpacing(T.S3)
        v.addWidget(Elided(item.title, "play"))
        facts = [item.hero, f"{item.when:%b} {item.when.day}",
                 "Used in " + ", ".join(item.montages) if item.montages else "Not used yet"]
        about = Elided(" · ".join(facts), "body")
        about.setObjectName("sub")
        v.addWidget(about)
        self.player = Player()
        v.addWidget(self.player, 1)
        row = QHBoxLayout()
        row.setSpacing(T.S2)
        keys = "Space plays and pauses" + ". Press . for the next kill" * bool(item.meta.get("markers"))
        row.addWidget(label(keys, "caption", T.MUTED), 1)
        row.addWidget(button("Close", self.reject))
        self.yes = button("Take out of montage" if chosen else "Add to montage", self.accept,
                          "" if chosen else "primary")
        self.yes.setDefault(True)  # Enter
        row.addWidget(self.yes)
        v.addLayout(row)
        room = (parent.window() if parent else self).size()
        self.resize(min(900, max(640, room.width() - 80)), min(660, max(440, room.height() - 80)))
        self.player.start_at_action = settings["general"].get("start_at_action", True)
        self.player.load(item.path, True, item.meta.get("markers"), item.meta.get("audio_tracks"))
        self.setFocus()

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key_Space:  # a focused button has already taken its own
            self.player.toggle()
        elif e.text() in (".", ","):
            self.player.jump_marker(1 if e.text() == "." else -1)
        else:
            super().keyPressEvent(e)

    def done(self, result: int) -> None:  # every way of closing ends here
        self.player.release()
        super().done(result)


class Still(QAbstractButton):
    """The finished montage's picture, with a play button on it."""

    def __init__(self):
        super().__init__()
        self.setAccessibleName("Watch the montage")
        self.setToolTip("Watch")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setAttribute(Qt.WA_Hover)
        self.pic, self._fit = QPixmap(), QPixmap()

    def set_picture(self, path: str) -> None:
        self.pic, self._fit = QPixmap(path) if path else QPixmap(), QPixmap()
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(480, 270)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        r, shape = QRectF(self.rect()), QPainterPath()
        shape.addRoundedRect(r, T.R_CARD, T.R_CARD)
        lit = self.underMouse() or self.isDown()
        p.fillPath(shape, QColor(T.HOVER if lit else T.RAISED))
        if not self.pic.isNull():
            dpr = self.devicePixelRatioF()
            want = self.size() * dpr
            if self._fit.size() != want:
                s = self.pic.scaled(want, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                self._fit = s.copy((s.width() - want.width()) // 2, (s.height() - want.height()) // 2,
                                   want.width(), want.height())
            p.save()
            p.setClipPath(shape)
            p.drawPixmap(self.rect(), self._fit)
            p.restore()
        c = r.center()
        p.setPen(QPen(QColor(T.TEXT), 2) if lit else Qt.NoPen)
        p.setBrush(QColor(*T.SCRIM))
        p.drawEllipse(c, 34, 34)
        p.drawPixmap(QPointF(c.x() - 13, c.y() - 14), icons.pixmap("play", T.TEXT, 28, self.devicePixelRatioF()))
        if T.shows_focus(self):
            T.focus_ring(p, r.adjusted(2, 2, -2, -2))


class Finished(QWidget):
    """Where things go in the finished view: the picture as big as fits, Share it beside it, thumbnails below.
    Everything stays on screen at the smallest window size."""
    SIDE, GAP, STRIP = 260, T.S4, 158

    def __init__(self, still: Still, share: QWidget, strip: QWidget):
        super().__init__()
        self.still, self.share, self.strip = still, share, strip
        for w in (still, share, strip):
            w.setParent(self)

    def minimumSizeHint(self) -> QSize:
        return QSize(self.SIDE + self.GAP + 320, 180 + self.GAP + self.STRIP)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self.arrange()

    def arrange(self) -> None:
        w, h = self.width(), self.height()
        high = max(180, min((w - self.SIDE - self.GAP) * 9 // 16, h - self.GAP - self.STRIP))
        wide = high * 16 // 9
        self.still.setGeometry(0, 0, wide, high)
        side = min(360, w - wide - self.GAP)
        self.share.setGeometry(wide + self.GAP, 0, side, min(high, self.share.sizeHint().height()))
        self.strip.setGeometry(0, high + self.GAP, w, min(h - high - self.GAP, 252))


class MontageUpload(UploadDialog):
    """The normal upload window, filled in with the text the montage maker wrote."""

    def _suggest(self, seed) -> None:
        text = ""
        try:
            text = Path(self.item.youtube).read_text(encoding="utf-8")
        except (OSError, TypeError):
            pass
        part = {k: v.strip() for k, v in re.findall(r"^(TITLE|DESCRIPTION|TAGS)\n(.*?)(?=^(?:DESCRIPTION|TAGS)\n|\Z)",
                                                    text, re.M | re.S)}
        self.title.setText((part.get("TITLE") or self.item.title).splitlines()[0][:100])
        self.desc.setPlainText(part.get("DESCRIPTION", ""))
        self.tags.setText(", ".join(t.strip() for t in part.get("TAGS", "").split(",") if t.strip()))
        for b in self.findChildren(QPushButton):
            if "New suggestion" in b.text():
                b.setText(b.text().replace("New suggestion", "Start over"))


# =============================================================================== the page
class MontagePage(QStackedWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.setObjectName("page")
        self.setAcceptDrops(True)
        self.song: Optional[Path] = None
        self.starts: dict[Path, float] = {}  # where you want each song to start, in seconds
        self.proc: Optional[QProcess] = None
        self.result: dict = {}
        self.making = ""
        self._loaded: Optional[Path] = None
        self._items: list[ClipItem] = []  # every saved clip, newest first
        self._chosen: set[Path] = set()   # also holds clips the filters are hiding
        self._mine = False   # you changed the choice of clips
        self._named = False  # you typed a name
        self._shown_clips: Optional[list] = None
        self._later: list[Path] = []  # clips sent here while a montage was being made
        self._pct = -1
        self._peek: Optional[ClipPreview] = None
        for build in (self._setup_view, self._working_view, self._done_view, self._missing_view):
            w = QWidget()
            w.setObjectName("page")
            v = QVBoxLayout(w)
            v.setSpacing(T.S3)
            build(v)
            self.addWidget(w)
        self._back = SETUP  # where you were before My montages
        self.shelf = Shelf(self, lambda: MONTAGES)
        self.addWidget(self.shelf)
        self._margins()
        self._clock = QTimer(self, interval=1000, timeout=self._tick)
        self.update_ready()

    # ---------------------------------------------------------------- layout
    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._margins()

    def _margins(self) -> None:
        low = T.S3 if self.height() < 660 else T.MARGIN
        for i in range(self.count()):
            self.widget(i).layout().setContentsMargins(T.MARGIN, T.MARGIN, T.MARGIN, low)
            self.widget(i).layout().setSpacing(T.S2 if self.height() < 660 else T.S3)
        self.head.sub.setVisible(self.height() >= 660)  # the clips need the room more
        self.song_head.setMinimumHeight(T.H_CONTROL if self.height() >= 660 else 0)  # level with the other card's

    def _setup_view(self, v: QVBoxLayout) -> None:
        self.head = PageHeader("MONTAGE", "Add a song. CLUTCH cuts your clips to the beat.")
        self.last_btn = self.head.add(button("Last montage", self.show_last, "quiet", "back", "Go back to your finished montage"))
        self.last_btn.hide()
        self.switch = self.head.add(Segmented([("Make", 0), ("My montages", 1)], 0))
        self.switch.changed.connect(self._switched)
        v.addWidget(self.head)
        v.addSpacing(T.S1)
        self.note = Notice()
        v.addWidget(self.note)

        cols = QHBoxLayout()
        cols.setSpacing(T.S3)
        v.addLayout(cols, 1)
        music, mv = card(T.S3, T.S2)
        music.setMinimumWidth(250)
        music.setMaximumWidth(360)
        cols.addWidget(music, 2)
        self.song_head = label("1  Song", "section")
        mv.addWidget(self.song_head)
        self.area = DropArea()
        self.area.clicked.connect(self.choose_songs)
        mv.addWidget(self.area, 1)
        self.songs = SongList()
        self.songs.setAccessibleName("Songs")
        self.songs.setMinimumHeight(56)
        self.songs.setResizeMode(QListView.Adjust)  # rows follow the window's width
        self.songs.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.songs.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.songs.currentItemChanged.connect(lambda li, _old: self.pick_song(li.data(Qt.UserRole) if li else None))
        self.songs.delete.connect(self.remove_song)
        self.songs.setContextMenuPolicy(Qt.CustomContextMenu)
        self.songs.customContextMenuRequested.connect(self._song_menu)
        mv.addWidget(self.songs, 3)

        self.preview = QWidget()  # only once a song is picked
        pv = QVBoxLayout(self.preview)
        pv.setContentsMargins(0, 0, 0, 0)
        pv.setSpacing(T.S1)
        bar = QHBoxLayout()
        self.slider = Timeline()
        self.slider.setToolTip("Drag to any part of the song")
        self.time = label("0:00 / 0:00", "caption", T.TEXT_2)
        bar.addWidget(self.slider, 1)
        bar.addWidget(self.time, 0, Qt.AlignBottom)  # level with the line, not with the marker above it
        pv.addLayout(bar)
        self.start_lbl = label("", "caption", T.TEXT_2, wrap=True)
        pv.addWidget(self.start_lbl)
        row = QHBoxLayout()
        row.setSpacing(T.S2)
        self.here = button("Start here", self.set_start,
                           tip="The montage's music starts at this part of the song. Drag the line or play the song to find it.")
        self.hear = button("", self.hear_start, "quiet", "play", "Play from your start")
        self.hear.setAccessibleName("Play from your start")
        self.auto = button("Pick for me", self.clear_start, "quiet", tip="Let CLUTCH choose the part, around the drop")
        row.addWidget(self.here)
        row.addWidget(self.hear)
        row.addWidget(self.auto)
        row.addStretch()
        pv.addLayout(row)
        mv.addWidget(self.preview)

        self.player = QMediaPlayer(self)
        self.audio = audio_output()
        self.audio.setVolume(0.6)
        self.player.setAudioOutput(self.audio)
        self.slider.sliderMoved.connect(self._seek)
        self.player.positionChanged.connect(self._pos)
        self.player.durationChanged.connect(self._duration)
        self.player.playbackStateChanged.connect(lambda _s: self._play_icons())
        self.player.metaDataChanged.connect(self._song_details)

        clips, cv = card(T.S3, T.S2)
        cols.addWidget(clips, 3)
        head = QHBoxLayout()
        head.setSpacing(T.S2)
        head.addWidget(label("2  Clips", "section"))
        head.addSpacing(T.S1)
        self.tally = Elided("", "body")
        self.tally.setObjectName("sub")
        head.addWidget(self.tally, 1)
        self.pick_btn = button("Pick for me", self.pick_for_me,
                               tip="The best of the clips below that haven't been in a montage yet")
        self.clear_btn = button("Clear", self.clear_clips, "quiet", tip="Take every clip out")
        head.addWidget(self.clear_btn)
        head.addWidget(self.pick_btn)
        cv.addLayout(head)
        row = QHBoxLayout()
        row.setSpacing(T.S3)
        self.hero = Dropdown()
        self.hero.setAccessibleName("Hero")
        self.hero.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.hero.setMinimumContentsLength(16)
        self.hero.currentIndexChanged.connect(lambda _i: self._show_clips())
        no_wheel(self.hero)
        self.unused = QCheckBox("Not used yet")
        self.unused.setToolTip("Hide clips that have already been in a montage")
        self.unused.toggled.connect(lambda _on: self._show_clips())
        row.addWidget(self.hero)
        row.addWidget(self.unused)
        row.addStretch(1)
        row.addWidget(label("Newest first", "caption", T.MUTED))
        self.filters = QWidget()
        row.setContentsMargins(0, 0, 0, 0)
        self.filters.setLayout(row)
        cv.addWidget(self.filters)
        self.clip_note = label("", "caption", T.TEXT_2, wrap=True)
        self.clip_note.hide()
        cv.addWidget(self.clip_note)
        self.clips = Picker(self.win.s, self.win.thumbs)
        self.clips.selection_changed.connect(self._clicked_clips)
        self.clips.peek.connect(self.peek)
        self.clips.menu_requested.connect(self._clip_menu)
        cv.addWidget(self.clips, 1)
        self.no_clips = EmptyState()
        self.no_clips.hide()
        cv.addWidget(self.no_clips, 1)

        low, lv = card(T.S3, T.S2)
        v.addWidget(low)
        row = QHBoxLayout()
        row.setSpacing(T.S2)
        row.addWidget(label("3  Finish", "section"))
        row.addSpacing(T.S2)
        self.name = QLineEdit()
        self.name.setAccessibleName("Name")
        self.name.setAcceptDrops(False)  # a song dropped here belongs to the page, not in the name
        self.name.setMaxLength(80)
        self.name.setMinimumWidth(80)
        self.name.setPlaceholderText("Name (the song's title)")
        self.name.textEdited.connect(self._name_typed)
        row.addWidget(self.name, 1)
        self.length = Dropdown()
        self.length.setAccessibleName("Length")
        for s in LENGTHS:
            self.length.addItem(f"Up to {s} s", s)
        self.length.setCurrentIndex(LENGTHS.index(45))
        self.length.setToolTip("The longest the montage can be. With few clips it comes out shorter.")
        no_wheel(self.length)
        row.addWidget(self.length)
        row.addSpacing(T.S2)
        row.addWidget(label("Effects", "body", T.TEXT_2))
        self.effects = Segmented(EFFECTS, 1, "How hard the zooms and flashes hit")
        row.addWidget(self.effects)
        lv.addLayout(row)
        row = QHBoxLayout()
        row.setSpacing(T.S2)
        row.addStretch()
        self.why_icon = QLabel()
        self.why_icon.setPixmap(icons.pixmap("warning", T.WARN, 16, self.devicePixelRatioF()))
        row.addWidget(self.why_icon)
        self.why = Elided("", "body")
        self.why.setAlignment(Qt.AlignRight)
        self.why.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        row.addWidget(self.why)
        row.addSpacing(T.S2)
        self.make_btn = T.SlantButton("Make montage", T.ACCENT)
        self.make_btn.setMinimumWidth(240)
        self.make_btn.clicked.connect(self.make)
        row.addWidget(self.make_btn)
        lv.addLayout(row)

    def _working_view(self, v: QVBoxLayout) -> None:
        v.addWidget(PageHeader("MONTAGE", "Keep playing, or use CLUTCH as normal. You'll get a message when it's ready."))
        v.addStretch()
        self.work_name = Elided("", "title")
        self.work_name.setAlignment(Qt.AlignCenter)
        v.addWidget(self.work_name)
        self.pct = label("", "hero_num", T.ACCENT)
        self.pct.setAlignment(Qt.AlignCenter)
        v.addWidget(self.pct)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(10)
        self.bar.setMaximumWidth(620)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.bar, 6)
        row.addStretch(1)
        v.addLayout(row)
        self.stage = Elided("", "body")
        self.stage.setAlignment(Qt.AlignCenter)
        v.addWidget(self.stage)
        self.took = label("", "caption", T.MUTED)
        self.took.setAlignment(Qt.AlignCenter)
        v.addWidget(self.took)
        self.next_lbl = label("", "body", T.TEXT_2, wrap=True)
        self.next_lbl.setAlignment(Qt.AlignCenter)
        self.next_lbl.hide()
        v.addWidget(self.next_lbl)
        v.addSpacing(T.S4)
        row = QHBoxLayout()
        row.setSpacing(T.S2)
        row.addStretch()
        self.cancel_btn = button("Cancel montage", self.cancel, "danger")
        self.leave_btn = button("Keep using CLUTCH", lambda: self._goto(1), tip="Go to your library. This keeps going.")
        row.addWidget(self.cancel_btn)
        row.addWidget(self.leave_btn)
        self.shelf_btn = button("My montages", self.show_shelf, icon="montage", tip="The ones you made before. This keeps going.")
        row.addWidget(self.shelf_btn)
        row.addStretch()
        v.addLayout(row)
        v.addStretch()

    def _done_view(self, v: QVBoxLayout) -> None:
        head = PageHeader("", " ")
        self.done_title, self.done_sub = head.title, head.sub
        self.done_title.shown_text = self._ready_words
        self.folder_btn = head.add(button("Open folder", lambda: self._open(self.result.get("folder")), icon="folder"))
        self.again_btn = head.add(T.SlantButton("Make another montage", T.ACCENT))
        self.again_btn.setToolTip("Start a new one. This montage stays in its folder.")
        self.again_btn.setAutoDefault(True)  # Enter presses it too
        self.again_btn.clicked.connect(self.make_another)
        v.addWidget(head)
        v.addSpacing(T.S1)
        self.done_note = Notice()
        v.addWidget(self.done_note)
        self.checks = Notice(closable=False)
        v.addWidget(self.checks)

        watch = lambda: self._open(self.result.get("video"))  # noqa: E731
        self.still = Still()
        self.still.clicked.connect(lambda *_: watch())
        share, sv = card(T.S4, T.S2)
        sv.addWidget(label("Share it", "section"))
        sv.addSpacing(T.S1)
        self.watch_btn = button("Watch", watch, icon="play")
        self.up_btn = button("Upload to YouTube", self.upload, icon="upload")
        self.copy_btn = button("Copy file", self.copy_file, icon="copy",
                               tip="Then paste it in Discord, a chat or a folder")
        self.sort_btn = button("Put in a folder", self.show_shelf, icon="folders", tip="Open My montages with this one selected")
        for b in (self.watch_btn, self.up_btn, self.copy_btn, self.sort_btn):
            sv.addWidget(b)
        sv.addStretch()
        strip = QWidget()
        tv = QVBoxLayout(strip)
        tv.setContentsMargins(0, 0, 0, 0)
        tv.setSpacing(T.S1)
        self.thumbs_lbl = label("Thumbnails", "section")
        self.thumbs_lbl.setToolTip("Click one to open it full size.")
        tv.addWidget(self.thumbs_lbl)
        self.thumbs = QListWidget()
        self.thumbs.setAccessibleName("Thumbnails")
        self.thumbs.setViewMode(QListView.IconMode)
        self.thumbs.setFlow(QListView.LeftToRight)
        self.thumbs.setWrapping(False)
        self.thumbs.setMovement(QListView.Static)
        self.thumbs.setSpacing(0)
        self.thumbs.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.thumbs.setSelectionMode(QListWidget.NoSelection)
        self.thumbs.itemClicked.connect(lambda li: self._open(li.data(Qt.UserRole)))
        self.thumbs.itemActivated.connect(lambda li: self._open(li.data(Qt.UserRole))
                                          if T.keyboard_moved_focus() else None)  # a double-click has opened it already
        tv.addWidget(self.thumbs)
        self.drop_hint = Elided("Got the next song? Drop it anywhere on this page.", "caption")
        self._hint(False)
        tv.addWidget(self.drop_hint)
        tv.addStretch()
        self.strip = strip
        strip.installEventFilter(self)
        v.addWidget(Finished(self.still, share, strip), 1)

    def eventFilter(self, obj, e) -> bool:
        if obj is self.strip and e.type() == QEvent.Resize:
            self._size_thumbs()
        return super().eventFilter(obj, e)

    def _size_thumbs(self) -> None:
        """As big as the strip allows, with three side by side."""
        words = self.thumbs_lbl.sizeHint().height() + self.drop_hint.sizeHint().height() + 2 * T.S1
        edge = 12 + (12 if self.thumbs.count() > 3 else 0)  # a scroll bar
        h = max(60, min(180, self.strip.height() - words - edge, (self.strip.width() // 3 - 14) * 9 // 16))
        size = QSize(h * 16 // 9, h)
        self.thumbs.setFixedHeight(h + edge)
        self.thumbs.setIconSize(size)
        for i in range(self.thumbs.count()):
            self.thumbs.item(i).setSizeHint(size + QSize(12, 8))

    def _ready_words(self) -> str:
        """The title, shortened in the name and never in the IS READY."""
        w, fm, room = self.done_title, self.done_title.fontMetrics(), self.done_title.contentsRect().width() - 3
        name, tail = self.making.upper(), " IS READY"
        if fm.horizontalAdvance(w.text()) <= room or not w.text().endswith(tail):
            return fm.elidedText(w.text(), Qt.ElideRight, room)
        return fm.elidedText(name, Qt.ElideRight, room - fm.horizontalAdvance(tail)) + tail

    def _missing_view(self, v: QVBoxLayout) -> None:
        v.addWidget(PageHeader("MONTAGE"))
        empty = EmptyState("warning", "The montage maker is missing", " ")
        self.missing = empty.text
        self.missing.setMaximumWidth(720)  # it lists paths
        v.addWidget(empty, 1)

    def _hint(self, over: bool) -> None:
        self.drop_hint.setStyleSheet(f"color:{T.ACCENT if over else T.TEXT_2};")

    def say(self, text: str, kind: str = "error", action=None) -> None:
        """A message at the top of the page; an empty one takes it away."""
        (self.done_note if self.currentIndex() == DONE else self.note).show_message(text, kind, action)

    def _open(self, path) -> None:
        if not path or not Path(path).exists():
            QMessageBox.information(self, "Montage", "That file isn't there any more.")
            return
        os.startfile(path)

    def _goto(self, page: int) -> None:
        self.win.nav_btns[page].setChecked(True)
        self.win._go(page)

    # ---------------------------------------------------------------- my montages
    def _switched(self, i: int) -> None:
        if i:
            self.switch.set_index(0)  # it always shows the view it's on
            self.show_shelf()

    def show_shelf(self) -> None:
        was = self.currentIndex()
        if was != SHELF:
            self._back = was
        self.player.pause()
        self.setCurrentIndex(SHELF)
        if was == DONE and self.result.get("video"):
            self.shelf.show_one(Path(self.result["video"]).parent)
        else:
            self.shelf.refresh()

    def leave_shelf(self) -> None:
        """Back to making one: where you were, or how that has gone since."""
        if self.running:
            self.setCurrentIndex(WORKING)
        elif self._back == DONE:
            self.show_last()
        else:
            self.show_setup()

    def montage_moved(self, old: Path, new: Path) -> None:
        """The montage that was just made is in another folder now, or has another name."""
        d = self.result
        if not d.get("video") or Path(d["video"]).parent != old:
            return

        def there(p):
            return montages.renamed(p, old, new)
        for key in ("video", "folder", "youtube"):
            if d.get(key):
                d[key] = there(d[key])
        d["thumbnails"] = [there(t) for t in d.get("thumbnails") or []]
        for i in range(self.thumbs.count()):
            li = self.thumbs.item(i)
            li.setData(Qt.UserRole, there(li.data(Qt.UserRole)))
        if new.name != old.name:
            self.making = new.name
            self.done_title.setText(f"{self.making.upper()} IS READY")
        self._say_where()

    def montage_deleted(self, path: Path) -> None:
        """If it's the one that was just made, there's nothing to go back to."""
        if self.result.get("video") and Path(self.result["video"]).parent == path:
            self.result = {}
            if self._back == DONE:
                self._back = SETUP

    def rename_in_clips(self, old: str, new: str) -> int:
        """Clips remember the montages they are in by name. Returns how many couldn't be changed."""
        store, missed = self.win.store, 0
        for c in [*store.saved_clips(), *store.binned_clips()]:
            if old in c.montages:
                try:
                    retry(lambda: set_montages(c.path, [new if n == old else n for n in c.montages]), tries=5)
                except OSError:
                    missed += 1
        self.win.library.reload()
        if self.result.get("video"):
            self._say_where()
        return missed

    # ---------------------------------------------------------------- coming and going
    @property
    def running(self) -> bool:
        return self.proc is not None

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.refresh()
        if self.running:
            self._tick()
            self._clock.start()
        elif self.currentIndex() == DONE:
            QTimer.singleShot(0, self, self._focus_again)  # after the main window has given a list the keyboard

    def _focus_again(self) -> None:
        if self.isVisible() and self.currentIndex() == DONE:
            self.again_btn.setFocus()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self._clock.stop()
        self.close_peek()
        self.player.pause()  # no sound from a page you can't see

    def refresh(self) -> None:
        if self.currentIndex() == SHELF:
            if not self.shelf.busy:
                self.shelf.refresh()
            return
        if self.running or self.currentIndex() == DONE:
            return
        gone = [p for p in (ENGINE, PYTHON) if not p.exists()]
        if gone:
            self.missing.setText("CLUTCH can't make montages without it. Nothing else is affected.\n\nLooked for:\n"
                                 + "\n".join(map(str, gone)))
            self.setCurrentIndex(MISSING)
            return
        self.setCurrentIndex(SETUP)
        self.list_songs()
        self.list_clips()
        self.load_current()

    def show_setup(self) -> None:
        self.setCurrentIndex(SETUP)
        self.last_btn.setText(f"{self.making} is ready" if len(self.making) < 24 else "Last montage")
        self.last_btn.setVisible(bool(self.result.get("video")) and Path(self.result["video"]).exists())
        self.refresh()

    def show_last(self) -> None:
        """Back to the finished montage, in case you left it too soon."""
        self.player.pause()
        self.setCurrentIndex(DONE)
        self.again_btn.setFocus()

    def make_another(self) -> None:
        """A fresh start: no song, no name, clips that haven't been used. Length and effects stay as you had them."""
        self.say("")
        self.pick_song(None)
        self._named = False
        self._auto_name("")
        self._mine, self._shown_clips = False, None
        self._clear_filters()
        self.note.dismiss()
        self.show_setup()
        self.songs.setCurrentRow(-1)
        if self._later:
            later, self._later = self._later, []
            self.use_clips(later)
        self.area.setFocus()

    def use_clips(self, paths: list[Path]) -> None:
        """Open set-up with exactly these clips chosen; the Library calls this. While a montage is being made they
        wait for the next one."""
        paths = [Path(p) for p in paths]
        if self.running:
            self._later = paths
            n = len(paths)
            self.next_lbl.setText(f"Your {n} clips are saved for the next montage." if n != 1 else
                                  "Your clip is saved for the next montage.")
            self.next_lbl.setVisible(n > 0)
            if self.currentIndex() == SHELF:
                self.setCurrentIndex(WORKING)
            self._goto(2)
            return
        if self.currentIndex() == SHELF:
            self.leave_shelf()
        if self.currentIndex() == DONE:
            self.make_another()
        self._clear_filters()
        self._goto(2)
        self.refresh()
        if self.currentIndex() != SETUP:
            return  # the montage maker is missing, and the page says so
        self.list_clips()
        self._mine = True
        self._choose(set(paths))
        lost = len(set(paths) - self._chosen)
        if lost:
            self.say(f"{lost} of those clips {'is' if lost == 1 else 'are'} not in your library any more.", "warn")
        else:
            self.say("")

    # the main window calls these when you go in and out of the game
    def unload(self) -> None:
        self.close_peek()
        self.player.stop()
        self.player.setSource(QUrl())
        self._loaded = None

    def load_current(self) -> None:
        if self.song and self._loaded != self.song and self.isVisible() and not self.win.gaming \
                and self.currentIndex() == SETUP:
            self._loaded = self.song
            self.slider.setRange(0, 0)
            self.slider.setValue(0)
            self.player.setSource(QUrl.fromLocalFile(str(self.song)))

    # ---------------------------------------------------------------- music
    def _dropped(self, e) -> list[QUrl]:
        ok = e.mimeData().hasUrls() and self.currentIndex() in (SETUP, DONE)
        return e.mimeData().urls() if ok else []

    def dragEnterEvent(self, e) -> None:
        if self._dropped(e):
            e.setDropAction(Qt.CopyAction)
            e.accept()
            self._drag_over(True)

    def _drag_over(self, on: bool) -> None:
        self.area.set_over(on)
        self._hint(on)

    def dragLeaveEvent(self, _e) -> None:
        self._drag_over(False)

    def dropEvent(self, e) -> None:
        self._drag_over(False)
        urls = self._dropped(e)
        if not urls:
            return
        e.setDropAction(Qt.CopyAction)
        e.accept()
        files = [Path(u.toLocalFile()) for u in urls if u.isLocalFile()]
        if files:
            self.add_songs(files)
        else:
            self.say("That's a link, not a song file. Save the song on this PC first, then drop the file here.")

    def choose_songs(self) -> None:
        start = next((d for d in (Path.home() / "Downloads", Path.home() / "Music") if d.exists()), Path.home())
        files, _ = QFileDialog.getOpenFileNames(self, "Choose a song", str(start),
                                                f"Songs ({' '.join('*' + x for x in AUDIO)})")
        if files:
            self.add_songs([Path(f) for f in files])

    def add_songs(self, files: list[Path]) -> None:
        good = [f for f in files if f.suffix.lower() in AUDIO and f.is_file()]
        self.say("")
        if not good:
            self.say(f"{files[0].name} isn't a song CLUTCH can use. Use "
                     f"{', '.join(x[1:] for x in AUDIO[:-1])} or {AUDIO[-1][1:]}.")
            return
        if self.currentIndex() == DONE:  # a new song means a new montage
            self.make_another()
        first = None
        for f in good:
            try:
                added = add_song(f)
            except OSError as e:
                self.say(f"Couldn't add {f.name}: {e.strerror or e}")
                continue
            first = first or added
        if first:
            self.list_songs()
            self.select_song(first)

    def list_songs(self) -> None:
        have = songs()
        if have != [self.songs.item(r).data(Qt.UserRole) for r in range(self.songs.count())]:
            self.songs.blockSignals(True)
            self.songs.clear()
            for s in have:
                row = SongRow(s, self.play, self.remove_song)
                li = QListWidgetItem()
                li.setData(Qt.UserRole, s)
                li.setSizeHint(QSize(100, T.H_ROW))
                self.songs.addItem(li)
                self.songs.setItemWidget(li, row)
            self.songs.setCurrentRow(have.index(self.song) if self.song in have else -1)
            self.songs.blockSignals(False)
            self._play_icons()
        self.songs.setVisible(bool(have))
        self.area.set_small(bool(have))
        if self.song not in have:
            self.pick_song(None)

    def select_song(self, song: Path) -> None:
        for r in range(self.songs.count()):
            if self.songs.item(r).data(Qt.UserRole) == song:
                self.songs.setCurrentRow(r)
                self.songs.scrollToItem(self.songs.item(r))

    def pick_song(self, song: Optional[Path]) -> None:
        if song != self.song:
            self.unload()
        self.song = song
        self.load_current()
        self._auto_name(song.stem if song else "")
        self._show_start()
        self.update_ready()

    def play(self, song: Path) -> None:
        self.select_song(song)
        self.load_current()
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def remove_song(self, song: Path) -> None:
        from send2trash import send2trash
        if song == self.song:
            self.pick_song(None)  # lets go of the file
        try:
            retry(lambda: send2trash(str(song)))
        except OSError as e:
            if song.exists():
                self.say(f"Couldn't remove {song.name}: {e}")
        self.starts.pop(song, None)
        QTimer.singleShot(0, self.list_songs)  # not while the row's own button is still handling the click

    def _song_menu(self, at) -> None:
        li = self.songs.itemAt(at)
        if not li:
            return
        song = li.data(Qt.UserRole)
        m = Menu(self)
        m.addAction("Listen", lambda: self.play(song))
        m.addAction("Delete song", lambda: self.remove_song(song))
        m.exec(self.songs.viewport().mapToGlobal(at))
        m.deleteLater()

    def _play_icons(self) -> None:
        on = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        for r in range(self.songs.count()):
            row = self.songs.itemWidget(self.songs.item(r))
            if row:
                row.set_playing(on and row.song == self.song)

    def _seek(self, ms: int) -> None:
        self.player.setPosition(ms)
        self._times(ms)

    def _pos(self, ms: int) -> None:
        if not self.slider.isSliderDown():
            self.slider.setValue(ms)
        self._times(ms)

    def _times(self, ms: int) -> None:
        self.time.setText(f"{fmt_ms(ms)} / {fmt_ms(self.player.duration())}")
        self.here.setEnabled(self.player.duration() > 0)

    def _duration(self, ms: int) -> None:
        self.slider.setRange(0, ms)
        self._times(self.slider.value)
        self._show_start()

    def set_start(self) -> None:
        if self.song:
            self.starts[self.song] = round(self.slider.value / 1000, 2)
            self._show_start()

    def clear_start(self) -> None:
        self.starts.pop(self.song, None)
        self._show_start()

    def hear_start(self) -> None:
        if self.song in self.starts:
            ms = int(self.starts[self.song] * 1000)
            self.slider.setValue(ms)
            self._seek(ms)
            self.player.play()

    def _show_start(self) -> None:
        t = self.starts.get(self.song)
        self.preview.setVisible(self.song is not None)
        self.auto.setVisible(t is not None)
        self.hear.setVisible(t is not None)
        self.slider.set_markers([] if t is None else [(int(t * 1000), False)])
        self.start_lbl.setText("Find the part you want, then press Start here. If you don't, CLUTCH picks one." if t is None
                               else f"Your montage starts at {int(t // 60)}:{t % 60:04.1f} in the song, on the nearest beat.")

    # ---------------------------------------------------------------- clips
    def chosen(self) -> list[Path]:
        """Every clip that goes in, newest first, also ones the filters are hiding."""
        return [c.path for c in self._items if c.path in self._chosen]

    def list_clips(self) -> None:
        items = [(_when(c), c) for c in self.win.library.clips()]
        items = [c for _, c in sorted(items, key=lambda x: x[0], reverse=True)]
        look = [(c.path, tuple(c.montages), c.title, c.hero, c.meta.get("trimmed"), bool(c.meta.get("markers")))
                for c in items]
        if look != self._shown_clips:
            self._shown_clips = look
            self._items = items
            self._chosen &= {c.path for c in items}
            self._list_heroes()
            if not self._mine:
                self._chosen = self._best(items, used_too=False)
            self._show_clips()
        self.clip_note.setText("" if not items or any(not c.montages for c in items) else
                               "Every clip has already been in a montage. Click the ones you want to use again.")
        self.clip_note.setVisible(bool(self.clip_note.text()))

    def clip_moved(self, old: Path, new: Path) -> None:
        """A clip you may have chosen is in another folder now. It stays chosen."""
        if old in self._chosen:
            self._chosen = self._chosen - {old} | {new}
        if self.isVisible():
            self.refresh()

    def _list_heroes(self) -> None:
        """Only heroes you have clips of; the filter stays where it was."""
        was, count = self.hero.currentData(), {}
        for c in self._items:
            count[c.hero] = count.get(c.hero, 0) + 1
        self.hero.blockSignals(True)
        self.hero.clear()
        self.hero.addItem("All heroes", None)
        for h in sorted(count, key=str.casefold):
            self.hero.addItem(f"{h} ({count[h]})", h)
        self.hero.setCurrentIndex(max(0, self.hero.findData(was)) if was else 0)
        self.hero.blockSignals(False)

    def _filtered(self) -> list[ClipItem]:
        hero, unused = self.hero.currentData(), self.unused.isChecked()
        return [c for c in self._items if (not hero or c.hero == hero) and not (unused and c.montages)]

    def _show_clips(self) -> None:
        shown = self._filtered()
        self.clips.blockSignals(True)  # hiding a clip isn't taking it out
        self.clips.grow_for = len(self._items)
        self.clips.set_items(shown)
        self.clips.select_paths(self._chosen)
        self.clips.blockSignals(False)
        self.clips.setVisible(bool(shown))
        self.no_clips.setVisible(not shown)
        self.filters.setVisible(bool(self._items))
        if not self._items:
            self.no_clips.set("video", "No clips yet",
                              self.win.store.offline() or "Clips you keep in Review show up here.",
                              ("Go to Review", lambda: self._goto(0)))
        elif not shown:
            hero = self.hero.currentData()
            self.no_clips.set("search", "No clips match",
                              f"Every {hero} clip has already been in a montage." if hero else
                              "Every clip has already been in a montage.", ("Clear filters", self._clear_filters))
        self.pick_btn.setEnabled(any(c.meta.get("markers") for c in shown))
        self.update_ready()

    def _clear_filters(self) -> None:
        for w in (self.hero, self.unused):
            w.blockSignals(True)
        self.hero.setCurrentIndex(0)
        self.unused.setChecked(False)
        for w in (self.hero, self.unused):
            w.blockSignals(False)
        self._show_clips()

    @staticmethod
    def _best(items: list[ClipItem], used_too: bool) -> set[Path]:
        all_ = [c for c in items if c.meta.get("markers")]  # clips saved by hand are yours to add
        pool = [c for c in all_ if not c.montages] or (all_ if used_too else [])
        pool.sort(key=lambda c: -looks.value(c.meta))
        return {c.path for c in pool[:MOST]}

    def _choose(self, paths: set[Path]) -> None:
        self._chosen = {c.path for c in self._items if c.path in paths}
        self.clips.select_paths(self._chosen)
        self.update_ready()

    def pick_for_me(self) -> None:
        shown = self._filtered()
        self._mine = len(shown) < len(self._items)  # with a filter on, it's a choice of yours
        self._choose(self._best(shown, used_too=True))

    def clear_clips(self) -> None:
        self._mine = True
        self._choose(set())

    def _clicked_clips(self) -> None:
        self._mine = True
        self._chosen -= {c.path for c in self.clips.items()}
        self._chosen |= set(self.clips.selected_paths())
        self.update_ready()

    def _set_chosen(self, path: Path, on: bool) -> None:
        self._mine = True
        self._choose(self._chosen | {path} if on else self._chosen - {path})

    def _clip_menu(self, row: int, at) -> None:
        item = self.clips.item(row)
        on = item.path in self._chosen
        m = Menu(self)
        m.addAction("Watch it first", lambda: self.peek(row))
        m.addAction("Take out of montage" if on else "Add to montage", lambda: self._set_chosen(item.path, not on))
        m.exec(at)
        m.deleteLater()

    # ---------------------------------------------------------------- watching a clip before choosing it
    def peek(self, row: int) -> None:
        item = self.clips.item(row)
        if not item or self._peek or self.win.gaming:
            return
        if not item.path.exists():
            self.win.library.dirty = True
            self.list_clips()
            self.say("That clip isn't there any more.")
            return
        self.player.pause()
        on = item.path in self._chosen
        self._peek = d = ClipPreview(item, on, self.win.s, self)
        d.accepted.connect(lambda: self._set_chosen(item.path, not on))
        d.finished.connect(self._peek_closed)
        d.open()

    def _peek_closed(self, _result: int = 0) -> None:
        d, self._peek = self._peek, None
        if d:
            d.deleteLater()  # and its player with it

    def close_peek(self) -> None:
        if self._peek:
            self._peek.reject()

    # ---------------------------------------------------------------- name
    def _name_typed(self, text: str) -> None:
        self._named = bool(text.strip())

    def _auto_name(self, title: str) -> None:
        if not self._named:
            self.name.setText(song_title(title) if title else "")
            self.name.setCursorPosition(0)  # a long name shows its start

    def _song_details(self) -> None:
        title = self.player.metaData().stringValue(QMediaMetaData.Key.Title).strip()
        if title and self.song and self._loaded == self.song:
            self._auto_name(title)

    # ---------------------------------------------------------------- making it
    def update_ready(self) -> None:
        n = len(self.chosen())
        hidden = n - len(self.clips.selected_rows())
        self.tally.setText((f"{n} chosen" + (f", {hidden} not shown" if hidden else "")) if n else "None chosen")
        self.clear_btn.setEnabled(n > 0)
        have = self.songs.count() > 0
        why = (("Choose a song and a clip first." if have else "Add a song and choose a clip first.")
               if not self.song and not n else
               ("Choose a song first." if have else "Add a song first.") if not self.song else
               "Choose at least one clip first." if not n else "")
        self.make_btn.setEnabled(not why)
        self.why_icon.setVisible(bool(why))
        self.why.setStyleSheet(f"color:{T.WARN if why else T.TEXT_2};")
        self.why.setText(why or ("Only one clip, so it will be short." if n == 1 else
                                 f"Ready: {n} clips. Weaker ones are left out if they don't fit."))

    def make(self) -> None:
        clips = self.chosen()
        if self.running or not self.song or not clips:
            return
        if not self.song.exists():
            self.say(f"{self.song.name} isn't there any more. Add it again.")
            self.list_songs()
            return
        gone = [c for c in clips if not c.exists()]
        clips = [c for c in clips if c not in gone]
        if gone:
            self.win.library.dirty = True
            self.list_clips()
        if not clips:
            self.say("Those clips aren't there any more. Choose others.")
            return
        self.player.pause()
        self.say("")
        self.win.store.in_montage = set(clips)  # they have to stay put until it's done
        self.making = free_name(self.name.text().strip() or song_title(self.song.stem), self.shelf.places())
        self._new_folder = not (MONTAGES / self.making).exists()
        self._buf, self._log, self._error, self.result = b"", deque(maxlen=60), "", {}
        self._cancelled, self._t0 = False, time.monotonic()
        args = [*(["--montage"] if FROZEN else ["-u", str(ENGINE)]), "--song", str(self.song), "--clips", *map(str, clips), "--name", self.making,
                "--length", str(self.length.currentData()), "--energy", str(self.effects.value()),
                "--events"]
        if self.song in self.starts:
            args += ["--start", str(self.starts[self.song])]
        env = _environment()
        self._tmp = tempfile.mkdtemp(prefix="clutch-montage-")  # so a cancelled render leaves nothing behind
        env.insert("TEMP", self._tmp)
        env.insert("TMP", self._tmp)
        self.proc = QProcess(self)
        self.proc.setProcessEnvironment(env)
        self.proc.setWorkingDirectory(str(ENGINE.parent))
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.readyReadStandardError.connect(self._read_err)
        self.proc.finished.connect(self._finished)
        self.proc.errorOccurred.connect(self._start_failed)
        self.work_name.setText(self.making.upper())
        self.cancel_btn.setEnabled(True)
        self._later = []
        self.next_lbl.hide()
        self._pct = -1
        self._progress("Starting", 0)
        self._tick()
        if self.isVisible():
            self._clock.start()
        self.setCurrentIndex(WORKING)
        _start_low(self.proc, str(PYTHON), args)

    def _progress(self, stage: str, pct: float) -> None:
        pct = int(max(0, min(100, pct)))
        if stage != self.stage.text():
            self.stage.setText(stage)
        if pct == self._pct:
            return
        self._pct = pct
        self.bar.setValue(pct)
        self.pct.setText(f"{pct}%")
        self.win.set_montage_progress(pct)

    def _tick(self) -> None:
        self.took.setText(f"{fmt_ms(int((time.monotonic() - self._t0) * 1000))} so far")

    def _read(self) -> None:
        self._buf += bytes(self.proc.readAllStandardOutput())
        *lines, self._buf = self._buf.split(b"\n")
        for ln in lines:
            self._line(ln.decode("utf-8", "replace").strip())

    def _read_err(self) -> None:
        text = bytes(self.proc.readAllStandardError()).decode("utf-8", "replace")
        self._log.extend(ln.strip() for ln in text.splitlines() if ln.strip())

    def _line(self, ln: str) -> None:
        """@@{"stage", "pct"} | @@{"error"} | @@{"done", "video", "folder", ...}; anything else is just log."""
        if not ln.startswith("@@"):
            if ln:
                self._log.append(ln)
            return
        try:
            d = json.loads(ln[2:])
            if "error" in d:
                self._error = str(d["error"])
            elif d.get("done"):
                self.result = d
            elif not self._cancelled:
                self._progress(str(d.get("stage") or self.stage.text()), float(d.get("pct", self.bar.value())))
        except (ValueError, TypeError, AttributeError):
            self._log.append(ln)

    def cancel(self) -> None:
        if not self.running or self._cancelled:
            return
        if not confirm(self, "Stop making this montage?", "What's done so far is lost.", "Cancel montage", "Keep going",
                       danger=True) or not self.running:  # may have finished meanwhile
            return
        self._cancelled = True
        self.cancel_btn.setEnabled(False)
        self.stage.setText("Stopping")
        self._kill()

    def _kill(self) -> None:
        pid = self.proc.processId() if self.proc else 0
        if pid:
            try:
                kill_tree(pid)
            except (OSError, subprocess.SubprocessError):
                self.proc.kill()

    def shutdown(self) -> None:
        """CLUTCH is closing: stop the montage with it."""
        self.close_peek()
        self.player.stop()
        if self.running:
            self._cancelled = True
            self._kill()
            if self.proc:
                self.proc.waitForFinished(5000)

    def _start_failed(self, err) -> None:
        if err == QProcess.ProcessError.FailedToStart and self.proc:
            self._error = f"The montage maker didn't start: {self.proc.errorString()}"
            self._finished(1)

    def _finished(self, code: int, *_a) -> None:
        if not self.proc:
            return
        browsing = self.currentIndex() == SHELF
        self._wrap_up(code)
        if browsing and not self.running:  # the message has said so; you're not pulled away from your folders
            self._back = self.currentIndex()
            self.setCurrentIndex(SHELF)
            if not self.shelf.busy:
                self.shelf.refresh()

    def _wrap_up(self, code: int) -> None:
        self._read()
        self._read_err()
        if self._buf:  # a last line without a line break
            self._line(self._buf.decode("utf-8", "replace").strip())
        self.proc.deleteLater()
        self.proc = None
        self.win.store.in_montage = set()
        self._clock.stop()
        self.win.set_montage_progress(None)
        shutil.rmtree(self._tmp, ignore_errors=True)
        if self._cancelled and not self.result:  # (it may have finished just before you cancelled)
            self._bin_leftovers()
            self.show_setup()
            if self._later:
                later, self._later = self._later, []
                self.use_clips(later)
            self.say("Montage cancelled.", "info")
            return
        video = self.result.get("video")
        if video and Path(video).exists():
            self._show_done()
            return
        why = self._error or "\n".join(["The montage maker stopped before it was finished.", "Its last messages:",
                                        *(list(self._log)[-4:] or [f"(none, exit code {code})"])])
        self.show_setup()
        self.say(f"Couldn't make the montage. {why}", action=("Try again", self.make))
        self.win.toast.pop("Montage failed", "Open the Montage page to see why.", T.DANGER, 5000)

    def _bin_leftovers(self) -> None:
        """A cancelled montage's half-made folder goes to the Recycle Bin, but only one this run made."""
        folder = MONTAGES / self.making
        if self._new_folder and folder.is_dir():
            from send2trash import send2trash
            try:
                retry(lambda: send2trash(str(folder)), tries=5)
            except OSError:
                pass  # only leftovers; the next montage with this name reuses the folder

    def _show_done(self) -> None:
        d = self.result
        bad = [str(x) for x in d.get("failed_checks") or []]
        self.win.library.reload()  # its clips are now marked as used
        self._say_where()
        self.done_title.setText(f"{self.making.upper()} IS READY")
        self.done_note.dismiss()
        self.checks.show_message(f"{len(bad)} check{'s' if len(bad) != 1 else ''} failed: {', '.join(bad)}. "
                                 "Watch it closely before you share it." if bad else "", "warn", closable=False)
        self.thumbs.clear()
        first = ""
        for t in d.get("thumbnails") or []:
            pm = _cover(str(t), 480, 270) if Path(t).is_file() else QPixmap()
            if pm.isNull():
                continue
            first = first or str(t)
            li = QListWidgetItem(QIcon(pm), "")
            li.setData(Qt.UserRole, str(t))
            li.setData(Qt.AccessibleTextRole, f"Thumbnail {self.thumbs.count() + 1}")
            li.setToolTip(f"{Path(t).name}\nClick to open it full size")
            self.thumbs.addItem(li)
        self.still.set_picture(first)
        self._size_thumbs()
        has = self.thumbs.count() > 0
        self.thumbs_lbl.setVisible(has)
        self.thumbs.setVisible(has)
        self.setCurrentIndex(DONE)
        self.again_btn.setFocus()
        self.win.toast.pop("Montage ready", self.making + (f"  ·  {len(bad)} failed checks" if bad else ""),
                           T.DANGER if bad else T.GOOD, 5000)

    def _say_where(self) -> None:
        used = sum(self.making in c.montages for c in self.win.library.clips())
        folder = Path(self.result["video"]).parent
        self.done_sub.setText((f"{used} clip{'s' if used != 1 else ''} · " if used else "")
                              + f"Saved in {folder.parent.name}\\{folder.name}")
        self.done_sub.setToolTip(str(folder))
        self.done_sub.show()

    def copy_file(self) -> None:
        video = Path(self.result["video"])
        if not video.exists():
            self._open(video)  # says so
            return
        copy_file_to_clipboard(video)
        self.done_note.show_message("Copied. Paste it in Discord, a chat or a folder.", "good", ms=5000)

    def upload(self) -> None:
        item = ClipItem(Path(self.result["video"]), {"title": self.making})
        item.youtube = self.result.get("youtube")
        MontageUpload(item, self.win.s, self.win).exec()
