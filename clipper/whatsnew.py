"""The "What's new" screen, and which version of it you've seen.

To add something, edit assets/whatsnew.json; no code needed. The newest release comes first and its "version" is
CLUTCH's version. A new version number makes the screen open by itself once more. A highlight's "show" is a page
(review, library, matches, montage, stats), "deleted", "shortcuts" or "settings:<section>"; leave it out for no button.
"""
from __future__ import annotations

import json
from datetime import date
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QScrollArea, QSizePolicy,
                               QVBoxLayout, QWidget)

from . import icons, settings
from . import theme as T
from .controls import button, card, label

SOURCE = settings.RES_DIR / "assets" / "whatsnew.json"


def latest() -> dict | None:
    """The newest release, or None if the file can't be read: CLUTCH works without it."""
    try:
        return json.loads(SOURCE.read_text(encoding="utf-8"))["releases"][0]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None


def version() -> str:
    return (latest() or {}).get("version", "")


def _seen_file():
    return settings.DATA_DIR / "seen_version.txt"


def is_seen() -> bool:
    try:
        return _seen_file().read_text(encoding="utf-8").strip() == version()
    except (OSError, ValueError):
        return False


def mark_seen() -> None:
    try:
        _seen_file().parent.mkdir(parents=True, exist_ok=True)
        _seen_file().write_text(version(), encoding="utf-8")
    except OSError:
        pass  # it shows again after the next start; the window doesn't offer it twice in one run


class WhatsNew(QDialog):
    COLUMNS = 3

    def __init__(self, parent: QWidget, release: dict, show: Callable[[str], object]):
        super().__init__(parent)
        self.setWindowTitle("What's new")
        self._show = show
        room = parent.size()
        self.resize(min(920, room.width() - 40), min(720, room.height() - 40))
        self.setMinimumSize(640, 420)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("page")
        self.scroll.setWidget(body)
        v.addWidget(self.scroll, 1)
        b = QVBoxLayout(body)
        b.setContentsMargins(T.S6, T.S5, T.S6, T.S5)
        b.setSpacing(T.S1)
        head = QHBoxLayout()
        head.addWidget(label("WHAT'S NEW", "hero_num", T.ACCENT))
        head.addStretch()
        head.addWidget(label(f"Version {release['version']} · {_day(release.get('date', ''))}", "caption", T.MUTED), 0,
                       Qt.AlignBottom)
        b.addLayout(head)
        b.addWidget(label(release.get("sub", ""), "body", T.TEXT_2, wrap=True))
        b.addSpacing(T.S4)

        grid = QGridLayout()
        grid.setSpacing(T.S3)
        self.cards = [self._card(h) for h in release.get("highlights", [])]
        for i, c in enumerate(self.cards):
            grid.addWidget(c, i // self.COLUMNS, i % self.COLUMNS)
        for i in range(self.COLUMNS):
            grid.setColumnStretch(i, 1)
        b.addLayout(grid)
        b.addSpacing(T.S5)

        b.addWidget(label("Everything that changed", "section"))
        for area, lines in release.get("changes", {}).items():
            b.addSpacing(T.S2)
            b.addWidget(_line())
            b.addSpacing(T.S2)
            row = QHBoxLayout()
            row.setSpacing(T.S4)
            name = label(area, "strong")
            name.setFixedWidth(110)
            row.addWidget(name, 0, Qt.AlignTop)
            col = QVBoxLayout()
            col.setSpacing(6)
            for text in lines:
                col.addWidget(label(text, "body", T.TEXT_2, wrap=True))
            row.addLayout(col, 1)
            b.addLayout(row)
        b.addStretch()

        v.addWidget(_line())
        foot = QHBoxLayout()
        foot.setContentsMargins(T.S6, T.S3, T.S6, T.S3)
        foot.setSpacing(T.S4)
        foot.addWidget(label(release.get("note", ""), "caption", T.MUTED, wrap=True), 1)
        self.close_btn = button("Got it", self.accept, "primary")
        self.close_btn.setDefault(True)
        foot.addWidget(self.close_btn)
        v.addLayout(foot)
        self.scroll.setFocus()  # the arrow keys scroll; Enter and Esc close

    def _card(self, h: dict) -> QFrame:
        f, v = card(T.S4, T.S2)
        f.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        row = QHBoxLayout()
        row.setSpacing(10)
        icon = QLabel()
        icon.setPixmap(icons.pixmap(h["icon"], T.ACCENT, 20, self.devicePixelRatioF()))
        row.addWidget(icon, 0, Qt.AlignTop)
        row.addWidget(label(h["title"], "section", wrap=True), 1)
        v.addLayout(row)
        v.addWidget(label(h["text"], "body", T.TEXT_2, wrap=True))
        v.addStretch()
        if h.get("show"):
            b = button("Show me", lambda: self._go(h["show"]))
            b.setAccessibleName(f"Show me: {h['title']}")
            v.addWidget(b, 0, Qt.AlignLeft)
        return f

    def _go(self, where: str) -> None:
        self.accept()
        self._show(where)


def _line() -> QFrame:
    f = QFrame()
    f.setFixedHeight(1)
    f.setStyleSheet(f"background:{T.LINE};")
    return f


def _day(iso: str) -> str:
    try:
        d = date.fromisoformat(iso)
        return f"{d:%B} {d.day}, {d.year}"
    except ValueError:
        return iso
