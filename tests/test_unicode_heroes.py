"""Heroes with accents (Lúcio, Torbjörn) must save, load and be recognised like any other."""
import numpy as np

from clipper.detect import HeroDetector, fix_garbled_names, imread, imwrite


def test_imwrite_imread_accented_path(tmp_path):
    img = (np.arange(48 * 192) % 251).astype(np.uint8).reshape(48, 192)
    p = tmp_path / "Lúcio.png"
    assert imwrite(p, img)
    assert p.exists()
    back = imread(p, 0)
    assert back is not None and np.array_equal(back, img)


def test_garbled_names_are_renamed(tmp_path):
    img = np.zeros((48, 192), np.uint8)
    imwrite(tmp_path / "Ana.png", img)
    # what older builds wrote for Lúcio / Torbjörn
    imwrite(tmp_path / "Lúcio.png".encode("utf-8").decode("cp1252"), img)
    imwrite(tmp_path / "Torbjörn.png".encode("utf-8").decode("cp1252"), img)
    fix_garbled_names(tmp_path)
    assert sorted(p.name for p in tmp_path.glob("*.png")) == ["Ana.png", "Lúcio.png", "Torbjörn.png"]


def test_detector_learns_and_finds_lucio(tmp_path):
    from test_hero_icons import bar as make_bar
    bar = make_bar("Lúcio", bg=1)
    det = HeroDetector(tmp_path, region=(0, 0, 1, 1))
    det.learn("Lúcio", bar)
    assert (tmp_path / "Lúcio.png").exists()
    det2 = HeroDetector(tmp_path, region=(0, 0, 1, 1))  # fresh start reads it back
    assert "Lúcio" in det2.prints
    hero, score = det2.identify(bar)
    assert hero == "Lúcio" and score > 0.9


def test_a_crash_while_teaching_keeps_the_old_picture(tmp_path, monkeypatch):
    import os
    import pytest
    from test_hero_icons import bar
    det = HeroDetector(tmp_path, region=(0, 0, 1, 1))
    det.learn("Ana", bar("Ana", bg=1))
    before = (tmp_path / "Ana.png").read_bytes()

    def crash(fd):
        raise OSError("power cut")
    monkeypatch.setattr(os, "fsync", crash)
    with pytest.raises(OSError):
        det.learn("Ana", bar("Ana", bg=2))
    assert (tmp_path / "Ana.png").read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["Ana.png"]


def test_damaged_pictures_are_skipped_and_logged(tmp_path, caplog):
    from test_hero_icons import bar
    det = HeroDetector(tmp_path, region=(0, 0, 1, 1))
    for h in ("Ana", "Genji", "Mei", "Echo"):
        det.learn(h, bar(h, bg=1))
    good = (tmp_path / "Genji.png").read_bytes()
    (tmp_path / "Genji.png").write_bytes(good[:len(good) * 2 // 3])           # cut short: cv2 may still open it
    (tmp_path / "Mei.png").write_bytes(b"")
    flipped = bytearray((tmp_path / "Echo.png").read_bytes())
    flipped[len(flipped) // 2] ^= 0xFF
    (tmp_path / "Echo.png").write_bytes(flipped)
    with caplog.at_level("WARNING", logger="clutch.detect"):
        fresh = HeroDetector(tmp_path, region=(0, 0, 1, 1))
    assert list(fresh.prints) == ["Ana"] and sorted(fresh.unusable) == ["Echo", "Genji", "Mei"]
    assert all(h in caplog.text for h in ("Genji", "Mei", "Echo")) and "Ana" not in caplog.text
