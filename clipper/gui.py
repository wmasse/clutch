"""CLUTCH: main window, pages, tray, hotkeys."""
from __future__ import annotations

import copy
import ctypes
import os
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QProcess, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel, QMainWindow,
                               QMenu, QMessageBox, QPushButton, QStackedWidget, QSystemTrayIcon, QVBoxLayout, QWidget)

from . import theme as T
from . import common
from .common import bin_clip, retry as _retry
from .engine import LiveRunner
from .library import LibraryPage
from .montage_page import MontagePage
from .review_page import ReviewPage
from .settings import APP_DIR, DATA_DIR, FROZEN, load_settings, save_settings
from .settings_page import SettingsPage
from .store import ClipItem, ClipStore
from .widgets import ThumbHub, hero_color, lbl


class Bridge(QObject):
    """Thread-safe hop from capture/keyboard threads onto the UI thread."""
    event = Signal(str, object)


# =============================================================================== Main window
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.s = load_settings()
        self.store = ClipStore(self.s)
        from .stats import Stats
        self.stats = Stats()
        # batch stat writes: nothing touches the disk mid-fight
        self._stats_timer = QTimer(self, interval=15000, timeout=self.stats.flush)
        self._stats_timer.start()
        self.bridge = Bridge()
        self.bridge.event.connect(self.on_event)
        self.thumbs = ThumbHub()
        self.toast = T.Toast()
        self.runner: LiveRunner | None = None
        self.gaming = False
        self._quitting = False
        self._binned: list[ClipItem] = []  # what you deleted since CLUTCH started, for undo
        self._session = {"kills": 0, "headshots": 0, "clips": 0}

        self.setWindowTitle("CLUTCH · Overwatch Auto-Clipper")
        self.setWindowIcon(T.app_icon())
        self.resize(1380, 860)
        # no fixed minimum: the layouts set it, so the window can't shrink past what its buttons need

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
        self.banner = QLabel()
        self.banner.setWordWrap(True)
        self.banner.setStyleSheet(f"background:rgba(255,77,94,0.14); color:{T.TEXT}; border-bottom:1px solid {T.DANGER};"
                                  "padding:10px 28px;")
        self.banner.hide()
        right.addWidget(self.banner)
        self.pages = QStackedWidget()
        self.review = ReviewPage(self)
        self.library = LibraryPage(self)
        self.montage_page = MontagePage(self)
        self.settings_page = SettingsPage(self)
        from .statspage import StatsPage
        self.stats_page = StatsPage(self)
        for p in (self.review, self.library, self.montage_page, self.stats_page, self.settings_page):
            self.pages.addWidget(p)
        right.addWidget(self.pages, 1)
        h.addLayout(right, 1)

        self._tray()
        self.settings_page.load()
        self.review.refresh()
        self._dark_titlebar()
        self.start_runner()
        if self.store.problem:
            self.show_banner(self.store.problem)
        self.register_hotkeys()
        # pick up clips saved by other tools / while the app was closed
        self._poll = QTimer(self, interval=5000, timeout=self._poll_review)
        self._poll.start()
        self.wizard = None
        self._sync_startup()
        self._cleanup_timer = QTimer(self, interval=3600_000, timeout=self.cleanup_review)
        self._cleanup_timer.start()
        QTimer.singleShot(20000, self.cleanup_review)
        if not self.s["general"].get("setup_done"):
            QTimer.singleShot(500, self.open_setup)

    # ---------------------------------------------------------------- layout bits
    def _sidebar(self) -> QWidget:
        side = QWidget()
        side.setObjectName("sidebar")
        side.setFixedWidth(250)
        v = QVBoxLayout(side)
        v.setContentsMargins(0, 26, 0, 18)
        v.setSpacing(2)
        logo = lbl("CLUTCH", font=T.Fonts.disp(38))
        logo.setStyleSheet(f"color:{T.ACCENT}; padding-left:22px;")
        v.addWidget(logo)
        tag = lbl("OVERWATCH AUTO-CLIPPER", "muted")
        tag.setStyleSheet(f"color:{T.MUTED}; padding-left:24px; font-size:10px; letter-spacing:2px;")
        v.addWidget(tag)
        v.addSpacing(26)

        self.nav = QButtonGroup(self)
        self.nav_btns = []
        for i, name in enumerate(["REVIEW", "LIBRARY", "MONTAGE", "STATS", "SETTINGS"]):
            b = QPushButton(name)
            b.setObjectName("nav")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            self.nav.addButton(b, i)
            self.nav_btns.append(b)
            v.addWidget(b)
        self.nav_btns[0].setChecked(True)
        self.nav.idClicked.connect(self._go)
        v.addStretch()

        card = QFrame()
        card.setObjectName("card")
        cv = QVBoxLayout(card)
        cv.setContentsMargins(14, 14, 14, 14)
        cv.setSpacing(10)
        row = QHBoxLayout()
        self.dot = T.StatusDot()
        row.addWidget(self.dot)
        self.state_lbl = lbl("STARTING", font=T.Fonts.disp(16))
        row.addWidget(self.state_lbl, 1)
        cv.addLayout(row)
        hr = QHBoxLayout()
        hr.addWidget(lbl("PLAYING", "muted"))
        hr.addStretch()
        self.hero_chip = T.HeroChip("UNKNOWN", T.MUTED)
        hr.addWidget(self.hero_chip)
        cv.addLayout(hr)
        stats = QHBoxLayout()
        self.stat_lbls = {}
        for key, name in (("kills", "KILLS"), ("headshots", "LETHAL HS"), ("clips", "CLIPS")):
            col = QVBoxLayout()
            col.setSpacing(0)
            n = lbl("0", font=T.Fonts.disp(24))
            n.setAlignment(Qt.AlignCenter)
            c = lbl(name, "muted")
            c.setAlignment(Qt.AlignCenter)
            c.setStyleSheet(f"color:{T.MUTED}; font-size:9px; letter-spacing:1px;")
            col.addWidget(n)
            col.addWidget(c)
            stats.addLayout(col)
            self.stat_lbls[key] = n
        cv.addLayout(stats)
        self.reset_btn = QPushButton("Reset kills and HS")
        self.reset_btn.setObjectName("mini")
        self.reset_btn.setCursor(Qt.PointingHandCursor)
        self.reset_btn.setToolTip("Sets these two back to 0. Your totals on the Stats page stay.")
        self.reset_btn.clicked.connect(self.reset_counters)
        cv.addWidget(self.reset_btn, 0, Qt.AlignCenter)
        btns = QHBoxLayout()
        self.pause_btn = QPushButton("Pause")
        self.pause_btn.setObjectName("ghost")
        self.pause_btn.clicked.connect(self.toggle_pause)
        clip = QPushButton("Clip now")
        clip.setObjectName("ghost")
        clip.clicked.connect(self.clip_now)
        btns.addWidget(self.pause_btn)
        btns.addWidget(clip)
        cv.addLayout(btns)
        self.hk_lbl = lbl("", "muted")
        self.hk_lbl.setAlignment(Qt.AlignCenter)
        self.hk_lbl.setWordWrap(True)
        self.hk_lbl.setStyleSheet(f"color:{T.MUTED}; font-size:10px;")
        cv.addWidget(self.hk_lbl)
        wrap = QHBoxLayout()
        wrap.setContentsMargins(14, 0, 14, 0)
        wrap.addWidget(card)
        v.addLayout(wrap)
        return side

    def _tray(self) -> None:
        self.tray = QSystemTrayIcon(T.app_icon(), self)
        self.tray.setToolTip("CLUTCH: Overwatch Auto-Clipper")
        m = QMenu()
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
        """Settings without calibration-derived regions merged in (what we write back)."""
        import json
        from .settings import DEFAULTS, SETTINGS_PATH, _merge
        data = {}
        if SETTINGS_PATH.exists():
            try:
                data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        s = _merge(DEFAULTS, data)
        s["heroes"] = copy.deepcopy(self.s["heroes"])
        return s

    def _emit(self, kind: str, data: dict) -> None:
        """Called from worker threads; harmless no-op once the window is gone."""
        try:
            self.bridge.event.emit(kind, data)
        except RuntimeError:
            pass

    def start_runner(self) -> None:
        self.runner = LiveRunner(self.s, self._emit)
        self.runner.paused = not self.s["general"]["start_watching_on_launch"]
        self.pause_btn.setText("Resume" if self.runner.paused else "Pause")
        self.runner.start()

    def apply_settings(self) -> None:
        if self.runner:
            self.runner.stop()
        self.s = load_settings()
        self.store.update(self.s)
        self._sync_startup()
        self.banner.hide()
        self.settings_page.load()
        self.start_runner()
        self.register_hotkeys()
        self.review.refresh()
        self.library.dirty = True

    def _sync_startup(self) -> None:
        if not FROZEN:  # only the installed app registers itself, never a dev run
            return
        from . import winutil
        want = bool(self.s["general"].get("start_with_windows"))
        try:
            if want != winutil.starts_with_windows():
                winutil.set_start_with_windows(want, sys.executable)
        except OSError as e:
            self.show_banner(f"Couldn't change Start with Windows: {e}")

    def cleanup_review(self) -> None:
        """Old deleted clips move on to the Recycle Bin, and long-forgotten review clips get deleted (only if
        you turned that on)."""
        from .store import old_review_clips
        if self.gaming:
            return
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
        s = self.raw_settings()
        s["heroes"]["manual_hero"] = hero
        save_settings(s)
        if self.runner:
            self.runner.set_manual_hero(hero)
        self.hero_chip.set((hero or "AUTO").upper(), hero_color(hero, self.s) if hero else T.MUTED)
        self.library.update_mode()

    HOTKEYS = [  # (settings key, action, short label for the sidebar)
        ("manual_clip_hotkey", "clip", "clip"),
        ("record_hotkey", "record", "record"),
        ("keep_last_hotkey", "keep", "keep last"),
        ("delete_last_hotkey", "delete", "bin last"),
        ("toggle_hotkey", "toggle", "pause"),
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
        self.hk_lbl.setText("\n".join(f"{g[k].upper():>7}   {lab}" for k, _, lab in self.HOTKEYS if g.get(k)))
        try:
            import keyboard
        except Exception as e:  # noqa: BLE001
            self.show_banner(f"Hotkeys unavailable: {e}")
            return
        self._unhook_hotkeys()
        bad = []
        for key, action, _ in self.HOTKEYS:
            combo = g.get(key, "").strip()
            if not combo:
                continue
            try:
                self._hk_handles.append(
                    keyboard.add_hotkey(combo, lambda a=action: self._emit("hotkey", {"a": a})))
            except Exception:  # noqa: BLE001 - unknown key name
                bad.append(combo)
        if bad:
            self.show_banner(f"Couldn't register hotkey(s): {', '.join(bad)}. Fix them in Settings > App.")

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
        self.toast.pop("Kept", f"{it.hero}  ·  {dst.name}", T.GOOD, 2000)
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
        self.toast.pop("Binned", f"{it.title}  ·  get it back in Library > Recently deleted", T.DANGER, 2000)
        if not self.gaming:
            self.review.refresh()
        else:
            self.set_review_count(len(items) - 1)

    def note_binned(self, item: ClipItem | None) -> None:
        """Call with what bin_clip returned."""
        if item:
            self.stats.add("deleted")
            self._binned.append(item)

    def undo_delete(self) -> Path | None:
        """Bring back the clip you deleted last. Returns where it is now, or None if there's nothing to undo."""
        while self._binned:
            item = self._binned.pop()
            if item.path.exists():
                return self.restore_clip(item)
        return None

    def restore_clip(self, item: ClipItem) -> Path | None:
        """Bring back any recently deleted clip."""
        try:
            path = _retry(lambda: self.store.restore(item))
        except OSError as e:
            QMessageBox.warning(self, "Couldn't restore clip", str(e))
            return None
        if (item.meta.get("binned") or {}).get("reason") == "deleted":
            self.stats.add("deleted", n=-1)
        self.library.dirty = True
        self.review.refresh()
        self.toast.pop("Restored", path.stem, T.GOOD, 1800)
        return path

    def toggle_record(self) -> None:
        if self.runner:
            self.runner.toggle_record()

    # ---------------------------------------------------------------- actions
    def toggle_pause(self) -> None:
        if not self.runner:
            return
        self.runner.paused = not self.runner.paused
        self.pause_btn.setText("Resume" if self.runner.paused else "Pause")
        self.tray_pause.setText("Resume" if self.runner.paused else "Pause")
        if self.s["general"]["sound_on_clip"]:
            from .winutil import beep
            threading.Thread(target=beep, args=("off" if self.runner.paused else "on",), daemon=True).start()

    def clip_now(self) -> None:
        if self.runner:
            self.runner.clip_now()

    def reset_counters(self) -> None:
        """Zero the sidebar's kills and lethal headshots. All-time stats aren't touched."""
        for key in ("kills", "headshots"):
            self._session[key] = 0
            self.stat_lbls[key].setText("0")

    def set_review_count(self, n: int) -> None:
        self.nav_btns[0].setText(f"REVIEW   ({n})" if n else "REVIEW")

    def set_montage_progress(self, pct: int | None) -> None:
        self.nav_btns[2].setText("MONTAGE" if pct is None else f"MONTAGE   ({pct}%)")

    def show_banner(self, msg: str) -> None:
        self.banner.setText(msg)
        if self.is_full:
            self._had_banner = True  # shown once you leave full screen
        else:
            self.banner.show()

    def set_gaming(self, on: bool) -> None:
        """While Overwatch has focus the window does as little as possible."""
        if on == self.gaming:
            return
        self.gaming = on
        self.thumbs.set_paused(on)
        self.dot.set_animating(not on)
        if on:
            self.review.unload()
            self.library.unload()
            self.montage_page.unload()
        else:  # back from the game: pick up clips saved meanwhile and load the one you're on
            self.review.refresh()
            self.review.load_current()
            self.library.load_current()
            self.montage_page.load_current()

    def changeEvent(self, e) -> None:
        super().changeEvent(e)
        if e.type() == QEvent.ActivationChange and self.isActiveWindow():
            self.review.load_current()
            self.library.load_current()
            self.montage_page.load_current()

    def _go(self, i: int) -> None:
        if i == 1 and self.pages.currentIndex() == 1:
            self.library.show_heroes()  # LIBRARY again: back to the hero list
        self.pages.setCurrentIndex(i)

    is_full = False

    def set_fullscreen(self, on: bool) -> None:
        """Full screen for the clip you're watching: this same window, without the sidebar."""
        if on == self.is_full:
            return
        self.is_full = on
        self.side.setVisible(not on)
        if on:
            self._was_max = self.isMaximized()
            self._had_banner = not self.banner.isHidden()
            self.banner.hide()
            self.showFullScreen()
        else:
            self.showMaximized() if self._was_max else self.showNormal()
            self.banner.setVisible(self._had_banner)

    def _poll_review(self) -> None:
        if self.gaming:
            return
        n = len(self.store.review_clips())
        if n != len(self.review.items):
            self.review.refresh()

    # ---------------------------------------------------------------- events
    def on_event(self, kind: str, d: dict) -> None:
        if kind == "state":
            st = d["state"]
            self.dot.set_state(st)
            self.state_lbl.setText({"watching": "WATCHING", "waiting": "WAITING",
                                    "paused": "PAUSED"}[st])
            self.set_gaming(st == "watching")
        elif kind in ("kill", "headshot"):
            key = "kills" if kind == "kill" else "headshots"
            self._session[key] += 1
            self.stats.add(key, self.runner.engine.hero if self.runner and self.runner.engine else "")
            self.stat_lbls[key].setText(str(self._session[key]))
        elif kind in ("death", "ult_kill"):  # for the Stats page afterwards; nothing shows while you play
            hero = self.runner.engine.hero if self.runner and self.runner.engine else ""
            self.stats.death(hero, d["kills"]) if kind == "death" else self.stats.add("ult_kills", hero)
        elif kind == "combo":
            self.dot.set_state("combo")
            self.state_lbl.setText("COMBO!")
        elif kind == "hero":
            hero = d["hero"]
            self.hero_chip.set(hero.upper(), hero_color(hero, self.s))
        elif kind == "clip":
            req, hero = d["req"], d["hero"]
            self._session["clips"] += 1
            if d.get("path"):
                self.stats.clip(hero, req.kills, req.headshots, req.label)
            self.stat_lbls["clips"].setText(str(self._session["clips"]))
            self.dot.set_state("watching" if self.gaming else "waiting")
            self.state_lbl.setText("WATCHING" if self.gaming else "WAITING")
            title = {"Double": "Double kill", "Triple": "Triple kill", "Quad": "Quad kill", "Penta": "Penta kill",
                     "TeamWipe": "Team wipe", "Manual": "Clipped", "EnvKill": "Environmental kill"}.get(req.label, req.label)
            hs = f", {req.headshots} lethal HS" if req.headshots else ""
            sub = f"{hero}  ·  {req.kills} kill{'s' * (req.kills != 1)}{hs}  ·  ready to review"
            if self.s["general"]["toast_on_clip"]:
                self.toast.pop(title, sub, hero_color(hero, self.s))
            if self.s["general"]["sound_on_clip"]:
                from .winutil import beep
                threading.Thread(target=beep, daemon=True).start()
            if not self.gaming:
                self.review.refresh()
        elif kind == "recorder":
            if not d["ok"]:
                self._recorder_msg = d["msg"]
                self.show_banner(d["msg"])
            elif getattr(self, "_recorder_msg", None) and self.banner.text() == self._recorder_msg:
                self._recorder_msg = None
                self.banner.hide()  # OBS problem fixed itself (e.g. you opened OBS)
        elif kind == "error":
            if d.get("fatal"):
                self.dot.set_state("error")
                self.state_lbl.setText("SETUP NEEDED")
            self.show_banner(d["msg"])
            if d["msg"].startswith("Saving clip failed"):
                # you're probably in game: say so on screen, not just in the app window
                self.toast.pop("Clip not saved", d["msg"].split(": ", 1)[-1], T.DANGER, 6000)
        elif kind == "relabeled":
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
        elif kind == "hotkey":
            {"clip": self.clip_now, "toggle": self.toggle_pause, "record": self.toggle_record,
             "keep": self.keep_last, "delete": self.delete_last}[d["a"]]()

    # ---------------------------------------------------------------- window
    def show_normal(self) -> None:
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized | Qt.WindowActive)
        self.raise_()
        self.activateWindow()
        self.review.refresh()
        self.library.load_current()

    def closeEvent(self, e) -> None:
        if self.s["general"]["minimize_to_tray"] and not self._quitting:
            e.ignore()
            if self.is_full:
                self.library.clip.toggle_fullscreen()
            self.review.unload()
            self.library.unload()
            self.montage_page.unload()
            self.hide()
            self.tray.showMessage("CLUTCH is still clipping", "Right-click the tray icon to quit.",
                                  QSystemTrayIcon.Information, 2500)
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
        return not self.montage_page.running or QMessageBox.question(
            self, "Quit CLUTCH", "A montage is still being made. Quit and lose it?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def quit(self) -> None:
        if not self._ok_to_quit():
            return
        self._quitting = True
        self._shutdown()
        QApplication.quit()

    def _shutdown(self) -> None:
        try:
            self.stats.flush()
        except OSError:
            pass
        self.montage_page.shutdown()
        if self.runner:
            self.runner.stop()
        try:
            self._unhook_hotkeys()
        except Exception:  # noqa: BLE001
            pass
        self.tray.hide()


INSTANCE_KEY = "clutch-ow-clipper-single-instance"


def _setup_logging() -> Path:
    """No console in the installed app: send output and crashes to data/clutch.log."""
    import logging
    import traceback
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    log = DATA_DIR / "clutch.log"
    if sys.stdout is None or sys.stderr is None or FROZEN:
        f = open(log, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - lives for the process
        sys.stdout = sys.stderr = f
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


def main() -> int:
    from PySide6.QtNetwork import QLocalServer, QLocalSocket

    _setup_logging()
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
    T.Fonts.init()
    app.setFont(QFont(T.Fonts.body, 10))
    app.setStyleSheet(T.stylesheet())
    w = MainWindow()
    server.newConnection.connect(lambda: (server.nextPendingConnection(), w.show_normal()))
    if "--tray" not in sys.argv:
        w.show()
    return app.exec()
