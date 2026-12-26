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
