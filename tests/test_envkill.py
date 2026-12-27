"""Environmental kills: the falling-figure icon on your own kill line makes a clip, on any hero."""
import copy
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from clipper.engine import Engine
from clipper.envkill import EnvKillWatcher, _icons
from clipper.settings import DEFAULTS


def line(icon=None, size=48):
    """A kill-feed line right of your name: portrait, gap (with an icon or not), arrow, victim."""
    rng = np.random.default_rng(3)
    img = np.full((48, 330, 3), (60, 40, 40), np.uint8)
    img[:, :60] = cv2.resize(rng.integers(0, 255, (5, 8, 3), np.uint8), (60, 48), interpolation=cv2.INTER_CUBIC)
    if icon is not None:
        y = (48 - icon.shape[0]) // 2
        img[y:y + icon.shape[0], 75:75 + icon.shape[1]] = np.maximum(
            img[y:y + icon.shape[0], 75:75 + icon.shape[1]], icon[..., None])
    cv2.polylines(img, [np.array([(132, 16), (139, 23), (132, 30)])], False, (255, 255, 255), 3)
    img[:, 150:] = (60, 30, 180)
    cv2.putText(img, "VICTIM", (200, 27), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    return cv2.resize(img, None, fx=size / 48, fy=size / 48, interpolation=cv2.INTER_AREA)


def test_icon_is_found_once_and_normal_lines_are_not(tmp_path):
    w = EnvKillWatcher(tmp_path / "samples")
    fist = np.zeros((24, 24), np.uint8)
    cv2.circle(fist, (12, 12), 9, 255, -1)
    for plain in (line(), line(fist)):
        ln = SimpleNamespace(env_hits=0, env_pictured=False)
        assert not any(w.check(ln, plain) for _ in range(10))
    for icon in _icons():
        for size in (32, 48, 64):  # 720p, 1080p, 1440p
            ln = SimpleNamespace(env_hits=0, env_pictured=False)
            assert [w.check(ln, line(icon, size)) for _ in range(6)] == [False, False, True, False, False, False]
    assert list((tmp_path / "samples").glob("*.png"))
    assert w.score(np.zeros((0, 0, 3), np.uint8)) == 0


def test_the_icon_as_the_game_draws_it():
    """A real one (a hook off Ilios, Dec 26). The icon is as tall as the line; looking for a smaller one missed them all."""
    real = cv2.imread(str(Path(__file__).with_name("env_kill_line.png")))
    assert real.shape[0] == 48  # KillFeed.whole_line at 1080p
    w = EnvKillWatcher()
    for k in (2 / 3, 1, 4 / 3, 2):  # 720p, 1080p, 1440p, 4K
        assert w.score(cv2.resize(real, None, fx=k, fy=k, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)) > 0.88
    assert w.score(real[:, :66]) < 0.7  # the hook and the arrow alone


def play(hero, kills):
    s = copy.deepcopy(DEFAULTS)
    s["heroes"]["manual_hero"] = hero
    e, out, todo = Engine(s, lambda *a: None), [], list(kills)
    for i in range(30 * 15):
        t = 100 + i / 15
        while todo and t >= 100 + todo[0][0]:
            k = e.combo.add_kill(t)
            e.extra.add_kill(k)
            k.env = todo.pop(0)[1]
        req = e._tick(t)
        if req:
            out.append((req.label, req.kills))
    return out


def test_one_environmental_kill_is_a_clip_on_any_hero():
    for hero in ("Lúcio", "Roadhog", "Unknown"):
        assert play(hero, [(1, True)]) == [("EnvKill", 1)]
        assert play(hero, [(1, False)]) == []
    assert play("Lúcio", [(1, True), (2, False), (3, True)]) == [("Triple", 3)]  # one clip, not two
