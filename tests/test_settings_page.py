"""The Settings page: nothing in the settings file may change unless you changed it."""
import copy
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pytest  # noqa: E402
from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget  # noqa: E402

from clipper import gui, settings as S, settings_page as P, theme as T, winutil  # noqa: E402

PASSWORD = "p@ss \"w\\ord' " + "é漢🎮<&>" * 60 + " "


class Win(QWidget):
    """Only what the page needs from the main window, with the real way of reading and applying settings."""
    raw_settings = gui.MainWindow.raw_settings
    _sync_startup = gui.MainWindow._sync_startup

    def __init__(self):
        super().__init__()
        self.s, self.said, self.applied = S.load_settings(), [], 0
        self.toast = type("Toast", (), {"pop": lambda _s, *a: self.said.append(a)})()

    def apply_settings(self):
        self.applied += 1
        self.s = S.load_settings()
        self._sync_startup()
        self.page.load()

    def open_setup(self):
        pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    T.Fonts.init()
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(S, "DATA_DIR", data)
    monkeypatch.setattr(S, "SETTINGS_PATH", data / "settings.json")
    monkeypatch.setattr(S, "CALIBRATION_PATH", data / "calibration.json")
    # the registry is never touched: any call that isn't replaced by the test itself fails it
    for name in ("starts_with_windows", "set_start_with_windows", "ensure_shortcuts"):
        monkeypatch.setattr(winutil, name, lambda *a, n=name: pytest.fail(n))
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: warned.append(a[2]))
    made = []

    def start(**change):
        """A settings file with these changes ({"general": {...}}), and the page showing it."""
        s = copy.deepcopy(S.DEFAULTS)
        s["general"]["alt_r_checked"] = True  # not the first start of a version that gave up alt+r
        for name in ("review_dir", "save_dir", "export_dir"):
            s["recorder"][name] = str(tmp_path / name)
        for sec, values in change.items():
            s.setdefault(sec, {}).update(values)
        S.SETTINGS_PATH.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
        win = Win()
        win.page = P.SettingsPage(win)
        win.page.load()
        win.warned, win.before = warned, s
        made.append(win)
        return win
    yield start
    for w in made:
        w.page.deleteLater()
        w.deleteLater()
    app.processEvents()


def on_disk() -> dict:
    return json.loads(S.SETTINGS_PATH.read_text(encoding="utf-8"))


def same(a, b) -> bool:
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)  # unlike ==, tells 8 from 8.0


def put(win, sec, name, value):
    win.page._set((sec, name), value)


ODD = dict(
    general={"fps": 60, "from_a_newer_version": {"x": [1, 2.0, None]}, "bin_days": 2.5, "process_names": ["A.exe"]},
    combo={"window_seconds": 8, "post_roll_seconds": 3.125, "min_kills": 9},
    detection={"headshot_threshold": 0.7549},
    recorder={"obs_password": PASSWORD, "backend": "something-new", "export_sounds": ["game"], "discord_mb": 9},
    profiles={"heroes": {"Ana": "sniper"}, "tweaks": {"sniper": {"after": 2}}},
    heroes={"extra": {"Damage": ["Someone"]}}, a_new_section={"y": "é"})


def test_saving_changes_nothing_you_did_not_touch(env):
    win = env(**ODD)
    assert not win.page.changed() and win.page.bar.isHidden()
    win.page.save()
    assert win.applied == 1 and same(on_disk(), win.before)
    put(win, "combo", "min_headshots", 2)
    put(win, "general", "sound_on_clip", False)
    win.page.save()
    win.before["combo"]["min_headshots"], win.before["general"]["sound_on_clip"] = 2, False
    assert same(on_disk(), win.before) and not win.page.changed()


def test_every_row_can_be_changed_and_saved(env, tmp_path):
    win = env(recorder={"backend": "obs"})
    page, want = win.page, copy.deepcopy(win.before)
    letters = iter("bdefg")
    for (sec, name), (kind, w) in page.widgets.items():
        old = win.before[sec][name]
        new = {"bool": lambda: not old, "int": lambda: w.value() + w.singleStep(),
               "choice": lambda: next(w.itemData(i) for i in (1, 0) if w.itemData(i) != old),
               "float": lambda: w.value() - w.singleStep() if w.value() else w.singleStep(),
               "length": lambda: 75, "dir": lambda: str(tmp_path / f"new {name}"), "wide": lambda: "{hero} {date}", "password": lambda: PASSWORD,
               "str": lambda: "127.0.0.1" if name == "obs_host" else f"ctrl+alt+{next(letters)}"
               if sec == "general" else "alt+f9"}[kind]()
        if name == "import_dir":
            Path(new).mkdir()
        page._set((sec, name), new)
        want[sec][name] = new
    assert set(page.changed()) == set(page.widgets)
    page.save()
    assert not win.warned and on_disk() == want and not page.changed()


LENGTH = ("recorder", "manual_clip_seconds")


@pytest.mark.parametrize("stored, word, shown", [(None, "Whole replay", 0), (0, "Whole replay", 0), (60, "1 minute", 60),
                                                 (75, "Custom…", 75), ("odd", "Whole replay", 0), (9999, "Custom…", 300)])
def test_manual_length_shows_what_is_saved(env, stored, word, shown):
    win = env(**({} if stored is None else {"recorder": {"manual_clip_seconds": stored}}))
    if stored is None:  # a file from before this setting
        del win.before["recorder"]["manual_clip_seconds"]
        S.SETTINGS_PATH.write_text(json.dumps(win.before), encoding="utf-8")
        win.apply_settings()
    w = win.page.widgets[LENGTH][1]
    assert (w.menu.currentText(), w.value()) == (word, shown) and w.custom.isHidden() == (word != "Custom…")
    win.page.save()
    win.before["recorder"].setdefault("manual_clip_seconds", 0)
    assert not win.page.changed() and same(on_disk(), win.before)


def pick(w, word):
    w.menu.setCurrentIndex(w.menu.findText(word))
    w.menu.activated.emit(w.menu.currentIndex())


def test_manual_length_from_the_list_and_your_own(env):
    win = env()
    page, w = win.page, win.page.widgets[LENGTH][1]
    page.show()
    for word, seconds in (("15 seconds", 15), ("30 seconds", 30), ("1 minute", 60), ("Whole replay", 0)):
        pick(w, word)
        page.save()
        assert on_disk()["recorder"]["manual_clip_seconds"] == seconds and not w.custom.isVisible()
    pick(w, "1 minute")
    pick(w, "Custom…")
    assert w.custom.isVisible() and w.box.text() == "1 min" and w.box.selectedText() == "1 min"
    w.box.setText("1:15")
    w.box.editingFinished.emit()
    assert w.box.text() == "1 min 15 s" and "1 minute 15 seconds" in w.hint.text()
    page.save()
    assert on_disk()["recorder"]["manual_clip_seconds"] == 75
    page.load()
    assert w.value() == 75 and w.menu.currentText() == "Custom…" and not page.changed()


@pytest.mark.parametrize("text, why", [("", "Write how long"), ("banana", "can't read"), ("4", "too short"), ("0", "too short"),
                                       ("5:01", "too long"), ("99999", "too long"), ("-20", "can't read")])
def test_manual_length_that_cannot_be_is_refused(env, text, why):
    win = env(recorder={"manual_clip_seconds": 15})
    page, w = win.page, win.page.widgets[LENGTH][1]
    page.show()
    pick(w, "Custom…")
    w.box.setText(text)
    w.box.editingFinished.emit()
    row = page.rows[LENGTH]
    assert why in row.error.text() and w.box.property("bad") and w.box.text() == text
    page.save()
    assert win.warned and same(on_disk(), win.before) and not win.applied
    page.load()  # Setup saved something meanwhile
    assert w.box.text() == text and page.changed() == [LENGTH]
    w.box.setText("20")
    assert not row.error.text() and not w.box.property("bad")
    page.save()
    assert on_disk()["recorder"]["manual_clip_seconds"] == 20
    w.box.setText("oops")
    page.discard()
    assert w.value() == 20 and not page.changed() and not row.error.text()


def test_whole_numbers_stay_whole(env):
    win = env(combo={"window_seconds": 8})
    put(win, "combo", "window_seconds", 9)
    win.page.save()
    assert same(on_disk()["combo"]["window_seconds"], 9)


def test_what_another_part_of_clutch_saved_meanwhile_survives(env):
    win = env()
    s = on_disk()
    s["general"]["fps"] = 20
    S.save_settings(s)
    put(win, "combo", "min_kills", 4)
    win.page.save()
    assert on_disk()["general"]["fps"] == 20 and on_disk()["combo"]["min_kills"] == 4


def test_discard_brings_everything_back(env):
    win = env(**ODD)
    page = win.page
    shown = {k: page._get(k) for k in page.widgets}
    for k, (kind, w) in page.widgets.items():
        page._set(k, not shown[k] if kind == "bool" else "hotkey" if kind == "choice"
                  else w.minimum() if kind in ("int", "float") else "zzz")
    assert not page.bar.isHidden() and "Clips" in page.where.text() and "Advanced" in page.where.text()
    page.save()
    assert win.warned and same(on_disk(), win.before)
    page.discard_btn.click()
    assert {k: page._get(k) for k in page.widgets} == shown and page.bar.isHidden()
    assert not any(r.error.text() for r in page.rows.values()) and same(on_disk(), win.before)


def test_putting_a_value_back_is_no_change(env):
    win = env()
    put(win, "combo", "min_kills", 5)
    assert not win.page.bar.isHidden()
    put(win, "combo", "min_kills", 3)
    assert win.page.bar.isHidden()


def test_edits_stay_when_you_leave_or_setup_saves(env):
    win = env()
    page = win.page
    page.show()
    put(win, "combo", "min_kills", 5)
    page.hide()
    page.open_section(3)
    s = win.raw_settings()
    s["recorder"]["obs_password"] = PASSWORD  # what Setup does
    S.save_settings(s)
    win.apply_settings()
    page.show()
    assert page.changed() == [("combo", "min_kills")] and page._get(("combo", "min_kills")) == 5
    assert page._get(("recorder", "obs_password")) == PASSWORD and not page.bar.isHidden()
    page.save()
    assert on_disk()["combo"]["min_kills"] == 5 and on_disk()["recorder"]["obs_password"] == PASSWORD


@pytest.mark.parametrize("sec, name, value", [
    ("recorder", "review_dir", ""), ("recorder", "save_dir", "Clips"), ("recorder", "save_dir", "BLOCKED"),
    ("recorder", "export_dir", "BLOCKED"), ("recorder", "filename", "{date}_{oops}"), ("recorder", "filename", "{date"),
    ("recorder", "filename", " "), ("general", "toggle_hotkey", "alt+nosuchkey"), ("general", "toggle_hotkey", "ALT + C"),
])
def test_what_cannot_work_is_refused_beside_its_field(env, tmp_path, sec, name, value):
    win = env()
    page, blocked = win.page, tmp_path / "file"
    blocked.write_text("x")
    put(win, sec, name, str(blocked / "in") if value == "BLOCKED" else value)
    put(win, "combo", "min_kills", 5)
    page.show()
    page.save()
    row = page.rows[(sec, name)]
    assert win.warned == [row.error.text()] and row.error.isVisible() and row.value.property("bad")
    assert same(on_disk(), win.before) and not win.applied and page._get(("combo", "min_kills")) == 5
    put(win, sec, name, win.before[sec][name])
    assert not row.error.text() and not row.value.property("bad")
    page.save()
    assert on_disk()["combo"]["min_kills"] == 5


def test_file_that_cannot_be_read_is_never_replaced_by_defaults(env, monkeypatch):
    win = env(recorder={"obs_password": PASSWORD})
    put(win, "combo", "min_kills", 5)
    with monkeypatch.context() as m:
        m.setattr(P, "file_state", lambda: "locked")
        win.page.save()
    assert win.warned and same(on_disk(), win.before)
    S.SETTINGS_PATH.write_text("{half", encoding="utf-8")
    win.page.save()
    assert on_disk()["recorder"]["obs_password"] == PASSWORD and on_disk()["combo"]["min_kills"] == 5
    assert (S.DATA_DIR / "settings.broken.json").read_text(encoding="utf-8") == "{half"


def test_failed_write_keeps_your_changes(env, monkeypatch):
    win = env()
    put(win, "combo", "min_kills", 5)

    def full(_s):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(P, "save_settings", full)
    win.page.save()
    assert "No space left" in win.warned[0] and win.page.changed() and not win.applied


def test_start_with_windows_still_registers_the_app(env, monkeypatch):
    win, calls, on = env(), [], [False]
    put(win, "general", "start_with_windows", True)
    win.page.save()  # running from source: nothing is registered
    monkeypatch.setattr(gui, "FROZEN", True)
    monkeypatch.setattr(winutil, "starts_with_windows", lambda: on[0])
    monkeypatch.setattr(winutil, "set_start_with_windows", lambda want, exe: (calls.append(want), on.__setitem__(0, want)))
    put(win, "combo", "min_kills", 4)
    win.page.save()
    put(win, "general", "start_with_windows", False)
    win.page.save()
    win.page.save()
    assert calls == [True, False]


def test_search_and_sections(env):
    page = env(recorder={"backend": "obs"}).page
    page.show()

    def seen():
        return {k for k, r in page.rows.items() if r.isVisible()}
    assert ("combo", "min_kills") in seen() and ("general", "fps") not in seen()
    page.search.setText("discord LIMIT")
    assert seen() == {("recorder", "discord_mb")}
    page.search.setText("zzz")
    assert not seen() and page.nothing.isVisible() and "zzz" in page.nothing.text.text()
    page.nav.button(1).click()
    assert not page.search.text() and page.nav.checkedId() == 1 and not page.nothing.isVisible()
    assert ("recorder", "hd_video") in seen() and ("recorder", "import_dir") not in seen()
    page._set(P.BACKEND, "hotkey")
    assert ("recorder", "hd_video") not in seen() and ("recorder", "import_dir") in seen()


def test_every_setting_is_known_and_explained(env):
    page = env().page
    for sec, name in page.widgets:
        assert name in S.DEFAULTS[sec] and page.rows[(sec, name)].caption.text().endswith("."), name
    assert {("general", "bin_days"), ("general", "start_at_action"), ("recorder", "discord_mb")} <= set(page.widgets)


def test_scrolling_past_a_number_leaves_it_alone(env):
    page = env().page
    w = page.widgets[("combo", "min_kills")][1]
    at = QPointF(5, 5)
    QApplication.sendEvent(w, QWheelEvent(at, at, QPoint(), QPoint(0, 120), Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase,
                                          False))
    assert not page.changed()


def test_page_fits_the_smallest_window(env):
    page = env(recorder={"review_dir": "C:\\" + "very long folder name " * 14}).page
    page.resize(896, 600)
    page.show()
    assert page.minimumSizeHint().width() <= 896 and page.minimumSizeHint().height() <= 560
    for i in range(len(P.FIELDS)):
        page.open_section(i)
        QApplication.processEvents()
        assert page.body.width() <= page.scroll.viewport().width()


def test_password_is_hidden_and_never_shown_elsewhere(env, capsys, monkeypatch):
    from clipper import recorder
    win = env(recorder={"obs_password": PASSWORD})
    monkeypatch.setattr(recorder, "OBSRecorder", lambda cfg: (_ for _ in ()).throw(recorder.RecorderError("no OBS")))
    win.page._test_obs()
    assert win.page.obs_result.text() == "no OBS" and win.page.obs_btn.isEnabled()
    w = win.page.widgets[("recorder", "obs_password")][1]
    assert w.displayText() != PASSWORD and PASSWORD not in "".join(capsys.readouterr())
