"""Reusable UI pieces: the video player and its trim row, thumbnails, and the export and upload windows."""
from __future__ import annotations

import os
import random
import threading
from html import escape
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QEvent, QMimeData, QObject, QPointF, QRect, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QColor, QDesktopServices, QFontMetrics, QKeySequence, QPainter, QPen, QPixmap, QPolygonF,
                           QShortcut)
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QAbstractButton, QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QFormLayout,
                               QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QProgressBar,
                               QPushButton, QRadioButton, QSlider, QStackedWidget, QStyle, QStyleOptionButton,
                               QStylePainter, QToolTip, QVBoxLayout, QWidget)

from . import icons, store, youtube
from . import settings as settings_mod
from . import theme as T
from .audioout import audio_output
from .controls import Dropdown, Elided, EmptyState, button, label, no_wheel
from .editing import shown_frames
from .heroes import ROLE_COLORS, all_heroes, role_of
from .recorder import write_sidecar
from .store import ClipItem


def lbl(text: str = "", name: str = "", font=None) -> QLabel:
    w = QLabel(text)
    if name:
        w.setObjectName(name)
    if font is not None:
        w.setFont(font)
    return w


def hero_color(hero: str, settings: dict) -> str:
    return ROLE_COLORS[role_of(hero, settings["heroes"].get("extra"))]


def fill_hero_combo(combo: QComboBox, settings: dict, first: str = "Unknown") -> None:
    combo.clear()
    combo.addItem(first)
    for role, names in all_heroes(settings["heroes"].get("extra")).items():
        combo.insertSeparator(combo.count())
        for n in names:
            combo.addItem(n)


def sound_name(track: str) -> str:
    """A sound track's name as shown. Some clips store "spotify" where CLUTCH's own say "music"."""
    from .recorder import AUDIO_NAMES
    return AUDIO_NAMES.get(track) or track[:1].upper() + track[1:]


def fmt_ms(ms: int) -> str:
    s = max(0, ms) // 1000
    return f"{s // 60}:{s % 60:02d}"


_lengths: dict[str, float] = {}  # seconds, of clips that were open anyway in this run
THUMB_W = 480  # pixels. Library cards are up to 364 wide, more with Windows scaling


def known_length(path: Path | str) -> float | None:
    """A clip's length in seconds if CLUTCH happens to know it. Never opens the video."""
    return _lengths.get(str(path))


def note_length(path: Path | str, secs: float) -> None:
    if secs > 0:
        _lengths[str(path)] = secs


def _tagged(jpg: bytes, secs: float) -> bytes:
    """The thumbnail with its width and the clip's length in its comment field: known next time without another file."""
    note, at = b"clutch-%d-seconds=%.2f" % (THUMB_W, secs), 4 + int.from_bytes(jpg[4:6], "big")
    return jpg[:at] + b"\xff\xfe" + (len(note) + 2).to_bytes(2, "big") + note + jpg[at:]


def _read_tag(jpg: Path) -> tuple[bool, float]:
    """(is it as big as they're made now?, the clip's length in seconds or 0). OSError if there's no picture."""
    import re
    with open(jpg, "rb") as f:
        m = re.search(rb"clutch-(?:(\d+)-)?seconds=([\d.]+)", f.read(80))
    return bool(m and int(m[1] or 0) >= THUMB_W), float(m[2]) if m else 0.0


def _make_thumb(video: Path) -> str:
    """Save a frame from about 60% in (usually the action). Returns the picture's path, or "" if it can't be read."""
    import cv2
    tp = store.thumb_path(video)
    try:
        fresh, secs = _read_tag(tp)
        note_length(video, secs)
        if fresh:
            return str(tp)
    except OSError:
        pass
    cap = cv2.VideoCapture(str(video), cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, 1])  # it may use every core
    try:
        n, fps = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0), cap.get(cv2.CAP_PROP_FPS) or 0
        n = shown_frames(video, n, fps)
        if n > 0:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(n * 0.6))
        ok, frame = cap.read()
    finally:
        cap.release()
    if not ok or frame is None:
        return ""
    h, w = frame.shape[:2]
    if w > THUMB_W:
        frame = cv2.resize(frame, (THUMB_W, max(1, round(THUMB_W * h / w))), interpolation=cv2.INTER_AREA)
    ok, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        return ""
    secs = n / fps if n > 0 and fps > 0 else 0.0
    tp.parent.mkdir(parents=True, exist_ok=True)
    tmp = tp.with_suffix(f".{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(_tagged(jpg.tobytes(), secs))
        tmp.replace(tp)  # nobody ever sees half a picture
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
    note_length(video, secs)
    return str(tp)


class ThumbHub(QObject):
    """Makes thumbnails away from the window: two at a time, the one asked for last first, since that's what is on
    screen now. Stops while you're in game. A clip that can't be read is not tried again until CLUTCH restarts."""
    WORKERS = 2
    ready = Signal(str, str)  # clip, picture ("" = there won't be one)

    def __init__(self):
        super().__init__()
        self.waiting: dict[str, list[Callable[[str], None]]] = {}
        self.failed: set[str] = set()
        self.paused = False
        self._todo: list[str] = []  # the next one is last
        self._doing: set[str] = set()
        self._workers = 0
        self._lock = threading.Lock()
        self.ready.connect(self._deliver)

    @staticmethod
    def length_of(path: Path | str) -> float | None:
        """Seconds, once the clip's thumbnail has arrived (or it was played). None = not known."""
        return known_length(path)

    def request(self, video: Path, cb: Callable[[str], None]) -> None:
        """cb(picture) is called as soon as there is one: straight away if it was made before and you're not in game.
        A picture from an older version is shown at once, and cb is called again when a sharper one has replaced it."""
        key = str(video)
        cbs = self.waiting.setdefault(key, [])
        if not self.paused:
            try:
                fresh, secs = _read_tag(tp := store.thumb_path(Path(key)))
                note_length(key, secs)
                if fresh or key in self.failed:
                    cbs.append(cb)
                    self._deliver(key, str(tp))
                    return
                cb(str(tp))  # and wait for the sharper one
            except OSError:
                pass  # not made yet
        if key in self.failed:
            self.waiting.pop(key, None)
            return
        cbs.append(cb)
        with self._lock:
            if key in self._doing:
                return
            if key in self._todo:
                self._todo.remove(key)
            self._todo.append(key)
        self._start()

    def _start(self) -> None:
        with self._lock:
            n = 0 if self.paused else min(self.WORKERS - self._workers, len(self._todo))
            self._workers += max(0, n)
        for _ in range(n):
            threading.Thread(target=self._work, daemon=True).start()

    def _work(self) -> None:
        while True:
            with self._lock:
                if self.paused or not self._todo:
                    self._workers -= 1
                    return
                key = self._todo.pop()
                self._doing.add(key)
            jpg = ""
            try:
                jpg = _make_thumb(Path(key))
            except Exception:  # noqa: BLE001 - no picture is fine, a dead worker isn't
                pass
            if not jpg and Path(key).exists():  # one that was moved meanwhile may come back
                self.failed.add(key)
            with self._lock:
                self._doing.discard(key)
            try:
                self.ready.emit(key, jpg)
            except RuntimeError:  # CLUTCH is closing
                return

    def _deliver(self, video: str, thumb: str) -> None:
        for cb in self.waiting.pop(video, []):
            try:
                if thumb:
                    cb(thumb)
            except RuntimeError:  # card was deleted meanwhile
                pass

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        self._start()


def _cover(path: str, w: int, h: int) -> QPixmap:
    pm = QPixmap(path).scaled(w, h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    return pm.copy((pm.width() - w) // 2, (pm.height() - h) // 2, w, h)


class ClipCard(QWidget):
    """Row in the review queue."""

    def __init__(self, item: ClipItem, settings: dict):
        super().__init__()
        self.item = item
        self.setAttribute(Qt.WA_TranslucentBackground)
        h = QHBoxLayout(self)
        h.setContentsMargins(10, 8, 10, 8)
        h.setSpacing(12)
        self.thumb = QLabel()
        self.thumb.setFixedSize(*self.THUMB)
        self.thumb.setStyleSheet(f"background:{T.RAISED}; border-radius:6px;")
        h.addWidget(self.thumb, 0, Qt.AlignVCenter)
        v = QVBoxLayout()
        v.setSpacing(3)
        title = lbl(item.title, font=T.Fonts.disp(17))
        title.setMinimumWidth(10)
        v.addWidget(title)
        row = QHBoxLayout()
        row.addWidget(T.HeroChip(item.hero, hero_color(item.hero, settings)))
        row.addStretch()
        v.addLayout(row)
        hs = item.meta.get("headshots", 0)
        bits = [f"{hs} headshot{'s' * (hs != 1)}"] if hs else []
        bits.append(item.when.strftime("%H:%M"))
        v.addWidget(lbl("  ·  ".join(bits), "muted"))
        v.addStretch()
        h.addLayout(v, 1)

    THUMB = (112, 63)

    def set_thumb(self, path: str) -> None:
        self.thumb.setPixmap(_cover(path, *self.THUMB))

    def sizeHint(self) -> QSize:
        return QSize(270, 90)


class LibTile(QWidget):
    """Tile in the library grid."""
    W, H = 256, 144

    def __init__(self, item: ClipItem, settings: dict):
        super().__init__()
        self.item = item
        self.setAttribute(Qt.WA_TranslucentBackground)
        v = QVBoxLayout(self)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(6)
        self.thumb = QLabel()
        self.thumb.setFixedSize(self.W, self.H)
        self.thumb.setStyleSheet(f"background:{T.RAISED}; border-radius:8px;")
        v.addWidget(self.thumb)
        used = item.montages
        self.tag = QLabel("USED IN MONTAGE" if used else "NOT USED YET", self.thumb)
        self.tag.setStyleSheet(f"background:{T.ACCENT if used else 'rgba(0,0,0,165)'}; color:{'#111' if used else '#ddd'};"
                               "border-radius:4px; padding:2px 6px; font-size:10px; font-weight:bold;")
        self.tag.setToolTip("Used in: " + ", ".join(used) if used else "Not used in a montage yet")
        self.tag.move(8, 8)
        title = lbl(item.title, font=T.Fonts.disp(16))
        title.setMaximumWidth(self.W)
        v.addWidget(title)
        row = QHBoxLayout()
        row.addWidget(T.HeroChip(item.hero, hero_color(item.hero, settings)))
        meta = item.when.strftime("%b %d")
        if item.meta.get("fav"):
            meta = "★  " + meta
        if item.meta.get("youtube_url"):
            meta += "  ·  ▶ YouTube"
        row.addWidget(lbl(meta, "muted"))
        row.addStretch()
        v.addLayout(row)

    def set_thumb(self, path: str) -> None:
        self.thumb.setPixmap(_cover(path, self.W, self.H))

    def sizeHint(self) -> QSize:
        return QSize(self.W + 16, self.H + 82)


class _Keys(QObject):
    """Keys belong to the control you reached with Tab, not to the page's shortcuts. Answers for itself only: it
    never passes an event to another filter, and a click can't set off a second one inside itself."""
    ENTER = (Qt.Key_Return, Qt.Key_Enter)
    OWN = ((QAbstractButton, (Qt.Key_Space, *ENTER)), (QComboBox, (Qt.Key_Space, Qt.Key_Up, Qt.Key_Down)),
           (QSlider, (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down)))

    _clicking = False

    def eventFilter(self, w, e) -> bool:
        if e.type() == QEvent.ShortcutOverride and not e.modifiers():
            if any(isinstance(w, kind) and e.key() in keys for kind, keys in self.OWN):
                e.accept()
                return True
        elif e.type() == QEvent.KeyPress and e.key() in self.ENTER and isinstance(w, QAbstractButton):
            if not e.isAutoRepeat() and not self._clicking:
                self._clicking = True
                QTimer.singleShot(0, self._ready)  # also when the click opens a window that stays a while
                w.click()  # Qt only does this for buttons in dialogs
            return True
        return False

    def _ready(self) -> None:
        self._clicking = False


_keys = _Keys()


def own_keys(root: QWidget) -> None:
    """Make Space and Enter press the focused button in a page whose shortcuts use them too (and arrows move the
    focused slider or dropdown). Call once the page is built (again does no harm); a mouse click still leaves the
    keyboard alone."""
    for kind, _ in _Keys.OWN:
        for w in [root] if isinstance(root, kind) else root.findChildren(kind):
            w.setFocusPolicy(Qt.TabFocus)
            w.installEventFilter(_keys)


class KeyButton(QPushButton):
    """A standard button that shows its key as a small key cap."""

    def __init__(self, text: str, key: str, fn: Callable[[], object], tip: str = ""):
        super().__init__(text)
        self.key = key
        self.setFocusPolicy(Qt.TabFocus)
        self.setToolTip(tip)
        self.clicked.connect(lambda *_: fn())

    def _cap(self) -> int:
        return max(18, QFontMetrics(T.Fonts.role("caption")).horizontalAdvance(self.key) + 10) if self.key else 0

    def sizeHint(self) -> QSize:
        s = super().sizeHint()
        return QSize(s.width() + (self._cap() + 8 if self.key else 0), s.height())

    minimumSizeHint = sizeHint

    def paintEvent(self, _e) -> None:
        p = QStylePainter(self)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        opt.text = ""
        p.drawControl(QStyle.CE_PushButton, opt)
        p.setRenderHint(QPainter.Antialiasing)
        cap, words = self._cap(), self.fontMetrics().horizontalAdvance(self.text())
        x = (self.width() - words - (cap + 8 if cap else 0)) / 2
        p.setPen(QColor(T.TEXT if self.isEnabled() else T.DISABLED))
        p.drawText(QRectF(x, 0, words + 2, self.height()), Qt.AlignLeft | Qt.AlignVCenter, self.text())
        if cap:
            r = QRectF(x + words + 8, self.height() / 2 - 9, cap, 18)
            p.setPen(QPen(QColor(T.CONTROL if self.isEnabled() else T.LINE), 1))
            p.setBrush(QColor(T.PANEL))
            p.drawRoundedRect(r, 4, 4)
            p.setFont(T.Fonts.role("caption"))
            p.setPen(QColor(T.TEXT_2 if self.isEnabled() else T.DISABLED))
            p.drawText(r, Qt.AlignCenter, self.key)


class Timeline(QWidget):
    """Seek bar that also shows kill markers and a trim range (drag the orange handles, or press I / O).
    Mimics the bits of QSlider the player uses: setRange, setValue, isSliderDown, sliderMoved."""
    sliderMoved = Signal(int)
    trimChanged = Signal()
    markersChanged = Signal()
    H_PAD = 10
    GRAB = 8  # each side of a trim handle

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(30)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self.max = 0
        self.value = 0
        self.markers: list[tuple[int, bool]] = []  # (ms, headshot)
        self.trim_in: int | None = None
        self.trim_out: int | None = None
        self._drag: str | None = None  # "seek" | "in" | "out"

    # QSlider-ish API
    def setRange(self, _lo: int, hi: int) -> None:
        self.max = max(0, hi)
        self.update()

    def setValue(self, v: int) -> None:
        """Called many times a second while a clip plays: draws only the strip that changed, if any did."""
        old, self.value = self._x(self.value), v
        new = self._x(v)
        if round(old) != round(new):
            left = int(min(old, new)) - 9
            self.update(left, 0, int(max(old, new)) + 10 - left, self.height())

    def isSliderDown(self) -> bool:
        return self._drag == "seek"

    def set_markers(self, markers: list[tuple[int, bool]]) -> None:
        self.markers = markers
        self.update()
        self.markersChanged.emit()

    def set_trim(self, tin: int | None, tout: int | None) -> None:
        if tin is not None and tout is not None and tout - tin < 300:
            return  # keep at least 0.3 s
        self.trim_in, self.trim_out = tin, tout
        self.update()
        self.trimChanged.emit()

    def has_trim(self) -> bool:
        return self.trim_in is not None or self.trim_out is not None

    def trim_range(self) -> tuple[int, int]:
        return (self.trim_in or 0, self.trim_out if self.trim_out is not None else self.max)

    # geometry
    def _x(self, ms: int) -> float:
        w = self.width() - 2 * self.H_PAD
        return self.H_PAD + (ms / self.max * w if self.max else 0)

    def _ms(self, x: float) -> int:
        w = self.width() - 2 * self.H_PAD
        return int(max(0, min(1, (x - self.H_PAD) / max(1, w))) * self.max)

    def _handle_at(self, x: float) -> str | None:
        if not self.has_trim():
            return None
        far = {k: abs(x - self._x(ms)) for k, ms in zip(("in", "out"), self.trim_range())}
        k = min(far, key=far.get)
        return k if far[k] <= self.GRAB else None

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cy = self.height() / 2 + 6
        x0, x1 = self._x(0), self.width() - self.H_PAD
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(T.LINE))
        p.drawRoundedRect(QRectF(x0, cy - 3, x1 - x0, 6), 3, 3)
        if not self.max:
            return
        tin, tout = self.trim_range()
        a, b = self._x(tin), self._x(tout)
        if self.has_trim():
            p.setBrush(QColor(T.ACCENT).darker(180))
            p.drawRect(QRectF(a, cy - 3, b - a, 6))
        p.setBrush(QColor(T.ACCENT_2))
        p.drawRoundedRect(QRectF(x0, cy - 3, max(0.0, self._x(self.value) - x0), 6), 3, 3)
        if self.has_trim():  # dim what gets cut
            cut = QColor(T.BG)
            cut.setAlpha(150)
            p.setBrush(cut)
            p.drawRect(QRectF(x0, cy - 4, a - x0, 8))
            p.drawRect(QRectF(b, cy - 4, x1 - b, 8))
        for ms, hs in self.markers:  # a diamond per kill; a headshot is bigger, red and has a dot in it
            x, y, n = self._x(ms), cy - 14, 7 if hs else 4.5
            p.setBrush(QColor(T.DANGER if hs else T.TEXT))
            p.drawPolygon(QPolygonF([QPointF(x, y - n), QPointF(x + n, y), QPointF(x, y + n), QPointF(x - n, y)]))
            if hs:
                p.setBrush(QColor(T.BG))
                p.drawEllipse(QPointF(x, y), 1.8, 1.8)
        if self.has_trim():
            for x in (a, b):
                p.setBrush(QColor(T.ACCENT))
                p.drawRoundedRect(QRectF(x - 5, cy - 11, 10, 22), 3, 3)
                p.setBrush(QColor(T.BG))
                p.drawRect(QRectF(x - 1, cy - 5, 2, 10))
        p.setBrush(QColor(T.TEXT))
        p.drawEllipse(QPointF(self._x(self.value), cy), 6, 6)

    def mousePressEvent(self, e) -> None:
        if e.button() != Qt.LeftButton:
            return
        x = e.position().x()
        self._drag = self._handle_at(x) or "seek"
        if self._drag == "seek":
            self.value = self._ms(x)
            self.sliderMoved.emit(self.value)
            self.update()

    def mouseMoveEvent(self, e) -> None:
        ms = self._ms(e.position().x())
        if self.max:
            QToolTip.showText(e.globalPosition().toPoint(), fmt_ms(ms), self)
        if not self._drag:
            self.setCursor(Qt.SizeHorCursor if self._handle_at(e.position().x()) else Qt.PointingHandCursor)
            return
        tin, tout = self.trim_range()
        if self._drag == "in":
            self.set_trim(max(0, min(ms, tout - 300)), self.trim_out if self.trim_out is not None else self.max)
        elif self._drag == "out":
            self.set_trim(self.trim_in or 0, max(ms, tin + 300))
        else:
            self.value = ms
            self.sliderMoved.emit(ms)
            self.update()

    def mouseReleaseEvent(self, _e) -> None:
        self._drag = None

    def event(self, e) -> bool:
        if e.type() == QEvent.ToolTip and self.max:
            return True  # it's showing the time under the mouse
        return super().event(e)


class _Poster(QWidget):
    """The clip's thumbnail on black, until the video itself is there."""

    def __init__(self):
        super().__init__()
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.pm = QPixmap()

    def show_picture(self, path: Path | None) -> None:
        self.pm = QPixmap(str(path)) if path else QPixmap()
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), Qt.black)
        if not self.pm.isNull():
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            s = self.pm.size().scaled(self.size(), Qt.KeepAspectRatio)
            p.drawPixmap(QRect((self.width() - s.width()) // 2, (self.height() - s.height()) // 2, s.width(),
                               s.height()), self.pm)


def _set_icon(b: QPushButton, icon: str, tip: str) -> None:
    b.setIcon(icons.icon(icon, T.TEXT_2, 16))
    b.setToolTip(tip)
    b.setAccessibleName(tip)


class Player(QWidget):
    """The video, its timeline, and one row of controls."""
    VIDEO, POSTER, BROKEN = 0, 1, 2
    NARROW = 560  # below this the volume slider goes; the mute button stays
    pictureSaved = Signal(str)  # its path, or "" if it couldn't be saved

    def __init__(self, fullscreen: Callable[[], None] | None = None):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(T.S1)
        self.video = QVideoWidget()
        self.video.setMinimumHeight(180)
        self.video.setStyleSheet("background:#000;")
        self.poster = _Poster()
        self.broken = EmptyState("video", "This clip can't be played", "The file may be damaged, or still being written.",
                                 ("Show in folder", lambda: self._path and show_in_folder(self._path)))
        self.screen = QStackedWidget()
        for w in (self.video, self.poster, self.broken):
            self.screen.addWidget(w)
        self.screen.setCurrentIndex(self.POSTER)
        v.addWidget(self.screen, 1)

        self.player = QMediaPlayer(self)
        self.audio = audio_output()
        self.audio.setVolume(0.6)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video)
        self.player.setLoops(-1)  # loop forever while you decide

        self.slider = Timeline()
        self.slider.setMinimumSize(320, 36)
        self.slider.sliderMoved.connect(self.player.setPosition)
        v.addWidget(self.slider)
        self._path: Path | None = None
        self._pending_markers: list[tuple[float, bool]] = []
        self._pending_trim: tuple[float, float | None] | None = None
        self.start_at_action = True
        self._start = self._last = 0  # ms: where playback starts, and where it was a moment ago
        self._skip = 0       # ms: go there as soon as the clip is open
        self._hold = 0       # ms: until this picture is there, the thumbnail stays in front

        bar = QHBoxLayout()
        bar.setSpacing(T.S1)
        self.play_btn = button("", self.toggle, "quiet", "play", "Play (Space)")
        self.time = lbl("0:00 / 0:00", "muted")
        self.time.setMinimumWidth(self.time.fontMetrics().horizontalAdvance("00:00 / 00:00") + 4)
        self.speed = Dropdown()
        self.speed.addItems(["0.25x", "0.5x", "1x", "1.5x"])
        self.speed.setCurrentText("1x")
        self.speed.setFixedWidth(80)
        self.speed.setToolTip("Playback speed")
        self.speed.setAccessibleName("Playback speed")
        self.speed.currentTextChanged.connect(lambda t: self.player.setPlaybackRate(float(t[:-1])))
        self.sound = Dropdown()  # only for clips recorded with separate sounds
        self.sound.setToolTip("Which sound to listen to. Export lets you save it that way.")
        self.sound.setAccessibleName("Sound to listen to")
        self.sound.currentIndexChanged.connect(self._pick_sound)
        self.sound.hide()
        self.mute_btn = button("", self.toggle_mute, "quiet", "volume", "Mute (M)")
        self.vol = QSlider(Qt.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.setValue(60)
        self.vol.setFixedWidth(80)
        self.vol.setAccessibleName("Volume")
        self.vol.valueChanged.connect(self._volume)
        bar.addWidget(self.play_btn)
        bar.addWidget(self.time)
        bar.addStretch(1)
        for w in (self.speed, self.sound, self.mute_btn, self.vol):
            bar.addWidget(w)
        self.snap_btn = button("", self.save_picture, "quiet", "camera", "Save this picture")
        self.saved_btn = button("Saved", lambda: self._picture and show_in_folder(Path(self._picture)), "quiet", "folder",
                                "Show the picture in its folder")
        self.saved_btn.hide()
        self._picture = ""
        self._hide_saved = QTimer(self, singleShot=True, interval=8000)
        self._hide_saved.timeout.connect(self._saved_away)
        self.pictureSaved.connect(self._picture_saved)
        bar.insertWidget(bar.indexOf(self.speed), self.saved_btn)
        bar.addWidget(self.snap_btn)
        if fullscreen:
            self.full_btn = button("", fullscreen, "quiet", "fullscreen", "Full screen (F)")
            bar.addWidget(self.full_btn)
        v.addLayout(bar)
        no_wheel(self)
        own_keys(self)
        for key, n in ((Qt.Key_BracketLeft, -1), (Qt.Key_BracketRight, 1)):  # , and . are the pages' kill keys; these only work while the player is on screen
            QShortcut(QKeySequence(key), self, lambda n=n: self.step(n))

        self.player.tracksChanged.connect(self._pick_sound)
        self.player.positionChanged.connect(self._pos)
        self.player.durationChanged.connect(self._duration)
        self.player.playbackStateChanged.connect(self._state)
        self.player.mediaStatusChanged.connect(self._opened)
        self.player.mediaStatusChanged.connect(self._state)
        self.player.errorOccurred.connect(self._error)
        self.audio.mutedChanged.connect(lambda m: _set_icon(self.mute_btn, "mute" if m else "volume",
                                                            "Unmute (M)" if m else "Mute (M)"))

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit_bar()

    def _fit_bar(self) -> None:
        saved = not self.saved_btn.isHidden()
        self.vol.setVisible(self.width() >= self.NARROW + (90 if saved else 0))
        self.speed.setVisible(not saved or self.width() >= self.NARROW)

    def step(self, n: int) -> None:
        """Stop, and go one picture forward (1) or back (-1)."""
        if self.screen.currentIndex() != self.VIDEO:
            return
        self.player.pause()
        frame = self.video.videoSink().videoFrame()
        a, b = frame.startTime(), frame.endTime()  # microseconds
        if not frame.isValid() or a < 0:
            return
        half = (b - a) / 2 if b > a else 8000
        at = round((b + half if n > 0 else a - half) / 1000) if b > a else round(a / 1000 + n * 17)
        self.player.setPosition(max(0, min(at, self.player.duration() - 1)))

    def save_picture(self) -> None:
        """The picture you see now, at the video's own size, as a PNG in the exports folder."""
        frame = self.video.videoSink().videoFrame()
        if not self._path or self.screen.currentIndex() != self.VIDEO or not frame.isValid():
            return
        from .editing import unique_path
        src, img = self._path, frame.toImage()
        at = max(0, frame.startTime() / 1e6 if frame.startTime() >= 0 else self.player.position() / 1000)
        settings = getattr(self.window(), "s", None) or {}
        self.snap_btn.setEnabled(False)

        def work() -> None:
            out = ""
            try:
                folder = Path(settings.get("recorder", {}).get("export_dir") or src.parent)
                folder.mkdir(parents=True, exist_ok=True)
                p = unique_path(folder / f"{src.stem} {int(at // 60)}m{at % 60:05.2f}s.png")
                if img.save(str(p), "PNG"):
                    out = str(p)
            except OSError:
                pass
            try:
                self.pictureSaved.emit(out)
            except RuntimeError:
                pass  # closed meanwhile
        threading.Thread(target=work, daemon=True).start()

    def _picture_saved(self, path: str) -> None:
        self.snap_btn.setEnabled(True)
        if not path:
            QMessageBox.warning(self, "Couldn't save the picture", "Is there room on the drive with your exports folder?")
            return
        self._picture = path
        self.saved_btn.show()
        self._fit_bar()
        self._hide_saved.start()

    def _saved_away(self) -> None:
        self.saved_btn.hide()
        self._fit_bar()

    def _state(self, *_a) -> None:
        S, M = QMediaPlayer.PlaybackState, QMediaPlayer.MediaStatus
        state, status = self.player.playbackState(), self.player.mediaStatus()
        playing = state == S.PlayingState
        if self.play_btn.property("playing") != playing:
            self.play_btn.setProperty("playing", playing)
            _set_icon(self.play_btn, "pause" if playing else "play", "Pause (Space)" if playing else "Play (Space)")
        if status == M.InvalidMedia:
            self.screen.setCurrentIndex(self.BROKEN)
        elif state != S.StoppedState and not self._hold and status in (M.LoadedMedia, M.BufferingMedia, M.BufferedMedia, M.EndOfMedia):
            self.screen.setCurrentIndex(self.VIDEO)

    def _error(self, *_a) -> None:
        if self._path and self.player.duration() <= 0:
            self.screen.setCurrentIndex(self.BROKEN)

    def _volume(self, x: int) -> None:
        self.audio.setVolume(x / 100)
        if self.audio.isMuted():
            self.audio.setMuted(False)

    def _duration(self, d: int) -> None:
        self.slider.setRange(0, d)
        # markers are stored as seconds before the end of the clip (when OBS saved it)
        self.slider.set_markers([(int(d + off * 1000), hs) for off, hs in self._pending_markers
                                 if 0 <= d + off * 1000 <= d])
        if d <= 0:
            return
        if self._path:
            note_length(self._path, d / 1000)
        if self._pending_trim:
            (a, b), self._pending_trim = self._pending_trim, None
            self.slider.set_trim(int(a * 1000), d if b is None else min(d, int(b * 1000)))
            self._skip = int(a * 1000)
        if self.start_at_action and self.slider.markers:  # skip the walk to the fight
            self._start = max(0, min(ms for ms, _ in self.slider.markers) - 3000)
            if not self.slider.has_trim():  # a trim plays from its own start
                self._skip = self._start
        self._wait_for(self._skip)
        self._clock(self.player.position())

    def _opened(self, status) -> None:
        """Qt forgets a jump made while it's still telling how long the clip is, so it waits until the clip is open."""
        if self._skip and status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
            at, self._skip = self._skip, 0
            self.player.setPosition(at)

    def _wait_for(self, at: int) -> None:
        """Keep the thumbnail in front until the picture at `at` is there, so the first one doesn't flash by."""
        sink = self.video.videoSink()
        if at and not self._hold:
            sink.videoFrameChanged.connect(self._picture_came)
        elif self._hold and not at:
            sink.videoFrameChanged.disconnect(self._picture_came)
        self._hold = at

    def _picture_came(self, frame) -> None:
        if self._hold and frame.isValid() and frame.startTime() / 1000 >= self._hold - 250:
            self._wait_for(0)
            self._state()

    def _pos(self, p: int) -> None:
        if self._hold and p > self._hold + 500:  # no picture came: a clip with only sound
            self._wait_for(0)
            self._state()
        if not self.slider.isSliderDown():
            self.slider.setValue(p)
        if self.slider.has_trim():  # loop inside the trim range while you preview it
            tin, tout = self.slider.trim_range()
            if p >= tout or p < tin - 250:
                self.player.setPosition(tin)
        elif self._start and p < 400 and self._last > self.player.duration() - 600:
            self.player.setPosition(self._start)  # it looped
        self._last = p
        self._clock(p)

    def _clock(self, p: int) -> None:
        text = f"{fmt_ms(p)} / {fmt_ms(self.player.duration())}"
        if text != self.time.text():  # once a second, not at every step
            self.time.setText(text)

    def load(self, path: Path, autoplay: bool = True, markers: list | None = None,
             sounds: list[str] | None = None, trim: tuple[float, float | None] | None = None) -> None:
        self._path = Path(path)
        self._saved_away()
        thumb = store.thumb_path(self._path)
        self.poster.show_picture(thumb if thumb.exists() else None)
        self.screen.setCurrentIndex(self.POSTER)
        self._pending_trim, self._start, self._last, self._skip = trim, 0, 0, 0
        self._wait_for(0)
        self._pending_markers = [(float(m.get("t_from_end", 0)), bool(m.get("hs"))) for m in (markers or [])]
        self.slider.set_markers([])
        self.slider.set_trim(None, None)
        self.slider.setRange(0, 0)  # until this clip's own length is known
        self.time.setText("0:00 / 0:00")
        self.sound.blockSignals(True)
        self.sound.clear()
        self.sound.addItems([sound_name(k) for k in sounds or []])
        self.sound.blockSignals(False)
        self.sound.setVisible(len(sounds or []) > 1)
        url = QUrl.fromLocalFile(str(path))
        if self.player.source() == url:  # Qt does nothing for the file it already has, not even say how long it is
            self.player.setSource(QUrl())
        self.player.setSource(url)
        if autoplay:
            self.player.play()

    def _pick_sound(self, *_a) -> None:
        i = self.sound.currentIndex()
        if 0 <= i < len(self.player.audioTracks()) and self.player.activeAudioTrack() != i:
            self.player.setActiveAudioTrack(i)

    def toggle_mute(self) -> None:
        self.audio.setMuted(not self.audio.isMuted())

    def mark_in(self) -> None:
        _, tout = self.slider.trim_range()
        self.slider.set_trim(max(0, min(self.player.position(), tout - 300)), self.slider.trim_out)

    def mark_out(self) -> None:
        tin, _ = self.slider.trim_range()
        self.slider.set_trim(self.slider.trim_in, max(self.player.position(), tin + 300))

    def clear_trim(self) -> None:
        self.slider.set_trim(None, None)

    def trim_to_action(self) -> None:
        """Keep from 4 s before the first kill to 2.5 s after the last. Only sets the handles."""
        times = [ms for ms, _ in self.slider.markers]
        if times:
            tin = max(0, min(times) - 4000)
            self.slider.set_trim(tin, min(self.slider.max, max(times) + 2500))
            self.player.setPosition(tin)

    def to_start(self) -> None:
        """Back to the start: of the trimmed part if there is one, else of the whole clip."""
        self._last = 0
        self.player.setPosition(self.slider.trim_range()[0])

    def trim_seconds(self) -> tuple[float, float | None]:
        if not self.slider.has_trim():
            return 0.0, None
        a, b = self.slider.trim_range()
        return a / 1000, b / 1000

    def jump_marker(self, direction: int) -> None:
        """Jump to the next/previous kill (or 1.5 s before it, so you see the setup)."""
        pos = self.player.position()
        times = sorted(max(0, ms - 1500) for ms, _ in self.slider.markers)
        cands = [t for t in times if (t > pos + 300 if direction > 0 else t < pos - 300)]
        if cands:
            self.player.setPosition(cands[0] if direction > 0 else cands[-1])

    def release(self) -> None:
        """Stop and drop the file (frees the decoder's memory and the Windows file lock)."""
        self._path, self._skip = None, 0
        self._wait_for(0)
        self.player.stop()
        self.player.setSource(QUrl())
        self.poster.show_picture(None)
        self.screen.setCurrentIndex(self.POSTER)

    def toggle(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def seek(self, delta_ms: int) -> None:
        self.player.setPosition(max(0, self.player.position() + delta_ms))


class _Kept(Elided):
    """The longest of a few ways to say it that fits."""

    def say(self, *ways: str) -> None:
        self.ways = ways
        self.setText(ways[0])

    def shown_text(self) -> str:
        fm, room = self.fontMetrics(), self.contentsRect().width()
        return next((w for w in self.ways if fm.horizontalAdvance(w) <= room), super().shown_text())


class TrimRow(QHBoxLayout):
    """Start  End  Trim to the action  Clear  <what's kept>  Export: used in Review and for saved clips."""

    def __init__(self, player: Player, export: Callable[[], None]):
        super().__init__()
        self.player = player
        self.setSpacing(T.S2)
        self._button("Start", "I", "Cut everything before this moment (I)", player.mark_in)
        self._button("End", "O", "Cut everything after this moment (O)", player.mark_out)
        self.action_btn = self._button("Trim to the action", "A", "", player.trim_to_action)
        self.clear_btn = self._button("Clear", "", "Use the whole clip again (Esc)", player.clear_trim)
        self.label = _Kept()  # may shorten in a narrow window; the buttons never do
        self.label.setObjectName("muted")
        self.addSpacing(T.S1)
        self.addWidget(self.label, 1)
        self.export_btn = self._button("Export", "E", "Discord size, vertical for Shorts and TikTok, one sound only, or "
                                       "a trimmed copy (E)", export)
        player.slider.trimChanged.connect(self._changed)
        player.slider.markersChanged.connect(self._kills)
        self._changed()
        self._kills()

    def _button(self, text: str, key: str, tip: str, fn) -> KeyButton:
        b = KeyButton(text, key, fn, tip)
        own_keys(b)
        self.addWidget(b)
        return b

    def _kills(self) -> None:
        has = bool(self.player.slider.markers)
        self.action_btn.setEnabled(has)
        self.action_btn.setToolTip("Keep from 4 seconds before the first kill to just after the last (A)" if has else
                                   "This clip has no kill marks to trim to")

    def _changed(self) -> None:
        a, b = self.player.trim_seconds()
        self.clear_btn.setEnabled(b is not None)
        if b is None:
            self.label.say("Whole clip", "Whole")
        else:
            self.label.say(f"Keeps {b - a:.1f} s ({a:.1f} to {b:.1f})", f"Keeps {b - a:.1f} s", f"{b - a:.1f} s")


class SoundPicker(QWidget):
    """Tick which sounds go into an export. Hidden for clips recorded with one combined sound.
    names: the ones to start with, as in recorder.export_sounds (empty = all). With a title there's also a volume for
    each sound."""

    def __init__(self, tracks: list[str] | None, names: list[str] | None = None, title: str = ""):
        super().__init__()
        rows = QVBoxLayout(self)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(T.S2)
        h = QHBoxLayout()
        h.setSpacing(T.S3)
        head = QHBoxLayout() if title else h  # the buttons go beside the title if there is one
        if title:
            head.setSpacing(T.S1)
            head.addWidget(label(title, "section"))
            head.addStretch()
            rows.addLayout(head)
        rows.addLayout(h)
        self.volumes = QWidget()  # only after a click: most of the time nobody needs them
        grid = QGridLayout(self.volumes)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(T.S2)
        grid.setVerticalSpacing(T.S1)
        self.vols: dict[int, QSlider] = {}
        self.tracks = list(tracks or [])
        self.boxes: list[tuple[int, QCheckBox]] = []
        for i, key in enumerate(self.tracks):
            if key == "all":
                continue
            c = QCheckBox(sound_name(key))
            self.boxes.append((i, c))
            h.addWidget(c)
            s, pct = QSlider(Qt.Horizontal), lbl("100%", "muted")
            s.setRange(0, 150)
            s.setPageStep(10)
            s.setValue(100)
            s.setAccessibleName(f"{c.text()} volume")
            s.setToolTip("100% is as loud as it was recorded")
            pct.setFixedWidth(pct.fontMetrics().horizontalAdvance("150%") + 4)
            s.valueChanged.connect(lambda x, p=pct: p.setText(f"{x}%"))
            c.toggled.connect(s.setEnabled)
            self.vols[i] = s
            n = len(self.vols) - 1
            for col, w in enumerate((lbl(c.text(), "muted"), s, pct)):
                grid.addWidget(w, n // 2, n % 2 * 4 + col)
        grid.setColumnMinimumWidth(3, T.S3)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(5, 1)
        self.volumes.hide()
        rows.addWidget(self.volumes)
        h.addStretch()
        self.vol_btn = button("Volumes", self._show_volumes, "quiet", tip="Make one sound louder or quieter")
        self.vol_btn.setVisible(bool(title))
        head.addWidget(self.vol_btn)
        self.game_btn = button("Game only", lambda: self.pick(["game"]), tip="Leave out voices and music")
        self.game_btn.setVisible("game" in self.tracks and len(self.boxes) > 1)
        head.addWidget(self.game_btn)
        self.pick(names or [])
        if not self.boxes:
            self.hide()

    def pick(self, names: list[str]) -> None:
        """Tick these. All of them if the clip has none of these sounds."""
        have = [i for i, _ in self.boxes if self.tracks[i] in names]
        for i, c in self.boxes:
            c.setChecked(i in have or not have)

    def names(self) -> list[str]:
        """What's ticked, by name. Empty = all."""
        on = [self.tracks[i] for i, c in self.boxes if c.isChecked()]
        return [] if len(on) == len(self.boxes) else on

    def _show_volumes(self) -> None:
        self.volumes.setVisible(self.volumes.isHidden())
        if self.volumes.isHidden():  # what you can't see doesn't count
            for s in self.vols.values():
                s.setValue(100)
        self.vol_btn.setText("Volumes" if self.volumes.isHidden() else "Normal volumes")

    def sounds(self) -> list | None:
        """None = everything (the full mix), otherwise the ticked audio tracks: numbers, or (number, volume) if you
        changed a volume. As editing's exports take them."""
        on = [i for i, c in self.boxes if c.isChecked()]
        if any(self.vols[i].value() != 100 for i in on):
            return [(i, self.vols[i].value() / 100) for i in on if self.vols[i].value()]
        if len(on) == len(self.boxes):
            return usual_sound(self.tracks)
        return on


def usual_sound(tracks: list[str] | None) -> list[int] | None:
    """The tracks that together are everything you'd normally hear. None = the first track, which is the full mix in
    clips CLUTCH recorded and the only sound in others."""
    tracks = tracks or []
    if len(tracks) < 2 or tracks[0] == "all":
        return None
    return [tracks.index("all")] if "all" in tracks else list(range(len(tracks)))


class _UpSig(QObject):
    progress = Signal(float)
    done = Signal(str)
    fail = Signal(str)
    channel = Signal(str)


class _Upload:
    """One press on Upload."""

    def __init__(self):
        self.stop = threading.Event()  # you cancelled it
        self.sending = False           # past the sign-in: YouTube is getting the video
        self.lock = threading.Lock()


class UploadDialog(QDialog):
    """Pre-filled title/description/tags, privacy picker, progress, link at the end."""

    def __init__(self, item: ClipItem, settings: dict, parent=None):
        super().__init__(parent)
        self.item, self.s = item, settings
        self._run: _Upload | None = None  # while it's uploading
        self._signed_in = False
        self.setWindowTitle("Upload to YouTube")
        self.setMinimumWidth(560)
        self.sig = _UpSig()
        self.sig.progress.connect(self._progress)  # methods, not lambdas: those would outlive this window
        self.sig.done.connect(self._done)
        self.sig.fail.connect(self._fail)
        self.sig.channel.connect(self._show_channel)

        v = QVBoxLayout(self)
        v.setContentsMargins(T.S5, T.S5, T.S5, T.S5)
        v.setSpacing(T.S3)
        v.addWidget(label("UPLOAD TO YOUTUBE", "title"))
        self.channel = label("Checking your channel…", "body", T.TEXT_2, wrap=True)
        v.addWidget(self.channel)

        form = QFormLayout()
        form.setSpacing(10)
        self.title = QLineEdit()
        self.title.setMaxLength(100)
        self.count = lbl("", "muted")
        self.title.textChanged.connect(lambda t: self.count.setText(f"{len(t)}/100"))
        trow = QHBoxLayout()
        trow.addWidget(self.title, 1)
        trow.addWidget(self.count)
        form.addRow("Title", trow)
        self.desc = QPlainTextEdit()
        self.desc.setMinimumHeight(130)
        self.desc.setTabChangesFocus(True)
        form.addRow("Description", self.desc)
        self.tags = QLineEdit()
        form.addRow("Tags", self.tags)
        self.privacy = Dropdown()
        for p in ("private", "unlisted", "public"):
            self.privacy.addItem(p.capitalize(), p)
        form.addRow("Visibility", self.privacy)
        self.sound = SoundPicker(item.meta.get("audio_tracks"))
        if self.sound.boxes:
            form.addRow("Sound", self.sound)
        v.addLayout(form)

        reroll = button("New suggestion", lambda: self._suggest(random.randint(0, 1 << 30)), icon="refresh")
        v.addWidget(reroll, 0, Qt.AlignLeft)

        self.bar = _bar()
        self.bar.setRange(0, 100)
        v.addWidget(self.bar)
        self.result = label("", "body", T.TEXT_2, wrap=True)
        self.result.setOpenExternalLinks(True)
        self.result.setTextInteractionFlags(Qt.TextBrowserInteraction)
        v.addWidget(self.result)

        btns = QHBoxLayout()
        btns.setSpacing(T.S2)
        btns.addStretch()
        self.cancel = button("Close", self._close)
        self.go = button("Upload", kind="primary")
        self.go.setDefault(True)
        self.go.clicked.connect(self._upload)
        btns.addWidget(self.cancel)
        btns.addWidget(self.go)
        v.addLayout(btns)

        self._suggest(None)
        threading.Thread(target=self._check_channel, daemon=True).start()

    def _suggest(self, seed) -> None:
        s = youtube.suggest(self.item.meta | {"hero": self.item.hero}, self.s["heroes"].get("extra"), seed)
        self.title.setText(self.item.meta.get("title") or s["title"] if seed is None else s["title"])
        self.desc.setPlainText(s["description"])
        self.tags.setText(", ".join(s["tags"]))
        for field in (self.title, self.tags):
            field.setCursorPosition(0)  # show how it starts

    def _check_channel(self) -> None:
        try:
            ch = youtube.connected_channel(interactive=False)
            self._signed_in = bool(ch)
            self.sig.channel.emit(f"Uploading to: {ch}" if ch else
                                  "Not connected yet: you'll sign in to Google in your browser on first upload.")
        except Exception as e:  # noqa: BLE001
            self.sig.channel.emit(f"YouTube not set up: {e}")

    def _upload(self) -> None:
        from . import common
        run = self._run = _Upload()
        common.working += 1  # so CLUTCH isn't quit halfway by accident
        self.go.setEnabled(False)
        self.cancel.setText("Cancel")
        self.bar.setValue(0)
        self.bar.show()
        self.result.setText("Uploading…")
        title, desc = self.title.text().strip(), self.desc.toPlainText()
        tags = [t.strip() for t in self.tags.text().split(",") if t.strip()]
        privacy = self.privacy.currentData()
        sounds = self.sound.sounds()

        def work():
            import tempfile
            from . import editing as E
            with tempfile.TemporaryDirectory(prefix="clutch-", ignore_cleanup_errors=True) as tmp:
                try:
                    path = Path(self.item.path)
                    if sounds is not None:  # upload a copy with only the sounds you ticked
                        path = E.with_sound(path, Path(tmp) / "upload.mp4", sounds)
                    if not self._signed_in:  # in your browser, for as long as that takes: Cancel needn't wait for it
                        youtube.connected_channel(interactive=True)
                    with run.lock:
                        if run.stop.is_set():
                            return
                        run.sending = True
                    self._send(path, title, desc, tags, privacy)
                except Exception as e:  # noqa: BLE001
                    if run.sending or not run.stop.is_set():  # else you've already read that it's cancelled
                        try:
                            self.sig.fail.emit("" if isinstance(e, E.Cancelled) else str(e))
                        except RuntimeError:
                            pass  # CLUTCH is closing

        threading.Thread(target=work, daemon=True).start()

    def _send(self, path: Path, title: str, desc: str, tags: list[str], privacy: str) -> None:
        from .editing import Cancelled
        run = self._run

        def progress(f: float) -> None:
            if run.stop.is_set() and f < 1:  # at 1 it's on YouTube already
                raise Cancelled()
            self.sig.progress.emit(f)
        self.sig.done.emit(youtube.upload(path, title, desc, tags, privacy, progress))

    def _progress(self, f: float) -> None:
        self.bar.setValue(int(f * 100))

    def _show_channel(self, words: str) -> None:
        self.channel.setText(words)

    def _idle(self) -> None:
        from . import common
        if self._run:
            common.working -= 1
            self._run = None
        self.cancel.setText("Close")
        self.cancel.setEnabled(True)

    def _close(self) -> None:
        """Cancel while it uploads, else Close."""
        if not self._run:
            self.reject()
            return
        with self._run.lock:
            self._run.stop.set()
        if self._run.sending:  # it stops after the part that's on its way
            self.cancel.setEnabled(False)
            self.result.setText("Cancelling…")
        else:
            self._fail("")

    def reject(self) -> None:
        if self._run:  # Esc or the window's X
            if not self._run.stop.is_set():
                self.result.setText("Still uploading. Press Cancel to stop it.")
            return
        super().reject()

    def exec(self) -> int:
        try:
            return super().exec()
        finally:
            self.deleteLater()

    def _done(self, url: str) -> None:
        self._idle()
        self.item.meta["youtube_url"] = url
        path, noted = Path(self.item.path), ""
        try:
            if path.exists():  # moved while it was uploading: don't leave a details file with no clip
                write_sidecar(path, {**store.details(path, {}), "youtube_url": url})  # the disk may be newer
            else:
                noted = "<br>The clip was moved meanwhile, so CLUTCH can't mark it as uploaded."
        except OSError:
            noted = "<br>CLUTCH couldn't save the link with the clip, so keep it somewhere."
        QApplication.clipboard().setText(url)
        self.result.setText(f'Uploaded.  <a style="color:{T.ACCENT}" href="{url}">{url}</a>  (link copied){noted}')
        self.go.setText("Done")
        self.go.setEnabled(True)
        self.go.clicked.disconnect()
        self.go.clicked.connect(self.accept)

    def _fail(self, msg: str) -> None:
        """Nothing was uploaded. Without a message: because you cancelled it."""
        self._idle()
        self.bar.hide()
        self.result.setText(f'<span style="color:{T.DANGER}">{escape(msg)}</span>' if msg else
                            "Cancelled. Nothing was uploaded.")
        self.go.setEnabled(True)


def open_url(url: str) -> None:
    QDesktopServices.openUrl(QUrl(url))


def copy_file_to_clipboard(path: Path) -> bool:
    """Puts the file itself on the clipboard: paste straight into Discord, a DM or Explorer. False if another program
    was holding the clipboard."""
    md, url = QMimeData(), QUrl.fromLocalFile(str(path))
    md.setUrls([url])
    cb = QApplication.clipboard()
    cb.setMimeData(md)
    now = cb.mimeData()
    return now is not None and url in now.urls()


def why_not(e: Exception, clip: Path) -> str:
    """Why something couldn't be done with a clip, in words. A file that's gone has its own, not Windows'."""
    if store.drive_there(clip) and not clip.exists():
        return "The clip's file isn't there any more."
    return str(e)


def show_in_folder(path: Path) -> None:
    import subprocess
    subprocess.Popen(["explorer", "/select,", str(path)])


def discord_limit(settings: dict) -> float:
    """The upload limit from Settings, in MB."""
    from .editing import DISCORD_MB
    try:
        mb = float(settings["recorder"].get("discord_mb") or DISCORD_MB)
    except (TypeError, ValueError):
        mb = 0
    return mb if mb > 0 else DISCORD_MB


def _export_dir(item: ClipItem, settings: dict) -> Path:
    d = Path(settings["recorder"].get("export_dir") or Path(item.path).parent)
    d.mkdir(parents=True, exist_ok=True)
    return d


class _ExpSig(QObject):
    progress = Signal(float)
    done = Signal(str)
    fail = Signal(str)
    lead = Signal(float)


class _Job(QDialog):
    """A job on another thread behind a small window with a progress bar and Cancel."""

    def __init__(self, parent, title: str, fn: Callable):
        super().__init__(parent)
        self.setWindowTitle("CLUTCH")
        self.setMinimumWidth(420)
        self.fn, self.result_, self.error = fn, None, None
        self.stop = threading.Event()
        v = QVBoxLayout(self)
        v.setContentsMargins(T.S5, T.S5, T.S5, T.S5)
        v.setSpacing(T.S3)
        self.words = label(title, "section")
        v.addWidget(self.words)
        self.bar = _bar()
        self.bar.show()
        v.addWidget(self.bar)
        self.cancel = button("Cancel", self.reject)
        v.addWidget(self.cancel, 0, Qt.AlignRight)
        self.sig = _ExpSig()
        self.sig.progress.connect(lambda f: self.bar.setValue(int(f * 1000)))
        self.sig.done.connect(lambda _s: self.accept())
        self.thread_ = threading.Thread(target=self._work, daemon=True)

    def _work(self) -> None:
        from .editing import Cancelled

        def progress(f: float) -> None:
            if self.stop.is_set():
                raise Cancelled()
            self.sig.progress.emit(f)
        try:
            self.result_ = self.fn(progress)
        except Exception as e:  # noqa: BLE001 - shown by whoever started it
            self.error = e
        try:
            self.sig.done.emit("")
        except RuntimeError:
            pass

    def reject(self) -> None:
        """Cancel, Esc and the window's X. Closes once the job has really stopped."""
        self.stop.set()
        self.cancel.setEnabled(False)
        self.words.setText("Cancelling…")

    def run(self):
        from . import common
        from .editing import Cancelled
        common.working += 1  # so CLUTCH isn't quit halfway by accident
        try:
            self.thread_.start()
            self.exec()
        finally:
            common.working -= 1
            self.stop.set()
            self.deleteLater()
        if self.error:
            raise self.error
        if self.result_ is None:  # cancelled at the last moment, or CLUTCH is closing
            raise Cancelled()
        return self.result_


_discord_copies: dict[tuple, Path] = {}  # what was already exported in this run


def _paste_copy(path: Path) -> Path:
    """The clipboard only holds where a file is, and Keep moves the clip. So it gets a second name for the same file
    (a hard link: no copying, no extra space). Only the latest is kept. The clip itself if that isn't possible."""
    folder = Path(settings_mod.DATA_DIR) / "tmp" / "copied"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.iterdir():
            try:
                old.unlink()
            except OSError:
                pass  # still being uploaded
        link = folder / path.name
        os.link(path, link)
        return link
    except OSError:  # another drive, or that name is still in use
        return path


def copy_for_discord(win, item: ClipItem, trim: tuple[float, float | None] | None = None) -> bool:
    """Put a file on the clipboard that Discord takes as it is. The clip itself if it's whole, small enough and
    plays everywhere; otherwise a smaller copy is made first (which can be cancelled). trim: Player.trim_seconds().
    Says what was copied. True if something was."""
    from . import editing as E
    src, limit = Path(item.path), discord_limit(win.s)
    a, b = trim or (0.0, None)
    whole = not a and b is None
    sounds = usual_sound(item.meta.get("audio_tracks"))
    try:
        st = src.stat()
        fits = st.st_size <= limit * 1e6
        if whole and fits and sounds is None and E.plays_anywhere(src, E.probe(src)):
            out, what = _paste_copy(src), "The whole clip"
        else:
            key = (str(src), st.st_mtime_ns, st.st_size, a, b, limit)
            out = _discord_copies.get(key)
            if not out or not out.exists():
                out = _discord_copies[key] = _Job(
                    win, f"Making a copy under {limit:g} MB for Discord…",
                    lambda progress: _discord_file(item, win.s, a, b, limit, sounds, progress)).run()
            what = (f"A smaller copy of the whole clip" if not fits else "A copy of the whole clip that Discord can play"
                    ) if whole else "The trimmed part" + (f", {b - a:.1f} s" if b is not None else "")
        size = E.file_mb(out)
        if not copy_file_to_clipboard(out):
            raise OSError("Another program is using the clipboard. Try again.")
    except E.Cancelled:
        return False
    except (E.EditError, OSError) as e:
        gone = isinstance(e, FileNotFoundError)
        QMessageBox.warning(win, "Couldn't copy clip", "The clip's file isn't there any more." if gone else str(e))
        return False
    win.toast.pop("Copied for Discord", f"{what}, {max(size, 0.1):.1f} MB. Paste it with Ctrl+V.", T.GOOD, 3000)
    return True


def _discord_file(item: ClipItem, settings: dict, a: float, b: float | None, limit: float,
                  sounds: list | None, progress) -> Path:
    from . import editing as E
    dst = E.unique_path(_export_dir(item, settings) / f"{Path(item.path).stem} [discord].mp4")
    try:
        return E.export_discord(Path(item.path), dst, a, b, limit, progress, sounds)
    except BaseException:
        _remove(dst)
        raise


def _remove(unfinished: Path) -> None:
    try:
        unfinished.unlink(missing_ok=True)
    except OSError:
        pass


def _bar() -> QProgressBar:
    b = QProgressBar()
    b.setRange(0, 1000)
    b.setTextVisible(False)
    b.setFixedHeight(8)
    b.hide()
    return b


EXPORTS = [
    # key, title, what it's for ({mb} = the Discord limit from Settings)
    ("trim", "Trimmed clip", "Just the part you picked, in full quality."),
    ("instant", "Trimmed clip, instant", "Checking how close it can start…"),
    ("discord", "Discord", "Under {mb:g} MB, so it uploads without a problem."),
    ("crop", "Shorts / TikTok", "Vertical, centered on your crosshair."),
    ("fit", "Shorts, full frame", "Vertical, the whole screen over a blurred background."),
]


class _Choice(QFrame):
    """One export option: a title, a line about it, and all of it can be clicked."""

    def __init__(self, title: str, text: str):
        super().__init__()
        self.setObjectName("card")
        v = QVBoxLayout(self)
        v.setContentsMargins(T.S3, T.S2, T.S3, T.S2)
        v.setSpacing(0)
        self.radio = QRadioButton(title)
        self.radio.setFont(T.Fonts.role("section"))
        self.text = label(text, "caption", T.TEXT_2, wrap=True)
        self.text.setContentsMargins(32, 0, 0, 2)
        v.addWidget(self.radio)
        v.addWidget(self.text)

    def mouseReleaseEvent(self, e) -> None:
        if self.radio.isEnabled() and self.rect().contains(e.position().toPoint()):
            self.radio.setChecked(True)

    def allow(self, on: bool, text: str) -> None:
        self.radio.setEnabled(on)
        self.text.setText(text)


class ExportDialog(QDialog):
    """Export a new file from a clip (or its trimmed part). The original is never changed."""
    MAX_LEAD = 2.5  # s: an instant trim that starts earlier than this isn't offered

    def __init__(self, item: ClipItem, settings: dict, span: tuple[float, float | None] = (0.0, None),
                 parent=None, preset: str = "discord"):
        super().__init__(parent)
        self.item, self.s, self.span = item, settings, span
        self.out: Path | None = None
        self._busy, self._stop, self._lead = False, threading.Event(), 0.0
        self.setWindowTitle("Export clip")
        self.setMinimumWidth(520)
        v = QVBoxLayout(self)
        v.setContentsMargins(T.S5, T.S5, T.S5, T.S5)
        v.setSpacing(T.S2)
        v.addWidget(label("EXPORT", "title"))
        a, b = span
        cut = a > 0 or b is not None
        what = f"{b - a:.1f} s, from {a:.1f} to {b:.1f}" if b is not None else f"From {a:.1f} s" if cut else "The whole clip"
        v.addWidget(Elided(item.title, "strong"))
        v.addWidget(label(f"{what}. Makes a new file; the original stays as it is.", "body", T.TEXT_2, wrap=True))
        v.addSpacing(T.S1)
        self.group = QButtonGroup(self)
        self.choices: dict[str, _Choice] = {}
        for key, title, sub in EXPORTS:
            if key == "instant" and not cut:
                continue
            c = self.choices[key] = _Choice(title, sub.format(mb=discord_limit(settings)))
            c.radio.setProperty("key", key)
            self.group.addButton(c.radio)
            v.addWidget(c)
        if not cut:
            self.choices["trim"].allow(False, "Set a start or an end on the timeline first.")
        pick = self.choices.get(preset)
        (pick if pick and pick.radio.isEnabled() else self.choices["discord"]).radio.setChecked(True)
        self.sound = SoundPicker(item.meta.get("audio_tracks"), settings["recorder"].get("export_sounds"), "Sound")
        if self.sound.boxes:
            v.addSpacing(T.S1)
        v.addWidget(self.sound)
        self.bar = _bar()
        v.addWidget(self.bar)
        self.status = label("", "body", T.TEXT_2, wrap=True)
        self.status.setTextFormat(Qt.PlainText)
        v.addWidget(self.status)
        row = QHBoxLayout()
        row.setSpacing(T.S2)
        self.copy_btn = button("Copy file", self._copy, icon="copy", tip="Then paste into Discord with Ctrl+V")
        self.folder_btn = button("Show in folder", lambda: self.out and show_in_folder(self.out), icon="folder")
        for b_ in (self.copy_btn, self.folder_btn):
            b_.hide()
            row.addWidget(b_)
        row.addStretch()
        self.close_btn = button("Close", self._close)
        self.go = button("Export", self._start, "primary")
        self.go.setDefault(True)
        row.addWidget(self.close_btn)
        row.addWidget(self.go)
        v.addLayout(row)
        self.sig = _ExpSig()
        self.sig.progress.connect(lambda f: self.bar.setValue(int(f * 1000)))
        self.sig.done.connect(self._done)
        self.sig.fail.connect(self._fail)
        self.sig.lead.connect(self._set_lead)
        self.group.checkedButton().setFocus()
        if cut:
            self.choices["instant"].radio.setEnabled(False)
            threading.Thread(target=self._find_lead, daemon=True).start()

    def _find_lead(self) -> None:
        from . import editing as E
        try:
            secs = E.lead_in(Path(self.item.path), self.span[0])
        except (E.EditError, OSError):
            secs = -1.0
        try:
            self.sig.lead.emit(secs)
        except RuntimeError:
            pass

    def _set_lead(self, secs: float) -> None:
        self._lead = secs
        early = f"{secs:.1f} s early" if secs >= 0.05 else ""
        ok = 0 <= secs <= self.MAX_LEAD
        self.choices["instant"].allow(ok, "Not possible for this clip." if secs < 0 else
                                      f"Not for this trim: it would start {early}." if not ok else
                                      "Done at once, with the picture untouched. "
                                      + (f"Starts {early}." if early else "Starts where you picked."))

    def _key(self) -> str:
        b = self.group.checkedButton()
        return b.property("key") if b else "discord"

    def _start(self) -> None:
        if self._busy:
            return
        from . import common
        from . import editing as E
        key, (start, end), sounds, src = self._key(), self.span, self.sound.sounds(), Path(self.item.path)
        suffix = {"trim": "trim", "instant": "trim", "discord": "discord", "crop": "shorts", "fit": "shorts-full"}[key]
        self._remember_sounds()
        self._busy = True
        self._stop.clear()
        self.go.setEnabled(False)
        self.close_btn.setText("Cancel")
        self.bar.show()
        self.bar.setValue(0)
        self.status.setText("Exporting…")
        common.working += 1

        def progress(f: float) -> None:
            if self._stop.is_set():
                raise E.Cancelled()
            self.sig.progress.emit(f)

        def work():
            dst = None
            try:
                dst = E.unique_path(_export_dir(self.item, self.s) / f"{src.stem} [{suffix}].mp4")
                if key == "trim":
                    E.export_trim(src, dst, start, end, progress, sounds)
                elif key == "instant":
                    E.export_trim_instant(src, dst, start, end, progress, sounds)
                elif key == "discord":
                    E.export_discord(src, dst, start, end, discord_limit(self.s), progress, sounds)
                else:
                    E.export_vertical(src, dst, start, end, mode=key, progress=progress, sounds=sounds)
                self.sig.done.emit(str(dst))
            except Exception as e:  # noqa: BLE001
                if dst:
                    _remove(dst)
                self.sig.fail.emit(str(e))
        threading.Thread(target=work, daemon=True).start()

    def _remember_sounds(self) -> None:
        names = self.sound.names()
        if (self.sound.boxes and self.sound.sounds() != []  # "no sound at all" is a one-off
                and names != self.s["recorder"].get("export_sounds")):
            self.s["recorder"]["export_sounds"] = names
            try:
                raw = self.parent().raw_settings() if hasattr(self.parent(), "raw_settings") else None
                if raw:
                    raw["recorder"]["export_sounds"] = names
                    settings_mod.save_settings(raw)
            except OSError:
                pass  # only forgotten after a restart

    def _idle(self) -> None:
        from . import common
        common.working -= 1
        self._busy = False
        self.go.setEnabled(True)
        self.close_btn.setEnabled(True)
        self.close_btn.setText("Close")

    def _done(self, path: str) -> None:
        from .editing import file_mb
        self._idle()
        self.out = Path(path)
        self.bar.setValue(1000)
        self.status.setText(f"Done: {self.out.name} ({file_mb(self.out):.1f} MB)")
        self.go.setText("Export another")
        self.copy_btn.show()
        self.folder_btn.show()

    def _fail(self, msg: str) -> None:
        self._idle()
        self.bar.hide()
        self.status.setText(msg)

    def _copy(self) -> None:
        if self.out:
            ok = copy_file_to_clipboard(self.out)
            self.status.setText(f"Copied {self.out.name}. Paste it into Discord with Ctrl+V." if ok else
                                "Another program is using the clipboard. Try again.")

    def _close(self) -> None:
        if self._busy:
            self._stop.set()
            self.close_btn.setEnabled(False)
            self.status.setText("Cancelling…")
        else:
            self.reject()

    def reject(self) -> None:
        if self._busy:  # Esc or the window's X
            self.status.setText("Still exporting. Press Cancel to stop it.")
            return
        super().reject()

    def exec(self) -> int:
        try:
            return super().exec()
        finally:
            self.deleteLater()
