"""Icons drawn from the symbol font that comes with Windows 10 and 11, so there are no image files to ship.

If the font is missing an icon is simply empty: every button keeps its words."""
from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontInfo, QGuiApplication, QIcon, QPainter, QPixmap

from . import settings
from . import theme as T

GLYPHS = {
    "review": 0xE7C4, "library": 0xE8F1, "montage": 0xE8B2, "stats": 0xE9D2, "settings": 0xE713,
    "play": 0xE768, "pause": 0xE769, "volume": 0xE767, "mute": 0xE74F, "fullscreen": 0xE740,
    "search": 0xE721, "folder": 0xE8B7, "upload": 0xE898, "copy": 0xE8C8, "delete": 0xE74D, "edit": 0xE70F,
    "tick": 0xE73E, "close": 0xE711, "back": 0xE72B, "forward": 0xE72A, "undo": 0xE7A7, "refresh": 0xE72C,
    "chevron-down": 0xE70D, "chevron-up": 0xE70E, "chevron-right": 0xE76C, "star": 0xE734, "star-filled": 0xE735, "more": 0xE712,
    "add": 0xE710, "warning": 0xE7BA, "info": 0xE946, "error": 0xE783, "music": 0xE8D6, "video": 0xE714,
    "record": 0xE7C8, "matches": 0xE7FC, "camera": 0xE722, "cut": 0xE8C6, "keyboard": 0xE765, "clock": 0xE823, "lock": 0xE72E,
    "rank": 0xEA18, "coach": 0xE7BE, "place": 0xE81D, "folders": 0xF12B,
}
_family: str | None = None  # "" = this PC has no symbol font
_icons: dict[tuple, QIcon] = {}


def family() -> str:
    global _family
    if _family is None:
        have = QFontDatabase.families()
        _family = next((f for f in ("Segoe Fluent Icons", "Segoe MDL2 Assets")
                        if f in have and QFontInfo(QFont(f)).family() == f), "")
    return _family


def pixmap(name: str, color: str = T.TEXT, px: int = 16, dpr: float = 1.0, gap: int = 0) -> QPixmap:
    """One icon as a picture px wide on screen; dpr is the screen's scaling. For painting by hand. gap adds that much
    empty space at its right."""
    n = max(1, round(px * dpr))
    pm = QPixmap(n + round(gap * dpr), n)
    pm.fill(Qt.transparent)
    if family():
        f = QFont(family())
        f.setPixelSize(n)
        p = QPainter(pm)
        p.setRenderHint(QPainter.TextAntialiasing)
        p.setFont(f)
        p.setPen(QColor(color))
        p.drawText(0, 0, n, n, Qt.AlignCenter, chr(GLYPHS[name]))
        p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def _flat(pm: QPixmap) -> QPixmap:
    pm.setDevicePixelRatio(1)  # QIcon chooses by real pixels
    return pm


def icon(name: str, color: str = T.TEXT, px: int = 16, gap: int = 0) -> QIcon:
    """An icon for a button, sharp at every display scaling and grey when the button is disabled. Set the button's
    iconSize to (px + gap, px)."""
    key = (name, color, px, gap)
    if key not in _icons:
        out = QIcon()
        if family():
            for k in (1, 1.25, 1.5, 2, 3):
                out.addPixmap(_flat(pixmap(name, color, px, k, gap)))
                out.addPixmap(_flat(pixmap(name, T.DISABLED, px, k, gap)), QIcon.Disabled)
        _icons[key] = out
    return _icons[key]


# ---- pictures the stylesheet needs (it can only take them from files)
_QSS = {"tick": ("tick", T.BG, 14), "down": ("chevron-down", T.TEXT_2, 10), "up": ("chevron-up", T.TEXT_2, 8),
        "spin": ("chevron-down", T.TEXT_2, 8), "check": ("tick", T.ACCENT, 12), "more": ("chevron-right", T.TEXT_2, 10)}


def qss_images() -> dict[str, str]:
    """{"tick", "down", "up", "spin", "check", "more": path}, made once in DATA_DIR/ui, or in the temp folder when that can't be
    written. Empty when neither works; the stylesheet then does without them."""
    if QGuiApplication.instance() is None or not family():
        return {}
    look = hashlib.sha1(repr((sorted(_QSS.items()), family(), 1)).encode()).hexdigest()[:8]  # 1: raise if redrawn
    for folder in (Path(settings.DATA_DIR) / "ui", Path(tempfile.gettempdir()) / "clutch-ui"):
        try:
            folder.mkdir(parents=True, exist_ok=True)
            out = {}
            for key, (name, color, px) in _QSS.items():
                file = folder / f"{key}-{look}.png"
                for path, k in ((folder / f"{key}-{look}@2x.png", 2), (file, 1)):
                    if not path.is_file() or not path.stat().st_size:
                        pm = pixmap(name, color, px * k)
                        if not pm.save(str(path), "PNG"):
                            raise OSError(f"couldn't write {path}")
                out[key] = file.as_posix()
            return out
        except OSError:
            continue
    return {}
