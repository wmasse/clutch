"""The "used in a montage" tag: shown on every clip, filterable, and never lost."""
from clipper.cards import TagRole
from clipper.common import retry
from clipper.recorder import read_sidecar, set_montages, write_sidecar
from tests.test_library import make, win  # noqa: F401


def test_tag_shows_filters_and_survives_edits(win):  # noqa: F811
    lib = win.library
    lib.open_hero("Hanzo")
    grid = lib.grid
    tags = lambda: sorted(grid.list.clips.index(r).data(TagRole) for r in range(grid.list.count()))
    assert tags() == ["Not used yet", "Not used yet"]
    it = grid.shown()[0]

    set_montages(it.path, ["82 92"])  # another program tags it while CLUTCH holds the old details
    lib.toggle_fav(it)
    assert read_sidecar(it.path)["montages"] == ["82 92"] and read_sidecar(it.path)["fav"]
    grid.populate()
    assert tags() == ["Not used yet", "Used in montage"]

    grid.used.setCurrentText("Not used yet")
    assert grid.list.count() == 1 and not grid.shown()[0].montages
    grid.used.setCurrentText("Used in montage")
    assert [c.montages for c in grid.shown()] == [["82 92"]]

    stale = grid.shown()[0]
    set_montages(stale.path, ["82 92", "Second"])
    moved = retry(lambda: win.store.rename(stale, "Renamed"))  # the thumbnail maker may still have it open
    assert read_sidecar(moved)["montages"] == ["82 92", "Second"]
    from clipper.store import ClipItem
    old = ClipItem(moved, {**read_sidecar(moved), "montages": []})
    assert read_sidecar(retry(lambda: win.store.retag(old, "Genji")))["montages"] == ["82 92", "Second"]


def test_mark_by_hand_and_back(win):  # noqa: F811
    lib = win.library
    lib.open_hero("Hanzo")
    it = lib.grid.shown()[0]
    lib.grid._mark_used(it)
    assert read_sidecar(it.path)["montages"]
    it = next(c for c in lib.grid.shown() if c.path == it.path)
    lib.grid._mark_used(it)
    assert read_sidecar(it.path)["montages"] == [] and read_sidecar(it.path)["kills"] == 3


def test_clutch_montage_button_tags_its_clips(win, monkeypatch):  # noqa: F811
    from clipper import library, widgets
    monkeypatch.setattr(library, "run_with_progress", lambda *a: None)
    monkeypatch.setattr(widgets, "show_in_folder", lambda p: None)
    lib = win.library
    lib.open_hero("Hanzo")
    lib.grid.list.selectAll()
    lib.grid.montage()
    assert all(c.montages for c in lib.grid.shown()) and lib.grid.list.count() == 2
