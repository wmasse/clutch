"""My montages: the folders on disk, and the view that shows them."""
import errno
import json
import os
from pathlib import Path

import pytest

from clipper import montage_page as M, montages as F, shelf as S, settings
from clipper.montages import Refused
from tests.test_library import wait, win as library_win  # noqa: F401
from tests.test_montage_page import finished, out, page  # noqa: F401

from PySide6.QtCore import QMimeData, QPointF, Qt
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QFileDialog, QInputDialog


def made(place: Path, name: str, when: int = 0, seconds: float = 40, size: int = 10) -> Path:
    d = place / name
    d.mkdir(parents=True)
    v = d / f"{name} (1080p60).mp4"
    v.write_bytes(b"x" * size)
    (d / "plan.json").write_text(json.dumps({"seconds": seconds}), encoding="utf-8")
    os.utime(v, (1.7e9 + when, 1.7e9 + when))
    return d


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "Montages"
    (r / "Music").mkdir(parents=True)
    (r / ".cache" / "clips").mkdir(parents=True)
    return r


# ------------------------------------------------------------------------------- the files
def test_what_is_a_montage_and_what_is_a_folder(root):
    made(root, "92")
    made(root / "Hanzo", "the spins")
    (root / "Empty").mkdir()
    (root / "Failed").mkdir()
    (root / "Failed" / "plan.json").write_text("{}")  # the maker stopped before there was a video
    (root / "Other").mkdir()
    (root / "Other" / "holiday.mp4").write_bytes(b"x")  # a video, not a montage
    made(root, "Now")
    assert [m.name for m in F.find(root, "Now")] == ["92"] and F.find(root, "Now")[0].seconds == 40
    assert [d.name for d in F.folders(root, "Now")] == ["Empty", "Hanzo", "Other"]
    assert [m.name for m in F.find(root / "Hanzo")] == ["the spins"]
    assert F.find(root / "gone") == [] and F.folders(root / "gone") == []


def test_a_damaged_plan_still_shows_the_montage(root):
    (made(root, "a") / "plan.json").write_text("[1")
    (made(root, "b") / "plan.json").write_text("[]")
    assert [m.seconds for m in F.find(root)] == [0, 0]


def test_moving_keeps_everything_and_never_replaces(root):
    a = made(root, "a")
    (root / "Best").mkdir()
    new = F.move(a, root / "Best")
    assert new == root / "Best" / "a" and not a.exists() and len(list(new.iterdir())) == 2
    made(root, "a", size=99)
    with pytest.raises(Refused, match="already"):
        F.move(root / "a", root / "Best")
    assert (root / "a" / "a (1080p60).mp4").stat().st_size == 99 and (new / "a (1080p60).mp4").stat().st_size == 10
    for place, why in ((root / "a", "itself"), (root / "nowhere", "reached"), (root / "Best" / "a", "not a folder")):
        with pytest.raises(Refused, match=why):
            F.move(root / "a", place)
    with pytest.raises(Refused, match="any more"):
        F.move(root / "gone", root / "Best")


def test_a_montage_that_is_open_stays_whole(root):
    a = made(root, "a")
    (root / "Best").mkdir()
    with open(a / "a (1080p60).mp4", "rb"), pytest.raises(Refused, match="open in another program"):
        F.move(a, root / "Best")
    assert len(list(a.iterdir())) == 2 and not list((root / "Best").iterdir())


@pytest.fixture
def two_drives(monkeypatch, root, tmp_path):
    """tmp_path/other behaves like another drive."""
    other, real = tmp_path / "other", os.rename
    other.mkdir()

    def rename(a, b):
        if (other in Path(a).parents) != (other in Path(b).parents):
            raise OSError(errno.EXDEV, "other drive")
        real(a, b)
    monkeypatch.setattr(F.os, "rename", rename)
    return other


def test_to_another_drive(root, two_drives):
    a = made(root, "a", size=5000)
    new = F.move(a, two_drives)
    assert not a.exists() and (new / "a (1080p60).mp4").stat().st_size == 5000
    assert [p.name for p in two_drives.iterdir()] == ["a"] and F.move(new, root) == a


@pytest.mark.parametrize("how", ["full", "short", "open"])
def test_to_another_drive_going_wrong(root, two_drives, monkeypatch, how):
    a, real = made(root, "a"), F.shutil.copytree

    def copytree(src, dst):
        real(src, dst)
        if how == "full":
            raise OSError(errno.ENOSPC, "full")
        (dst / "plan.json").unlink()
    if how == "open":
        with open(a / "plan.json", "rb"), pytest.raises(Refused, match="open in another"):
            F.move(a, two_drives)
    else:
        monkeypatch.setattr(F.shutil, "copytree", copytree)
        with pytest.raises(Refused, match="room" if how == "full" else "complete"):
            F.move(a, two_drives)
    assert len(list(a.iterdir())) == 2 and not list(two_drives.iterdir())
    assert not [p for p in root.iterdir() if p.name.startswith("~")]


@pytest.mark.parametrize("name", ["", "  ", "a/b", "a?", "music", "NUL", "con.x", ".hid", "end.", "x" * 61, "there", "THERE", "92"])
def test_names_that_cannot_be_used(root, name):
    (root / "there").mkdir()
    made(root, "92")
    with pytest.raises(Refused):
        F.new_folder(root, name)


def test_folders_come_and_go_without_losing_anything(root):
    d = F.new_folder(root, "  Best   of  ")
    assert d.name == "Best of"
    made(d, "a")
    d = F.rename_folder(root, d, "best OF")  # only the capitals
    assert [x.name for x in F.folders(root)] == ["best OF"]
    (d / "notes.txt").write_text("mine")
    with pytest.raises(Refused, match="notes.txt"):
        F.remove_folder(root, d)
    assert (d / "a").is_dir()
    (d / "notes.txt").unlink()
    made(root, "a")
    with pytest.raises(Refused, match="outside"):
        F.remove_folder(root, d)
    F.move(root / "a", F.new_folder(root, "c"))
    assert F.remove_folder(root, d) == 1 and not d.exists() and (root / "a").is_dir()


def test_renaming_takes_the_videos_along(root):
    d = made(root, "92")
    (d / "92 (phone).mp4").write_bytes(b"p")
    (d / "thumbnail_1.jpg").write_bytes(b"t")
    new = F.rename(d, "The one")
    assert not d.exists() and sorted(p.name for p in new.iterdir()) == [
        "The one (1080p60).mp4", "The one (phone).mp4", "plan.json", "thumbnail_1.jpg"]
    assert F.rename(new, "THE ONE").name == "THE ONE" and [m.name for m in F.find(root)] == ["THE ONE"]
    assert F.video_in(root / "THE ONE").name == "THE ONE (1080p60).mp4"


def test_a_rename_that_fails_changes_nothing(root, monkeypatch):
    d, real = made(root, "92"), os.rename
    (d / "92 (phone).mp4").write_bytes(b"p")
    was = sorted(p.name for p in d.iterdir())
    with open(d / "plan.json", "rb"), pytest.raises(Refused, match="open in another"):
        F.rename(d, "new")
    assert sorted(p.name for p in d.iterdir()) == was

    def rename(a, b):
        if str(b).endswith("new (phone).mp4"):
            raise PermissionError(13, "in use")
        real(a, b)
    monkeypatch.setattr(F.os, "rename", rename)
    with pytest.raises(Refused, match="open in another"):
        F.rename(d, "new")
    assert sorted(p.name for p in d.iterdir()) == was and not (root / "new").exists()


def test_deleting_goes_to_the_recycle_bin_or_not_at_all(root, monkeypatch):
    import send2trash
    binned = []
    monkeypatch.setattr(send2trash, "send2trash", lambda p: (binned.append(p), F.shutil.rmtree(p)))
    d = made(root, "a", size=5000)
    for room in (0, 5000):  # a drive without a Recycle Bin, and one that's too small
        with pytest.raises(Refused, match="gone for good"):
            F.delete(d, room)
    with open(d / "plan.json", "rb"), pytest.raises(Refused, match="open in another"):
        F.delete(d, 1 << 40)
    assert len(list(d.iterdir())) == 2 and not binned
    F.delete(d, 1 << 40)
    assert binned == [str(d)] and not d.exists()
    with pytest.raises(Refused, match="any more"):
        F.delete(d, 1 << 40)


def test_natural_order():
    assert sorted(["92 10", "b", "92 2", "Álpha", "92"], key=S.natural) == ["92", "92 2", "92 10", "Álpha", "b"]


# ------------------------------------------------------------------------------- the view
@pytest.fixture
def shelf(page, out):  # noqa: F811
    made(out, "92", 10, 60, 30)
    made(out, "92 10", 20, 20, 10)
    made(out, "92 2", 30, 40, 20)
    made(out / "Hanzo", "spins", 40, 50, 40)
    page.switch.group.button(1).click()
    assert page.currentIndex() == M.SHELF and page.switch.index() == 0
    return page.shelf


def names(s) -> list[str]:
    return [m.name for m in s.grid.montages()]


def rows(s) -> list[tuple]:
    return [(s.folders.item(r).text(), s.folders.item(r).data(Qt.UserRole)[2]) for r in range(s.folders.count())]


def go(s, name: str) -> None:
    s.folders.setCurrentItem(next(s.folders.item(r) for r in range(s.folders.count()) if s.folders.item(r).text() == name))


def path(s, name: str) -> Path:
    return next(m.path for ms in s._all.values() for m in ms if m.name == name)


def test_sorting_searching_and_remembering(shelf, library_win):  # noqa: F811
    s = shelf
    assert rows(s) == [("All montages", 4), ("Not in a folder", 3), ("Hanzo", 1)]
    want = {"Newest first": ["spins", "92 2", "92 10", "92"], "Oldest first": ["92", "92 10", "92 2", "spins"],
            "Name (A to Z)": ["92", "92 2", "92 10", "spins"], "Longest first": ["92", "spins", "92 2", "92 10"],
            "Shortest first": ["92 10", "92 2", "spins", "92"]}
    for sort, order in want.items():
        s.sort.setCurrentText(sort)
        assert names(s) == order, sort
    assert json.loads(settings.SETTINGS_PATH.read_text(encoding="utf-8"))["montages"]["sort"] == "Shortest first"
    assert S.Shelf(s.page, s.root).sort.currentText() == "Shortest first"
    s.search.setText("SPI")
    assert names(s) == ["spins"]
    s.search.setText("zzz")
    assert s.grid.isHidden() and s.empty.title.text() == "No montages match"
    s._escape()
    assert len(names(s)) == 4
    go(s, "Hanzo")
    assert names(s) == ["spins"] and s.head.title.text() == "HANZO"


def test_moving_and_undo(shelf, out):  # noqa: F811
    s = shelf
    s.grid.pick({out / "92", out / "92 2"})
    assert s.bars.currentIndex() == 1 and s.watch_btn.isHidden()
    s.move_to(s.grid.picked(), out / "Hanzo")
    assert s.busy and wait(lambda: not s.busy)
    assert rows(s)[1:] == [("Not in a folder", 1), ("Hanzo", 3)] and (out / "Hanzo" / "92").is_dir()
    assert s.note.text() == "Moved 2 montages to Hanzo."
    s.note.action.click()
    assert wait(lambda: not s.busy) and (out / "92").is_dir() and s.note.text() == "Moved back."
    with open(out / "92" / "plan.json"):
        s.grid.pick({out / "92"})
        s.move_to(s.grid.picked(), out / "Hanzo")
        assert wait(lambda: not s.busy) and "wasn't moved" in s.note.text() and (out / "92").is_dir()


def test_dropping_on_a_folder(shelf, out):  # noqa: F811
    s = shelf
    s.grid.pick({out / "92"})

    def drop(name: str, mime: str = S.MIME) -> None:
        li = next(s.folders.item(r) for r in range(s.folders.count()) if s.folders.item(r).text() == name)
        data = QMimeData()
        data.setData(mime, b"1")
        s.folders.dropEvent(QDropEvent(QPointF(s.folders.visualItemRect(li).center()), Qt.CopyAction, data, Qt.LeftButton,
                                       Qt.NoModifier))
    drop("All montages")
    drop("Hanzo", "text/plain")
    assert not s.busy
    drop("Hanzo")
    assert wait(lambda: not s.busy) and (out / "Hanzo" / "92").is_dir()


def test_somewhere_else_on_the_pc(shelf, out, tmp_path, monkeypatch):  # noqa: F811
    s, far = shelf, tmp_path / "Desktop" / "Keep"
    far.mkdir(parents=True)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a: str(far))
    s.grid.pick({out / "92"})
    s.move_elsewhere(s.grid.picked())
    assert wait(lambda: not s.busy) and (far / "92").is_dir() and rows(s)[-1] == ("Keep", 1)
    assert json.loads(settings.SETTINGS_PATH.read_text(encoding="utf-8"))["montages"]["places"] == [str(far)]
    assert M.free_name("92", s.places()) == "92 3" and M.free_name("hanzo") == "hanzo 2"  # neither is mixed up with a new one
    far.rename(far.with_name("Gone"))  # like a drive that isn't connected
    s.refresh()
    go(s, "Keep")
    assert s.empty.title.text() == "This folder is out of reach"
    s.forget_place()
    assert rows(s)[-1][0] == "Hanzo" and (tmp_path / "Desktop" / "Gone" / "92").is_dir()


def test_folders_in_the_view(shelf, out, monkeypatch):  # noqa: F811
    s, said = shelf, iter([("Hanzo", True), ("Best", True), ("Best of", True)])
    monkeypatch.setattr(QInputDialog, "getText", lambda *a: next(said))
    monkeypatch.setattr(S, "confirm", lambda *a, **k: True)
    s.grid.pick({out / "92"})
    s.new_folder(s.grid.picked())  # Hanzo is taken, so it asks again
    assert wait(lambda: not s.busy) and (out / "Best" / "92").is_dir()
    go(s, "Best")
    s.rename_folder()
    assert (out / "Best of" / "92").is_dir() and s.head.title.text() == "BEST OF"
    s.remove_folder()
    assert (out / "92").is_dir() and not (out / "Best of").exists() and rows(s)[1] == ("Not in a folder", 3)


def test_folders_say_how_much_they_hold(shelf, out):  # noqa: F811
    s = shelf
    (out / "Empty").mkdir()
    big = out / "Hanzo" / "spins" / "spins (1080p60).mp4"
    with open(big, "r+b") as f:
        f.truncate(300 << 20)
    s.refresh()
    said = {s.folders.item(r).text(): s.folders.item(r).data(Qt.AccessibleTextRole) for r in range(s.folders.count())}
    assert said["Hanzo"] == "Hanzo, 1 montage · 300 MB" and said["All montages"] == "All montages, 4 montages · 300 MB"
    assert said["Empty"] == "Empty, 0 montages"
    go(s, "Hanzo")
    assert s.head.sub.text() == "1 montage · 300 MB"


def test_renaming_in_the_view(shelf, out, library_win, monkeypatch):  # noqa: F811
    s, said = shelf, iter([("spins", True), ("Hanzo", True), ("Better", True)])
    monkeypatch.setattr(QInputDialog, "getText", lambda *a: next(said))
    from clipper.recorder import set_montages
    from clipper.store import details
    clips = library_win.library.clips()[:2]
    for c in clips:
        set_montages(c.path, ["92", "other"])
    s.grid.pick({out / "92"})
    assert not s.name_btn.isHidden()
    s.name_btn.click()  # two names are taken, also in another folder, so it asks again
    assert (out / "Better" / "Better (1080p60).mp4").is_file() and not (out / "92").exists()
    assert [m.name for m in s.grid.picked()] == ["Better"] and s.note.text() == "Renamed to Better."
    assert all(details(c.path, {})["montages"] == ["Better", "other"] for c in clips)
    s.grid.pick({out / "Better", out / "92 2"})
    assert s.name_btn.isHidden() and not s.delete_btn.isHidden()


def test_deleting_in_the_view(shelf, out, monkeypatch):  # noqa: F811
    s, asked, answer = shelf, [], [False]
    monkeypatch.setattr(S, "confirm", lambda *a, **k: asked.append(a[1]) or answer[0])
    monkeypatch.setattr(S, "recycle_room", lambda p: 1 << 40)
    s.grid.pick({out / "92"})
    s.delete_btn.click()
    assert (out / "92").is_dir() and asked == ["Delete 92?"]
    answer[0] = True
    s.delete_btn.click()
    assert not (out / "92").exists() and s.note.text() == "92 is in the Recycle Bin."
    s.grid.pick({out / "92 2", out / "Hanzo" / "spins"})
    with open(out / "92 2" / "plan.json"):
        s.delete()
    assert (out / "92 2").is_dir() and not (out / "Hanzo" / "spins").exists() and "92 2 wasn't deleted" in s.note.text()


def test_the_one_just_made_renamed_and_deleted(page, out, tmp_path, monkeypatch):  # noqa: F811
    finished(page, tmp_path)
    page.sort_btn.click()
    s = page.shelf
    monkeypatch.setattr(QInputDialog, "getText", lambda *a: ("Fresh", True))
    monkeypatch.setattr(S, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(S, "recycle_room", lambda p: 1 << 40)
    s.rename()
    assert page.making == "Fresh" and Path(page.result["video"]).name == "Fresh (1080p60).mp4"
    assert Path(page.result["video"]).exists() and page.done_title.text() == "FRESH IS READY"
    s.delete()
    page.leave_shelf()
    assert page.currentIndex() == M.SETUP and page.last_btn.isHidden()


def test_from_a_finished_montage(page, out, tmp_path):  # noqa: F811
    finished(page, tmp_path)
    (out / "Best").mkdir()
    page.sort_btn.click()
    s = page.shelf
    assert [m.name for m in s.grid.picked()] == [page.making]
    s.move_to(s.grid.picked(), out / "Best")
    assert wait(lambda: not s.busy)
    s.switch.group.button(0).click()
    assert page.currentIndex() == M.DONE and s.switch.index() == 1
    assert Path(page.result["video"]).exists() and Path(page.result["youtube"]).exists()
    assert all(Path(page.thumbs.item(i).data(Qt.UserRole)).exists() for i in range(3)) and "Best\\" in page.done_sub.text()


def test_looking_around_while_one_is_made(page, out, tmp_path):  # noqa: F811
    from tests.test_montage_page import drop, tone
    drop(page, tone(tmp_path / "in" / "one.mp3"))
    page.make()
    page.shelf_btn.click()
    assert page.currentIndex() == M.SHELF and names(page.shelf) == []
    assert wait(lambda: not page.running)
    assert page.currentIndex() == M.SHELF and names(page.shelf) == [page.making]  # not pulled away, and it's there
    page.leave_shelf()
    assert page.currentIndex() == M.DONE


def test_clips_sent_from_the_library_leave_the_shelf(shelf):
    shelf.page.use_clips([])
    assert shelf.page.currentIndex() == M.SETUP


@pytest.mark.parametrize("bad", [{"montages": 3}, {"montages": {"places": "x", "sort": 4}}, {"montages": {"places": [1, None, ""]}}])
def test_odd_settings(shelf, bad):
    shelf.win.s.update(bad)
    assert shelf.places() == [] and S.Shelf(shelf.page, shelf.root).sort.currentText() == "Newest first"


def test_the_mouse(shelf, monkeypatch):
    """A card can be dragged, also one that wasn't selected; a double-click plays it."""
    from PySide6.QtTest import QTest
    s, dragged, played = shelf, [], []
    monkeypatch.setattr(S.MontageGrid, "startDrag", lambda self, _a: dragged.append([m.name for m in self.picked()]))
    monkeypatch.setattr(S.os, "startfile", lambda p: played.append(Path(p).name), raising=False)
    view = s.grid.viewport()
    at = s.grid.visualItemRect(s.grid.item(1)).center()
    QTest.mousePress(view, Qt.LeftButton, pos=at)
    for d in (5, 20, 40):
        QTest.mouseMove(view, at + S.QPoint(-d, 0))
        QTest.qWait(10)
    QTest.mouseRelease(view, Qt.LeftButton, pos=at)
    assert dragged and dragged[0] == [s.grid.montages()[1].name]
    s.grid.clearSelection()
    QTest.mouseClick(view, Qt.LeftButton, pos=at)
    assert not played and len(s.grid.picked()) == 1
    QTest.mouseDClick(view, Qt.LeftButton, pos=at)
    assert played == [s.grid.montages()[1].video.name]
