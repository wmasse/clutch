"""The What's new screen: opens once per version, at a good moment, and its list is sound."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_shell import looked, win  # noqa: E402, F401 - the window with fake clips, and what it needs
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton  # noqa: E402

from clipper import gui, icons, settings as S, whatsnew  # noqa: E402


@pytest.fixture
def shown(win, monkeypatch):  # noqa: F811
    """How often it opened, with a window that says it's in front."""
    calls = []
    monkeypatch.setattr(win, "isActiveWindow", lambda: True)
    monkeypatch.setattr(win, "show_news", lambda: calls.append(whatsnew.mark_seen()))
    return calls


def screen(win):  # noqa: F811
    return win.findChild(whatsnew.WhatsNew)


def test_never_by_itself_unless_the_app_asks(win, shown):  # noqa: F811
    assert not gui.MainWindow.tells_news
    win._news_soon()
    assert not win._news_timer.isActive()
    win._offer_news()
    assert not shown and not whatsnew._seen_file().exists()


def test_once_per_version(win, shown, monkeypatch):  # noqa: F811
    win.tells_news = True
    win._news_soon()
    assert win._news_timer.isActive()
    win._offer_news()
    win._offer_news()
    win.tells_news = True  # the next start
    win._offer_news()
    assert len(shown) == 1 and whatsnew.is_seen()
    monkeypatch.setattr(whatsnew, "version", lambda: "99.0")
    win.tells_news = True
    win._offer_news()
    assert len(shown) == 2


def test_waits_for_a_good_moment(win, shown):  # noqa: F811
    win.tells_news = True
    win.on_event("state", {"state": "watching"})
    win._offer_news()
    win.on_event("state", {"state": "waiting"})
    other = QDialog(win)
    other.open()
    win._offer_news()
    other.close()
    win.hide()  # started in the tray
    win._news_timer.stop()
    win._news_soon()
    assert not win._news_timer.isActive()
    win._offer_news()
    assert not shown
    win.show()
    assert win._news_timer.isActive()
    win._offer_news()
    assert len(shown) == 1


def test_a_new_user_is_not_told_what_changed(win, shown):  # noqa: F811
    win.tells_news, win.s["general"]["setup_done"] = True, False
    win._offer_news()
    assert not shown and whatsnew.is_seen()


def test_a_folder_that_cannot_be_written(win, shown, monkeypatch, tmp_path):  # noqa: F811
    (tmp_path / "file").write_text("x")
    monkeypatch.setattr(S, "DATA_DIR", tmp_path / "file" / "data")
    win.tells_news = True
    win._offer_news()
    win._news_soon()
    win._offer_news()
    assert len(shown) == 1 and not whatsnew.is_seen()


def test_a_broken_list_is_harmless(win, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(whatsnew, "SOURCE", tmp_path / "none.json")
    win.show_news()
    assert screen(win) is None and whatsnew.version() == "" and win.said == ["What's new"]


def test_the_screen(win):  # noqa: F811
    win.resize(960, 600)
    win.news_btn.click()
    d = screen(win)
    assert d.isVisible() and d.width() <= 960 and d.height() <= 600 and whatsnew.is_seen()
    assert d.scroll.widget().width() <= d.scroll.viewport().width()
    words = {w.text() for w in d.findChildren(QLabel)}
    for lines in whatsnew.latest()["changes"].values():
        assert set(lines) <= words
    QTest.qWait(20)  # it takes the keyboard
    assert QApplication.focusWidget() is d.scroll
    QTest.keyClick(d.scroll, Qt.Key_Escape)
    assert not d.isVisible()


def test_every_show_me_goes_somewhere(win):  # noqa: F811
    for i, h in enumerate(whatsnew.latest()["highlights"]):
        where = h.get("show")
        if not where:
            continue
        d = whatsnew.WhatsNew(win, whatsnew.latest(), win.show_place)
        d.open()
        d.cards[i].findChild(QPushButton).click()
        assert not d.isVisible()
        page, _, section = where.partition(":")
        at = {"deleted": 1, "shortcuts": win.pages.currentIndex()}.get(page)
        if at is None:
            at = [icon for _, icon in win.PAGES].index(page)
        assert win.pages.currentIndex() == at
        if section:
            assert gui.FIELDS[win.settings_page._section][0] == section
        if page == "deleted":
            assert win.library.currentWidget() is win.library.deleted


def test_the_list_is_sound():
    releases = json.loads(whatsnew.SOURCE.read_text(encoding="utf-8"))["releases"]
    versions = [r["version"] for r in releases]
    assert len(set(versions)) == len(versions)
    for r in releases:
        assert whatsnew._day(r["date"]) != r["date"]
        for h in r["highlights"]:
            assert h["icon"] in icons.GLYPHS and h["title"] and len(h["text"]) <= 120, h["title"]
        for area, lines in r["changes"].items():
            assert lines and all(isinstance(x, str) and x.strip() and not x.endswith(".") for x in lines), area
