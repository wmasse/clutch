"""Library: every clip you kept. Find them, watch and edit them, join them, and get deleted ones back.
All inside the main window."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
import unicodedata
from collections import Counter
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Optional

from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (QApplication, QBoxLayout, QComboBox, QCompleter, QGridLayout, QHBoxLayout,
                               QInputDialog, QLineEdit, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
                               QSizePolicy, QSlider, QStackedWidget, QVBoxLayout, QWidget)

from . import icons, widgets
from . import theme as T
from .cards import ClipView
from .common import bin_clip, retry, run_with_progress
from .controls import (Dropdown, Elided, EmptyState, Menu, PageHeader, Segmented, button, card, confirm, ghost, label,  # noqa: F401
                       no_wheel, set_variant)
from .detect import safe_name
from .engine import teach_hero_from_screen
from .heroes import ROLE_COLORS, all_heroes, role_of
from .settings import DATA_DIR
from .statspage import StatTile
from .store import ClipItem, DriveAway, binned_at, details, drive_there, folder_size
from .widgets import ExportDialog, Player, TrimRow, UploadDialog, copy_for_discord, fill_hero_combo

if TYPE_CHECKING:
    from .gui import MainWindow

HEROES, CLIPS, CLIP, DELETED, STORAGE = 0, 1, 2, 3, 4  # the views
GONE = "The clip's file isn't there any more."
MAX_TAGS, TAG_LENGTH, NOTE_LENGTH = 12, 30, 400  # of one clip


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def space(n: int) -> str:
    """A size in as few digits as say enough: 702 MB, 5.1 GB, 412 GB, 1.8 TB."""
    mb = n / 1024 ** 2
    if mb < 1000:
        return f"{max(1, round(mb)) if n else 0} MB"
    gb = mb / 1024
    return f"{gb:.1f} GB" if gb < 100 else f"{gb:.0f} GB" if gb < 1000 else f"{gb / 1024:.1f} TB"


def the_clips(items: list[ClipItem]) -> str:
    return items[0].title if len(items) == 1 else f"{len(items)} clips"


# =============================================================================== tags and notes
def tags_of(it: ClipItem) -> list[str]:
    t = it.meta.get("tags")
    return [x for x in t if isinstance(x, str)] if isinstance(t, list) else []


def note_of(it: ClipItem) -> str:
    n = it.meta.get("note")
    return n if isinstance(n, str) else ""


def split_tags(text: str, known: Iterable[str] = ()) -> list[str]:
    """What was typed, as tags: "#Clutch, 1v3" is two. One you already use keeps the spelling you gave it."""
    spelled = {plain(t): t for t in known}
    out: dict[str, str] = {}
    for bit in text.split(","):
        if t := " ".join(bit.split()).lstrip("#").strip()[:TAG_LENGTH].strip():
            out.setdefault(plain(t), spelled.get(plain(t), t))
    return list(out.values())


def add_tags(have: list[str], more: Iterable[str]) -> list[str]:
    seen = {plain(t) for t in have}
    return (have + [t for t in more if plain(t) not in seen])[:max(MAX_TAGS, len(have))]


def must_exist(path: Path) -> None:
    """Before a clip's details are written: they never go down for a clip that isn't there."""
    if not path.exists():
        raise FileNotFoundError(GONE) if drive_there(path) else DriveAway(path)


def was_kept(it: ClipItem, review: Path) -> ClipItem:
    """A clip in Recently deleted. If you had kept it, deleting it said nothing about your keep rate, so bringing it
    back mustn't either: the main window only counts back what is marked "deleted"."""
    info = it.meta.get("binned")
    if isinstance(info, dict) and info.get("reason") == "deleted" and Path(str(info.get("from"))).parent != review:
        info["reason"] = "kept"  # only here, not on disk
    return it


def save_details(it: ClipItem, **changes) -> None:
    """Change some of a clip's details and keep the others as they are on disk now, where another program may just
    have written. OSError if they can't be saved; the clip is as it was then."""
    from .recorder import write_sidecar
    must_exist(it.path)
    meta = {**details(it.path, it.meta), **changes}
    for k in ("tags", "note"):
        if not meta.get(k):
            meta.pop(k, None)
    write_sidecar(it.path, meta)
    it.meta.clear()
    it.meta.update(meta)


def switch(page: "LibraryPage", here: int) -> Segmented:
    """Clips | Heroes, in the corner of both views. It always shows the view it's on."""
    mine = 0 if here == CLIPS else 1
    seg = Segmented([("Clips", CLIPS), ("Heroes", HEROES)], mine)

    def go(i: int) -> None:
        if i != mine:
            seg.set_index(mine)
            page.show_heroes() if i else page.show_clips()
    seg.changed.connect(go)
    return seg


# =============================================================================== searching
@lru_cache(4096)  # names and notes are compared again at every letter you type
def plain(text: str) -> str:
    """Small letters without accents, so "lucio" finds Lúcio."""
    if text.isascii():
        return text.lower()
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))


def matcher(query: str):
    """A test for clips: every word typed has to be in the clip's name, hero, tags or note, or start a word in
    its date or details (dec, friday, ultimate, 4 kills, youtube, a montage's name). None if nothing was typed."""
    joined = re.compile(r"(\d+)\s+(kill|headshot)")
    words = [w for w in (w.lstrip("#") for w in joined.sub(r"\1\2", plain(query)).split()) if w]
    if not words:
        return None
    today = datetime.now().date()

    def test(it: ClipItem, when: datetime) -> bool:
        m = it.meta
        name = joined.sub(r"\1\2", plain(" ".join([it.title, it.path.stem, it.hero, note_of(it), *tags_of(it)])))
        bits = [f"{m.get('kills') or 0}kills", when.strftime("%A %B"), str(when.day), str(when.year),
                when.strftime("%Y-%m-%d"), *it.montages]
        if m.get("headshots"):
            bits.append(f"{m['headshots']}headshots headshots")
        ago = (today - when.date()).days
        bits += [w for w, on in (("today", ago == 0), ("yesterday", ago == 1), ("ultimate", m.get("ult_kills")),
                                 ("environmental", m.get("env_kills")), ("ate eaten ultimate", m.get("ult_eats")),
                                 ("favorite favourite", m.get("fav")),
                                 ("youtube uploaded", m.get("youtube_url")), ("trimmed", m.get("trimmed")),
                                 ("used montage", it.montages), ("manual", m.get("label") == "Manual")) if on]
        tags = f" {plain(' '.join(bits))} "
        return all(w in name or (f" {w} " if w.isdigit() else f" {w}") in tags for w in words)
    return test


# =============================================================================== heroes
class HeroTile(QPushButton):
    H = 60

    def __init__(self, hero: str, color: str, clips: int, learned: bool, again: bool = False):
        super().__init__()
        self.hero, self.color, self.clips, self.learned = hero, QColor(color), clips, learned
        self.again = again  # taught, but no icons are readable in that snapshot
        state = "Teach again" if again else "Learned" if learned else "Not learned yet"
        self.setToolTip({"Teach again": "Something covered the ability icons when this hero was taught. "
                                        "Open the hero and press Teach again.",
                         "Learned": "Learned: new clips are tagged with this hero by themselves."}.get(
                             state, "Not learned yet. Open the hero and press Teach."))
        self.setAccessibleName(f"{hero}, {plural(clips, 'clip')}, {state}")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)  # every column is as wide as the next
        self.setFixedHeight(self.H)
        self.setAttribute(Qt.WA_Hover)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        lit = self.underMouse() or self.isDown()
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        shape = T.slant_path(r, T.SLANT)
        p.fillPath(shape, QColor(T.HOVER if lit else T.RAISED if self.clips else T.PANEL))
        p.setPen(QPen(QColor(T.MUTED if lit else T.LINE), 1))
        p.drawPath(shape)
        p.save()
        p.setClipPath(shape)
        p.fillPath(T.slant_path(QRectF(r.left(), r.top(), T.SLANT + 5, r.height()), T.SLANT), self.color)
        p.restore()
        x, w = r.left() + 28, r.width() - 28 - 14
        p.setFont(T.Fonts.role("nav"))
        p.setPen(QColor(T.TEXT if self.clips or lit else T.TEXT_2))
        p.drawText(QRectF(x, r.top() + 8, w, 22), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.hero.upper(), Qt.ElideRight, int(w) - 2))
        p.setFont(T.Fonts.role("caption"))
        x -= 5
        p.setPen(QColor(T.TEXT_2))
        p.drawText(QRectF(x, r.top() + 32, w, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   plural(self.clips, "clip") if self.clips else "No clips")
        right = QRectF(r.right() - 110, r.top() + 32, 110 - 16, 18)
        if self.again:
            p.setPen(QColor(T.WARN))
            p.drawText(right, Qt.AlignRight | Qt.AlignVCenter, "Teach again")
        elif self.learned:
            p.drawPixmap(right.right() - 14, right.top() + 2,
                         icons.pixmap("tick", T.GOOD, 14, self.devicePixelRatioF()))
        if T.shows_focus(self):
            T.focus_ring(p, shape)


class HeroGrid(QWidget):
    def __init__(self, page: "LibraryPage"):
        super().__init__()
        self.page, self.win = page, page.win
        v = QVBoxLayout(self)
        v.setContentsMargins(T.MARGIN, T.MARGIN, T.MARGIN, T.S4)
        v.setSpacing(T.S4)
        self.header = PageHeader("LIBRARY", " ")
        self.header.add(button("Add hero", self._add_hero, icon="add",
                               tip="For heroes released after this version of CLUTCH"))
        self.header.add(switch(page, HEROES))
        v.addWidget(self.header)
        row = QHBoxLayout()
        self.mode = label("", "body", T.TEXT_2, wrap=True)
        self.unlock = button("Back to auto-detect", lambda: self.win.set_manual_hero(""))
        row.addWidget(self.mode, 1)
        row.addWidget(self.unlock)
        v.addLayout(row)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFocusPolicy(Qt.NoFocus)
        self.scroll.setMinimumWidth(360)  # the grid reflows to fit; it must not push the window wider
        v.addWidget(self.scroll, 1)
        self.show_all: Optional[bool] = None  # the heroes without clips; None = if there's room for them all
        self._built_cols = 0

    def _cols(self) -> int:
        """As many tiles as fit, so the grid never forces the window wider or gets cut off."""
        avail = self.scroll.viewport().width() if self.scroll.isVisible() else self.width() - 2 * T.MARGIN
        return max(2, (avail - 10 + T.S2) // (176 + T.S2))

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.build()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        if self.isVisible() and (self._cols() != self._built_cols or self.show_all is None and
                                 e.oldSize().height() != e.size().height()):
            QTimer.singleShot(0, self.build)  # after the resize settles

    def build(self) -> None:
        from .detect import default_heroes, fix_garbled_names
        counts: dict[str, int] = {}
        for c in self.page.clips():
            counts[c.hero] = counts.get(c.hero, 0) + 1
        hero_dir = DATA_DIR / "heroes"
        if hero_dir.exists():
            fix_garbled_names(hero_dir)
        self._built_cols = self._cols()
        again, known = self.page.teach_again(), default_heroes()
        roles = all_heroes(self.win.s["heroes"].get("extra"))
        color = {n: ROLE_COLORS.get(role, T.MUTED) for role, names in roles.items() for n in names}

        def tiles(names: Iterable[str]) -> list[HeroTile]:
            out = []
            for n in names:
                t = HeroTile(n, color.get(n, ROLE_COLORS["Other"]), counts.get(n, 0),
                             n in known or (hero_dir / f"{safe_name(n)}.png").exists(), n in again)
                t.clicked.connect(lambda _=False, n=n: self.page.open_hero(n))
                out.append(t)
            return out

        have = sorted(counts, key=lambda n: (-counts[n], plain(n)))
        fix = sorted((n for n in again if n not in counts), key=plain)  # never out of sight in a closed group
        rest = [n for n in color if n not in counts and n not in fix]
        old = self.scroll.verticalScrollBar().value()
        lines = sum(-(-len(x) // self._built_cols) for x in (have, fix, rest))
        fits = lines * (HeroTile.H + T.S2) + 60 + 40 * bool(fix) <= self.scroll.height()
        self._open = not have or (fits if self.show_all is None else self.show_all)
        body = QWidget()
        body.setObjectName("page")
        bv = QVBoxLayout(body)
        bv.setContentsMargins(0, 0, T.S1, 0)
        bv.setSpacing(T.S3)
        if have:
            bv.addLayout(self._grid(tiles(have)))
        if fix:
            bv.addSpacing(T.S2)
            bv.addWidget(label("Teach again", "section"))
            bv.addLayout(self._grid(tiles(fix)))
        if rest:
            bv.addSpacing(T.S2)
            self.more = button(f"No clips yet ({len(rest)})", self._toggle, "quiet",
                               "chevron-up" if self._open else "chevron-down",
                               "Heroes you have no clips of")
            bv.addWidget(self.more, 0, Qt.AlignLeft)
            if self._open:
                bv.addLayout(self._grid(tiles(rest)))
        bv.addStretch()
        self.scroll.setWidget(body)
        QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(old))
        self.header.set_sub(f"{plural(len(have), 'hero').replace('heros', 'heroes')} · "
                            f"{plural(sum(counts.values()), 'clip')}" if have else
                            self.win.store.offline() or "No clips yet")
        self.update_mode()

    def _grid(self, tiles: list[HeroTile]) -> QGridLayout:
        g, cols = QGridLayout(), self._built_cols
        g.setSpacing(T.S2)
        for i, t in enumerate(tiles):
            g.addWidget(t, i // cols, i % cols)
        for c in range(cols):
            g.setColumnStretch(c, 1)
            if c >= len(tiles):
                g.addWidget(QWidget(), 0, c)  # an empty column would lose its gap, and the others would be wider
        return g

    def _toggle(self) -> None:
        self.show_all = not self._open
        QTimer.singleShot(0, self.build)  # not while the button being replaced is still handling the click

    def update_mode(self) -> None:
        mh = self.win.s["heroes"].get("manual_hero")
        self.unlock.setVisible(bool(mh))
        self.mode.setText(f"Locked to {mh}: every new clip is tagged {mh}." if mh else
                          "New clips are tagged by reading your ability bar. If a hero has no green tick, or "
                          "is tagged wrong, open them and press Teach.")

    def _add_hero(self) -> None:
        name, ok = QInputDialog.getText(self, "Add hero", "Hero name:")
        if not ok or not name.strip():
            return
        role, ok = QInputDialog.getItem(self, "Add hero", "Role:", ["Tank", "Damage", "Support"], 1, False)
        if not ok:
            return
        extra = self.win.s["heroes"].setdefault("extra", {})
        extra.setdefault(role, [])
        if name.strip() not in extra[role]:
            extra[role].append(name.strip())
        self.win.save_raw()  # says so itself if it can't
        self.show_all = True  # a new hero has no clips yet
        self.build()


# =============================================================================== the clips
class ClipGrid(QWidget):
    taught = Signal(str, str)
    SORTS = {"Newest": None, "Oldest": None,
             "Best plays": lambda c: (-(c.meta.get("score") or 0), -(c.meta.get("kills") or 0),
                                      -(c.meta.get("headshots") or 0)),
             "Most kills": lambda c: -(c.meta.get("kills") or 0),
             "Most headshots": lambda c: -(c.meta.get("headshots") or 0),
             "Favorites first": lambda c: not c.meta.get("fav"), "Largest files": None}
    DAYS = {"Any time": None, "Today": 0, "Last 7 days": 7, "Last 30 days": 30}

    def __init__(self, page: "LibraryPage"):
        super().__init__()
        self.page, self.win = page, page.win
        self.hero: Optional[str] = None  # None = every hero
        self.taught.connect(self._taught)
        v = QVBoxLayout(self)
        v.setContentsMargins(T.MARGIN, T.MARGIN, T.MARGIN, T.S4)
        v.setSpacing(T.S4)
        self.header = PageHeader("LIBRARY", " ")
        self.title, self.count = self.header.title, self.header.sub
        self.lock_btn = self.header.add(button("Lock", self._lock))
        self.teach_btn = self.header.add(button("Teach", self._teach))
        self.more = self.header.add(button("", self._more_menu, icon="more", tip="More"))
        self.header.add(switch(page, CLIPS))
        v.addWidget(self.header)

        self.bars = QStackedWidget()  # filters, or what to do with the clips you've selected
        self.bars.setFixedHeight(T.H_CONTROL)
        self.bars.addWidget(self._filters())
        self.bars.addWidget(self._selection())
        v.addWidget(self.bars)

        self.empty = EmptyState()
        self.empty.hide()
        v.addWidget(self.empty, 1)
        self.list = ClipView("grid", self.win.s, self.win.thumbs)
        self.list.opened.connect(self.watch)
        self.list.menu_requested.connect(self._menu)
        self.list.selection_changed.connect(self._sel_changed)
        v.addWidget(self.list, 1)
        for key, fn in (("Escape", self._escape), ("F2", self._rename_selected), ("Delete", self.delete_selected)):
            QShortcut(QKeySequence(key), self, activated=fn, context=Qt.WidgetWithChildrenShortcut, autoRepeat=False)
        self._countdown, self._teaching = 0, ""
        self._timer = QTimer(self, interval=1000, timeout=self._tick)
        self._typing = QTimer(self, singleShot=True, interval=120, timeout=self._fill)

    def _filters(self) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(T.S2)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search")
        self.search.setToolTip("Name, hero, tag, note, day, or words like ultimate, 4 kills or youtube (Ctrl+F)")
        self.search.setAccessibleName("Search clips")
        self.search.setMinimumWidth(120)
        self.search.setClearButtonEnabled(False)
        self.search.addAction(icons.icon("search", T.MUTED), QLineEdit.LeadingPosition)
        self.heroes, self.days, self.sort, self.used, self.tag = (Dropdown() for _ in range(5))
        self.tag.hide()  # until a clip has a tag
        self._sort_back = ""  # how the clips were sorted before Storage picked some out
        self.days.addItems(list(self.DAYS))
        self.sort.addItems(list(self.SORTS))
        self.used.addItems(["Used or not", "Not used yet", "Used in montage"])
        for c, name, tip in ((self.heroes, "Hero", "Show one hero or one role"),
                             (self.days, "Date", "Show only recent clips"),
                             (self.sort, "Sort", "What comes first"),
                             (self.tag, "Tag", "Show only clips with this tag"),
                             (self.used, "Used", "Show only clips that have, or haven't, been in a montage")):
            c.setAccessibleName(name)
            c.setToolTip(tip)
            c.setMinimumWidth(96)  # give way in a small window instead of making it wider
            c.setMaxVisibleItems(18)
            c.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.fav_only = button("", icon="star", tip="Only favorites")
        self.fav_only.setCheckable(True)
        self.clear_btn = button("Clear", self.clear_filters, "quiet", tip="Show every clip again (Esc)")
        h.addWidget(self.search, 1)
        for c in (self.heroes, self.days, self.used, self.tag, self.sort, self.fav_only, self.clear_btn):
            h.addWidget(c)
        no_wheel(w)
        self.search.textChanged.connect(lambda _t: self._typing.start())
        self.search.returnPressed.connect(self._search_now)
        self.heroes.currentIndexChanged.connect(self._hero_picked)
        for c in (self.days, self.sort, self.used, self.tag):
            c.currentIndexChanged.connect(self._refilter)
        self.sort.activated.connect(lambda _i: setattr(self, "_sort_back", ""))
        self.fav_only.toggled.connect(self._refilter)
        return w

    def _selection(self) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(T.S2)
        self.picked = Elided("", "strong")
        h.addWidget(self.picked, 1)
        self.fav_btn = button("Favorite", self.favorite_selected, icon="star")
        self.copy_btn = button("Copy for Discord", lambda: self._copy(self.selected()[0]), icon="copy",
                               tip="Makes a small copy you can paste into Discord. Select one clip")
        self.tag_btn = button("Tags", self._show_tags, tip="Add tags to these clips, or take them off")
        self.use_btn = button("Use in montage", self.use_in_montage, icon="montage",
                              tip="Open the Montage page with these clips chosen")
        self.montage_btn = button("Join clips", self.montage, icon="video",
                                  tip="Put these clips one after another in a single video. Select two or more")
        self.delete_btn = button("Delete", self.delete_selected, "danger", "delete",
                                 "Move to Recently deleted (Del)")
        for b in (self.fav_btn, self.tag_btn, self.copy_btn, self.use_btn, self.montage_btn, self.delete_btn):
            h.addWidget(b)
        h.addWidget(button("", self.clear_selection, "quiet", "close", "Clear the selection (Esc)"))
        return w

    # ---- content
    def show_hero(self, hero: Optional[str]) -> None:
        """One hero's clips, or everyone's, with nothing else filtered out."""
        self.hero = hero
        self._reset_filters()
        self.populate()
        self.list.scrollToTop()

    def _reset_filters(self) -> None:
        for w, clear in ((self.search, self.search.clear), (self.days, lambda: self.days.setCurrentIndex(0)),
                         (self.used, lambda: self.used.setCurrentIndex(0)),
                         (self.tag, lambda: self.tag.setCurrentIndex(0)),
                         (self.sort, lambda: self._sort_back and self.sort.setCurrentText(self._sort_back)),
                         (self.fav_only, lambda: self.fav_only.setChecked(False)),
                         (self.heroes, lambda: self.heroes.setCurrentIndex(0))):
            w.blockSignals(True)
            clear()
            w.blockSignals(False)
        self._sort_back = ""
        self._typing.stop()

    def show_picked(self, items: list[ClipItem], sort: str) -> None:
        """Clips already used in a montage, sorted, with some of them selected: what Storage suggests."""
        self._reset_filters()
        back = self.sort.currentText()
        for w, text in ((self.used, "Used in montage"), (self.sort, sort)):
            w.blockSignals(True)
            w.setCurrentText(text)
            w.blockSignals(False)
        self.hero, self._sort_back = None, back if back != sort else ""
        self.populate()
        self.list.scrollToTop()
        self.list.select_paths([c.path for c in items], emit=True)

    def clear_filters(self) -> None:
        self.show_hero(None)
        self.list.setFocus()

    def _refilter(self, *_a) -> None:
        self._fill()
        self.list.scrollToTop()

    def _search_now(self) -> None:
        self._fill()
        self.list.setFocus()

    def focus_search(self) -> None:
        self.clear_selection()  # its buttons are where the search box goes
        self.search.setFocus(Qt.ShortcutFocusReason)
        self.search.selectAll()

    def _role(self) -> str:
        """The role picked in the hero list, if it's one of those."""
        d = self.heroes.currentData()
        return d[1] if isinstance(d, (tuple, list)) else ""

    def _hero_picked(self, *_a) -> None:
        d = self.heroes.currentData()
        self.hero = d if isinstance(d, str) else None
        self._refilter()

    def _list_heroes(self) -> None:
        """The heroes you have clips of, and the roles."""
        role, names = self._role(), sorted({c.hero for c in self.page.known()} | ({self.hero} if self.hero else set()),
                                           key=plain)
        want = [("All heroes", None), *((r, ("role", r)) for r in ("Tank", "Damage", "Support")),
                *((n, n) for n in names)]
        c = self.heroes
        c.blockSignals(True)
        if [c.itemText(i) for i in range(c.count())] != [t for t, _ in want[:4]] + [""] + names:
            c.clear()
            for i, (text, data) in enumerate(want):
                if i == 4:
                    c.insertSeparator(4)
                c.addItem(text, data)
        c.setCurrentIndex(max(0, c.findText(self.hero or role or "All heroes")))
        c.blockSignals(False)

    def _list_tags(self) -> None:
        """Every tag in use. The filter is only there when there's something to pick."""
        c, names = self.tag, sorted(self.page.tags(), key=plain)
        was = c.currentText() if c.currentIndex() > 0 else ""
        if [c.itemText(i) for i in range(1, c.count())] != names or not c.count():
            c.blockSignals(True)
            c.clear()
            c.addItems(["Any tag", *names])
            c.setCurrentIndex(max(0, c.findText(was, Qt.MatchFixedString | Qt.MatchCaseSensitive)) if was else 0)
            c.blockSignals(False)
        c.setVisible(bool(names))

    def update_mode(self) -> None:
        real = bool(self.hero) and self.hero != "Unknown"
        self.lock_btn.setVisible(real)
        self.teach_btn.setVisible(real)
        locked = bool(self.hero) and self.win.s["heroes"].get("manual_hero") == self.hero
        self.lock_btn.setText("Unlock" if locked else "Lock")
        self.lock_btn.setToolTip("Go back to detecting your hero automatically" if locked else
                                 f"Tag every new clip as {self.hero} until you unlock")
        if self._countdown <= 0:
            again = self.hero in self.page.teach_again()
            self.teach_btn.setText("Teach again" if again else "Teach")
            self.teach_btn.setToolTip(
                ("Something covered the ability icons last time. " if again else "") +
                "Shows CLUTCH this hero's ability icons. You get 5 seconds to switch to the game, alive and with your "
                "abilities ready.")

    def shown(self) -> list[ClipItem]:
        return self.list.items()

    def selected(self) -> list[ClipItem]:
        return self.list.selected_items()

    def populate(self) -> None:
        """Look at the files again, then show what matches."""
        self.page.clips()
        self._fill()

    def _active(self) -> list[str]:
        """The filters that are on, in words."""
        q = self.search.text().strip()
        return [w for w in (f'"{q}"' if q else "", self.hero or self._role(),
                            self.days.currentText().lower() if self.days.currentIndex() else "",
                            self.used.currentText().lower() if self.used.currentIndex() else "",
                            f"tagged {self.tag.currentText()}" if self.tag.currentIndex() > 0 else "",
                            "favorites" if self.fav_only.isChecked() else "") if w]

    def _fill(self) -> None:
        self._typing.stop()
        self._list_heroes()
        self._list_tags()
        tag = self.tag.currentText() if self.tag.currentIndex() > 0 else ""
        every, when = self.page.known(), self.page.when
        role, extra = self._role(), self.win.s["heroes"].get("extra")
        in_role = {h: role_of(h, extra) == role for h in {c.hero for c in every}} if role else {}
        match, used, days = matcher(self.search.text()), self.used.currentIndex(), self.DAYS[self.days.currentText()]
        since = datetime.min if days is None else datetime.now() - timedelta(days=days) if days else \
            datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        items = [c for c in every
                 if (not self.hero or c.hero == self.hero) and (not role or in_role[c.hero])
                 and (not used or bool(c.montages) == (used == 2))
                 and (not self.fav_only.isChecked() or c.meta.get("fav")) and (not tag or tag in tags_of(c))
                 and when(c) >= since and (match is None or match(c, when(c)))]
        items.sort(key=when, reverse=self.sort.currentText() != "Oldest")
        if key := self.SORTS[self.sort.currentText()]:
            items.sort(key=key)
        elif self.sort.currentText() == "Largest files":
            items.sort(key=self.page.size, reverse=True)
        self.list.grow_for = len(every)
        self.list.set_items(items)

        self.header.set_title((self.hero or "Library").upper())
        size = sum(map(self.page.size, items))
        self.header.set_sub(plural(len(items), "clip") + (f" · {space(size)}" if items else "") if every else "")
        on = self._active()
        self.clear_btn.setVisible(bool(on))
        self.fav_only.setIcon(icons.icon("star-filled" if self.fav_only.isChecked() else "star",
                                         T.ACCENT if self.fav_only.isChecked() else T.TEXT))
        self.bars.setVisible(bool(every))
        self.list.setVisible(bool(items))
        self.empty.setVisible(not items)
        if not items:
            self._say_empty(bool(every), on)
        self.update_mode()
        self._sel_changed()

    def _say_empty(self, any_clips: bool, on: list[str]) -> None:
        review, away = ("Go to Review", lambda: self.win._go(0)), "" if any_clips else self.win.store.offline()
        if not away and self.hero and on == [self.hero]:
            self.empty.set("library", f"No {self.hero} clips yet", "Clips you keep in Review show up here.",
                           ("All clips", self.clear_filters))
        elif not any_clips and away:
            self.empty.set("warning", "Your clips are out of reach", away, ("Look again", self.page.reload))
        elif not any_clips:
            self.empty.set("library", "No clips yet", "Clips you keep in Review show up here.", review)
        else:
            self.empty.set("search", "No clips match", "Looking for " + ", ".join(on) + ".",
                           ("Clear filters", self.clear_filters))

    def _sel_changed(self) -> None:
        items = self.selected()
        n = len(items)
        self.bars.setCurrentIndex(1 if n else 0)
        self.picked.setText(f"{n} selected · {space(sum(map(self.page.size, items)))}" if n else "")
        for b, on in ((self.copy_btn, n == 1), (self.montage_btn, n >= 2)):  # one or the other: both don't fit
            b.setEnabled(on)
            b.setVisible(on)
        all_fav = bool(items) and all(c.meta.get("fav") for c in items)
        self.fav_btn.setText("Unfavorite" if all_fav else "Favorite")

    def clear_selection(self) -> None:
        self.list.select_paths([], emit=True)

    def _escape(self) -> None:
        if self.search.hasFocus() and not self.search.text():
            self.list.setFocus()
        elif self.selected():
            self.clear_selection()
        elif self._active():
            self.clear_filters()

    # ---- clip actions
    def watch(self, row: int) -> None:
        if self.list.item(row):
            self.page.open_clip(self.shown(), row)

    def _more_menu(self) -> None:
        m = Menu(self)
        m.addAction(icons.icon("folder"), "Open folder", self._folder)
        m.addAction(icons.icon("info"), "Storage", self.page.show_storage)
        m.addAction(icons.icon("delete"), "Recently deleted", self.page.show_deleted)
        m.exec(self.more.mapToGlobal(QPoint(0, self.more.height() + 4)))
        m.deleteLater()

    def _folder(self) -> None:
        d = self.win.store.save_dir
        mine = d / safe_name(self.hero) if self.hero else d
        os.startfile(mine if mine.exists() else d)

    def _menu(self, row: int, pos: QPoint) -> None:
        it = self.list.item(row)
        items = self.selected()
        m = self.group_menu(items) if len(items) > 1 and it in items else self.clip_menu(row)
        m.exec(pos)
        m.deleteLater()

    def _show_tags(self) -> None:
        m = self.tag_menu(self.selected())
        m.exec(self.tag_btn.mapToGlobal(QPoint(0, self.tag_btn.height() + 4)))
        m.deleteLater()

    def tag_menu(self, items: list[ClipItem], parent: Optional[QWidget] = None) -> QMenu:
        """The tags in use, with a tick at those all these clips have. Picking one adds it to all of them, or
        takes it off all of them."""
        m = Menu("Tags", parent or self)
        m.addAction(icons.icon("add"), "New tag…", lambda: self._new_tag(items))
        has = Counter(t for c in items for t in tags_of(c))
        used = self.page.tags()
        names = sorted(sorted(used, key=lambda t: (-has[t], -used[t], plain(t)))[:20], key=plain)
        if names:
            m.addSeparator()
        for t in names:
            every = has[t] == len(items)
            a = m.addAction(t.replace("&", "&&") + (f"  ({has[t]} of {len(items)})" if has[t] and not every else ""),
                            lambda t=t, off=every: self.set_tag(items, t, not off))
            a.setCheckable(True)
            a.setChecked(every)
        return m

    def _new_tag(self, items: list[ClipItem]) -> None:
        text, ok = QInputDialog.getText(self, "New tag", f"Tag for {the_clips(items)}:")
        if ok and split_tags(text):
            self.set_tag(items, text, True)

    def set_tag(self, items: list[ClipItem], text: str, on: bool) -> None:
        """Put a tag (or several, with commas) on these clips, or take it off."""
        tags = split_tags(text, self.page.tags())
        gone, full = {plain(t) for t in tags}, []

        def work() -> bool:
            full.clear()
            for c in items:
                old = tags_of(c)
                new = add_tags(old, tags) if on else [t for t in old if plain(t) not in gone]
                if on and not gone <= {plain(t) for t in new}:
                    full.append(c)
                if new != old:
                    save_details(c, tags=new)
            return True
        if self._do(work, "Couldn't change the tags"):
            if full:
                self.win.toast.pop("Not tagged", f"{the_clips(full)}: {MAX_TAGS} tags is the most a clip can have.",
                                   T.WARN, 3000)
            else:
                self.win.toast.pop("Tagged" if on else "Tag removed", f"{', '.join(tags)}: {the_clips(items)}",
                                   T.GOOD, 1800)

    def group_menu(self, items: list[ClipItem]) -> QMenu:
        """For several selected clips."""
        m = Menu(self)
        m.addAction(self.fav_btn.text(), self.favorite_selected)
        used = all(c.montages for c in items)
        m.addAction("Mark as not used in a montage" if used else "Mark as used in a montage",
                    lambda: self._mark([c for c in items if used or not c.montages], not used))
        m.addMenu(self.tag_menu(items, m))
        m.addSeparator()
        m.addAction("Use in montage", self.use_in_montage)
        m.addAction("Join clips", self.montage)
        m.addSeparator()
        m.addAction(f"Delete {len(items)} clips\tDel", self.delete_selected)
        return m

    def clip_menu(self, row: int) -> QMenu:
        it = self.list.item(row)
        m = Menu(self)
        m.addAction("Watch and edit\tEnter", lambda: self.watch(row))
        m.addAction("Rename…\tF2", lambda: self._rename(it))
        m.addAction("Unfavorite" if it.meta.get("fav") else "Favorite", lambda: self._fav([it]))
        m.addAction("Mark as not used in a montage" if it.montages else "Mark as used in a montage",
                    lambda: self._mark_used(it))
        m.addAction("Use in montage", lambda: self.use_in_montage([it]))
        m.addMenu(self.tag_menu([it], m))
        sub = m.addMenu("Change hero")
        for role, names in all_heroes(self.win.s["heroes"].get("extra")).items():
            rm = sub.addMenu(role)
            for n in names:
                rm.addAction(n, lambda n=n: self._retag(it, n))
        m.addSeparator()
        m.addAction("Copy for Discord", lambda: self._copy(it))
        m.addAction("Copy the full file", lambda: self._copy_file(it))
        m.addAction("Export (Shorts, one sound)…", lambda: ExportDialog(it, self.win.s, parent=self.win).exec())
        m.addAction("Upload to YouTube…", lambda: UploadDialog(it, self.win.s, self.win).exec())
        if it.meta.get("youtube_url"):
            m.addAction("Copy YouTube link", lambda: QApplication.clipboard().setText(it.meta["youtube_url"]))
        m.addSeparator()
        m.addAction("Open in another player", lambda: os.startfile(it.path))
        m.addAction("Show in Explorer", lambda: subprocess.Popen(["explorer", "/select,", str(it.path)]))
        m.addSeparator()
        m.addAction("Delete\tDel", lambda: self._delete([it]))
        return m

    def _rename_selected(self) -> None:
        if len(sel := self.selected()) == 1:
            self._rename(sel[0])

    def _rename(self, it: ClipItem) -> None:
        name, ok = QInputDialog.getText(self, "Rename clip", "Clip name:", text=it.meta.get("title") or it.title)
        if ok and name.strip():
            self._moved(it, lambda: self.win.store.rename(it, name), "Couldn't rename clip")

    def _do(self, fn, problem: str, it: Optional[ClipItem] = None):
        out = None
        try:
            out = retry(fn)
        except OSError as e:
            QMessageBox.warning(self, problem, widgets.why_not(e, it.path) if it else str(e))
        self.page.reload()
        return out

    def _moved(self, it: ClipItem, fn, problem: str) -> None:
        """fn gives the clip a new path; it stays selected if it was."""
        was = it.path in self.list.selected_paths()
        new = self._do(fn, problem, it)
        if new and was:
            self.list.select_paths([*self.list.selected_paths(), new], emit=True)

    def _fav(self, items: list[ClipItem]) -> None:
        on = not all(c.meta.get("fav") for c in items)

        def work() -> None:
            for c in items:
                if bool(c.meta.get("fav")) != on:
                    self.page.toggle_fav(c)
        self._do(work, "Couldn't change favorites")

    def favorite_selected(self) -> None:
        if items := self.selected():
            self._fav(items)

    def _mark(self, items: list[ClipItem], used: bool) -> None:
        from .recorder import set_montages

        def work() -> None:
            for c in items:
                must_exist(c.path)
                set_montages(c.path, ["Marked by hand"] if used else [])
        self._do(work, "Couldn't change the tag")

    def _mark_used(self, it: ClipItem) -> None:
        self._mark([it], not it.montages)

    def _copy(self, it: ClipItem) -> None:
        copy_for_discord(self.win, it)

    def _copy_file(self, it: ClipItem) -> None:
        if not widgets.copy_file_to_clipboard(it.path):
            self.win.toast.pop("Not copied", "Another program is using the clipboard. Try again.", T.DANGER, 3000)
            return
        self.win.toast.pop("Copied", f"{it.path.name}: paste it anywhere with Ctrl+V", T.ACCENT_2, 2500)

    def _retag(self, it: ClipItem, hero: str) -> None:
        self._moved(it, lambda: self.win.store.retag(it, hero), "Couldn't change hero")

    def delete_selected(self) -> None:
        if items := self.selected():
            self._delete(items)

    def _delete(self, items: list[ClipItem]) -> None:
        if len(items) > 1 and not confirm(self.win, f"Delete {len(items)} clips?", "They go to Recently deleted, "
                                          "where you can get them back.", f"Delete {len(items)} clips", danger=True):
            return
        gone, problems = self.page.delete(items)
        self.page.reload()
        if gone:
            self.win.toast.pop("Deleted", f"{the_clips(gone)}. Ctrl+Z brings "
                               f"{'it' if len(gone) == 1 else 'them'} back.", T.DANGER, 2500)
        if problems:
            QMessageBox.warning(self, "Couldn't delete clip" if len(problems) == 1 else
                                f"Couldn't delete {len(problems)} clips", "\n".join(dict.fromkeys(problems)))

    def use_in_montage(self, items: Optional[list[ClipItem]] = None) -> None:
        if items := items or self.selected():
            self.win.montage_page.use_clips([c.path for c in items])

    def montage(self) -> None:
        """Join the selected clips end to end."""
        from . import editing as E
        # oldest first reads like a story; the order you see is newest first
        items = sorted(self.selected(), key=self.page.when)
        if len(items) < 2:
            return
        out_dir = Path(self.win.s["recorder"].get("export_dir") or self.win.store.save_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        heroes = sorted({c.hero for c in items})
        name = safe_name(f"Montage {time.strftime('%Y-%m-%d %H.%M')} - {heroes[0] if len(heroes) == 1 else 'Mixed'}")
        dst = E.unique_path(out_dir / f"{name}.mp4")
        try:
            run_with_progress(self, f"Joining {len(items)} clips…",
                              lambda cb: E.export_montage([c.path for c in items], dst, cb))
        except Exception as e:  # noqa: BLE001
            if dst.exists():
                dst.unlink()
            QMessageBox.warning(self, "Couldn't join the clips", str(e))
            return
        from .recorder import set_montages
        missed = []
        for c in items:
            try:
                retry(lambda: set_montages(c.path, (details(c.path, c.meta).get("montages") or []) + [dst.stem]))
            except OSError:
                missed.append(c)
        self.page.reload()
        if missed:
            QMessageBox.warning(self, "Joined, but not marked as used", f"The video is ready: {dst.name}\n\nCLUTCH "
                                f"couldn't mark {the_clips(missed)} as used. You can do that from the right-click menu.")
        self.win.toast.pop("Clips joined", dst.name, T.GOOD, 3000)
        widgets.show_in_folder(dst)

    # ---- hero detection
    def _lock(self) -> None:
        locked = self.win.s["heroes"].get("manual_hero") == self.hero
        self.win.set_manual_hero("" if locked else self.hero or "")

    def _teach(self) -> None:
        self._countdown, self._teaching = 5, self.hero or ""
        self.teach_btn.setEnabled(False)
        self.teach_btn.setText("5…")
        self.win.toast.pop(f"Teaching {self._teaching}", "Switch to Overwatch now: 5 seconds.", T.ACCENT, 4000)
        self._timer.start()

    def _tick(self) -> None:
        self._countdown -= 1
        if self._countdown > 0:
            self.teach_btn.setText(f"{self._countdown}…")
            return
        self._timer.stop()
        hero = self._teaching

        def work():
            try:
                self.taught.emit(hero, teach_hero_from_screen(self.win.s, hero))
            except Exception as e:  # noqa: BLE001
                self.taught.emit(hero, f"ERROR {e}")

        threading.Thread(target=work, daemon=True).start()

    def _taught(self, hero: str, result: str) -> None:
        self.teach_btn.setEnabled(True)
        if result.startswith("ERROR"):
            self.update_mode()
            self.win.toast.pop("Couldn't learn hero", result[6:], T.DANGER)
            return
        self.win.runner_reload_heroes()
        self.update_mode()
        self.win.toast.pop(f"Learned {hero}", "Clips will now be tagged automatically.", T.GOOD)


# =============================================================================== one clip
class NameEdit(QLineEdit):
    """A clip's name. Reads like a title until you point at it or type in it."""

    def paintEvent(self, e) -> None:
        if self.hasFocus() or self.underMouse():
            super().paintEvent(e)
            return
        p = QPainter(self)
        p.setPen(QColor(T.TEXT))
        p.setFont(self.font())
        r = self.rect().adjusted(13, 0, -13, 0)  # where the field draws it, so nothing moves
        p.drawText(r, Qt.AlignLeft | Qt.AlignVCenter, p.fontMetrics().elidedText(self.text(), Qt.ElideRight, r.width()))


class Details(QWidget):
    """The tags and the note of one clip, beside the video. Saved by itself."""
    W = 264

    def __init__(self, page: "LibraryPage", keys: QWidget):
        super().__init__()
        self.page, self.keys = page, keys  # keys: who gets the keyboard back
        self.item: Optional[ClipItem] = None
        self.tags: list[str] = []
        self.problem = ""
        self._saving = False
        self._tall = 0  # of all the tags
        self.setFixedWidth(self.W)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(T.S1)
        v.addWidget(label("Tags", "strong"))
        self.new = QLineEdit()
        self.new.setPlaceholderText("Add a tag")
        self.new.setToolTip("Any word you like. Enter or a comma adds it (T)")
        self.new.setAccessibleName("Add a tag")
        self.new.setMaxLength(MAX_TAGS * (TAG_LENGTH + 2))
        self.found = QCompleter([], self)
        self.found.setCaseSensitivity(Qt.CaseInsensitive)
        self.found.setFilterMode(Qt.MatchContains)
        self.found.setMaxVisibleItems(8)
        self.found.popup().setStyleSheet(
            f"QListView {{ background:{T.RAISED}; border:1px solid {T.CONTROL}; outline:none; padding:4px; }}"
            f"QListView::item {{ padding:5px 8px; }}"
            f"QListView::item:selected, QListView::item:hover {{ background:{T.HOVER}; color:{T.TEXT}; }}")
        self.found.activated[str].connect(self._picked)
        self.new.setCompleter(self.found)
        self.new.textEdited.connect(self._typed)
        self.new.returnPressed.connect(self._add_typed)  # leaving the field does it too: see eventFilter
        v.addWidget(self.new)
        self.box = QScrollArea()
        self.box.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.box.setFocusPolicy(Qt.NoFocus)
        self.box.setFrameShape(QScrollArea.NoFrame)
        v.addWidget(self.box)
        v.addSpacing(T.S2)
        v.addWidget(label("Note", "strong"))
        self.note = QPlainTextEdit()
        self.note.setPlaceholderText("Anything worth remembering, or the replay code")
        self.note.setToolTip("Saved by itself (N)")
        self.note.setAccessibleName("Note")
        self.note.setTabChangesFocus(True)
        self.note.setMinimumHeight(56)
        self.note.setMaximumHeight(220)
        self.note.textChanged.connect(self._note_typed)
        v.addWidget(self.note, 1)
        v.addStretch()
        self._wait = QTimer(self, singleShot=True, interval=800, timeout=self.save)
        self.new.installEventFilter(self)
        self.note.installEventFilter(self)

    # ---- which clip
    def load(self, it: ClipItem) -> None:
        self._wait.stop()
        self.item, self.tags, self.problem = it, tags_of(it), ""
        self.new.clear()
        self.note.blockSignals(True)
        self.note.setPlainText(note_of(it))
        self.note.blockSignals(False)
        self._chips()

    def save(self) -> bool:
        """Write down what changed, but no tag you're still typing. False if it couldn't be; it's still here then."""
        self._wait.stop()
        it, note, tags = self.item, self.note.toPlainText().strip(), self.tags
        if not it or self._saving or (tags == tags_of(it) and note == note_of(it)) or not it.path.exists():
            return True
        self._saving = True
        try:
            retry(lambda: save_details(it, tags=tags, note=note))
        except OSError as e:
            if not self.problem:
                self.page.win.toast.pop("Note not saved yet", str(e), T.DANGER, 3000)
            self.problem = str(e)
            return False
        finally:
            self._saving = False
        self.problem = ""
        return True

    def finish(self) -> bool:
        """You're done with this clip: what's in the tag field is a tag now."""
        self._add_typed()
        return self.save()

    # ---- tags
    def _suggest(self) -> None:
        mine, used = {plain(t) for t in self.tags}, self.page.tags()
        self.found.model().setStringList([t for t in sorted(used, key=lambda t: (-used[t], plain(t)))
                                          if plain(t) not in mine])

    def _typed(self, text: str) -> None:
        if "," in text:
            self._add_typed()

    def _picked(self, tag: str) -> None:
        self._add(tag)
        QTimer.singleShot(0, self.new, self.new.clear)  # Qt puts the picked words in the field after this

    def _add_typed(self) -> None:
        text = self.new.text()
        self.new.clear()
        self._add(text)

    def _add(self, text: str) -> None:
        more = split_tags(text, self.page.tags())
        if more:
            self.set_tags(add_tags(self.tags, more))
            if not {plain(t) for t in more} <= {plain(t) for t in self.tags}:
                self.page.win.toast.pop("Not added", f"{MAX_TAGS} tags is the most a clip can have.", T.WARN, 2500)

    def set_tags(self, tags: list[str]) -> None:
        if tags != self.tags:
            self.tags = tags
            self._chips()
            self.save()

    def _chips(self) -> None:
        """The clip's tags as small buttons, as many on a line as fit. Pressing one takes it off."""
        w, x, y = QWidget(), 0, 0
        w.setObjectName("page")
        room = self.W - 12  # a scroll bar may come
        for t in self.tags:
            b = button(t.replace("&", "&&") + "\u00a0", lambda t=t: self._remove(t), icon="close", tip=f"Take off {t}")
            b.setParent(w)
            b.setLayoutDirection(Qt.RightToLeft)
            b.setIcon(icons.icon("close", T.TEXT_2, 10))
            b.setIconSize(QSize(10, 10))
            b.setStyleSheet("padding:0 8px; min-height:0; font-weight:normal;")
            b.setAccessibleName(f"Tag {t}, press to take it off")
            b.installEventFilter(self.keys)
            wide = min(b.sizeHint().width(), room)
            if x and x + wide > room:
                x, y = 0, y + T.H_SMALL + T.S1
            b.setGeometry(x, y, wide, T.H_SMALL)
            x += wide + T.S1
        self._tall = y + T.H_SMALL if self.tags else 0
        w.setFixedSize(self.W - 8, self._tall)
        self.box.setWidget(w)
        self._fit()
        self._suggest()

    def _fit(self) -> None:
        others = 190  # the two titles, the field and a small note
        self.box.setVisible(bool(self.tags))
        self.box.setFixedHeight(min(self._tall, max(T.H_SMALL, self.height() - others)))

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit()

    def _remove(self, tag: str) -> None:
        self.keys.setFocus()  # the button is about to go
        QTimer.singleShot(0, self, lambda: self.set_tags([t for t in self.tags if t != tag]))

    # ---- note
    def _note_typed(self) -> None:
        if len(text := self.note.toPlainText()) > NOTE_LENGTH:
            at = self.note.textCursor().position()
            self.note.blockSignals(True)
            self.note.setPlainText(text[:NOTE_LENGTH])
            c = self.note.textCursor()
            c.setPosition(min(at, NOTE_LENGTH))
            self.note.setTextCursor(c)
            self.note.blockSignals(False)
        self._wait.start()

    def eventFilter(self, obj, e) -> bool:
        kind = e.type()
        if kind in (QEvent.KeyPress, QEvent.ShortcutOverride) and e.key() == Qt.Key_Escape:
            e.accept()  # out of the field, not out of the clip
            if kind == QEvent.KeyPress:
                if obj is self.new:
                    self.new.clear()
                self.keys.setFocus()
            return True
        if obj is self.new and kind == QEvent.ShortcutOverride and e.key() in (Qt.Key_Up, Qt.Key_Down):
            e.accept()
            return True
        if obj is self.new and not self.new.text() and (
                kind == QEvent.MouseButtonRelease or (kind == QEvent.KeyPress and e.key() == Qt.Key_Down)):
            if self.found.model().rowCount():  # the tags you already use
                self.found.setCompletionPrefix("")
                self.found.complete()
        if obj is self.note and kind == QEvent.FocusOut:
            self.save()
        if obj is self.new and kind == QEvent.FocusOut and e.reason() not in (
                Qt.ActiveWindowFocusReason, Qt.PopupFocusReason):  # a game came to the front: you're still typing
            self._add_typed()
        return super().eventFilter(obj, e)


class ClipPage(QWidget):
    """Watch and edit one saved clip: the same player, trimming and keys as Review."""

    def __init__(self, page: "LibraryPage"):
        super().__init__()
        self.page, self.win = page, page.win
        self.items: list[ClipItem] = []
        self.i = 0
        self._busy = False
        self._loaded: Optional[Path] = None
        self._away = False  # a game came to the front while you were typing a name: you haven't finished it
        self._draft = None  # (clip, trim) while the player is closed because you went into the game
        self.v = v = QVBoxLayout(self)
        self.MARGINS = (T.MARGIN, T.S4, T.MARGIN, T.S4)
        v.setContentsMargins(*self.MARGINS)
        v.setSpacing(T.S3)

        self.head = QWidget()
        hv = QVBoxLayout(self.head)
        hv.setContentsMargins(0, 0, 0, 0)
        hv.setSpacing(T.S1)
        row = QHBoxLayout()
        row.setSpacing(T.S2)
        self.back = button("Back", self.close_clip, icon="back", tip="Back to the clips (Esc)")
        row.addWidget(self.back)
        self.name = NameEdit()
        self.name.setFont(T.Fonts.role("play"))
        self.name.setAttribute(Qt.WA_Hover)
        self.name.setAccessibleName("Clip name")
        self.name.setMinimumWidth(140)
        self.name.setMaxLength(100)
        self.name.setToolTip("Click to rename (F2). Enter saves, Esc cancels.")
        self.name.editingFinished.connect(lambda: self._away or self.rename())
        row.addWidget(self.name, 1)
        self.pos = label("", "body", T.TEXT_2)
        row.addWidget(self.pos)
        self.prev = button("", lambda: self.step(-1), icon="chevron-up", tip="Previous clip (up arrow)")
        self.next = button("", lambda: self.step(1), icon="chevron-down", tip="Next clip (down arrow)")
        row.addWidget(self.prev)
        row.addWidget(self.next)
        hv.addLayout(row)
        self.info = Elided("", "body")
        self.info.setObjectName("sub")
        hv.addWidget(self.info)
        v.addWidget(self.head)

        self.player = Player(fullscreen=self.toggle_fullscreen)
        self.player.video.setMinimumHeight(180)
        v.addWidget(self.player, 1)
        # Tags and note go beside the picture, where a wide window has black bars; the timeline stays full width.
        self.details = Details(page, self)
        beside = QWidget()
        bh = QHBoxLayout(beside)
        bh.setContentsMargins(0, 0, 0, 0)
        bh.setSpacing(T.S4)
        self.player.layout().removeWidget(self.player.screen)
        bh.addWidget(self.player.screen, 1)
        bh.addWidget(self.details)
        self.player.layout().insertWidget(0, beside, 1)

        self.tools = QWidget()
        tv = QVBoxLayout(self.tools)
        tv.setContentsMargins(0, 0, 0, 0)
        tv.setSpacing(T.S3)
        self.trim = TrimRow(self.player, self.export)
        self.save_trim = button("Save trim", self.do_trim, "primary",
                                tip="Keep only the trimmed part (S). The full clip goes to Recently deleted.")
        self.trim.addWidget(self.save_trim)
        self.player.slider.trimChanged.connect(lambda: self.save_trim.setEnabled(self.player.slider.has_trim()))
        tv.addLayout(self.trim)
        low = QHBoxLayout()
        low.setSpacing(T.S2)
        low.addWidget(label("Hero", "body", T.TEXT_2))
        self.hero = Dropdown()
        self.hero.setAccessibleName("Hero")
        self.hero.setToolTip("Which hero this clip belongs to (H)")
        self.hero.setMinimumWidth(150)
        self.hero.setMaxVisibleItems(18)
        self.hero.activated.connect(self.retag)
        low.addWidget(self.hero)
        low.addStretch()
        self.fav = button("Favorite", self.toggle_fav, icon="star", tip="B")
        low.addWidget(self.fav)
        low.addWidget(button("Copy for Discord", self.copy, icon="copy",
                             tip="Makes a small copy you can paste into Discord (D). Uses your trim if there is one."))
        low.addWidget(button("Upload", self.upload, icon="upload", tip="Upload to YouTube"))
        low.addSpacing(T.S5)
        low.addWidget(button("Delete", self.delete, "danger", "delete", "Move to Recently deleted (Del)"))
        tv.addLayout(low)
        v.addWidget(self.tools)

        no_wheel(self)
        self.lists = {c.view(): c for c in self.findChildren(QComboBox)}
        for w in self.findChildren(QWidget):  # Tab reaches them; a click leaves the keys to the shortcuts below
            if isinstance(w, (QPushButton, QComboBox, QSlider)):
                w.setFocusPolicy(Qt.TabFocus)
                w.installEventFilter(self)
        for w in self.lists:
            w.installEventFilter(self)
        self.setFocusPolicy(Qt.StrongFocus)
        self.name.installEventFilter(self)
        self.player.video.installEventFilter(self)
        p = self.player
        once = (self.delete, self.export, self.do_trim, self.toggle_fullscreen, self.copy, self.toggle_fav,
                self.escape, self._pick_hero, p.toggle, p.toggle_mute, p.trim_to_action)
        for keys, fn in ((("F",), self.toggle_fullscreen), (("Escape",), self.escape), (("Space",), p.toggle),
                         (("Left",), lambda: p.seek(-2000)), (("Right",), lambda: p.seek(2000)),
                         (("Up",), lambda: self.step(-1)), (("Down",), lambda: self.step(1)),
                         ((",",), lambda: p.jump_marker(-1)), ((".",), lambda: p.jump_marker(1)),
                         (("Home",), p.to_start), (("I",), p.mark_in), (("O",), p.mark_out),
                         (("A",), p.trim_to_action), (("S",), self.do_trim), (("E",), self.export),
                         (("D",), self.copy), (("Delete",), self.delete), (("M",), p.toggle_mute),
                         (("B",), self.toggle_fav), (("H",), self._pick_hero), (("F2",), self._edit_name),
                         (("T",), lambda: self._type_in(self.details.new)),
                         (("N",), lambda: self._type_in(self.details.note))):
            for k in keys:
                QShortcut(QKeySequence(k), self, activated=fn, context=Qt.WidgetWithChildrenShortcut,
                          autoRepeat=fn not in once)

    # ---- showing clips
    def current(self) -> Optional[ClipItem]:
        return self.items[self.i] if 0 <= self.i < len(self.items) else None

    def open(self, items: list[ClipItem], i: int) -> None:
        self.items, self.i, self._draft = items, i, None
        self.show_clip()

    def show_clip(self) -> None:
        it = self.current()
        if not it:
            self.page.close_clip()
            return
        m = it.meta
        self.name.setText(it.title)
        self.name.setCursorPosition(0)  # a long name shows its start
        bits = [it.hero]
        if m.get("kills"):
            bits.append(plural(m["kills"], "kill"))
        if m.get("headshots"):
            bits.append(plural(m["headshots"], "headshot"))
        bits += [w for w, on in (("ultimate", m.get("ult_kills")), ("environmental", m.get("env_kills")),
                                 ("ate an ultimate", m.get("ult_eats"))) if on]
        bits.append(f"{it.when:%a %b} {it.when.day}, {it.when:%H:%M}")
        bits.append("Used in " + ", ".join(it.montages) if it.montages else "Not used in a montage yet")
        self.info.setText(" · ".join(bits))
        self.pos.setText(f"{self.i + 1} of {len(self.items)}")
        self.prev.setEnabled(self.i > 0)
        self.next.setEnabled(self.i < len(self.items) - 1)
        fill_hero_combo(self.hero, self.win.s)
        if self.hero.findText(it.hero) < 0:
            self.hero.addItem(it.hero)
        self.hero.setCurrentText(it.hero)
        self._show_fav()
        self.details.load(it)
        self._loaded = None
        self.load()
        self.save_trim.setEnabled(False)
        self.setFocus()

    def load(self) -> None:
        """Load the clip unless you're in game (saves memory) or it isn't on screen."""
        it = self.current()
        if self._busy or not it or self.win.gaming or not self.isVisible() or self._loaded == it.path:
            return
        self._loaded = it.path
        self.player.start_at_action = self.win.s["general"].get("start_at_action", True)
        self.player.load(it.path, self.win.isActiveWindow(), it.meta.get("markers"), it.meta.get("audio_tracks"),
                         trim=self._draft[1] if self._draft and self._draft[0] == it.path else None)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.load()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.details.save()
        self.unload()
        if self.win.is_full:
            self.toggle_fullscreen()

    def unload(self) -> None:
        if self._loaded and self.player.slider.max:  # 0: it hadn't opened yet, so the trim is still to come
            trim = self.player.trim_seconds() if self.player.slider.has_trim() else None
            self._draft = (self._loaded, trim) if trim else None
        self.player.release()
        self._loaded = None

    def _leave(self) -> bool:
        """Before another clip takes this one's place: save its tags and note. False means stay."""
        return self.details.finish() or confirm(
            self.win, "The note couldn't be saved", f"{self.details.problem}\n\nIf you go on, what you typed is lost.",
            "Go on without it", "Stay", danger=True)

    def step(self, d: int) -> None:
        if not self._busy and 0 <= self.i + d < len(self.items) and self._save_name() and self._leave():
            self.i += d
            self._draft = None
            self.show_clip()

    # ---- changing clips
    def _change(self, fn, problem: str) -> Optional[Path]:
        """Let go of the file, change it, then show it again. fn returns the clip's new path."""
        from .recorder import read_sidecar
        it = self.current()
        if self._busy or not it or not self._leave():
            return None
        self._busy = True
        self.unload()
        try:
            new = retry(fn)
            self.items[self.i] = ClipItem(new, read_sidecar(new))
            if self._draft:  # the same clip under another name; do_trim has already dropped a trim it saved
                self._draft = (new, self._draft[1])
            self.page.dirty = True
            return new
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, problem, widgets.why_not(e, it.path))
            return None
        finally:
            self._busy = False
            self.show_clip()

    # In full screen none of these can be seen, so their keys do nothing.
    def _type_in(self, field: QWidget) -> None:
        if not self.win.is_full:
            field.setFocus()

    def _edit_name(self) -> None:
        if not self.win.is_full:
            self.name.setFocus()
            self.name.selectAll()

    def _pick_hero(self) -> None:
        if not self.win.is_full:
            self.hero.showPopup()

    def _save_name(self) -> bool:
        """Save a name you're still typing. False if that didn't work."""
        it, name = self.current(), self.name.text().strip()
        if not it or not name or name == it.title:
            return True
        self.rename()
        return self.current().title == name

    def rename(self) -> None:
        it, name = self.current(), self.name.text().strip()
        if self._busy or not it or name == it.title:
            return
        if not name:
            self.name.setText(it.title)
            return
        if self._change(lambda: self.win.store.rename(it, name), "Couldn't rename clip"):
            self.win.toast.pop("Renamed", name, T.GOOD, 1500)

    def retag(self, *_a) -> None:
        it, hero = self.current(), self.hero.currentText()
        if it and (hero != it.hero or self.win.store.unsure(it)):  # Unknown on purpose is a choice too
            self._change(lambda: self.win.store.retag(it, hero), "Couldn't change hero")

    def do_trim(self) -> None:
        it = self.current()
        if self._busy or not it or not self.player.slider.has_trim():
            return
        from . import editing as E
        a, b = self.player.trim_seconds()
        tmp = DATA_DIR / "tmp" / f"{it.path.stem}.mp4"
        tmp.parent.mkdir(parents=True, exist_ok=True)

        def work() -> Path:
            if not tmp.exists():  # a retry after a brief file lock doesn't encode again
                run_with_progress(self, "Trimming…",
                                  lambda cb: E.export_trim(it.path, tmp, a, b, cb, all_tracks=True))
            new = self.win.store.swap_in_trim(it.path, tmp, E.probe(it.path).duration, a, b)
            self._draft = None
            return new

        tmp.unlink(missing_ok=True)
        try:
            if new := self._change(work, "Couldn't trim clip"):
                self.page.grid.list.refresh(new)  # the picture is from the longer clip
                self.win.toast.pop("Trimmed", f"Now {b - a:.1f}s. The full clip is in Recently deleted.", T.GOOD, 2500)
        finally:
            tmp.unlink(missing_ok=True)

    def toggle_fav(self) -> None:
        it = self.current()
        if it and not self._busy:
            try:
                retry(lambda: self.page.toggle_fav(it))
            except OSError as e:
                self.win.toast.pop("Couldn't change favorites", str(e), T.DANGER, 3000)
            self._show_fav()

    def _show_fav(self) -> None:
        on = bool(self.current().meta.get("fav"))
        self.fav.setText("Unfavorite" if on else "Favorite")
        self.fav.setIcon(icons.icon("star-filled" if on else "star", T.ACCENT if on else T.TEXT, 16, 5))

    def copy(self) -> None:
        it = self.current()
        if it and not self._busy:
            self.player.player.pause()
            copy_for_discord(self.win, it, self.player.trim_seconds() if self.player.slider.has_trim()
                                     else None)

    def export(self) -> None:
        it = self.current()
        if it and not self._busy:
            self.player.player.pause()
            ExportDialog(it, self.win.s, self.player.trim_seconds(), self.win).exec()

    def upload(self) -> None:
        it = self.current()
        if it and not self._busy:
            self.player.player.pause()
            UploadDialog(it, self.win.s, self.win).exec()

    def delete(self) -> None:
        it = self.current()
        if self._busy or not it:  # X again while this clip is still being deleted
            return
        self.details.finish()  # it comes along to Recently deleted
        self._busy = True
        self.unload()
        try:
            gone, problems = self.page.delete([it])
        finally:
            self._busy = False
        if gone or GONE in problems:
            self.items.pop(self.i)
            self.i = max(0, min(self.i, len(self.items) - 1))
        if gone:
            self.win.toast.pop("Deleted", f"{it.title}. Ctrl+Z brings it back.", T.DANGER, 2500)
        if problems:
            QMessageBox.warning(self, "Couldn't delete clip", problems[0])
        self.show_clip()

    # ---- leaving / full screen
    def escape(self) -> None:
        if self.win.is_full:
            self.toggle_fullscreen()
        elif self.player.slider.has_trim():
            self.player.clear_trim()
        else:
            self.close_clip()

    def close_clip(self) -> None:
        if self._busy:
            return
        self._save_name()  # the field may have lost the keyboard to a game, with a name still in it
        if self._leave():
            self.page.close_clip()

    def toggle_fullscreen(self) -> None:
        on = not self.win.is_full
        self.head.setVisible(not on)
        self.tools.setVisible(not on)
        self.details.setVisible(not on)
        self.v.setContentsMargins(*((0, 0, 0, 8) if on else self.MARGINS))
        self.win.set_fullscreen(on)
        self.setFocus()

    def eventFilter(self, obj, e) -> bool:
        if e.type() == QEvent.ShortcutOverride and obj is not self.name:
            box = obj if isinstance(obj, QComboBox) else self.lists.get(obj)
            # Space presses the button you've tabbed to, and only that. An open list keeps every key.
            if e.key() == Qt.Key_Space or (box and box.view().isVisible()):
                e.accept()
                return e.key() not in (Qt.Key_Return, Qt.Key_Enter)  # the list only chooses if it sees this too
        if obj is self.player.video and e.type() == QEvent.MouseButtonDblClick:
            self.toggle_fullscreen()
            return True
        if obj is self.name and e.type() in (QEvent.FocusIn, QEvent.FocusOut):
            self._away = e.type() == QEvent.FocusOut and e.reason() == Qt.ActiveWindowFocusReason
        if obj is self.name and e.type() in (QEvent.KeyPress, QEvent.ShortcutOverride):
            if e.key() == Qt.Key_Escape:
                e.accept()
                if e.type() == QEvent.KeyPress:
                    it = self.current()
                    self.name.setText(it.title if it else "")
                    self.setFocus()
                return True
            if e.key() in (Qt.Key_Return, Qt.Key_Enter) and e.type() == QEvent.KeyPress:
                self.setFocus()  # leaving the field saves the name
                return True
        return super().eventFilter(obj, e)


# =============================================================================== recently deleted
class DeletedPage(QWidget):
    """Clips you deleted lately, and how long they stay. There's no way to delete for good here on purpose."""

    def __init__(self, page: "LibraryPage"):
        super().__init__()
        self.page, self.win = page, page.win
        v = QVBoxLayout(self)
        v.setContentsMargins(T.MARGIN, T.MARGIN, T.MARGIN, T.S4)
        v.setSpacing(T.S4)
        self.header = PageHeader("RECENTLY DELETED", " ")
        self.header.row.insertWidget(0, button("", page.show_clips, icon="back", tip="Back to your clips (Esc)"))
        self.header.row.insertSpacing(1, T.S1)
        self.all_btn = self.header.add(button("Select all", self._select_all, "quiet", tip="Ctrl+A"))
        self.restore_btn = self.header.add(button("Restore", self.restore, "primary", "undo",
                                                  "Put the selected clips back where they were"))
        v.addWidget(self.header)
        self.empty = EmptyState()
        v.addWidget(self.empty, 1)
        self.list = ClipView("grid", self.win.s, self.win.thumbs)
        self.list.describe = self._describe
        self.list.selection_changed.connect(self._sel_changed)
        self.list.menu_requested.connect(self._menu)
        v.addWidget(self.list, 1)
        QShortcut(QKeySequence("Escape"), self, activated=page.show_clips, context=Qt.WidgetWithChildrenShortcut)

    def days(self) -> float:
        return float(self.win.s["general"].get("bin_days", 7))

    def _describe(self, it: ClipItem) -> tuple[str, str]:
        at = binned_at(it)
        left = (at + timedelta(days=self.days()) - datetime.now()).total_seconds()
        stays = (f"{plural(int(left // 86400) + 1, 'day')} left" if left > 86400 else
                 f"{plural(int(left // 3600) + 1, 'hour')} left" if left > 0 else "Leaving soon")
        full = (it.meta.get("binned") or {}).get("reason") == "trimmed"
        day = "today" if at.date() == datetime.now().date() else f"{at:%b} {at.day}"
        return stays, f"{'Before trim' if full else 'Deleted'} {day}, {at:%H:%M}"

    def populate(self) -> None:
        items = self.win.store.binned_clips()
        self.list.set_items(items)
        if away := "" if items else self.win.store.offline():
            self.empty.set("warning", "These clips are out of reach", away, ("Look again", self.populate))
        else:
            self.empty.set("delete", "Nothing deleted lately", "Clips you delete wait here, so you can change your "
                           "mind.", ("Back to clips", self.page.show_clips))
        n = self.days()
        self.header.set_sub(f"Clips stay here for {plural(int(n) if n == int(n) else n, 'day')}, then move to the "
                            "Windows Recycle Bin." if n > 0 else "Clips move on to the Windows Recycle Bin within "
                            "the hour.")
        self.list.setVisible(bool(items))
        self.empty.setVisible(not items)
        self.all_btn.setVisible(bool(items))
        self.restore_btn.setVisible(bool(items))
        self._sel_changed()

    def _select_all(self) -> None:
        self.list.selectAll()
        self.list.setFocus()

    def _sel_changed(self) -> None:
        n = len(self.list.selected_rows())
        self.restore_btn.setEnabled(n > 0)
        self.restore_btn.setText(f"Restore {n}" if n > 1 else "Restore")

    def _menu(self, _row: int, pos: QPoint) -> None:
        m = Menu(self)
        m.addAction(self.restore_btn.text(), self.restore)
        m.exec(pos)
        m.deleteLater()

    def restore(self) -> None:
        for it in self.list.selected_items():
            if not it.path.exists():
                continue  # moved on to the Recycle Bin, or already restored
            if self.win.restore_clip(was_kept(it, self.win.store.review_dir)) is None:
                break  # it has said why
        self.populate()


# =============================================================================== storage
class HeroBar(QPushButton):
    """One hero's share of the space. Opens that hero's clips."""

    def __init__(self, hero: str, color: str, clips: int, size: int, share: float):
        super().__init__()
        self.hero, self.color, self.clips, self.size_, self.share = hero, QColor(color), clips, size, share
        self.setAccessibleName(f"{hero}, {plural(clips, 'clip')}, {space(size)}")
        self.setToolTip(f"Show {hero} clips" if hero != "Unknown" else "Show clips without a hero")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setFixedHeight(T.H_ROW)
        self.setAttribute(Qt.WA_Hover)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.underMouse() or self.isDown():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(T.HOVER))
            p.drawRoundedRect(r, T.R_CONTROL, T.R_CONTROL)
        x, w = r.left() + T.S2, r.width() - 2 * T.S2
        p.setFont(T.Fonts.role("body"))
        words = f"{plural(self.clips, 'clip')} · {space(self.size_)}"
        right = p.fontMetrics().horizontalAdvance(words) + 4
        line = QRectF(x, r.top() + 4, w, 22)
        p.setPen(QColor(T.TEXT))
        p.drawText(line, Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.hero, Qt.ElideRight, int(w - right - T.S3)))
        p.setPen(QColor(T.TEXT_2))
        p.drawText(line, Qt.AlignRight | Qt.AlignVCenter, words)
        bar = QRectF(x, r.bottom() - 11, w, 5)
        p.setPen(Qt.NoPen)
        for part, color in ((1.0, QColor(T.LINE)), (self.share, self.color)):
            p.setBrush(color)
            p.drawRoundedRect(QRectF(bar.left(), bar.top(), max(5.0, w * part), 5), 2.5, 2.5)
        if T.shows_focus(self):
            T.focus_ring(p, T.slant_path(r, 0))


class StoragePage(QWidget):
    """What takes the space, and which clips could go. It only ever selects them: deleting is up to you."""
    AT_ONCE = 10  # clips in one suggestion
    WIDE = 1000

    def __init__(self, page: "LibraryPage"):
        super().__init__()
        self.page, self.win = page, page.win
        v = QVBoxLayout(self)
        v.setContentsMargins(T.MARGIN, T.MARGIN, T.MARGIN, T.S4)
        v.setSpacing(T.S4)
        self.header = PageHeader("STORAGE", " ")
        self.header.row.insertWidget(0, button("", page.show_clips, icon="back", tip="Back to your clips (Esc)"))
        self.header.row.insertSpacing(1, T.S1)
        v.addWidget(self.header)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFocusPolicy(Qt.NoFocus)
        v.addWidget(self.scroll, 1)
        bar = self.scroll.verticalScrollBar()  # it takes its room from the margin, so the cards stay put
        bar.rangeChanged.connect(lambda _low, high: self._room_for(bar.sizeHint().width() if high else 0))
        self.columns: Optional[QBoxLayout] = None
        self.picks: list[tuple[QPushButton, list[ClipItem]]] = []
        QShortcut(QKeySequence("Escape"), self, activated=page.show_clips, context=Qt.WidgetWithChildrenShortcut)

    def _drive(self) -> Optional[tuple[str, int, int]]:
        """(name, free, total) of the drive the clips are on."""
        d = self.win.store.save_dir
        try:
            u = shutil.disk_usage(next(p for p in (d, *d.parents) if p.exists()))
            return d.drive or "your drive", u.free, u.total
        except (OSError, StopIteration):
            return None

    def suggestions(self) -> list[tuple[str, str, list[ClipItem]]]:
        """(name, how to sort the library, clips): used in a montage and not a favorite."""
        page = self.page
        done = [c for c in page.known() if c.montages and not c.meta.get("fav")]
        if not done:
            return []
        if len(done) <= self.AT_ONCE:
            return [("All of them" if len(done) > 1 else done[0].title, "Largest files",
                     sorted(done, key=page.size, reverse=True))]
        return [("The biggest", "Largest files", sorted(done, key=page.size, reverse=True)[:self.AT_ONCE]),
                ("The oldest", "Oldest", sorted(done, key=page.when)[:self.AT_ONCE])]

    def populate(self) -> None:
        clips, size = self.page.clips(), self.page.size
        store, total = self.win.store, sum(map(size, self.page.known()))
        body = QWidget()
        body.setObjectName("page")
        v = QVBoxLayout(body)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(T.S3)
        top = QHBoxLayout()
        top.setSpacing(T.S3)
        binned, waiting, days = store.binned_clips(), store.review_clips(), self.page.deleted.days()
        drive = self._drive()
        tiles = [("Library", space(total), plural(len(clips), "clip"), ""),
                 ("Review", space(folder_size(store.review_dir)), f"{plural(len(waiting), 'clip')} waiting", ""),
                 ("Recently deleted", space(folder_size(store.bin_dir)),
                  f"{plural(len(binned), 'clip')}, for {plural(int(days) if days == int(days) else days, 'day')}"
                  if binned and days > 0 else plural(len(binned), "clip"), "")]
        if drive:
            low = drive[1] < 10 * 1024 ** 3
            tiles.append((f"Free on {drive[0]}", space(drive[1]), f"of {space(drive[2])}" + (", running low" * low),
                          T.WARN if low else ""))
        for name, number, more, color in tiles:
            tile = StatTile(name, color or T.TEXT)
            tile.set(number, more)
            top.addWidget(tile, 1)
        v.addLayout(top)

        self.columns = QBoxLayout(QBoxLayout.LeftToRight)
        self.columns.setSpacing(T.S3)
        left, lv = card(gap=T.S1)
        lv.setContentsMargins(T.S2, T.S4, T.S2, T.S3)  # the bars light up a little wider than their words
        head = label("By hero", "section")
        head.setContentsMargins(T.S2, 0, 0, 0)
        lv.addWidget(head)
        lv.addSpacing(T.S1)
        sizes: Counter[str] = Counter()
        for c in clips:
            sizes[c.hero] += size(c)
        counts = Counter(c.hero for c in clips)
        most, extra = max(sizes.values(), default=0) or 1, self.win.s["heroes"].get("extra")
        for hero, n in sizes.most_common():
            b = HeroBar(hero, ROLE_COLORS.get(role_of(hero, extra), T.MUTED), counts[hero], n, n / most)
            b.clicked.connect(lambda _=False, h=hero: self.page.open_hero(h))
            lv.addWidget(b)
        if not clips:
            none = label(store.offline() or "No clips yet. Clips you keep in Review show up here.", "body",
                         T.TEXT_2, wrap=True)
            none.setContentsMargins(T.S2, 0, T.S2, 0)
            lv.addWidget(none)
        lv.addStretch()

        right, rv = card()
        rv.addWidget(label("Clips you could let go", "section"))
        rv.addWidget(label("Already used in a montage, and not a favorite.", "body", T.TEXT_2, wrap=True))
        self.picks = []
        for name, sort, items in self.suggestions():
            row = QHBoxLayout()
            row.setSpacing(T.S2)
            words = QVBoxLayout()
            words.setSpacing(0)
            words.addWidget(Elided(name, "strong"))
            words.addWidget(label(f"{plural(len(items), 'clip')} · {space(sum(map(size, items)))}", "caption", T.MUTED))
            row.addLayout(words, 1)
            b = button("Select it" if len(items) == 1 else "Select them",
                       lambda i=items, s=sort: self.page.show_picked(i, s),
                       tip="Shows them selected in the library, so you can look before you delete")
            row.addWidget(b)
            self.picks.append((b, items))
            rv.addLayout(row)
        rv.addWidget(label("This only selects clips. Nothing goes until you press Delete." if self.picks else
                           "Nothing to suggest right now.", "caption", T.MUTED, wrap=True))
        self.right = right
        self.columns.addWidget(left, 3)
        self.columns.addWidget(right, 2)
        v.addLayout(self.columns)
        v.addStretch(1)  # all of the room to spare, or the cards would share it
        old = self.scroll.verticalScrollBar().value()
        self.scroll.setWidget(body)
        QTimer.singleShot(0, self, lambda: self.scroll.verticalScrollBar().setValue(old))
        self.header.set_sub("Where the space goes, and clips you could let go.")
        self._turn()

    def _room_for(self, bar: int) -> None:
        self.layout().setContentsMargins(T.MARGIN, T.MARGIN, T.MARGIN - bar, T.S4)
        self.header.layout().setContentsMargins(0, 0, bar, 0)

    def _turn(self) -> None:
        """Side by side when there's room, else the suggestions first."""
        if self.columns:
            wide = self.width() >= self.WIDE
            self.columns.setDirection(QBoxLayout.LeftToRight if wide else QBoxLayout.BottomToTop)
            self.columns.setAlignment(self.right, Qt.AlignTop if wide else Qt.Alignment())

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._turn()


# =============================================================================== the page
class LibraryPage(QStackedWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self._dirty = True
        self._clips: list[ClipItem] = []
        self._facts: dict[Path, tuple[datetime, int]] = {}  # each clip's own date, and its size
        self._seen = 0
        self._stale = False  # read again, for another page perhaps, but not shown here yet
        self.setObjectName("page")
        self.heroes, self.grid, self.clip = HeroGrid(self), ClipGrid(self), ClipPage(self)
        self.deleted, self.storage = DeletedPage(self), StoragePage(self)
        for w in (self.heroes, self.grid, self.clip, self.deleted, self.storage):
            w.setObjectName("page")
            self.addWidget(w)
        self.setCurrentIndex(CLIPS)

    # ---- the clips on disk
    @property
    def dirty(self) -> bool:
        """The clips have changed since they were last read. If they're on screen, they're shown again."""
        return self._dirty

    @dirty.setter
    def dirty(self, on: bool) -> None:
        self._dirty = on
        if on:
            QTimer.singleShot(0, self, self._catch_up)

    def _catch_up(self) -> None:
        if self._dirty and self.isVisible() and not self.win.gaming:
            self.refresh()

    def _stamp(self) -> int:
        """Changes when another program (the montage maker) edits a clip's details."""
        try:
            return max((p.stat().st_mtime_ns for p in self.win.store.save_dir.rglob("*.json")), default=0)
        except OSError:
            return 0

    def clips(self) -> list[ClipItem]:
        if (stamp := self._stamp()) != self._seen:
            self._seen, self._dirty = stamp, True
        if self._dirty:
            self._clips = self.win.store.saved_clips()
            self._facts.clear()
            self._dirty, self._stale = False, True
        self._clips = [c for c in self._clips if c.path.exists()]  # deleted or moved in Explorer
        return self._clips

    def known(self) -> list[ClipItem]:
        """The clips as they were last read, without looking at the disk: for filtering while you type."""
        return self._clips

    def tags(self) -> Counter[str]:
        """Every tag in use, and on how many clips."""
        return Counter(t for c in self._clips for t in tags_of(c))

    def _fact(self, it: ClipItem) -> tuple[datetime, int]:
        f = self._facts.get(it.path)
        if f is None:
            try:
                size = it.path.stat().st_size
                f = it.when.replace(tzinfo=None), size
            except (OSError, TypeError, ValueError):
                f = datetime.min, 0
            self._facts[it.path] = f
        return f

    def when(self, it: ClipItem) -> datetime:
        return self._fact(it)[0]

    def size(self, it: ClipItem) -> int:
        return self._fact(it)[1]

    def teach_again(self) -> set[str]:
        """Heroes that were taught while something covered their ability icons."""
        eng = self.win.runner.engine if self.win.runner else None
        return set(eng.hero_det.unusable) if eng else set()

    # ---- which view
    def showEvent(self, e) -> None:
        super().showEvent(e)
        if self._dirty or self._stale or self._stamp() != self._seen or self.currentIndex() in (DELETED, STORAGE):
            self.refresh()

    def refresh(self) -> None:
        if self.currentIndex() == HEROES:
            self.heroes.build()
        elif self.currentIndex() == CLIPS:
            self.grid.populate()
        elif self.currentIndex() == DELETED:
            self.deleted.populate()
        elif self.currentIndex() == STORAGE:
            self.storage.populate()
        self._stale = False

    def reload(self) -> None:
        self._dirty = True
        self.refresh()

    def show_heroes(self) -> None:
        self.setCurrentIndex(HEROES)
        self.heroes.setFocus()

    def show_clips(self) -> None:
        """Every hero's clips, with the filters as you left them."""
        if self.grid.hero:
            self.open_hero(None)
            return
        self.setCurrentIndex(CLIPS)
        self.grid.populate()
        self.grid.list.setFocus()

    def show_deleted(self) -> None:
        self.deleted.populate()
        self.setCurrentIndex(DELETED)
        self.deleted.list.setFocus()

    def show_storage(self) -> None:
        self.setCurrentIndex(STORAGE)
        self.storage.populate()
        self.storage.setFocus()

    def show_picked(self, items: list[ClipItem], sort: str) -> None:
        """Storage's suggestions, selected among the clips."""
        self.setCurrentIndex(CLIPS)
        self.grid.show_picked(items, sort)
        self.grid.list.setFocus()

    def open_hero(self, hero: Optional[str]) -> None:
        self.grid.show_hero(hero)
        self.setCurrentIndex(CLIPS)
        self.grid.list.setFocus()

    def focus_search(self) -> None:
        """Ctrl+F."""
        if self.currentIndex() == CLIP:
            self.close_clip()
        elif self.currentIndex() != CLIPS:
            self.show_clips()
        self.grid.focus_search()

    def home(self) -> None:
        """LIBRARY pressed again: back to all the clips."""
        self.clip.close_clip() if self.currentIndex() == CLIP else self.show_clips()

    def open_clip(self, items: list[ClipItem], i: int) -> None:
        self.setCurrentIndex(CLIP)
        self.clip.open(items, i)

    def close_clip(self) -> None:
        self.setCurrentIndex(CLIPS)  # first: leaving the clip saves a name you were still typing
        several, last = len(self.grid.selected()) > 1, self.clip.current()
        self.grid.populate()  # keeps your place in the list
        if last and not several:
            row = self.grid.list.row_of(last.path)
            if row >= 0:
                self.grid.list.set_current_row(row)
        self.grid.list.setFocus()

    # ---- changes shared by the views
    def toggle_fav(self, it: ClipItem) -> None:
        save_details(it, fav=not it.meta.get("fav"))

    def delete(self, items: list[ClipItem]) -> tuple[list[ClipItem], list[str]]:
        """To Recently deleted. Returns the clips that went, and what was wrong with the others."""
        gone, problems, binned = [], [], []
        for it in items:
            try:
                if there := bin_clip(self.win.store, it):
                    binned.append(was_kept(there, self.win.store.review_dir))
                    gone.append(it)
                else:
                    problems.append(GONE)
                    self.dirty = True
            except OSError as e:  # also a clip that a montage is being made from
                problems.append(str(e))
        if gone:
            self.win.note_binned(binned)  # together, so one Ctrl+Z brings them all back
            if kept := sum(b.meta["binned"]["reason"] == "kept" for b in binned):
                self.win.stats.add("deleted", n=-kept)  # it counted them, but only clips in Review tell your keep rate
            self.dirty = True
        return gone, problems

    def update_mode(self) -> None:
        self.heroes.update_mode()
        self.grid.update_mode()

    # the main window calls these when you go in and out of the game
    def unload(self) -> None:
        if self.currentIndex() == CLIP:
            self.clip.details.save()
        self.clip.unload()

    def load_current(self) -> None:
        self._catch_up()
        if self.currentIndex() == CLIP:
            self.clip.load()
