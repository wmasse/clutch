"""Reusable UI pieces: clip cards, video player, thumbnail hub, YouTube upload dialog."""
from __future__ import annotations

import random
import threading
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QProgressBar, QPushButton, QSlider, QVBoxLayout, QWidget)

from . import theme as T
from . import youtube
from .heroes import ROLE_COLORS, all_heroes, role_of
from .recorder import write_sidecar
from .store import ClipItem, make_thumb_async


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


def fmt_ms(ms: int) -> str:
    s = max(0, ms) // 1000
    return f"{s // 60}:{s % 60:02d}"


class ThumbHub(QObject):
    """Generates thumbnails off the UI thread; pauses entirely while you're in game."""
    ready = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.waiting: dict[str, list[Callable[[str], None]]] = {}
        self.deferred: list[str] = []
        self.paused = False
        self.ready.connect(self._deliver)

    def request(self, video: Path, cb: Callable[[str], None]) -> None:
        key = str(video)
        self.waiting.setdefault(key, []).append(cb)
        if len(self.waiting[key]) > 1:
            return
        if self.paused:
            self.deferred.append(key)
        else:
            make_thumb_async(Path(key), self.ready.emit)

    def _deliver(self, video: str, thumb: str) -> None:
        for cb in self.waiting.pop(video, []):
            try:
                cb(thumb)
            except RuntimeError:  # card was deleted meanwhile
                pass

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        if not paused:
            pending, self.deferred = self.deferred, []
            for k in pending:
                make_thumb_async(Path(k), self.ready.emit)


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
        bits = [f"{hs} lethal HS"] if hs else []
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


class Timeline(QWidget):
    """Seek bar that also shows kill markers and a trim range (drag the orange handles, or press I / O).
    Mimics the bits of QSlider the player uses: setRange, setValue, isSliderDown, sliderMoved."""
    sliderMoved = Signal(int)
    trimChanged = Signal()
    H_PAD = 8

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
        self.value = v
        self.update()

    def isSliderDown(self) -> bool:
        return self._drag == "seek"

    def set_markers(self, markers: list[tuple[int, bool]]) -> None:
        self.markers = markers
        self.update()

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

    def paintEvent(self, _e) -> None:
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QColor, QPainter, QPolygonF
        from PySide6.QtCore import QPointF
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cy = self.height() / 2
        x0, x1 = self._x(0), self._x(self.max)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(T.RAISED))
        p.drawRoundedRect(QRectF(x0, cy - 3, x1 - x0, 6), 3, 3)
        tin, tout = self.trim_range()
        if self.has_trim():  # dim what gets cut
            p.setBrush(QColor(0, 0, 0, 120))
            p.drawRect(QRectF(x0, cy - 9, self._x(tin) - x0, 18))
            p.drawRect(QRectF(self._x(tout), cy - 9, x1 - self._x(tout), 18))
            p.setBrush(QColor(T.ACCENT).darker(160))
            p.drawRect(QRectF(self._x(tin), cy - 3, self._x(tout) - self._x(tin), 6))
        p.setBrush(QColor(T.ACCENT_2))
        p.drawRoundedRect(QRectF(x0, cy - 3, max(0.0, self._x(self.value) - x0), 6), 3, 3)
        for ms, hs in self.markers:  # kill markers: diamond, red for headshots
            x = self._x(ms)
            p.setBrush(QColor(T.DANGER if hs else "#FFFFFF"))
            p.drawPolygon(QPolygonF([QPointF(x, cy - 11), QPointF(x + 4, cy - 7), QPointF(x, cy - 3),
                                     QPointF(x - 4, cy - 7)]))
        if self.has_trim():
            p.setBrush(QColor(T.ACCENT))
            for ms in (tin, tout):
                p.drawRoundedRect(QRectF(self._x(ms) - 3, cy - 11, 6, 22), 2, 2)
        p.setBrush(QColor(T.TEXT))
        p.drawEllipse(QPointF(self._x(self.value), cy), 6, 6)

    def mousePressEvent(self, e) -> None:
        x = e.position().x()
        if self.has_trim():
            tin, tout = self.trim_range()
            if abs(x - self._x(tin)) < 7:
                self._drag = "in"
                return
            if abs(x - self._x(tout)) < 7:
                self._drag = "out"
                return
        self._drag = "seek"
        self.value = self._ms(x)
        self.sliderMoved.emit(self.value)
        self.update()

    def mouseMoveEvent(self, e) -> None:
        if not self._drag:
            return
        ms = self._ms(e.position().x())
        tin, tout = self.trim_range()
        if self._drag == "in":
            self.set_trim(min(ms, tout - 300), self.trim_out if self.trim_out is not None else self.max)
        elif self._drag == "out":
            self.set_trim(self.trim_in or 0, max(ms, tin + 300))
        else:
            self.value = ms
            self.sliderMoved.emit(ms)
            self.update()

    def mouseReleaseEvent(self, _e) -> None:
        self._drag = None


class Player(QWidget):
    def __init__(self, fullscreen: Callable[[], None] | None = None):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        self.video = QVideoWidget()
        self.video.setMinimumHeight(300)
        self.video.setStyleSheet("background:#000; border-radius:10px;")
        v.addWidget(self.video, 1)

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.6)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video)
        self.player.setLoops(-1)  # loop forever while you decide

        bar = QHBoxLayout()
        self.play_btn = QPushButton("❚❚")
        self.play_btn.setObjectName("ghost")
        self.play_btn.setFixedWidth(44)
        self.play_btn.clicked.connect(self.toggle)
        self.slider = Timeline()
        self.slider.sliderMoved.connect(self.player.setPosition)
        self._pending_markers: list[tuple[float, bool]] = []
        self._pending_trim: tuple[float, float | None] | None = None
        self.start_at_action = True
        self._start = self._last = 0  # ms: where playback starts, and where it was a moment ago
        self.time = lbl("0:00 / 0:00", "muted")
        self.speed = QComboBox()
        self.speed.addItems(["0.25x", "0.5x", "1x", "1.5x"])
        self.speed.setCurrentText("1x")
        self.speed.currentTextChanged.connect(lambda t: self.player.setPlaybackRate(float(t[:-1])))
        self.vol = QSlider(Qt.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.setValue(60)
        self.vol.setFixedWidth(70)
        self.speed.setFixedWidth(64)
        self.vol.valueChanged.connect(lambda x: self.audio.setVolume(x / 100))
        self.sound = QComboBox()  # only for clips recorded with separate sounds
        self.sound.setToolTip("Which sound to listen to. Export lets you save it that way.")
        self.sound.setFocusPolicy(Qt.NoFocus)
        self.sound.currentIndexChanged.connect(self._pick_sound)
        self.sound.hide()
        for w in (self.play_btn, self.slider, self.time, self.speed, self.sound, lbl("🔊", "muted"), self.vol):
            bar.addWidget(w, 1 if w is self.slider else 0)
        if fullscreen:
            fs = QPushButton("⛶")
            fs.setObjectName("ghost")
            fs.setFixedWidth(44)
            fs.setToolTip("Full screen (F)")
            fs.clicked.connect(lambda *_: fullscreen())
            bar.addWidget(fs)
        self.player.tracksChanged.connect(self._pick_sound)
        v.addLayout(bar)

        self.player.positionChanged.connect(self._pos)
        self.player.durationChanged.connect(self._duration)
        self.player.playbackStateChanged.connect(
            lambda s: self.play_btn.setText("❚❚" if s == QMediaPlayer.PlaybackState.PlayingState else "▶"))

    def _duration(self, d: int) -> None:
        self.slider.setRange(0, d)
        # markers are stored as seconds before the end of the clip (when OBS saved it)
        self.slider.set_markers([(int(d + off * 1000), hs) for off, hs in self._pending_markers
                                 if 0 <= d + off * 1000 <= d])
        if d <= 0:
            return
        if self._pending_trim:
            (a, b), self._pending_trim = self._pending_trim, None
            self.slider.set_trim(int(a * 1000), d if b is None else min(d, int(b * 1000)))
        if self.start_at_action and self.slider.markers:  # skip the walk to the fight
            self._start = max(0, min(ms for ms, _ in self.slider.markers) - 3000)
            if self._start:
                self.player.setPosition(self._start)

    def _pos(self, p: int) -> None:
        if not self.slider.isSliderDown():
            self.slider.setValue(p)
        if self.slider.has_trim():  # loop inside the trim range while you preview it
            tin, tout = self.slider.trim_range()
            if p >= tout or p < tin - 250:
                self.player.setPosition(tin)
        elif self._start and p < 400 and self._last > self.player.duration() - 600:
            self.player.setPosition(self._start)  # it looped
        self._last = p
        self.time.setText(f"{fmt_ms(p)} / {fmt_ms(self.player.duration())}")

    def load(self, path: Path, autoplay: bool = True, markers: list | None = None,
             sounds: list[str] | None = None, trim: tuple[float, float | None] | None = None) -> None:
        from .recorder import AUDIO_NAMES
        self._pending_trim, self._start, self._last = trim, 0, 0
        self._pending_markers = [(float(m.get("t_from_end", 0)), bool(m.get("hs"))) for m in (markers or [])]
        self.slider.set_markers([])
        self.slider.set_trim(None, None)
        self.slider.setRange(0, 0)  # until this clip's own length is known
        self.sound.blockSignals(True)
        self.sound.clear()
        self.sound.addItems([AUDIO_NAMES.get(k, k) for k in sounds or []])
        self.sound.blockSignals(False)
        self.sound.setVisible(len(sounds or []) > 1)
        self.player.setSource(QUrl.fromLocalFile(str(path)))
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
        self.slider.set_trim(min(self.player.position(), tout - 300), self.slider.trim_out)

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
        self.player.stop()
        self.player.setSource(QUrl())

    def toggle(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def seek(self, delta_ms: int) -> None:
        self.player.setPosition(max(0, self.player.position() + delta_ms))


class TrimRow(QHBoxLayout):
    """TRIM  Start  End  Clear  <what's kept>  Export: used in Review and for saved clips."""

    def __init__(self, player: Player, export: Callable[[], None]):
        super().__init__()
        self.player = player
        self.setSpacing(8)
        self.addWidget(lbl("TRIM", "h2"))
        for text, tip, fn in (("Start · I", "Trim start: cut everything before this moment (I)", player.mark_in),
                              ("End · O", "Trim end: cut everything after this moment (O)", player.mark_out),
                              ("Clear", "Use the whole clip again (Esc)", player.clear_trim)):
            self._button(text, tip, fn)
        self.label = lbl("Whole clip", "muted")
        self.label.setMinimumWidth(10)  # may shorten in a narrow window; the buttons never do
        self.addSpacing(6)
        self.addWidget(self.label, 1)
        self._button("Export · E", "Discord-size, Shorts/TikTok vertical, one sound only, or a trimmed copy", export)
        player.slider.trimChanged.connect(self._changed)

    def _button(self, text: str, tip: str, fn) -> None:
        b = QPushButton(text)
        b.setObjectName("ghost")
        b.setToolTip(tip)
        b.setFocusPolicy(Qt.NoFocus)
        b.clicked.connect(lambda *_: fn())
        self.addWidget(b)

    def _changed(self) -> None:
        a, b = self.player.trim_seconds()
        if b is None:
            self.label.setText("Whole clip")
            self.label.setToolTip("")
        else:
            self.label.setText(f"{a:.1f}–{b:.1f}s")
            self.label.setToolTip(f"Keeps {b - a:.1f}s, from {a:.1f}s to {b:.1f}s")


class SoundPicker(QWidget):
    """Tick which sounds go into an export. Hidden for clips recorded with one combined sound."""

    def __init__(self, tracks: list[str] | None):
        super().__init__()
        from PySide6.QtWidgets import QCheckBox
        from .recorder import AUDIO_NAMES
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(14)
        self.boxes: list[tuple[int, QCheckBox]] = []
        for i, key in enumerate(tracks or []):
            if key == "all":
                continue
            c = QCheckBox(AUDIO_NAMES.get(key, key))
            c.setChecked(True)
            self.boxes.append((i, c))
            h.addWidget(c)
        h.addStretch()
        if not self.boxes:
            self.hide()

    def sounds(self) -> list[int] | None:
        """None = everything (the full mix), otherwise the ticked audio tracks."""
        on = [i for i, c in self.boxes if c.isChecked()]
        return None if len(on) == len(self.boxes) else on


class _UpSig(QObject):
    progress = Signal(float)
    done = Signal(str)
    fail = Signal(str)
    channel = Signal(str)


class UploadDialog(QDialog):
    """Pre-filled title/description/tags, privacy picker, progress, link at the end."""

    def __init__(self, item: ClipItem, settings: dict, parent=None):
        super().__init__(parent)
        self.item, self.s = item, settings
        self.setWindowTitle("Upload to YouTube")
        self.setMinimumWidth(560)
        self.setStyleSheet(f"QDialog {{ background:{T.BG}; }}")
        self.sig = _UpSig()
        self.sig.progress.connect(lambda f: self.bar.setValue(int(f * 100)))
        self.sig.done.connect(self._done)
        self.sig.fail.connect(self._fail)
        self.sig.channel.connect(lambda c: self.channel.setText(c))

        v = QVBoxLayout(self)
        v.setContentsMargins(24, 20, 24, 20)
        v.setSpacing(12)
        v.addWidget(lbl("UPLOAD TO YOUTUBE", "h1"))
        self.channel = lbl("Checking your channel…", "muted")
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
        self.desc.setStyleSheet(f"background:{T.RAISED}; border:1px solid {T.LINE}; border-radius:6px; padding:6px;")
        form.addRow("Description", self.desc)
        self.tags = QLineEdit()
        form.addRow("Tags", self.tags)
        self.privacy = QComboBox()
        self.privacy.addItems(["private", "unlisted", "public"])
        form.addRow("Visibility", self.privacy)
        self.sound = SoundPicker(item.meta.get("audio_tracks"))
        if self.sound.boxes:
            form.addRow("Sound", self.sound)
        v.addLayout(form)

        reroll = QPushButton("↻  New suggestion")
        reroll.setObjectName("ghost")
        reroll.clicked.connect(lambda: self._suggest(random.randint(0, 1 << 30)))
        v.addWidget(reroll, 0, Qt.AlignLeft)

        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.bar.setStyleSheet(f"QProgressBar {{ background:{T.LINE}; border:none; border-radius:3px; }}"
                               f"QProgressBar::chunk {{ background:{T.ACCENT}; border-radius:3px; }}")
        self.bar.hide()
        v.addWidget(self.bar)
        self.result = lbl("", "muted")
        self.result.setOpenExternalLinks(True)
        self.result.setTextInteractionFlags(Qt.TextBrowserInteraction)
        v.addWidget(self.result)

        btns = QHBoxLayout()
        btns.addStretch()
        self.cancel = T.SlantButton("Close", T.MUTED, filled=False)
        self.cancel.clicked.connect(self.reject)
        self.go = T.SlantButton("Upload", "#FF3B3B")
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

    def _check_channel(self) -> None:
        try:
            ch = youtube.connected_channel(interactive=False)
            self.sig.channel.emit(f"Uploading to: {ch}" if ch else
                                  "Not connected yet: you'll sign in to Google in your browser on first upload.")
        except Exception as e:  # noqa: BLE001
            self.sig.channel.emit(f"YouTube not set up: {e}")

    def _upload(self) -> None:
        self.go.setEnabled(False)
        self.bar.show()
        self.result.setText("Uploading…")
        title, desc = self.title.text().strip(), self.desc.toPlainText()
        tags = [t.strip() for t in self.tags.text().split(",") if t.strip()]
        privacy = self.privacy.currentText()
        sounds = self.sound.sounds()

        def work():
            import tempfile
            from . import editing as E
            with tempfile.TemporaryDirectory(prefix="clutch-", ignore_cleanup_errors=True) as tmp:
                try:
                    path = Path(self.item.path)
                    if sounds is not None:  # upload a copy with only the sounds you ticked
                        path = E.with_sound(path, Path(tmp) / "upload.mp4", sounds)
                    self._send(path, title, desc, tags, privacy)
                except Exception as e:  # noqa: BLE001
                    self.sig.fail.emit(str(e))

        threading.Thread(target=work, daemon=True).start()

    def _send(self, path: Path, title: str, desc: str, tags: list[str], privacy: str) -> None:
        self.sig.done.emit(youtube.upload(path, title, desc, tags, privacy, self.sig.progress.emit))

    def _done(self, url: str) -> None:
        self.item.meta["youtube_url"] = url
        try:
            write_sidecar(self.item.path, self.item.meta)
        except OSError:
            pass
        QApplication.clipboard().setText(url)
        self.result.setText(f'Uploaded ✔  <a style="color:{T.ACCENT}" href="{url}">{url}</a>  (link copied)')
        self.go.setText("Done")
        self.go.setEnabled(True)
        self.go.clicked.disconnect()
        self.go.clicked.connect(self.accept)

    def _fail(self, msg: str) -> None:
        self.bar.hide()
        self.result.setText(f'<span style="color:{T.DANGER}">{msg}</span>')
        self.go.setEnabled(True)


def open_url(url: str) -> None:
    QDesktopServices.openUrl(QUrl(url))


def copy_file_to_clipboard(path: Path) -> None:
    """Puts the file itself on the clipboard: paste straight into Discord, a DM or Explorer."""
    from PySide6.QtCore import QMimeData
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(str(path))])
    QApplication.clipboard().setMimeData(md)


def show_in_folder(path: Path) -> None:
    import subprocess
    subprocess.Popen(["explorer", "/select,", str(path)])


class _ExpSig(QObject):
    progress = Signal(float)
    done = Signal(str)
    fail = Signal(str)


EXPORTS = [
    # key, title, what it's for
    ("trim", "TRIMMED CLIP", "Full quality, just the part you picked."),
    ("discord", "DISCORD", "Under 10 MB so it uploads without Nitro."),
    ("crop", "SHORTS / TIKTOK", "Vertical 9:16, centred on your crosshair."),
    ("fit", "SHORTS · FULL FRAME", "Vertical, whole screen over a blurred backdrop."),
]


class ExportDialog(QDialog):
    """Export a new file from a clip (or its trimmed part). The original is never changed."""

    def __init__(self, item: ClipItem, settings: dict, span: tuple[float, float | None] = (0.0, None),
                 parent=None, preset: str = "discord"):
        super().__init__(parent)
        from PySide6.QtWidgets import QButtonGroup, QRadioButton
        self.item, self.s, self.span = item, settings, span
        self.out: Path | None = None
        self.setWindowTitle("Export clip")
        self.setMinimumWidth(520)
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 22, 24, 22)
        v.setSpacing(12)
        v.addWidget(lbl("EXPORT", "h1"))
        a, b = span
        what = "the whole clip" if b is None and a == 0 else f"{a:.1f}s to {b:.1f}s" if b else f"from {a:.1f}s"
        v.addWidget(lbl(f"{item.title}  ·  {what}. Makes a new file; the original stays as it is.", "muted"))
        self.group = QButtonGroup(self)
        for key, title, sub in EXPORTS:
            rb = QRadioButton(f"{title}    {sub}")
            rb.setProperty("key", key)
            rb.setMinimumHeight(30)
            self.group.addButton(rb)
            v.addWidget(rb)
            if key == preset:
                rb.setChecked(True)
        self.sound = SoundPicker(item.meta.get("audio_tracks"))
        if self.sound.boxes:
            v.addWidget(lbl("SOUND", "h2"))
        v.addWidget(self.sound)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        self.bar.hide()
        v.addWidget(self.bar)
        self.status = lbl("", "muted")
        self.status.setWordWrap(True)
        v.addWidget(self.status)
        row = QHBoxLayout()
        self.copy_btn = QPushButton("Copy file")
        self.copy_btn.setToolTip("Then paste into Discord with Ctrl+V")
        self.folder_btn = QPushButton("Show in folder")
        for b_ in (self.copy_btn, self.folder_btn):
            b_.setObjectName("ghost")
            b_.hide()
            row.addWidget(b_)
        row.addStretch()
        self.close_btn = QPushButton("Close")
        self.close_btn.setObjectName("ghost")
        self.close_btn.clicked.connect(self.reject)
        self.go = QPushButton("Export")
        self.go.setObjectName("primary")
        self.go.clicked.connect(self._start)
        row.addWidget(self.close_btn)
        row.addWidget(self.go)
        v.addLayout(row)
        self.copy_btn.clicked.connect(self._copy)
        self.folder_btn.clicked.connect(lambda: self.out and show_in_folder(self.out))
        self.sig = _ExpSig()
        self.sig.progress.connect(lambda f: self.bar.setValue(int(f * 1000)))
        self.sig.done.connect(self._done)
        self.sig.fail.connect(self._fail)
        self._busy = False

    def _key(self) -> str:
        b = self.group.checkedButton()
        return b.property("key") if b else "discord"

    def _start(self) -> None:
        from . import editing as E
        key = self._key()
        out_dir = Path(self.s["recorder"].get("export_dir") or Path(self.item.path).parent)
        out_dir.mkdir(parents=True, exist_ok=True)
        suffix = {"trim": "trim", "discord": "discord", "crop": "shorts", "fit": "shorts-full"}[key]
        dst = E.unique_path(out_dir / f"{Path(self.item.path).stem} [{suffix}].mp4")
        start, end = self.span
        sounds = self.sound.sounds()
        self._busy = True
        self.go.setEnabled(False)
        self.bar.show()
        self.bar.setValue(0)
        self.status.setText("Exporting…")
        src = Path(self.item.path)

        def work():
            try:
                if key == "trim":
                    E.export_trim(src, dst, start, end, self.sig.progress.emit, sounds)
                elif key == "discord":
                    E.export_discord(src, dst, start, end, progress=self.sig.progress.emit, sounds=sounds)
                else:
                    E.export_vertical(src, dst, start, end, mode=key, progress=self.sig.progress.emit,
                                      sounds=sounds)
                self.sig.done.emit(str(dst))
            except Exception as e:  # noqa: BLE001
                if dst.exists():
                    try:
                        dst.unlink()
                    except OSError:
                        pass
                self.sig.fail.emit(str(e))
        threading.Thread(target=work, daemon=True).start()

    def _done(self, path: str) -> None:
        from .editing import file_mb
        self._busy = False
        self.out = Path(path)
        self.bar.setValue(1000)
        self.status.setText(f"Done: {self.out.name}  ({file_mb(self.out):.1f} MB)")
        self.go.setText("Export another")
        self.go.setEnabled(True)
        self.copy_btn.show()
        self.folder_btn.show()

    def _fail(self, msg: str) -> None:
        self._busy = False
        self.bar.hide()
        self.status.setText(msg)
        self.go.setEnabled(True)

    def _copy(self) -> None:
        if self.out:
            copy_file_to_clipboard(self.out)
            self.status.setText(f"Copied {self.out.name}. Paste it into Discord with Ctrl+V.")

    def reject(self) -> None:
        if self._busy:
            self.status.setText("Still exporting: it'll finish in a moment.")
            return
        super().reject()
