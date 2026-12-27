"""Your clip rank: how hard your kept plays were, next to a small built-in scale. Nothing to do with your rank in the game.

Works from the numbers CLUTCH saved with each clip while you played, so no video is opened and nothing goes online.
A play's difficulty is how rarely an average player's kills would land like that: how many, how close together, and how
many were headshots for that hero. assets/rank_scale.json turns it into "harder than 83% of plays", then into SR.
The scale is modelled (tools/rank_scale.py), not measured on real players. To use real data one day, only that file changes.
"""
from __future__ import annotations

import json
import math
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache

from . import settings
from .hero_profiles import HERO_PROFILE, _key

SCALE = settings.RES_DIR / "assets" / "rank_scale.json"
TIERS = ("Bronze", "Silver", "Gold", "Platinum", "Diamond", "Master", "Grandmaster", "Champion")
LOWEST, HIGHEST = 1000, 5000   # 500 a tier, 100 a division
PLACEMENTS = 5                 # kept plays before you get a rank
LAST = 30                      # only your newest plays count, so a rank can go down too
ULT = 0.5                      # a kill made with your ultimate counts as this much of one

AT_LEAST = (1.0, 0.75, 0.20, 0.05, 0.01)   # share of plays with at least 2, 3, 4, 5, 6 kills
GAP = 4.0                                  # seconds a kill may take on average and still be one play
FASTEST = 0.25                             # kills closer together than this can't be told apart
# how many of an average player's kills are headshots
NO_HEADSHOTS = {_key(h) for h in ("Brigitte", "Junkrat", "Moira", "Pharah", "Reinhardt", "Sigma", "Symmetra",
                                  "Winston", "Zarya")}
HEADSHOTS = {"sniper": 0.25, "precision": 0.30}
USUAL, WIDOWMAKER = 0.15, 0.50
SHARES = (0.0, USUAL, 0.25, 0.30, WIDOWMAKER)


def headshot_share(hero: str) -> float:
    k = _key(hero)
    if k in NO_HEADSHOTS:
        return 0.0
    return WIDOWMAKER if k == "widowmaker" else HEADSHOTS.get(HERO_PROFILE.get(k, ""), USUAL)


def difficulty(kills: float, seconds: float, headshots: int, share: float) -> float:
    """In bits: one more means an average player does it half as often. kills may be a fraction (ultimate kills)."""
    gaps = max(1.0, kills - 1)
    i = min(max(kills, 2.0) - 2, len(AT_LEAST) - 1)
    low = int(i)
    high = min(low + 1, len(AT_LEAST) - 1)
    many = -math.log2(AT_LEAST[low]) * (1 - i + low) - math.log2(AT_LEAST[high]) * (i - low)
    fast = -math.log2(min(1.0, max(seconds, FASTEST * gaps) / (GAP * gaps))) * gaps
    n, heads = max(1, round(kills)), min(headshots, max(1, round(kills)))
    aim = 0.0
    if share and heads:
        aim = -math.log2(sum(math.comb(n, j) * share ** j * (1 - share) ** (n - j) for j in range(heads, n + 1)))
    return many + fast + aim


@lru_cache(maxsize=1)
def scale() -> dict:
    return json.loads(SCALE.read_text(encoding="utf-8"))


def _between(x: float, xs: list, ys: list) -> float:
    i = min(max(bisect_right(xs, x), 1), len(xs) - 1)
    a, b = xs[i - 1], xs[i]
    return ys[i - 1] + (ys[i] - ys[i - 1]) * min(1.0, max(0.0, (x - a) / (b - a)))


@dataclass(frozen=True)
class Play:
    at: str                # captured_at: what a clip keeps wherever it goes
    hero: str
    kills: int
    headshots: int
    seconds: float
    ult_kills: int = 0

    @property
    def beats(self) -> float:
        """Harder than this share (0-1) of plays with the same kind of hero."""
        share = headshot_share(self.hero)
        counted = max(1.0, self.kills - (1 - ULT) * min(self.ult_kills, self.kills))
        s = scale()
        return _between(difficulty(counted, self.seconds, self.headshots, share), s["bits"][str(share)], s["beats"]) / 100

    @property
    def sr(self) -> int:
        return to_sr(self.beats)


def play_of(meta: dict) -> Play | None:
    """None for a clip that can't be ranked: one you asked for yourself, a single kill, or an eaten ultimate."""
    try:
        kills = int(meta.get("kills") or 0)
        if kills < 2 or not meta.get("captured_at") or meta.get("label") == "UltEat":
            return None
        return Play(str(meta["captured_at"]), str(meta.get("hero") or "Unknown"), kills,
                    int(meta.get("headshots") or 0), max(0.0, float(meta["combo_seconds"])),
                    int(meta.get("ult_kills") or 0))
    except (KeyError, TypeError, ValueError, OverflowError):  # no timing saved: it would look impossibly fast
        return None


# ---- SR and tiers ----------------------------------------------------------------------
def to_sr(beats: float) -> int:
    ladder = scale()["ladder"]
    return round(_between(100 * beats, [p for p, _ in ladder], [sr for _, sr in ladder]))


def tier(sr: int) -> tuple[str, int]:
    """("Gold", 2). Division 1 is the best, as in Overwatch."""
    i = min(max(sr - LOWEST, 0) // 500, len(TIERS) - 1)
    return TIERS[i], max(1, 5 - max(0, sr - LOWEST - 500 * i) // 100)


def steps(sr: int) -> int:
    """Divisions above the lowest one, to tell whether a rank went up."""
    t, d = tier(sr)
    return 5 * TIERS.index(t) + 5 - d


def name(sr: int) -> str:
    return "{} {}".format(*tier(sr))


@dataclass(frozen=True)
class Rank:
    sr: int | None         # None: still in placements
    plays: tuple           # the newest ones it looked at, newest first
    counted: tuple         # the best third of them, best first

    @property
    def to_place(self) -> int:
        return max(0, PLACEMENTS - len(self.plays))


def _same(a: Play, b: Play) -> bool:
    """One play, clipped while you played and again from the recorded match."""
    try:
        near = abs((datetime.fromisoformat(a.at) - datetime.fromisoformat(b.at)).total_seconds()) <= 60
    except (TypeError, ValueError):
        return False
    return near and (a.hero, a.kills, a.headshots) == (b.hero, b.kills, b.headshots) and abs(a.seconds - b.seconds) < 0.5


def rank(plays) -> Rank:
    """The best third of your newest plays. A third, not a fixed number: keeping more clips must not raise it."""
    new: list[Play] = []
    for p in sorted(plays, key=lambda p: p.at, reverse=True):
        if len(new) < LAST and not any(_same(p, q) for q in new[-3:]):
            new.append(p)
    new = tuple(new)
    best = tuple(sorted(new, key=lambda p: -p.beats)[:math.ceil(len(new) / 3)])
    if len(new) < PLACEMENTS:
        return Rank(None, new, best)
    mean = sum(p.beats for p in best) / len(best)
    # an average player's best third beats well over half of all plays; this puts that player at exactly 50%, and
    # leaves room below for one good play to still make a difference
    average = 1 - (len(best) + 1) / (2 * (len(new) + 1))
    return Rank(to_sr(mean ** (math.log(0.5) / math.log(average))), new, best)
