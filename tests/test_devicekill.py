"""Turrets and D.Va mechs get a smaller kill-feed line. They aren't kills, and must not hide real ones."""
from pathlib import Path

import cv2
import numpy as np
import pytest

from clipper.detect import crop
from clipper.killfeed import KillFeed

REGION = [0.68, 0.03, 1.0, 0.40]
WORD = np.full((15, 56), 120, np.uint8)
cv2.putText(WORD, "PLAYER", (2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.42, 250, 1)
PLAYER, DEVICE = 23, 15                                 # line heights at 720p
SCENES = {"dark": (40, 35, 30), "sky": (240, 200, 90), "red": (40, 30, 190), "white": (245, 245, 245)}


def screen(lines, scene, k):
    """lines, newest first: (line height, x of your name) or None for a teammate's."""
    img = np.full((720, 1280, 3), SCENES[scene], np.uint8)
    for i, ln in enumerate(lines):
        if ln is None:
            continue
        h, x = ln
        mid, x = 28 * i + 26 + 7, x + round(.68 * 1280)
        y0, y1 = mid - h // 2, mid - h // 2 + h
        img[y0:y1, x - 6:x + 120] = (140, 130, 30)       # your half, its bright bar, the arrow, their bar and half
        img[y0:y1, x + 120:x + 123] = (240, 240, 20)
        img[y0:y1, x + 123:x + 142] = (60, 50, 50)
        img[y0:y1, x + 142:x + 145] = (60, 20, 235)
        img[y0:y1, x + 145:1250] = (70, 30, 160)
        img[mid - 7:mid + 8, x:x + 56] = WORD[..., None]
    return cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC) if k != 1 else img


def play(events, scene="dark", k=1, banners=(), until=9.0):
    """events: (time, height, x). Returns when each kill was counted."""
    feed, out = KillFeed(Path("missing.png"), REGION), []
    feed.name = WORD
    feed._shifted = []
    for i in range(int(until * 15)):
        t = i / 15
        up = sorted((e for e in events if e[0] <= t < e[0] + 7.4), key=lambda e: -e[0])
        img = screen([e[1:] if e[1] else None for e in up], scene, k)
        part = crop(img, REGION)
        slots = feed.slots(cv2.cvtColor(part, cv2.COLOR_BGR2GRAY), img.shape[1], img.shape[0])
        new = sum(1 for b in banners if t - 1 / 15 < b <= t)
        out += [round(t, 2)] * len(feed.update(slots, new, t, part, img.shape[0]))
    return out


@pytest.mark.parametrize("k", [1, 1.5, 2])
@pytest.mark.parametrize("scene", SCENES)
def test_turret_is_not_a_kill_and_a_player_is(scene, k):
    if scene != "red":                                  # solid red hides where the line ends: counted as before
        assert play([(1.0, DEVICE, 120)], scene, k) == []
    assert len(play([(1.0, PLAYER, 120)], scene, k)) == 1


def test_mech_with_its_own_banner_is_not_a_kill():
    assert play([(1.0, DEVICE, 120)], banners=[1.0]) == []


def test_kills_around_a_turret_all_count():
    events = [(1.0, PLAYER, 120), (2.0, DEVICE, 150), (3.0, PLAYER, 90)]
    assert len(play(events, banners=[1.0, 3.0])) == 2
    assert len(play(events)) == 2                       # and when the banners were hidden


def test_player_is_counted_as_fast_as_before():
    assert play([(1.0, PLAYER, 120)], banners=[1.0])[0] <= 1.1


def slide(rows, back=True):
    """rows: slot -> name x. The feed is steady, slides up a line for half a second, and comes back."""
    feed, n = KillFeed(Path("missing.png"), REGION), 0
    for i in range(60):
        up = 1 if 30 <= i < 38 or (not back and i >= 30) else 0
        feed._name_x = {s - up: x for s, x in rows.items() if s >= up} if i > 10 else {}
        n += len(feed.update(sorted(feed._name_x), 0, i / 15))
    return n


@pytest.mark.parametrize("back", [True, False])
def test_full_feed_sliding_up_counts_nothing_twice(back):
    # Cassidy, Dec 26: one kill and one mech became a "Quad"
    assert slide({2: 117, 5: 136}, back) == 2
    assert slide({1: 117, 3: 150, 4: 136}, back) == 3
    assert slide({3: 117}, back) == 1


def test_new_kill_on_top_with_a_name_as_long_still_counts():
    feed, n = KillFeed(Path("missing.png"), REGION), 0
    for i in range(60):
        feed._name_x = {} if i < 10 else {1: 120} if i < 30 else {0: 120}
        n += len(feed.update(sorted(feed._name_x), 0, i / 15))
    assert n == 2
