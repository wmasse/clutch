"""Clip cards: one painter for the Library grid, the Review queue and the Montage picker."""
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QColor, QContextMenuEvent, QPixmap  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from clipper import cards, theme as T  # noqa: E402
from clipper.cards import ClipView, TagRole  # noqa: E402
from clipper.store import ClipItem  # noqa: E402

HEROES = ["Hanzo", "Genji", "Soldier: 76", "Ana"]


class Hub:
    """Stands in for ThumbHub: answers at once unless it's paused, like the real one with a cached picture."""

    def __init__(self, jpg: Path):
        self.jpg, self.asked, self.paused, self.waiting = str(jpg), [], False, []

    def request(self, video, cb):
        self.asked.append(str(video))
        self.waiting.append(cb) if self.paused else cb(self.jpg)

    def resume(self):
        self.paused = False
        for cb in self.waiting:
            cb(self.jpg)


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    T.Fonts.init()
    return a


@pytest.fixture
def hub(app, tmp_path):
    pm = QPixmap(320, 180)
    pm.fill(QColor("#4080C0"))
    pm.save(str(tmp_path / "t.jpg"), "JPG")
    return Hub(tmp_path / "t.jpg")


def clips(n: int, folder="C:/nowhere", **meta) -> list[ClipItem]:
    t = datetime(2026, 12, 25, 22, 40)
    return [ClipItem(Path(folder) / f"clip{i}.mp4", {
        "label": "Triple", "hero": HEROES[i % 4], "kills": 3, "headshots": i % 3, "markers": [{"t_from_end": -2}],
        "captured_at": (t - timedelta(hours=i)).isoformat(), **meta}) for i in range(n)]


@pytest.fixture
def make(app, hub):
    views = []

    def go(mode, n=12, size=(1040, 640), items=None):
        v = ClipView(mode, {"heroes": {}}, hub)
        v.resize(*size)
        v.set_items(clips(n) if items is None else items)
        v.show()
        app.processEvents()
        views.append(v)
        v.heard = []
        v.opened.connect(lambda r: v.heard.append(("open", r)))
        v.current_changed.connect(lambda r: v.heard.append(("current", r)))
        v.selection_changed.connect(lambda: v.heard.append(("selection", v.selected_rows())))
        v.menu_requested.connect(lambda r, _p: v.heard.append(("menu", r)))
        return v
    yield go
    for v in views:
        v.close()
        v.deleteLater()


def click(v, row, mods=Qt.NoModifier, button=Qt.LeftButton):
    QTest.mouseClick(v.viewport(), button, mods, v.card_rect(row).center())


# ---- what's on a card
def test_card_words(app):
    it = clips(1, ult_kills=2, env_kills=1, headshots=1, montages=["82 92"], fav=True)[0]
    m = cards.ClipModel()
    m.set_items([it])
    i = m.index(0)
    assert m.card(0).words() == ["3 kills", "1 headshot", "ultimate", "environmental"]
    assert m.data(i, TagRole) == "Used in montage" and "Used in: 82 92" in m.data(i, Qt.ToolTipRole)
    spoken = m.data(i, Qt.AccessibleTextRole)
    assert all(w in spoken for w in ("TRIPLE KILL", "Hanzo", "3 kills", "Dec 25", "Used in montage", "favorite"))
    it.meta.update(montages=[], fav=False)
    assert m.data(i, TagRole) == "Used in montage"
    m.refresh(it.path)
    assert m.data(i, TagRole) == "Not used yet"


def test_captions_drop_whole_words_and_keep_what_matters(make):
    v = make("row", items=clips(1, headshots=2, ult_kills=1), size=(300, 300))
    d, card = v.delegate, v.clips.card(0)

    def at(w):
        card.fit = None
        return d._fit(card, w)[2]
    assert at(400) == "Hanzo · 3 kills · 2 headshots · ultimate · 22:40"
    assert at(170) == "Hanzo · 3 kills · ultimate · 22:40" or at(170) == "Hanzo · 3 kills · 22:40"
    assert at(130) == "Hanzo · 3 kills · 22:40"
    for w in range(40, 400, 7):
        assert d.text_fm.horizontalAdvance(at(w)) <= w


def test_long_names_end_in_an_ellipsis(make):
    for mode in ("grid", "row", "pick"):
        v = make(mode, items=clips(1, title="Nano blade on Lijiang " * 6))
        name = v.clips.card(0).fit[1]
        assert name.endswith("…") and v.delegate.name_fm.horizontalAdvance(name) <= v.card_rect(0).width() - 16
        d = v.delegate
        assert d.name_h >= d.name_fm.height() and d.text_h >= d.text_fm.height()  # room for g and y


def test_odd_details_dont_break_a_card(make):
    odd = [ClipItem(Path("C:/nowhere/gone.mp4"), {}), ClipItem(Path("C:/nowhere/b.mp4"), {"captured_at": None}),
           ClipItem(Path("C:/nowhere/c.mp4"), {"captured_at": "yesterday", "kills": None, "duration": "x", "title": "<b>a</b>"})]
    for mode in ("grid", "row", "pick"):
        v = make(mode, items=odd)
        v.grab()
        assert "&lt;b&gt;" in v.clips.data(v.clips.index(2), Qt.ToolTipRole)
    make("grid", 0).grab()


def test_painting_never_touches_a_clip(make, monkeypatch):
    v = make("grid", items=[ClipItem(Path(f"C:/nowhere/{i}.mp4"), {}) for i in range(8)])
    v.clips._cards.clear()
    monkeypatch.setattr(Path, "stat", lambda *a, **k: pytest.fail("read a file while painting"))
    monkeypatch.setattr(Path, "exists", lambda *a, **k: pytest.fail("read a file while painting"))
    v.grab()


# ---- layout
@pytest.mark.parametrize("width,cols", [(672, 3), (1032, 4), (1660, 6), (300, 2)])
def test_grid_columns_fill_the_width(make, width, cols):
    for n in (1, 300):
        v = make("grid", n, (width, 700))
        assert v.cols == cols
        r = [v.card_rect(i) for i in range(min(n, cols))]
        assert all(a.right() + 1 + 12 == b.left() for a, b in zip(r, r[1:])) and r[0].left() == 0
        if n > 1:
            assert v.card_rect(cols).top() > r[0].bottom() and v.card_rect(cols).left() == 0  # wraps where we think
            assert 0 <= v.viewport().width() - 1 - r[-1].right() <= cols + 3


def test_few_clips_get_bigger_cards(make):
    v = make("grid", 9, (1656, 930))
    assert v.cols == 6  # unless the page says how many clips there are
    normal = v._card_w
    v.grow_for = 9
    v.set_items(clips(9))
    big = v._card_w
    assert v.cols == 5 and normal < big <= 380 and v.card_rect(8).bottom() < 930
    v.set_items(clips(2))  # a search: the cards stay as they were
    assert v._card_w == big
    v.grow_for = 300
    v.set_items(clips(9))
    assert v._card_w == normal


def test_length_comes_with_the_picture(app):
    class Lengths(Hub):
        def length_of(self, key):
            return {"0": 12.4, "1": 99.0}.get(Path(key).stem)
    pm = QPixmap(320, 180)
    pm.fill(Qt.red)
    import tempfile
    jpg = Path(tempfile.mkdtemp()) / "a.jpg"
    pm.save(str(jpg))
    v = ClipView("grid", {}, Lengths(jpg))
    v.resize(900, 500)
    v.set_items([ClipItem(Path(f"C:/nowhere/{i}.mp4"), {"duration": 5} if i == 1 else {}) for i in range(3)])
    v.show()
    app.processEvents()
    v.grab()
    assert [v.clips.card(i).length for i in range(3)] == ["0:12", "0:05", ""]  # the clip's own details come first
    v.hide()


def test_tags_on_a_card(make):
    v = make("grid", items=[ClipItem(Path("C:/nowhere/a.mp4"), {"tags": ["clutch", "funny"], "note": "Best one"}),
                            ClipItem(Path("C:/nowhere/b.mp4"), {"tags": "x", "note": 5})])
    a, b = v.clips.card(0), v.clips.card(1)
    assert "#clutch" in v.delegate._fit(a, 400)[2] and "#clutch" not in v.delegate._fit(a, 60)[2]
    assert "Tags: clutch, funny" in a.tip() and "Best one" in a.tip()
    assert b.tags == [] and b.remark == ""


def test_scroll_bar_settles_at_any_height(make, app):
    v = make("grid", 12, (1040, 640))
    for h in range(600, 700):
        v.resize(1040, h)
        app.processEvents()
        assert v.card_rect(v.cols).left() == 0
        if v.verticalScrollBarPolicy() == Qt.ScrollBarAlwaysOff:
            assert v.card_rect(11).bottom() < h


# ---- pictures
def test_only_painted_cards_ask_for_pictures(make, hub, app, monkeypatch):
    monkeypatch.setattr(cards, "LOAD_TIME", 60)  # a busy computer puts some off until the next repaint
    v = make("grid", 300)
    first = len(hub.asked)
    assert 0 < first <= 16 and len(set(hub.asked)) == first
    v.set_items(clips(300))
    v.grab()
    assert len(hub.asked) == first  # not asked twice
    v.verticalScrollBar().setValue(v.verticalScrollBar().maximum())
    v.grab()
    assert first < len(hub.asked) <= 2 * first + v.cols and str(v.item(150).path) not in hub.asked


def test_paused_pictures_arrive_later(make, hub, app):
    hub.paused = True
    v = make("grid", 4)
    v.set_items(clips(4))
    v.grab()
    assert len(hub.asked) == 4 and not v._pictures
    hub.resume()
    v.grab()
    assert len(v._pictures) == 4 and len(hub.asked) == 4


def test_pictures_are_bounded_and_let_go(make, hub, app, monkeypatch):
    monkeypatch.setattr(cards, "KEEP_CARDS", 20)
    v = make("grid", 300)
    for y in range(0, v.verticalScrollBar().maximum(), 400):
        v.verticalScrollBar().setValue(y)
        v.grab()
    assert len(v._pictures) == 20
    assert v._bytes == sum(p.width() * p.height() * 4 for p in v._pictures.values())
    assert not v._forget.isActive() and not v._settled.isActive()
    v.hide()
    assert v._forget.isActive()
    v._forget.timeout.emit()
    assert not v._pictures and v._bytes == 0
    asked = len(hub.asked)
    v.show()
    app.processEvents()
    assert v._pictures and not v._forget.isActive() and len(hub.asked) == asked


def test_a_trimmed_clip_gets_its_new_picture(make, hub):
    v = make("grid", 3)
    n = len(hub.asked)
    new = clips(3)
    new[1].meta.update(trimmed=True)
    v.set_items(new)
    v.grab()
    assert hub.asked[n:] == [str(new[1].path)]
    v.refresh(new[0].path)
    v.grab()
    assert hub.asked[n + 1:] == [str(new[0].path)]


def test_a_missing_picture_file_is_asked_for_once(make, hub):
    v = make("grid", 1)
    Path(hub.jpg).unlink()
    v.release()
    for _ in range(3):
        v.viewport().grab()
    assert len(hub.asked) == 2 and not v._pictures


def test_slow_disk_doesnt_hold_up_the_page(make, app, monkeypatch):
    monkeypatch.setattr(cards, "LOAD_TIME", 0.0)  # as if every read used the time up
    v = make("grid", 8)
    v.viewport().repaint()
    assert 0 < len(v._pictures) < 8
    QTest.qWait(50)
    assert len(v._pictures) == 8 and not v._late  # and then it stops


# ---- Library
def test_grid_selecting(make):
    v = make("grid", 12)
    click(v, 1)
    click(v, 6, Qt.ShiftModifier)
    assert v.selected_rows() == [1, 2, 3, 4, 5, 6]  # in reading order, not a rectangle
    click(v, 3, Qt.ControlModifier)
    assert v.selected_rows() == [1, 2, 4, 5, 6]
    click(v, 9)
    click(v, 6, Qt.ShiftModifier)
    assert v.selected_rows() == [6, 7, 8, 9]
    r = v.card_rect(0)
    QTest.mouseClick(v.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(r.right() + 5, r.center().y()))
    assert v.selected_rows() == []  # the gap isn't a clip


def test_grid_opening(make):
    v = make("grid", 12)
    click(v, 2)
    QTest.mouseDClick(v.viewport(), Qt.LeftButton, Qt.NoModifier, v.card_rect(2).center())
    assert ("open", 2) in v.heard
    v.set_current_row(5)
    QTest.keyClick(v, Qt.Key_Return)
    assert v.heard[-1] == ("open", 5)


def test_grid_keyboard(make):
    v = make("grid", 11)  # 4 + 4 + 3
    v.set_current_row(0)
    for key, row in ((Qt.Key_Left, 0), (Qt.Key_Right, 1), (Qt.Key_Down, 5), (Qt.Key_Right, 6), (Qt.Key_Right, 7),
                     (Qt.Key_Right, 8), (Qt.Key_Left, 7), (Qt.Key_Down, 10), (Qt.Key_Down, 10), (Qt.Key_Up, 6),
                     (Qt.Key_Home, 0), (Qt.Key_Up, 0), (Qt.Key_End, 10)):
        QTest.keyClick(v, key)
        assert (v.current_row(), v.selected_rows()) == (row, [row])
    QTest.keyClick(v, Qt.Key_Left, Qt.ShiftModifier)
    assert v.selected_rows() == [9, 10]
    QTest.keyClick(v, Qt.Key_A, Qt.ControlModifier)
    assert len(v.selected_rows()) == 11


def test_menu(make, app):
    v = make("grid", 6)
    click(v, 0)
    pos = v.card_rect(3).center()
    app.sendEvent(v.viewport(), QContextMenuEvent(QContextMenuEvent.Mouse, pos, v.viewport().mapToGlobal(pos)))
    assert v.heard[-1] == ("menu", 3)
    app.sendEvent(v, QContextMenuEvent(QContextMenuEvent.Keyboard, QPoint(), QPoint()))
    assert v.heard[-1] == ("menu", 0)
    gap = QPoint(v.card_rect(0).right() + 5, 20)
    n = len(v.heard)
    app.sendEvent(v.viewport(), QContextMenuEvent(QContextMenuEvent.Mouse, gap, gap))
    assert len(v.heard) == n


def test_selection_survives_filtering(make):
    v = make("grid", 12)
    all_ = v.items()
    v.select_paths([all_[2].path, all_[5].path, "C:/nowhere/none.mp4"])
    v.set_items(list(reversed(all_)))
    assert [p.name for p in v.selected_paths()] == ["clip5.mp4", "clip2.mp4"] and v.heard == []
    v.set_items(all_[4:])
    assert [p.name for p in v.selected_paths()] == ["clip5.mp4"]
    assert v.heard == [("selection", [1])]  # told, because a selected clip has gone


def test_scroll_position(make):
    v = make("grid", 300)
    all_ = v.items()
    v.verticalScrollBar().setValue(2000)
    v.set_items(all_[:100] + all_[101:])
    assert v.verticalScrollBar().value() == 2000
    v.set_items(all_[::2])
    assert v.verticalScrollBar().value() == 0


# ---- Review
def test_row_has_one_current_clip(make):
    v = make("row", 5, (340, 600))
    assert v.current_row() == -1 and v.current_item() is None
    v.set_current_row(0)
    assert v.heard == [("current", 0), ("selection", [0])] or v.heard == [("selection", [0]), ("current", 0)]
    v.heard.clear()
    v.set_current_row(2, emit=False)
    assert v.heard == [] and v.selected_rows() == [2]
    QTest.keyClick(v, Qt.Key_Down)
    assert v.current_row() == 3 and ("current", 3) in v.heard
    click(v, 3, Qt.ControlModifier)
    QTest.mouseClick(v.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(50, 580))
    assert v.selected_rows() == [3] and v.current_row() == 3  # can't end up with none


def test_row_after_the_list_changes(make):
    v = make("row", 5, (340, 600))
    v.set_current_row(2)
    v.heard.clear()
    new = [clips(1, "C:/new")[0], *clips(5)]
    v.set_items(new)
    assert v.current_row() == 3 and v.selected_rows() == [3]
    assert not [h for h in v.heard if h[0] == "current"]
    v.set_items(new[:3])
    assert v.current_row() == -1
    v.heard.clear()
    v.set_current_row(1)
    assert ("current", 1) in v.heard


# ---- Montage
def test_pick_toggles(make):
    v = make("pick", 8, (620, 600))
    for r in (0, 3, 5):
        click(v, r)
    assert v.selected_rows() == [0, 3, 5]
    click(v, 3)
    assert v.selected_rows() == [0, 5] and [i.path for i in v.selected_items()] == v.selected_paths()
    click(v, 1, button=Qt.RightButton)
    assert v.selected_rows() == [0, 5]
    v.set_current_row(2)
    assert v.selected_rows() == [0, 5]
    QTest.keyClick(v, Qt.Key_Space)
    assert v.selected_rows() == [0, 2, 5]
    QTest.keyClick(v, Qt.Key_Right)
    assert v.current_row() == 3 and v.selected_rows() == [0, 2, 5]
    assert not [h for h in v.heard if h[0] == "open"]
    v.heard.clear()
    v.select_paths([])
    assert v.heard == [] and v.selected_paths() == []
    v.select_paths([v.item(1).path], emit=True)
    assert v.heard == [("selection", [1])]


# ---- focus
def test_ring_only_for_the_keyboard(make, app):
    v = make("grid", 6)
    v.activateWindow()
    v.setFocus()
    app.processEvents()
    click(v, 1)
    assert not any(map(v.shows_focus, range(6)))
    QTest.keyClick(v, Qt.Key_Right)
    assert v.shows_focus(2) == v.hasFocus() and not v.shows_focus(1)


# ---- speed, and sharpness at other display scalings
def test_300_clips_filter_quickly(make, app):
    v = make("grid", 300, (1660, 1000))
    all_, best = v.items(), 9.0
    for _ in range(5):
        for some in (all_[::2], all_):
            t = time.perf_counter()
            v.set_items(some)
            best = min(best, time.perf_counter() - t)
    assert best < 0.05


SHARP = """
import sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication
app = QApplication([])
from clipper import theme as T
from clipper.cards import ClipView
from clipper.store import ClipItem
T.Fonts.init()
im = QImage(320, 180, QImage.Format_RGB32)
for y in range(180):
    for x in range(320):
        im.setPixelColor(x, y, QColor(255 * (x % 2), 255 * (y % 2), 90))
im.save(sys.argv[2])
class Hub:
    def request(self, video, cb): cb(sys.argv[2])
v = ClipView("grid", {}, Hub())
v.resize(701, 500)
v.set_items([ClipItem(Path(f"C:/nowhere/{i}.mp4"), {"montages": []}) for i in range(4)])
v.show(); app.processEvents()
shot = v.grab().toImage().convertToFormat(QImage.Format_RGB32)
assert abs(shot.devicePixelRatio() - float(sys.argv[3])) < .01
k = v._pictures[str(v.item(1).path)].toImage().convertToFormat(QImage.Format_RGB32)
part = k.copy(QRect(20, k.height() - 40, 60, 30))
left = v.card_rect(1).left() * shot.devicePixelRatio()
found = any(shot.copy(QRect(int(left) + dx, dy + int(v._card_h * shot.devicePixelRatio() * .3), 60, 30)) == part
            for dx in range(20, 45) for dy in range(0, 160))
print("SHARP" if found else "BLURRED")
"""


@pytest.mark.parametrize("scale", ["1", "1.25", "1.5"])
def test_pictures_land_on_whole_pixels(scale, tmp_path):
    env = {**os.environ, "QT_SCALE_FACTOR": scale, "QT_QPA_PLATFORM": "offscreen", "PYTHONUTF8": "1"}
    r = subprocess.run([sys.executable, "-c", SHARP, str(Path(__file__).resolve().parent.parent),
                        str(tmp_path / "t.png"), scale], capture_output=True, text=True, env=env)
    assert "SHARP" in r.stdout, r.stdout + r.stderr
