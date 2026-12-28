"""The shared look: theme, icons and the parts pages are built from."""
import os
import re
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest  # noqa: E402
from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (QApplication, QComboBox, QLabel, QPushButton, QSpinBox, QVBoxLayout,  # noqa: E402
                               QWidget)

from clipper import common, controls as K, icons, settings, theme as T  # noqa: E402


@pytest.fixture
def app(tmp_path, monkeypatch):
    a = QApplication.instance() or QApplication([])
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(icons.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    T.Fonts.init()
    a.setStyleSheet(T.stylesheet())
    yield a
    a.setStyleSheet("")


def contrast(a: str, b: str) -> float:
    def lum(c):
        v = [x / 12.92 if x <= .03928 else ((x + .055) / 1.055) ** 2.4 for x in QColor(c).getRgbF()[:3]]
        return .2126 * v[0] + .7152 * v[1] + .0722 * v[2]
    x, y = sorted((lum(a), lum(b)), reverse=True)
    return (x + .05) / (y + .05)


def test_every_text_colour_can_be_read():
    for fg in (T.TEXT, T.TEXT_2, T.MUTED, T.ACCENT, T.ACCENT_2, T.DANGER, T.GOOD, T.WARN):
        for bg in (T.BG, T.PANEL, T.RAISED):
            assert contrast(fg, bg) >= 4.5, (fg, bg)
    for fg in (T.TEXT, T.TEXT_2):
        assert contrast(fg, T.HOVER) >= 4.5
    for bg in (T.BG, T.PANEL):
        assert contrast(T.DISABLED, bg) >= 4.4
    for fill in (T.ACCENT, T.ACCENT_HOVER, T.ACCENT_DOWN, T.DANGER, T.GOOD, T.WARN, T.ACCENT_2):
        assert contrast(T.BG, fill) >= 4.5, fill
    for bg in (T.BG, T.PANEL, T.RAISED):
        assert contrast(T.CONTROL, bg) >= 3, bg


def test_stylesheet_has_no_holes_and_leaves_fonts_alone(app):
    css = T.stylesheet()
    assert css.count("{") == css.count("}") and "None" not in css
    assert "font-family" not in css.split("}")[0]  # on * it would override every setFont
    w = QLabel("x")
    w.setFont(T.Fonts.role("title"))
    w.ensurePolished()
    assert w.font().pixelSize() == 28 and w.font().family() == T.Fonts.role("title").family()


def test_font_roles(app):
    for name, (_, px, _) in T.Fonts.ROLES.items():
        assert T.Fonts.role(name).pixelSize() == px >= 12
    assert T.Fonts.disp(30).pixelSize() == 40


# ---- pictures for the stylesheet
def test_images_are_written_once(app):
    a = icons.qss_images()
    if not icons.family():
        pytest.skip("no symbol font here")
    assert set(a) == {"tick", "down", "up", "spin", "check", "more"}
    f = Path(a["tick"])
    assert f.parent == Path(settings.DATA_DIR) / "ui" and f.with_name(f.stem + "@2x.png").is_file()
    os.utime(f, (1, 1))
    icons.qss_images()
    assert f.stat().st_mtime == 1
    f.write_bytes(b"")  # cut short by a crash: made again
    icons.qss_images()
    assert f.stat().st_size


def test_images_when_the_folder_cannot_be_written(app, tmp_path, monkeypatch):
    if not icons.family():
        pytest.skip("no symbol font here")
    blocked = tmp_path / "file"
    blocked.write_text("x")
    monkeypatch.setattr(settings, "DATA_DIR", blocked)
    assert Path(icons.qss_images()["tick"]).parent == tmp_path / "temp" / "clutch-ui"
    monkeypatch.setattr(icons.tempfile, "gettempdir", lambda: str(blocked))
    assert icons.qss_images() == {}
    assert "image:" not in T.stylesheet()


def test_no_symbol_font_means_empty_icons(app, monkeypatch):
    monkeypatch.setattr(icons, "_family", "")
    monkeypatch.setattr(icons, "_icons", {})
    assert icons.icon("play").isNull() and icons.qss_images() == {}
    b = K.button("Play", icon="play")
    assert b.text() == "Play"


def test_every_icon_is_in_the_font(app):
    if not icons.family():
        pytest.skip("no symbol font here")
    from PySide6.QtGui import QFont, QRawFont
    raw = QRawFont.fromFont(QFont(icons.family()))
    assert not [n for n, c in icons.GLYPHS.items() if not raw.supportsCharacter(c)]


# ---- controls
def test_nav_button_keeps_the_text_the_window_uses(app):
    b = K.NavButton("MONTAGE", "montage")
    b.setText("MONTAGE   (41%)")
    assert (b.text(), b.name, b.badge) == ("MONTAGE   (41%)", "MONTAGE", "41%")
    b.set_badge(None)
    assert b.text() == "MONTAGE" and b.badge == ""
    b.set_badge(3)
    b.set_compact(True)
    assert b.toolTip() == "Montage (3)" and b.sizeHint().width() == 64
    b.grab()


def test_elided_never_widens_the_window(app):
    e = K.Elided("a very long name " * 20)
    assert e.minimumSizeHint().width() == 20
    e.resize(120, 20)
    assert e.shown_text().endswith("…") and e.text().startswith("a very")
    e.setText("ok")
    assert e.shown_text() == "ok"


def test_segmented(app):
    s = K.Segmented([("Soft", .6), ("Normal", 1.0), ("Strong", 1.4)], 1)
    got = []
    s.changed.connect(got.append)
    assert s.value() == 1.0 and not got
    s.group.button(2).click()
    assert s.value() == 1.4 and got == [2]


def test_notice(app):
    pressed, closed = [], []
    n = K.Notice()
    n.closed.connect(lambda: closed.append(1))
    assert n.isHidden()
    n.show_message("It failed.\nline two", "error", ("Try again", lambda: pressed.append(1)))
    assert not n.isHidden() and n.label.text() == "It failed." and n.text().endswith("line two")
    n.more.click()
    assert n.label.text().endswith("line two")
    n.action.click()
    n.close_btn.click()
    assert pressed == [1] and closed == [1] and n.isHidden()
    n.show_message("Fine", "good", closable=False)
    assert n.more.isHidden() and n.action.isHidden() and n.close_btn.isHidden()
    n.show_message("")
    assert n.isHidden()


def test_titles_are_level_on_every_page(app):
    heads = [K.PageHeader("STATS", "Since May"), K.PageHeader("LIBRARY"), K.PageHeader("HANZO", "3 clips")]
    heads[1].add(K.button("Teach"))
    heads[2].add(K.button("Teach"))
    for h in heads:
        h.show()
    app.processEvents()
    assert {h.title.y() for h in heads} == {0}


def test_notice_is_only_as_tall_as_its_words(app):
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(0, 0, 0, 0)
    n = K.Notice("error", "That's a link, not a song file. Save the song on this PC first, then drop it here.",
                 ("Try again", lambda: None))
    v.addWidget(n)
    v.addStretch()
    w.resize(900, 400)
    w.show()
    app.processEvents()
    wide = n.height()
    assert wide <= 60 and w.minimumSizeHint().height() <= 60  # one line, and the page isn't pushed taller
    w.resize(340, 400)
    app.processEvents()
    assert n.height() > wide and n.label.height() >= n.label.heightForWidth(n.label.width())  # nothing cut
    w.resize(900, 400)
    app.processEvents()
    assert n.height() == wide
    w.deleteLater()


def test_empty_state_buttons_follow_the_message(app):
    got = []
    e = K.EmptyState("video", "No clips yet", "Clips you keep show up here.", ("Go", lambda: got.append(1)))
    e.set("search", "Nothing found", "", ("Clear", lambda: got.append(2)), ("Back", lambda: got.append(3)))
    words = [e.buttons.itemAt(i).widget().text() for i in range(e.buttons.count()) if e.buttons.itemAt(i).widget()]
    assert words == ["Clear", "Back"] and e.text.isHidden()
    e.buttons.itemAt(1).widget().click()
    assert got == [2]
    e.set("video", "t", "one two three four five six seven")
    e.resize(700, 400)
    e.show()
    app.processEvents()
    assert e.text.width() > 300  # not squeezed to a word a line


def test_page_header(app):
    h = K.PageHeader("LIBRARY")
    assert h.sub.isHidden()
    h.set_sub("64 clips")
    b = h.add(K.button("Folder"))
    assert not h.sub.isHidden() and b.parent() is h


@pytest.mark.parametrize("danger", (True, False))
def test_confirm_enter_never_loses_work(app, danger):
    d = K.ConfirmDialog(None, "Stop?", "It's lost.", "Cancel montage", "Keep going", danger)
    assert d.no.isDefault() is danger and d.yes.isDefault() is not danger
    assert (d.yes.text(), d.no.text()) == ("Cancel montage", "Keep going")


def test_confirm_answers(app, monkeypatch):
    monkeypatch.setattr(K.ConfirmDialog, "exec", lambda self: (self.yes.click(), self.result())[1])
    assert K.confirm(None, "t", "x", "Do it")
    monkeypatch.setattr(K.ConfirmDialog, "exec", lambda self: (self.no.click(), self.result())[1])
    assert not K.confirm(None, "t", "x", "Do it")


def test_wheel_passes_over_fields(app):
    w = QWidget()
    v = QVBoxLayout(w)
    c, n = QComboBox(), QSpinBox()
    c.addItems(["a", "b", "c"])
    v.addWidget(c)
    v.addWidget(n)
    K.no_wheel(w)
    n.setValue(5)
    for x in (c, n):
        QApplication.sendEvent(x, QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(), QPoint(0, -120), Qt.NoButton,
                                              Qt.NoModifier, Qt.NoScrollPhase, False))
    assert c.currentIndex() == 0 and n.value() == 5


def test_focus_ring_is_for_the_keyboard(app, monkeypatch):
    w = QWidget()
    v = QVBoxLayout(w)
    a, b, s = QPushButton("a"), QPushButton("b"), T.SlantButton("c")
    for x in (a, b, s):
        v.addWidget(x)
    w.show()
    w.activateWindow()
    app.processEvents()
    size = b.size()
    monkeypatch.setattr(T, "keyboard_moved_focus", lambda: False)
    b.setFocus()
    plain = b.grab().toImage()
    assert not b.property("ring")
    a.setFocus()
    monkeypatch.setattr(T, "keyboard_moved_focus", lambda: True)
    b.setFocus()
    assert b.property("ring") and b.grab().toImage() != plain and b.size() == size
    s.setFocus()
    assert T.shows_focus(s)


def test_slant_button_fits_its_words(app):
    for text, hint in (("Make another montage", ""), ("Keep", "K  ·  a much longer hint")):
        b = T.SlantButton(text, hint=hint)
        assert b.minimumSizeHint().width() >= b._text_w() + 2 * T.SLANT


def test_status_dot_has_no_timer(app):
    from PySide6.QtCore import QTimer
    d = T.StatusDot()
    d.set_animating(True)
    d.set_state("watching")
    assert not d.findChildren(QTimer)
    d.grab()


def test_nothing_here_loops():
    for f in ("theme.py", "controls.py", "icons.py", "common.py"):
        code = Path(T.__file__).with_name(f).read_text(encoding="utf-8")
        assert not re.search(r"setLoopCount|setInterval|startTimer", code), f


def test_old_names_still_work(app):
    got = []
    g = K.ghost("Folder", lambda: got.append(1), "tip")
    g.click()
    assert g.objectName() == "ghost" and got == [1]
    h = common.page_header("T", "sub")
    assert h.itemAt(1).widget().text() == "sub"
    T.HeroChip("Hanzo", T.DANGER).grab()
    T.HeroChip().grab()


def test_dropdown_opens_under_the_box(app):
    w = QWidget()
    w.resize(500, 500)
    box = K.Dropdown(w)
    box.addItems(["Newest first", "Oldest first"])
    box.insertSeparator(2)
    box.addItem("A name that is a good deal longer than the box")
    box.setGeometry(20, 20, 110, 36)
    w.show()
    for _ in range(2):  # the second time it's already dressed
        box.showPopup()
        app.processEvents()
        view, pop = box.view(), box.view().window()
        assert pop.y() >= box.mapToGlobal(box.rect().bottomLeft()).y()  # it doesn't cover the box
        assert view.verticalScrollBar().maximum() == 0  # every row is there, none cut off
        assert pop.width() > box.width() and pop.testAttribute(Qt.WA_TranslucentBackground)
        view.setCurrentIndex(box.model().index(1, 0))
        QTest.keyClick(view, Qt.Key_Return)
        app.processEvents()
        assert box.currentIndex() == 1 and not view.isVisible()
    w.close()


def test_menu_hints_are_only_split_off_while_drawing(app):
    from PySide6.QtWidgets import QStyleOptionMenuItem
    m = K.Menu()
    a = m.addAction("Delete\tDel")
    sub = m.addMenu("Tags")
    assert isinstance(sub, K.Menu) and sub.testAttribute(Qt.WA_TranslucentBackground)
    m.popup(m.pos())
    app.processEvents()
    m.grab()
    o = QStyleOptionMenuItem()
    m.initStyleOption(o, a)
    assert o.text == "Delete\tDel" and a.text() == "Delete\tDel"  # or the menu would be too narrow for the hint
    m.close()
