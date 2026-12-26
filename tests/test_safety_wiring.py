"""Clip safety as the app uses it: the daily backup, restoring, damaged or locked settings, drives that are away.

Everything here is in a temp folder; the registry, OBS and the running programs are never looked at."""
import copy
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from PySide6.QtCore import QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from clipper import (backup, backup_ui, gui, library, review_page, settings as S, settings_page as P, stats,  # noqa: E402
                     store, winutil)

PASSWORD = "hunter2-obs"


def until(cond, secs=8):
    end = time.time() + secs
    while time.time() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def app(tmp_path, monkeypatch):
    """start() opens CLUTCH on what's in the data folder, reading and saving the real way."""
    q = QApplication.instance() or QApplication([])
    gui.T.Fonts.init()
    data = tmp_path / "data"
    data.mkdir()
    for name, path in (("DATA_DIR", data), ("SETTINGS_PATH", data / "settings.json"),
                       ("CALIBRATION_PATH", data / "calibration.json")):
        monkeypatch.setattr(S, name, path)
    for m in (library, gui, review_page):
        monkeypatch.setattr(m, "DATA_DIR", data, raising=False)
    monkeypatch.setattr(store, "THUMBS", tmp_path / "thumbs")
    monkeypatch.setattr(store, "make_thumb_async", lambda *a: None)
    monkeypatch.setattr(stats, "STATS_PATH", data / "stats.json")
    monkeypatch.setattr(winutil, "foreground_process_name", lambda: "")
    monkeypatch.setattr(winutil, "process_running", lambda n: False)
    for name in ("starts_with_windows", "set_start_with_windows", "ensure_shortcuts"):
        monkeypatch.setattr(winutil, name, lambda *a, n=name: pytest.fail(n))
    # the standard folders are the real ones: never let a test make or read them
    standard = copy.deepcopy(S.DEFAULTS)
    standard["recorder"].update(review_dir=str(tmp_path / "Standard" / "Review"),
                                save_dir=str(tmp_path / "Standard" / "Saved"), backend="none")
    monkeypatch.setattr(S, "DEFAULTS", standard)
    monkeypatch.setattr(gui, "DEFAULTS", standard)
    monkeypatch.setattr(review_page.Player, "load", lambda self, *a, **k: None)
    monkeypatch.setattr(gui.MainWindow, "start_runner", lambda self: None)
    monkeypatch.setattr(gui.MainWindow, "register_hotkeys", lambda self: None)
    monkeypatch.setattr(gui.MainWindow, "isActiveWindow", lambda self: True)
    setups, asked, told, made = [], [], [], []
    monkeypatch.setattr(gui.MainWindow, "open_setup", lambda self: setups.append(1))
    monkeypatch.setattr(gui, "confirm", lambda *a, **k: asked.append(a[2]) or env.answer)
    monkeypatch.setattr(gui, "tell", lambda parent, r: told.append(r))
    monkeypatch.setattr(gui.QMessageBox, "warning", lambda *a: told.append(a[2]))

    env = type("Env", (), {})()
    env.data, env.setups, env.asked, env.told, env.answer = data, setups, asked, told, True

    def settings(**general):
        s = copy.deepcopy(standard)
        s["recorder"].update(review_dir=str(tmp_path / "c" / "Review"), save_dir=str(tmp_path / "c" / "Saved"),
                             obs_password=PASSWORD)
        s["general"].update(setup_done=True, **general)
        S.save_settings(s)
        return s

    def start():
        w = gui.MainWindow()
        w.said = []
        w.toast.pop = lambda title, *a: w.said.append(title)
        w.show()
        q.processEvents()
        made.append(w)
        return w
    env.settings, env.start = settings, start
    yield env
    for w in made:
        w._quitting = True
        w.close()
        w.deleteLater()
    q.sendPostedEvents(None, QEvent.DeferredDelete)
    q.processEvents()


def clip(p, **meta):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"video" + p.stem.encode())
    p.with_suffix(".json").write_text(json.dumps(meta), encoding="utf-8")
    return p


# ---------------------------------------------------------------- the daily backup
def test_a_backup_a_day_with_the_latest_stats(app):
    app.settings()
    w = app.start()
    w.stats.add("kills", "Ana", 3)
    w.cleanup_review()
    assert until(lambda: backup.backups()) and not w.stats.dirty
    w.cleanup_review()
    until(lambda: False, 0.3)
    assert len(backup.backups()) == 1 and w.banner.isHidden() and not w.said


def test_no_backup_while_you_play(app, monkeypatch):
    app.settings()
    w = app.start()
    calls = []
    monkeypatch.setattr(backup, "start_daily", lambda s, busy, done: calls.append(busy))
    w.on_event("state", {"state": "watching"})
    w.cleanup_review()
    assert not calls
    w.on_event("state", {"state": "waiting"})
    w.cleanup_review()
    assert len(calls) == 1 and not calls[0]()
    monkeypatch.setattr(winutil, "process_running", lambda n: True)  # it's open, though not in front
    assert calls[0]()
    monkeypatch.setattr(winutil, "process_running", lambda n: False)
    w.on_event("state", {"state": "watching"})
    assert calls[0]()


def test_only_a_backup_that_keeps_failing_is_mentioned(app):
    app.settings()
    w = app.start()
    bad, stopped, good = ({"made": False, "problem": "The disk is full."}, {"made": False, "problem": ""},
                          {"made": True, "problem": ""})
    for d in (bad, bad, good, bad, stopped, bad):
        w.on_event("backup", d)
        assert w.banner.isHidden()
    w.on_event("backup", bad)
    assert "The disk is full." in w.banner.text()
    w.banner.action.click()
    assert w.pages.currentIndex() == 4 and P.FIELDS[w.settings_page._section][0] == "Backups"
    w.banner.dismiss()
    w.on_event("backup", bad)
    assert w.banner.isHidden()  # you know
    w.on_event("backup", good)
    assert not w.backup_problem


# ---------------------------------------------------------------- after a crash
def test_start_brings_back_what_a_crash_interrupted(app, monkeypatch):
    s = app.settings()
    left = Path(s["recorder"]["review_dir"]) / "a.trimming"
    left.parent.mkdir(parents=True)
    left.write_bytes(b"video")
    monkeypatch.setattr(store, "_age", lambda p: 7200)
    w = app.start()
    assert not w.review.items
    assert until(lambda: [i.path.name for i in w.review.items] == ["a.mp4"])


# ---------------------------------------------------------------- settings that can't be read
def test_locked_settings_are_never_saved_over(app, monkeypatch):
    app.settings()
    w = app.start()
    before = S.SETTINGS_PATH.read_bytes()

    def locked(path):
        raise PermissionError(13, "in use")
    with monkeypatch.context() as m:
        m.setattr(S, "read_json", locked)
        m.setattr(S.time, "sleep", lambda s: None)
        with pytest.raises(OSError):
            w.raw_settings()
        w.set_manual_hero("Ana")
        assert w.said == ["Not saved"] and w.s["heroes"]["manual_hero"] == "Ana"  # until you quit
        w.settings_page.save()
        assert "Nothing" in app.told[-1] or "try again" in app.told[-1].lower()
    assert S.SETTINGS_PATH.read_bytes() == before
    w.set_manual_hero("Genji")
    now = S.read_raw()
    assert now["heroes"]["manual_hero"] == "Genji" and now["recorder"]["obs_password"] == PASSWORD


def test_settings_locked_at_start(app, monkeypatch):
    app.settings(bin_days=30)
    before, real = S.SETTINGS_PATH.read_bytes(), S.read_json

    def locked(path):
        raise PermissionError(13, "in use")
    monkeypatch.setattr(S.time, "sleep", lambda s: None)
    monkeypatch.setattr(S, "read_json", locked)
    w = app.start()
    assert until(lambda: not w.banner.isHidden()) and "couldn't read its settings" in w.banner.text()
    monkeypatch.setattr(S, "read_json", real)  # free again, but this window still has only the defaults
    w.set_manual_hero("Ana")
    monkeypatch.setattr(backup, "start_daily", lambda *a, **k: pytest.fail("a backup of the defaults"))
    monkeypatch.setattr(w.store, "purge_binned", lambda d: pytest.fail("deleted by the default number of days"))
    w.cleanup_review()
    assert S.SETTINGS_PATH.read_bytes() == before and w.said == ["Not saved"] and not app.setups
    w.banner.action.click()
    assert w.banner.isHidden() and w.s["general"]["bin_days"] == 30


@pytest.mark.parametrize("damage", ["broken", "missing"])
def test_lost_settings_offer_the_last_backup_first(app, damage):
    s = app.settings(bin_days=30)
    backup.make(s)
    S.SETTINGS_PATH.write_text("{half", encoding="utf-8") if damage == "broken" else S.SETTINGS_PATH.unlink()
    w = app.start()
    w.set_manual_hero("Ana")  # before you answered: this must not become the settings file
    assert w.said == ["Not saved"]
    assert (S.SETTINGS_PATH.read_text() == "{half") if damage == "broken" else not S.SETTINGS_PATH.exists()
    assert until(lambda: app.told)
    assert len(app.asked) == 1 and not app.setups
    assert w.s["general"]["bin_days"] == 30 and app.told[0].settings and app.told[0].need_obs_password
    assert P.FIELDS[w.settings_page._section][0] == "Recording" and w.pages.currentIndex() == 4
    assert PASSWORD not in S.SETTINGS_PATH.read_text(encoding="utf-8")
    if damage == "broken":
        assert (app.data / "settings.broken.json").read_text() == "{half"
    w.set_manual_hero("Ana")
    assert S.read_raw()["heroes"]["manual_hero"] == "Ana"


def test_not_now_means_setup_and_saving_works(app):
    backup.make(app.settings())
    S.SETTINGS_PATH.write_text("{half", encoding="utf-8")
    app.answer = False
    w = app.start()
    assert until(lambda: app.setups) and len(app.asked) == 1 and not app.told
    w.set_manual_hero("Ana")
    assert S.read_raw()["heroes"]["manual_hero"] == "Ana"
    assert (app.data / "settings.broken.json").read_text() == "{half"


def test_first_start_goes_straight_to_setup(app):
    w = app.start()
    assert until(lambda: app.setups) and not app.asked and w.banner.isHidden()


# ---------------------------------------------------------------- a drive that's away
def test_drive_away_is_the_reason_the_list_is_empty(app, monkeypatch):
    s = app.settings()
    clip(Path(s["recorder"]["review_dir"]) / "a.mp4")
    away = [True]
    monkeypatch.setattr(store.ClipStore, "offline", lambda self: "Drive E: isn't connected." if away[0] else "")
    w = app.start()
    assert w.away.isVisible() and w.away.text() == "Drive E: isn't connected." and w.banner.isHidden()
    w.away.dismiss()
    w._poll_review()
    assert w.away.isHidden()  # closed is closed
    away[0] = False
    w._poll_review()
    assert not w.away.text() and w.library.dirty


# ---------------------------------------------------------------- Settings > Backups
@pytest.fixture
def panel(app):
    s = app.settings()
    app.kept = clip(Path(s["recorder"]["save_dir"]) / "Ana" / "k.mp4", hero="Ana", title="Best play", fav=True)
    w = app.start()
    w.open_settings("Backups")
    p = w.settings_page.backups
    assert until(lambda: p.last.text() == "No backup yet") and not p.restore_btn.isEnabled()
    return p


def words(w):
    return " ".join(x.text() for x in w.findChildren(gui.QLabel))


def test_back_up_now(panel):
    panel.now_btn.click()
    assert until(lambda: panel.last.text().startswith("Last backup: today at"))
    assert "1 clip " in panel.kept.text() and "14 at most" in panel.kept.text() and panel.restore_btn.isEnabled()
    assert "Not in a backup: your videos" in words(panel)
    assert panel.win.settings_page.changed() == {} or not panel.win.settings_page.changed()


def test_a_failed_backup_says_why(panel, monkeypatch):
    def fail(settings):
        raise backup.BackupError("The disk is full.")
    monkeypatch.setattr(backup, "make", fail)
    panel.now_btn.click()
    assert panel.error.isVisible() and panel.error.text() == "The disk is full."


def restore(panel, monkeypatch, replace):
    """Choose the newest backup in the list, the way you would."""
    asked = []
    monkeypatch.setattr(backup_ui, "confirm", lambda *a, **k: asked.append(k) or True)

    def choose(d):
        assert d.fill.isChecked() and "videos" in words(d) and "1 clip, 0 heroes" in d.list.item(0).text()
        d.replace.setChecked(replace)
        d.go.click()
        return d.result()
    monkeypatch.setattr(backup_ui.RestoreDialog, "exec", choose)
    panel.restore_btn.click()
    return asked


def test_restore_fills_in_only_what_is_missing(app, panel, monkeypatch):
    panel.win.stats.add("kills", "Ana", 5)
    panel.now_btn.click()
    assert until(lambda: panel.restore_btn.isEnabled())
    app.kept.with_suffix(".json").write_text('{"hero": "Ana", "title": "Newer name"}', encoding="utf-8")
    (app.data / "stats.json").unlink()
    asked = restore(panel, monkeypatch, replace=False)
    meta = json.loads(app.kept.with_suffix(".json").read_text(encoding="utf-8"))
    assert not asked and meta["title"] == "Newer name" and meta["fav"] is True
    assert app.kept.read_bytes() == b"videok" and app.told[0].stats and panel.win.stats.total("kills") == 5
    assert S.read_raw()["recorder"]["obs_password"] == PASSWORD and not app.told[0].need_obs_password


def test_replace_asks_first_and_goes_back(app, panel, monkeypatch):
    panel.now_btn.click()
    assert until(lambda: panel.restore_btn.isEnabled())
    app.kept.with_suffix(".json").write_text('{"hero": "Ana", "title": "Newer name"}', encoding="utf-8")
    panel.win.set_manual_hero("Genji")
    asked = restore(panel, monkeypatch, replace=True)
    assert asked == [{"danger": True}]
    assert json.loads(app.kept.with_suffix(".json").read_text(encoding="utf-8"))["title"] == "Best play"
    assert not panel.win.s["heroes"].get("manual_hero")
    assert any(b.before_restore for b in backup.backups())


def test_saying_no_to_replace_changes_nothing(app, panel, monkeypatch):
    found = [backup.Backup(Path("x"), datetime.now(), 1, 1, 1, False)]
    monkeypatch.setattr(backup_ui, "confirm", lambda *a, **k: False)
    d = backup_ui.RestoreDialog(panel.win, found)
    d.replace.setChecked(True)
    d.go.click()
    assert d.result() != QDialog.Accepted
    d.deleteLater()


def test_what_a_restore_says():
    say = backup_ui.in_words
    assert "Nothing was missing" in say(backup.Restored())
    r = backup.Restored(clips=2, clips_offline=3, settings=True, need_obs_password=True, problems=["a.json: in use"])
    text = say(r)
    assert all(x in text for x in ("the details of 2 clips", "your settings", "3 clips couldn't be checked",
                                   "OBS password", "a.json: in use"))
