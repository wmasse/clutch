"""The Review page: keys, undo, favorites, full screen, and what it says about a clip."""
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from clipper import review_page, store, widgets  # noqa: E402
from clipper.recorder import read_sidecar  # noqa: E402
from test_overnight_bugs import win  # noqa: E402,F401


@pytest.fixture
def page(win, monkeypatch):  # noqa: F811
    monkeypatch.setattr(win.toast, "pop", lambda *a: None)  # without a real desktop it takes the keyboard
    win.activateWindow()
    QTest.qWait(30)
    win.review.list.setFocus()
    return win.review


def key(k, mod=Qt.NoModifier):
    QTest.keyClick(QApplication.activePopupWidget() or QApplication.focusWidget(), k, mod)
    QApplication.processEvents()


def test_keys_do_their_job(page, monkeypatch):
    did = []
    p = page.player
    for name in ("trim_to_action", "to_start", "toggle", "toggle_mute"):
        assert hasattr(p, name)
    monkeypatch.setattr(p.player, "setPosition", did.append)
    p.slider.set_trim(4000, 9000)
    key(Qt.Key_Home)
    assert did[-1:] == [4000]
    key(Qt.Key_Escape)
    assert not p.slider.has_trim()
    key(Qt.Key_Down)
    assert page.list.current_row() == 1
    key(Qt.Key_Up)
    assert page.list.current_row() == 0
    key(Qt.Key_F2)
    assert page.rename.hasFocus()


def test_enter_and_k_keep_x_deletes(page, win):  # noqa: F811
    key(Qt.Key_Return)
    assert len(page.items) == 1 and len(win.store.saved_clips()) == 1
    key(Qt.Key_X)
    assert not page.items and len(win.store.binned_clips()) == 1


def test_letters_in_the_name_are_only_letters(page):
    key(Qt.Key_F2)
    before = [c.path for c in page.items]
    for k in (Qt.Key_K, Qt.Key_X, Qt.Key_U, Qt.Key_B, Qt.Key_D, Qt.Key_F, Qt.Key_Space, Qt.Key_Delete, Qt.Key_Down):
        key(k)
    assert [c.path for c in page.items] == before and page.rename.text() == "kxubdf "
    assert page.list.current_row() == 0 and not page._full
    key(Qt.Key_Escape)
    assert page.list.hasFocus() and page.rename.text() == "kxubdf "


def test_letters_in_the_hero_list_find_a_hero(page, win):  # noqa: F811
    """K in there used to keep the clip."""
    key(Qt.Key_H)
    assert page.hero.view().isVisible()
    for k in (Qt.Key_K, Qt.Key_X, Qt.Key_Delete):
        key(k)
    assert len(page.items) == 2
    page.hero.hidePopup()
    QTest.qWait(20)
    assert page.list.hasFocus()  # K means keep again
    page.hero.setFocus()
    for k in (Qt.Key_K, Qt.Key_X):
        key(k)
    assert len(page.items) == 2 and not win.store.saved_clips()


def test_undo_button_brings_the_clip_back_and_shows_it(page, win):  # noqa: F811
    first = page.items[0].path
    page.discard()
    assert not page.undo.isHidden() and page.undo._hide.interval() == review_page.UNDO_MS
    page.undo.action.click()
    assert page.undo.isHidden() and page.current().path == first and win.stats.total("deleted") == 0


def test_undo_from_the_empty_page(page):
    page.discard()
    page.discard()
    assert page.stack.currentIndex() == review_page.EMPTY and page.undo.isVisible()
    page.undo.action.click()
    assert len(page.items) == 1 and page.stack.currentIndex() == review_page.CLIP and page.undo.isHidden()


def test_undo_does_not_take_you_away_from_your_work(page):
    page.discard()
    page.rename.setText("Best one yet")
    now = page.current().path
    page.undo.action.click()
    assert page.current().path == now and page.rename.text() == "Best one yet" and len(page.items) == 2


def test_ctrl_z_elsewhere_also_takes_the_offer_away(page, win):  # noqa: F811
    page.discard()
    win.undo_delete()
    assert page.undo.isHidden()


def test_favorite_is_saved_and_survives_keeping(page):
    p = page.current().path
    key(Qt.Key_B)
    assert read_sidecar(p)["fav"] is True
    dst = page._keep()
    assert read_sidecar(dst)["fav"] is True


def test_favorite_never_wipes_details_it_cannot_read(page, monkeypatch):
    it = page.current()
    side = it.path.with_suffix(".json")
    side.write_text(json.dumps({"hero": "Ana", "montages": ["Midnight Drive"]}))
    before, said = side.read_bytes(), []

    def locked(_path):
        raise OSError(5, "in use")

    monkeypatch.setattr(store, "read_json", locked)
    monkeypatch.setattr(review_page.QMessageBox, "warning", lambda *a: said.append(a[2]))
    page.toggle_fav()
    assert side.read_bytes() == before and not it.meta.get("fav")
    assert len(said) == 1 and "Nothing changed" in said[0] and "in use" not in said[0]


def test_favorite_keeps_details_written_meanwhile(page):
    p = page.current().path
    p.with_suffix(".json").write_text(json.dumps({"hero": "Ana"}))
    page.toggle_fav()
    assert read_sidecar(p) == {"hero": "Ana", "fav": True}


def test_copy_for_discord_passes_the_trim(page, win, monkeypatch):  # noqa: F811
    got = []
    monkeypatch.setattr(widgets, "copy_for_discord", lambda w, it, trim=None: got.append((it.path, trim)), raising=False)
    key(Qt.Key_D)
    page.player.slider.set_trim(5000, 9000)
    page.rename.setText("x")
    page.list.setFocus()
    key(Qt.Key_D)
    p = page.current().path
    assert got == [(p, None), (p, (5, 9))] and page.rename.text() == "x" and not page._busy


def test_full_screen_and_back(page, win):  # noqa: F811
    key(Qt.Key_F)
    assert win.is_full and not page.tools.isVisible() and not page.side.isVisible()
    page.refresh()
    assert not page.side.isVisible()
    key(Qt.Key_Escape)
    assert not win.is_full and page.tools.isVisible() and page.side.isVisible() and page.head.isVisible()
    key(Qt.Key_F)
    win._go(1)
    assert not win.is_full and not page._full


def test_a_hero_missing_from_the_list_is_not_filed_as_unknown(page, win):  # noqa: F811
    p = page.current().path
    p.with_suffix(".json").write_text(json.dumps({"hero": "Brand New Hero"}))
    page.list.set_current_row(1)
    page.refresh()
    page.list.set_current_row(0)
    assert page.hero.currentText() == "Brand New Hero" and page._keep().parent.name == "Brand New Hero"


def test_words(tmp_path):
    b = review_page.badges
    assert b({}) == [] and b({"reason": "2 kills in 5 s"}) == []
    assert b({"ult_kills": 1, "env_kills": 2, "reason": "Environmental kill"}) == [
        "Ultimate kill", "2 environmental kills"]
    assert b({"reason": "Environmental kill"}) == ["Environmental kill"]
    assert b({"reason": "Multi-kill with assists"}) == ["With assists"] and b({"reason": "Flick headshot"}) == [
        "Flick headshot"]
    it = store.ClipItem(tmp_path / "a.mp4", {"kills": 1, "headshots": 1, "combo_seconds": 0.0,
                                             "captured_at": "2026-12-05T21:04:00"})
    assert review_page.facts(it) == "1 kill  ·  1 headshot  ·  Sat Dec 5, 21:04"


def test_long_names_do_not_widen_the_page(page):
    was = page.minimumSizeHint().width()
    it = page.current()
    it.meta.update(title="W" * 80, ult_kills=2, env_kills=1, hero="Ana")
    page._describe(it)
    QApplication.processEvents()
    assert page.minimumSizeHint().width() <= max(was, 860)


def test_deleting_closes_the_menu(page):
    from PySide6.QtWidgets import QMenu
    page._menu(1, page.mapToGlobal(page.rect().center()))
    assert page.list.current_row() == 1 and page.findChildren(QMenu, options=Qt.FindDirectChildrenOnly)
    page.discard()
    assert QApplication.activePopupWidget() is None and len(page.items) == 1


def test_every_player_key_does_one_thing(page, monkeypatch):
    """Two shortcuts on the same key cancel each other out, without any error: the kill keys once did that."""
    done = []
    monkeypatch.setattr(page.player, "jump_marker", lambda d: done.append(("kill", d)))
    monkeypatch.setattr(page.player, "step", lambda d: done.append(("picture", d)))
    page.setFocus()
    for k in (Qt.Key_Comma, Qt.Key_Period, Qt.Key_BracketLeft, Qt.Key_BracketRight):
        key(k)
    assert done == [("kill", -1), ("kill", 1), ("picture", -1), ("picture", 1)]


def test_every_shortcut_is_a_key_qt_knows(win):  # noqa: F811
    """An unknown name, such as "Comma" for ",", makes a shortcut that never fires and says nothing."""
    from PySide6.QtGui import QShortcut
    keys = win.findChildren(QShortcut)
    assert len(keys) > 30 and all(k.key().toString() for k in keys)


def test_escape_leaves_the_hero_list_as_it_was(page, win):  # noqa: F811
    was = page.hero.currentText()
    key(Qt.Key_H)
    for k in (Qt.Key_End, Qt.Key_Escape):
        QTest.keyClick(page.hero.view(), k)
    QTest.qWait(20)
    assert page.hero.currentText() == was and not page.hero.view().isVisible() and not page._chosen
    assert len(page.items) == 2


@pytest.mark.parametrize("pick", [True, False])
def test_unknown_on_purpose_and_unknown_because_nobody_knew(page, win, pick):  # noqa: F811
    it = page.current()
    it.path.with_suffix(".json").write_text(json.dumps({"hero": "Unknown", "hero_unsure": True}))
    page.refresh()
    if pick:
        key(Qt.Key_H)
        for k in (Qt.Key_Home, Qt.Key_Return):  # Unknown, from the list
            QTest.keyClick(page.hero.view(), k)
        QApplication.processEvents()
        assert page.hero.currentText() == "Unknown" and not page.hero.view().isVisible()
    page.list.setFocus()
    key(Qt.Key_K)
    (c,) = win.store.saved_clips()
    assert c.hero == "Unknown" and win.store.unsure(c) is not pick


def press(win, k, held=0):  # noqa: F811
    """A key as the keyboard sends it; held is how many times it repeats."""
    for i in range(held + 1):
        QTest.simulateEvent(win.windowHandle(), True, k, Qt.NoModifier, "", i > 0, 0)
        QApplication.processEvents()
    QTest.simulateEvent(win.windowHandle(), False, k, Qt.NoModifier, "", False, 0)
    QApplication.processEvents()


def test_a_click_on_the_players_lists_leaves_the_keys_to_the_page(page, win, monkeypatch):  # noqa: F811
    played = []
    monkeypatch.setattr(page.player.player, "play", lambda: played.append(1))
    page.player.sound.addItems(["All sound", "Game"])
    page.player.sound.show()
    QApplication.processEvents()
    for box in (page.player.speed, page.player.sound):
        page.list.set_current_row(0)
        page.list.setFocus()
        played.clear()
        QTest.mouseClick(win.windowHandle(), Qt.LeftButton, Qt.NoModifier, box.mapTo(win, box.rect().center()))
        assert box.view().isVisible()
        box.view().setCurrentIndex(box.model().index(1, 0))
        QTest.keyClick(box.view(), Qt.Key_Return)
        QTest.qWait(30)
        assert box.currentIndex() == 1 and not box.view().isVisible() and not box.hasFocus()
        press(win, Qt.Key_Space)
        assert played and not box.view().isVisible()
        press(win, Qt.Key_Down)
        assert box.currentIndex() == 1 and page.list.current_row() == 1


def test_a_typed_name_is_there_when_you_come_back(page, win):  # noqa: F811
    press(win, Qt.Key_F2)
    QTest.keyClicks(QApplication.focusWidget(), "ace")
    at = page.list.card_rect(1).center()
    QTest.mouseClick(page.list.viewport(), Qt.LeftButton, Qt.NoModifier, at)
    assert page.list.current_row() == 1 and page.rename.text() == ""
    press(win, Qt.Key_Up)
    assert page.list.current_row() == 0 and page.rename.text() == "ace"
    press(win, Qt.Key_K)
    assert win.store.saved_clips()[0].title == "ace" and page.rename.text() == ""


def test_keeping_a_clip_whose_file_is_gone(page, win, monkeypatch):  # noqa: F811
    said = []
    monkeypatch.setattr(review_page.QMessageBox, "warning", lambda *a: said.append(a[2]))
    page.current().path.unlink()
    press(win, Qt.Key_K)
    assert said == ["The clip's file isn't there any more."] and len(page.items) == 1


def test_holding_escape_in_full_screen_keeps_the_trim(page, win):  # noqa: F811
    page.player.slider.set_trim(4000, 9000)
    press(win, Qt.Key_F)
    assert page._full
    press(win, Qt.Key_Escape, held=6)
    assert not page._full and page.player.slider.has_trim()


def test_a_clip_that_is_gone_is_not_favorited(page, win, monkeypatch):  # noqa: F811
    said, gone = [], page.current().path
    monkeypatch.setattr(review_page.QMessageBox, "warning", lambda *a: said.append(a[2]))
    gone.unlink()
    press(win, Qt.Key_B)
    assert said == ["The clip's file isn't there any more."] and not gone.with_suffix(".json").exists()
    assert len(page.items) == 1
