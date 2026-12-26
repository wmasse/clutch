"""MONTAGE page: pick a song and some clips, press one button.

The montage maker is a separate program. It runs in its own process at low priority, so recording is never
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

from PySide6.QtCore import QProcess, QProcessEnvironment, QRectF, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QListView, QListWidget, QListWidgetItem, QMessageBox, QProgressBar, QPushButton,
                               QSizePolicy, QStackedWidget, QVBoxLayout, QWidget)

from . import theme as T
from .common import page_header, retry
from .detect import safe_name
from .library import ghost
from .settings import FROZEN
from .store import ClipItem
from .widgets import Timeline, UploadDialog, _cover, fmt_ms, lbl

if TYPE_CHECKING:
    from .gui import MainWindow

ENGINE = Path.home() / "claude-media-tools" / "montage" / "montage.py"
PYTHON = Path.home() / ".venvs" / "clutch" / "Scripts" / "python.exe"
MONTAGES = Path.home() / "Videos" / "Montages"  # the montage maker writes here: <name>/<name> (1080p60).mp4

AUDIO = (".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac")
LENGTHS = (30, 45, 60, 90)
EFFECTS = (("Soft", 0.6), ("Normal", 1.0), ("Strong", 1.3))
MOST = 12  # clips picked for you: more than fit in a montage, so the weakest can be left out

SETUP, WORKING, DONE, MISSING = 0, 1, 2, 3  # the four views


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


def free_name(name: str) -> str:
    """The name, or the name with a number when a finished montage already has it."""
    name = safe_name(name).strip(" .-") or "Montage"

    def taken(n: str) -> bool:
        return n.lower() == music_dir().name.lower() or any((MONTAGES / n).glob("*.mp4"))
    out, n = name, 2
    while taken(out):
        out = f"{name} {n}"
        n += 1
    return out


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
class Elided(QLabel):
    """One line of text that ends in … when there isn't room, instead of pushing the window wider."""

    def minimumSizeHint(self) -> QSize:
        return QSize(20, super().minimumSizeHint().height())

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setPen(self.palette().color(self.foregroundRole()))
        p.setFont(self.font())
        p.drawText(self.rect(), self.alignment() | Qt.AlignVCenter,
                   self.fontMetrics().elidedText(self.text(), Qt.ElideRight, self.width()))


class DropArea(QPushButton):
    """The page takes the actual drop, so a song can land anywhere; this is the part you see and click."""

    def __init__(self):
        super().__init__("Drop a song here, or click to choose")
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover)
        self.setMinimumHeight(96)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.over = False

    def set_over(self, on: bool) -> None:
        self.over = on
        self.update()

    def minimumSizeHint(self) -> QSize:
        return QSize(200, 96)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        lit = self.over or self.underMouse() or self.hasFocus()
        r = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        fill = QColor(T.ACCENT)
        fill.setAlpha(60 if self.over else 26 if lit else 12)
        p.setBrush(fill)
        p.setPen(QPen(QColor(T.ACCENT if lit else T.MUTED), 2, Qt.DashLine))
        p.drawRoundedRect(r, 10, 10)
        mid = self.rect().center().y()
        p.setPen(QColor(T.ACCENT))
        p.setFont(T.Fonts.disp(24))
        p.drawText(QRectF(0, mid - 34, self.width(), 40), Qt.AlignCenter,
                   "DROP IT!" if self.over else "+  ADD A SONG")
        p.setPen(QColor(T.TEXT))
        p.setFont(QFont(T.Fonts.body, 10))
        p.drawText(QRectF(6, mid + 8, self.width() - 12, 24), Qt.AlignCenter, self.text())


class SongRow(QWidget):
    def __init__(self, song: Path, play, remove):
        super().__init__()
        self.song = song
        h = QHBoxLayout(self)
        h.setContentsMargins(8, 5, 6, 5)
        h.setSpacing(8)
        self.play = QPushButton("▶")
        self.play.setObjectName("ghost")
        self.play.setFixedSize(34, 32)
        self.play.setStyleSheet("padding:0;")
        self.play.setToolTip("Listen")
        self.play.clicked.connect(lambda *_: play(song))
        h.addWidget(self.play)
        name = Elided(song.stem)
        name.setToolTip(song.stem)
        h.addWidget(name, 1)
        gone = QPushButton("✕")
        gone.setObjectName("mini")
        gone.setFixedSize(26, 28)
        gone.setStyleSheet("padding:0;")
        gone.setToolTip("Remove from this list. CLUTCH's copy goes to the Recycle Bin; your own file stays.")
        gone.clicked.connect(lambda *_: remove(song))
        h.addWidget(gone)
        for b in (self.play, gone):
            b.setFocusPolicy(Qt.NoFocus)


class PickTile(QWidget):
    """A clip to put in the montage or leave out. Bright with a tick = in."""
    W, H = 156, 88

    def __init__(self, item: ClipItem):
        super().__init__()
        self.item, self.on = item, False
        self.timed = bool(item.meta.get("markers"))  # CLUTCH knows when the kills are
        self.pix: Optional[QPixmap] = None
        self.setAttribute(Qt.WA_TranslucentBackground)
        tip = f"{item.title}\n{item.hero}, {item.when:%b %d}"
        if item.montages:
            tip += "\nUsed in: " + ", ".join(item.montages)
        if not self.timed:
            tip += ("\nYou saved this one by hand, so CLUTCH looks for the kills itself. "
                    "It's left out if none are found.")
        self.setToolTip(tip)

    def set_thumb(self, path: str) -> None:
        self.pix = _cover(path, self.W, self.H)
        self.update()

    def set_on(self, on: bool) -> None:
        self.on = on
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(self.W + 14, self.H + 52)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(7, 7, self.W, self.H)
        shape = QPainterPath()
        shape.addRoundedRect(r, 7, 7)
        p.fillPath(shape, QColor(T.RAISED))
        p.save()
        p.setClipPath(shape)
        if self.pix:
            p.drawPixmap(7, 7, self.pix)
        if not self.on:
            p.fillRect(r, QColor(11, 14, 20, 150))
        p.restore()
        tag = "USED" if self.item.montages else "SAVED BY HAND" if not self.timed else ""
        if tag:
            p.setFont(QFont(T.Fonts.body, 7, QFont.Bold))
            box = QRectF(12, 12, p.fontMetrics().horizontalAdvance(tag) + 12, 17)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(T.ACCENT if self.item.montages else T.MUTED))
            p.drawRoundedRect(box, 4, 4)
            p.setPen(QColor(T.BG))
            p.drawText(box, Qt.AlignCenter, tag)
        dot = QRectF(r.right() - 27, r.top() + 5, 22, 22)
        p.setPen(QPen(QColor(T.GOOD if self.on else T.TEXT), 1.5))
        p.setBrush(QColor(T.GOOD) if self.on else QColor(0, 0, 0, 120))
        p.drawEllipse(dot)
        if self.on:
            p.setPen(QPen(QColor(T.BG), 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            c = dot.center()
            p.drawPolyline([c.__class__(c.x() - 5, c.y()), c.__class__(c.x() - 1.5, c.y() + 4),
                            c.__class__(c.x() + 5, c.y() - 4)])
        p.setPen(QColor(T.TEXT if self.on else T.MUTED))
        p.setFont(T.Fonts.disp(12))
        p.drawText(QRectF(9, self.H + 9, self.W - 4, 20), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.item.title, Qt.ElideRight, self.W - 4))
        p.setPen(QColor(T.MUTED))
        p.setFont(QFont(T.Fonts.body, 8))
        p.drawText(QRectF(9, self.H + 28, self.W - 4, 17), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(f"{self.item.hero}  ·  {self.item.when:%b %d}", Qt.ElideRight, self.W - 4))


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
                b.setText("↻  Start over")


def card() -> tuple[QFrame, QVBoxLayout]:
    f = QFrame()
    f.setObjectName("card")
    v = QVBoxLayout(f)
    v.setContentsMargins(14, 12, 14, 12)
    v.setSpacing(10)
    return f, v


# =============================================================================== the page
class MontagePage(QStackedWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.setObjectName("page")
        self.setAcceptDrops(True)
        self.song: Optional[Path] = None
        self.drops: dict[Path, float] = {}  # songs whose drop you set yourself, in seconds
        self.proc: Optional[QProcess] = None
        self.result: dict = {}
        self._loaded: Optional[Path] = None
        self._mine = False   # you changed the choice of clips
        self._named = False  # you typed a name
        self._shown_clips: Optional[list] = None
        for build in (self._setup_view, self._working_view, self._done_view, self._missing_view):
            w = QWidget()
            w.setObjectName("page")
            v = QVBoxLayout(w)
            v.setContentsMargins(28, 24, 28, 24)
            v.setSpacing(12)
            build(v)
            self.addWidget(w)
        self._clock = QTimer(self, interval=1000, timeout=self._tick)
        self.update_ready()

    # ---------------------------------------------------------------- layout
    def _setup_view(self, v: QVBoxLayout) -> None:
        v.addLayout(page_header("MONTAGE", "Add a song. CLUTCH cuts your clips to the beat."))
        self.note = lbl()
        self._wrap(self.note)
        self.note.setTextFormat(Qt.PlainText)
        self.note.hide()
        v.addWidget(self.note)

        cols = QHBoxLayout()
        cols.setSpacing(14)
        v.addLayout(cols, 1)
        music, mv = card()
        music.setMinimumWidth(270)
        music.setMaximumWidth(360)
        cols.addWidget(music, 2)
        mv.addWidget(lbl("MUSIC", "h2"))
        self.area = DropArea()
        self.area.clicked.connect(self.choose_songs)
        mv.addWidget(self.area, 1)
        self.songs = QListWidget()
        self.songs.setMinimumHeight(56)
        self.songs.setResizeMode(QListView.Adjust)  # rows follow the window's width
        self.songs.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.songs.currentItemChanged.connect(lambda li, _old: self.pick_song(li.data(Qt.UserRole) if li else None))
        mv.addWidget(self.songs, 3)

        self.preview = QWidget()  # only once a song is picked
        pv = QVBoxLayout(self.preview)
        pv.setContentsMargins(0, 0, 0, 0)
        pv.setSpacing(6)
        bar = QHBoxLayout()
        self.slider = Timeline()
        self.slider.setToolTip("Drag to any part of the song")
        self.time = lbl("0:00 / 0:00", "muted")
        bar.addWidget(self.slider, 1)
        bar.addWidget(self.time)
        pv.addLayout(bar)
        self.drop_lbl = lbl("", "muted")
        self._wrap(self.drop_lbl)
        pv.addWidget(self.drop_lbl)
        row = QHBoxLayout()
        self.here = ghost("Drop is here", self.set_drop, "Play the song and press this the moment the beat kicks in.")
        self.auto = ghost("Let CLUTCH find it", self.clear_drop)
        row.addWidget(self.here)
        row.addWidget(self.auto)
        row.addStretch()
        pv.addLayout(row)
        mv.addWidget(self.preview)

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.6)
        self.player.setAudioOutput(self.audio)
        self.slider.sliderMoved.connect(self._seek)
        self.player.positionChanged.connect(self._pos)
        self.player.durationChanged.connect(self._duration)
        self.player.playbackStateChanged.connect(lambda _s: self._play_icons())
        self.player.metaDataChanged.connect(self._song_details)

        clips, cv = card()
        cols.addWidget(clips, 3)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(lbl("CLIPS", "h2"))
        self.tally = Elided()
        self.tally.setObjectName("muted")
        head.addWidget(self.tally, 1)
        self.pick_btn = ghost("Pick for me", self.pick_for_me, "Your best clips that haven't been in a montage yet")
        self.clear_btn = ghost("Clear", self.clear_clips, "Take every clip out")
        head.addWidget(self.pick_btn)
        head.addWidget(self.clear_btn)
        cv.addLayout(head)
        self.clip_note = lbl()
        self._wrap(self.clip_note)
        self.clip_note.setStyleSheet(f"color:{T.ACCENT};")
        cv.addWidget(self.clip_note)
        self.clips = QListWidget()
        self.clips.setViewMode(QListView.IconMode)
        self.clips.setResizeMode(QListView.Adjust)
        self.clips.setMovement(QListView.Static)
        self.clips.setSpacing(3)
        self.clips.setUniformItemSizes(True)
        self.clips.setSelectionMode(QListWidget.MultiSelection)  # a click puts a clip in or takes it out
        self.clips.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.clips.itemSelectionChanged.connect(self._clicked_clips)
        cv.addWidget(self.clips, 1)

        low, lv = card()
        v.addWidget(low)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(lbl("NAME", "h2"))
        self.name = QLineEdit()
        self.name.setAcceptDrops(False)  # a song dropped here belongs to the page, not in the name
        self.name.setMaxLength(80)
        self.name.setMinimumWidth(80)
        self.name.setPlaceholderText("The song's title")
        self.name.textEdited.connect(self._name_typed)
        row.addWidget(self.name, 1)
        row.addSpacing(6)
        self.length = QComboBox()
        for s in LENGTHS:
            self.length.addItem(f"Up to {s} s", s)
        self.length.setCurrentIndex(LENGTHS.index(45))
        self.length.setToolTip("The longest the montage can be. With few clips it comes out shorter.")
        row.addWidget(self.length)
        row.addSpacing(6)
        row.addWidget(lbl("EFFECTS", "h2"))
        self.effects = QButtonGroup(self)
        for i, (text, _) in enumerate(EFFECTS):
            b = ghost(text, lambda: None, "How hard the zooms and flashes hit")
            b.setCheckable(True)
            b.setChecked(text == "Normal")
            b.setStyleSheet(f"QPushButton {{ padding:7px 10px; }} QPushButton:checked {{ background:{T.ACCENT};"
                            f"color:{T.BG}; border-color:{T.ACCENT}; font-weight:bold; }}")
            self.effects.addButton(b, i)
            row.addWidget(b)
        lv.addLayout(row)
        row = QHBoxLayout()
        row.setSpacing(16)
        self.why = lbl("", "muted")
        self._wrap(self.why)
        row.addWidget(self.why, 1)
        self.make_btn = T.SlantButton("Make montage", T.ACCENT)
        self.make_btn.setMinimumHeight(56)
        self.make_btn.setMinimumWidth(260)
        self.make_btn.clicked.connect(self.make)
        row.addWidget(self.make_btn)
        lv.addLayout(row)

    def _working_view(self, v: QVBoxLayout) -> None:
        head = page_header("MONTAGE", "Keep playing, or use CLUTCH as normal. It tells you when this is ready.")
        self._wrap(head.itemAt(1).widget())
        v.addLayout(head)
        v.addStretch()
        self.work_name = lbl("", font=T.Fonts.disp(34))
        self.work_name.setAlignment(Qt.AlignCenter)
        self._wrap(self.work_name)
        v.addWidget(self.work_name)
        self.pct = lbl("", font=T.Fonts.disp(64))
        self.pct.setAlignment(Qt.AlignCenter)
        self.pct.setStyleSheet(f"color:{T.ACCENT};")
        v.addWidget(self.pct)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(12)
        self.bar.setMaximumWidth(620)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.bar, 6)
        row.addStretch(1)
        v.addLayout(row)
        self.stage = lbl()
        self.stage.setAlignment(Qt.AlignCenter)
        self._wrap(self.stage)
        v.addWidget(self.stage)
        self.took = lbl("", "muted")
        self.took.setAlignment(Qt.AlignCenter)
        v.addWidget(self.took)
        v.addSpacing(16)
        self.cancel_btn = T.SlantButton("Cancel", T.DANGER, filled=False)
        self.cancel_btn.setMinimumWidth(200)
        self.cancel_btn.clicked.connect(self.cancel)
        v.addWidget(self.cancel_btn, 0, Qt.AlignHCenter)
        v.addStretch()

    def _done_view(self, v: QVBoxLayout) -> None:
        self.done_title = lbl("", font=T.Fonts.disp(34))
        self._wrap(self.done_title)
        v.addWidget(self.done_title)
        self.done_sub = lbl("", "muted")
        self._wrap(self.done_sub)
        v.addWidget(self.done_sub)
        self.checks = lbl()
        self._wrap(self.checks)
        self.checks.setTextFormat(Qt.PlainText)
        self._strip(self.checks, T.DANGER)
        v.addWidget(self.checks)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.watch_btn = T.SlantButton("Watch", T.ACCENT)
        self.watch_btn.clicked.connect(lambda: self._open(self.result.get("video")))
        self.up_btn = T.SlantButton("Upload to YouTube", T.ACCENT_2, filled=False)
        self.up_btn.clicked.connect(self.upload)
        self.folder_btn = T.SlantButton("Open folder", T.TEXT, filled=False)
        self.folder_btn.clicked.connect(lambda: self._open(self.result.get("folder")))
        for b in (self.watch_btn, self.up_btn, self.folder_btn):
            row.addWidget(b, 1)
        v.addLayout(row)
        v.addSpacing(6)
        self.thumbs_lbl = lbl("THUMBNAILS", "h2")
        v.addWidget(self.thumbs_lbl)
        self.thumbs_sub = lbl("Click one to open it full size.", "muted")
        v.addWidget(self.thumbs_sub)
        self.thumbs = QListWidget()
        self.thumbs.setViewMode(QListView.IconMode)
        self.thumbs.setResizeMode(QListView.Adjust)
        self.thumbs.setMovement(QListView.Static)
        self.thumbs.setSpacing(6)
        self.thumbs.setIconSize(QSize(288, 162))
        self.thumbs.setSelectionMode(QListWidget.NoSelection)
        self.thumbs.itemClicked.connect(lambda li: self._open(li.data(Qt.UserRole)))
        v.addWidget(self.thumbs, 1)
        v.addWidget(ghost("Make another", self.show_setup), 0, Qt.AlignLeft)

    def _missing_view(self, v: QVBoxLayout) -> None:
        v.addLayout(page_header("MONTAGE", "Add a song. CLUTCH cuts your clips to the beat."))
        v.addStretch()
        big = lbl("THE MONTAGE MAKER IS MISSING", font=T.Fonts.disp(30))
        big.setAlignment(Qt.AlignCenter)
        self._wrap(big)
        v.addWidget(big)
        self.missing = lbl("", "muted")
        self.missing.setAlignment(Qt.AlignCenter)
        self._wrap(self.missing)
        v.addWidget(self.missing)
        v.addStretch()

    @staticmethod
    def _wrap(*labels: QLabel) -> None:
        for w in labels:
            w.setWordWrap(True)
            w.setMinimumWidth(10)  # one long word (a path, a file name) must not push the window wider

    @staticmethod
    def _strip(w: QLabel, color: str) -> None:
        c = QColor(color)
        w.setStyleSheet(f"background:rgba({c.red()},{c.green()},{c.blue()},36); border:1px solid {color};"
                        "border-radius:6px; padding:8px 12px;")

    def say(self, text: str, color: str = T.DANGER) -> None:
        """A message at the top of the page; an empty one takes it away."""
        self._strip(self.note, color)
        self.note.setText(text)
        self.note.setVisible(bool(text))

    def _open(self, path) -> None:
        if not path or not Path(path).exists():
            QMessageBox.information(self, "Montage", "That file isn't there any more.")
            return
        os.startfile(path)

    # ---------------------------------------------------------------- coming and going
    @property
    def running(self) -> bool:
        return self.proc is not None

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.refresh()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.player.pause()  # no sound from a page you can't see

    def refresh(self) -> None:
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
        self.refresh()

    # the main window calls these when you go in and out of the game
    def unload(self) -> None:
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
            self.area.set_over(True)

    def dragLeaveEvent(self, _e) -> None:
        self.area.set_over(False)

    def dropEvent(self, e) -> None:
        self.area.set_over(False)
        urls = self._dropped(e)
        if not urls:
            return
        e.setDropAction(Qt.CopyAction)
        e.accept()
        if self.currentIndex() == DONE:
            self.show_setup()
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
                li.setSizeHint(QSize(100, 46))
                self.songs.addItem(li)
                self.songs.setItemWidget(li, row)
            self.songs.setCurrentRow(have.index(self.song) if self.song in have else -1)
            self.songs.blockSignals(False)
            self._play_icons()
        self.songs.setVisible(bool(have))
        self.area.setMaximumHeight(96 if have else 16777215)  # it has the whole card until there's a song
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
        self._show_drop()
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
        self.drops.pop(song, None)
        QTimer.singleShot(0, self.list_songs)  # not while the row's own button is still handling the click

    def _play_icons(self) -> None:
        on = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        for r in range(self.songs.count()):
            row = self.songs.itemWidget(self.songs.item(r))
            if row:
                row.play.setText("❚❚" if on and row.song == self.song else "▶")

    def _seek(self, ms: int) -> None:
        self.player.setPosition(ms)
        self._times(ms)

    def _pos(self, ms: int) -> None:
        if not self.slider.isSliderDown():
            self.slider.setValue(ms)
        self._times(ms)

    def _times(self, ms: int) -> None:
        self.time.setText(f"{fmt_ms(ms)} / {fmt_ms(self.player.duration())}")
        self.here.setEnabled(ms > 0)

    def _duration(self, ms: int) -> None:
        self.slider.setRange(0, ms)
        self._times(self.slider.value)
        self._show_drop()

    def set_drop(self) -> None:
        if self.song:
            self.drops[self.song] = round(self.slider.value / 1000, 2)
            self._show_drop()

    def clear_drop(self) -> None:
        self.drops.pop(self.song, None)
        self._show_drop()

    def _show_drop(self) -> None:
        t = self.drops.get(self.song)
        self.preview.setVisible(self.song is not None)
        self.auto.setVisible(t is not None)
        self.slider.set_markers([] if t is None else [(int(t * 1000), False)])
        self.drop_lbl.setText("Your first kill lands on the drop. CLUTCH finds it by itself." if t is None else
                              f"Your first kill lands on the drop, at {int(t // 60)}:{t % 60:04.1f}.")

    # ---------------------------------------------------------------- clips
    def _tiles(self) -> list[tuple[QListWidgetItem, PickTile]]:
        return [(li, self.clips.itemWidget(li)) for li in map(self.clips.item, range(self.clips.count()))]

    def chosen(self) -> list[Path]:
        return [t.item.path for li, t in self._tiles() if li.isSelected()]

    def list_clips(self) -> None:
        items = self.win.library.clips()
        look = [(c.path, tuple(c.montages), c.title, c.hero) for c in items]
        if look != self._shown_clips:
            self._shown_clips = look
            before = set(self.chosen())
            self.clips.blockSignals(True)
            self.clips.clear()
            for it in items:
                tile = PickTile(it)
                li = QListWidgetItem()
                li.setSizeHint(tile.sizeHint())
                self.clips.addItem(li)
                self.clips.setItemWidget(li, tile)
                self.win.thumbs.request(it.path, tile.set_thumb)
            self.clips.blockSignals(False)
            self._choose(before if self._mine else self._best(used_too=False))
        tiles = [t for _, t in self._tiles()]
        self.clip_note.setText(
            "No clips yet. Clips you keep in Review show up here." if not items else
            "" if any(not t.item.montages for t in tiles) else
            "Every clip has already been in a montage. Click the ones you want to use again.")
        self.clip_note.setVisible(bool(self.clip_note.text()))
        self.pick_btn.setEnabled(any(t.timed for t in tiles))

    def _best(self, used_too: bool) -> set[Path]:
        all_ = [t.item for _, t in self._tiles() if t.timed]  # clips saved by hand are yours to add
        pool = [c for c in all_ if not c.montages] or (all_ if used_too else [])
        pool.sort(key=lambda c: (-c.meta.get("score", 0), -c.meta.get("kills", 0)))
        return {c.path for c in pool[:MOST]}

    def _choose(self, paths: set[Path]) -> None:
        self.clips.blockSignals(True)
        for li, t in self._tiles():
            li.setSelected(t.item.path in paths)
        self.clips.blockSignals(False)
        self._show_chosen()

    def pick_for_me(self) -> None:
        self._mine = False
        self._choose(self._best(used_too=True))

    def clear_clips(self) -> None:
        self._mine = True
        self._choose(set())

    def _clicked_clips(self) -> None:
        self._mine = True
        self._show_chosen()

    def _show_chosen(self) -> None:
        for li, t in self._tiles():
            t.set_on(li.isSelected())
        self.update_ready()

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
        self.tally.setText(f"{n} chosen" if n else "None chosen")
        self.clear_btn.setEnabled(n > 0)
        why = ("Add a song and choose a clip first." if not self.song and not n else
               "Add a song first." if not self.song else
               "Choose at least one clip first." if not n else "")
        self.make_btn.setEnabled(not why)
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
        self.making = free_name(self.name.text().strip() or song_title(self.song.stem))
        self._new_folder = not (MONTAGES / self.making).exists()
        self._buf, self._log, self._error, self.result = b"", deque(maxlen=60), "", {}
        self._cancelled, self._t0 = False, time.monotonic()
        args = ["-u", str(ENGINE), "--song", str(self.song), "--clips", *map(str, clips), "--name", self.making,
                "--length", str(self.length.currentData()), "--energy", str(EFFECTS[self.effects.checkedId()][1]),
                "--events"]
        if self.song in self.drops:
            args += ["--drop", str(self.drops[self.song])]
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
        self._progress("Starting", 0)
        self._tick()
        self._clock.start()
        self.setCurrentIndex(WORKING)
        _start_low(self.proc, str(PYTHON), args)

    def _progress(self, stage: str, pct: float) -> None:
        pct = int(max(0, min(100, pct)))
        self.stage.setText(stage)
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
        if QMessageBox.question(self, "Cancel montage", "Stop making this montage? What's done so far is lost."
                                ) != QMessageBox.Yes or not self.running:  # may have finished meanwhile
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
            self.say("Montage cancelled.", T.MUTED)
            return
        video = self.result.get("video")
        if video and Path(video).exists():
            self._show_done()
            return
        why = self._error or "\n".join(["The montage maker stopped before it was finished. Its last messages:",
                                        *(list(self._log)[-4:] or [f"(none, exit code {code})"])])
        self.show_setup()
        self.say(f"Couldn't make the montage. {why}")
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
        self.done_title.setText(f"{self.making.upper()} IS READY")
        self.done_sub.setText(f"Saved in {d.get('folder') or Path(d['video']).parent}")
        self.checks.setText(f"{len(bad)} check{'s' if len(bad) != 1 else ''} failed: {', '.join(bad)}.\n"
                            "Watch it closely before you share it.")
        self.checks.setVisible(bool(bad))
        self.thumbs.clear()
        for t in d.get("thumbnails") or []:
            pm = QPixmap(str(t))
            if pm.isNull():
                continue
            li = QListWidgetItem(QIcon(_cover(str(t), 288, 162)), "")
            li.setData(Qt.UserRole, str(t))
            li.setToolTip(Path(t).name)
            li.setSizeHint(QSize(300, 174))
            self.thumbs.addItem(li)
        has = self.thumbs.count() > 0
        self.thumbs_lbl.setVisible(has)
        self.thumbs_sub.setVisible(has)
        self.setCurrentIndex(DONE)
        self.win.library.reload()  # its clips are now marked as used
        self._mine = False  # next time, start from the clips that are still unused
        self._shown_clips = None
        self._named = False
        self._auto_name(self.song.stem if self.song else "")
        self.win.toast.pop("Montage ready", self.making + (f"  ·  {len(bad)} failed checks" if bad else ""),
                           T.DANGER if bad else T.GOOD, 5000)

    def upload(self) -> None:
        item = ClipItem(Path(self.result["video"]), {"title": self.making})
        item.youtube = self.result.get("youtube")
        MontageUpload(item, self.win.s, self.win).exec()
