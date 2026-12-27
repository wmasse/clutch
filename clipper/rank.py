"""Your clip rank: how good the best of your kept plays are, next to a built-in scale. Nothing to do with your rank in
the game.

How good a play is comes from score.py: first from the numbers saved while you played, better once the coach has watched
the clip (looks.py). That turns into "better than 83% of plays", then into SR. The plays it's compared with are modelled,
not other people's clips. Nothing goes online.
"""
from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass, field, replace
from datetime import datetime

from . import looks, score

TIERS = ("Bronze", "Silver", "Gold", "Platinum", "Diamond", "Master", "Grandmaster", "Champion")
LOWEST, HIGHEST = 1000, 5000   # 500 a tier, 100 a division
LADDER = ((0, 1000), (10, 1500), (30, 2000), (55, 2500), (77, 3000), (91, 3500), (97.5, 4000), (99.6, 4500), (100, 5000))
PLACEMENTS = 5                 # kept plays before you get a rank
LAST = 30                      # only your newest plays count, so a rank can go down too
REPLAYED = 40 * 60             # seconds from a play to the Play of the Match that shows it again, at most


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
    look: dict | None = field(default=None, compare=False, repr=False)   # what the coach saw, once it has watched it

    @property
    def _numbers(self) -> tuple:
        return self.hero, self.kills, self.headshots, self.seconds, self.ult_kills, self.look

    @property
    def features(self) -> dict:
        return score.features(*self._numbers)

    @property
    def beats(self) -> float:
        """Better than this share (0-1) of plays with the same kind of hero."""
        return score.beats(self.hero, self.features, looks.shared().weights)

    @property
    def sr(self) -> int:
        return to_sr(self.beats)

    @property
    def reasons(self) -> tuple[list[str], list[str]]:
        """(what speaks for it, what against)."""
        return score.reasons(*self._numbers)


def play_of(meta: dict) -> Play | None:
    """None for a clip that can't be ranked: a single kill, an eaten ultimate, one against bots, or one you asked for
    yourself, until the coach has found two kills in it."""
    try:
        at = meta.get("captured_at")
        if not at or meta.get("label") == "UltEat" or meta.get("bots"):
            return None
        kills, hero = int(meta.get("kills") or 0), str(meta.get("hero") or "Unknown")
        look = looks.shared().of(at)
        seen = (look or {}).get("kills") or []
        if kills < 2 and len(seen) >= 2:
            return Play(str(at), hero, len(seen), sum(k["head"] for k in seen), seen[-1]["t"] - seen[0]["t"], 0, look)
        if kills < 2:
            return None
        return Play(str(at), hero, kills, int(meta.get("headshots") or 0), max(0.0, float(meta["combo_seconds"])),
                    int(meta.get("ult_kills") or 0), look)
    except (KeyError, TypeError, ValueError, OverflowError):  # no timing saved: it would look impossibly fast
        return None


# ---- SR and tiers ----------------------------------------------------------------------
def to_sr(beats: float) -> int:
    return round(_between(100 * beats, [p for p, _ in LADDER], [sr for _, sr in LADDER]))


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
    left_out: tuple = ()   # [(play, why it doesn't count)]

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


def _seconds_after(a: Play, b: Play) -> float:
    try:
        return (datetime.fromisoformat(a.at) - datetime.fromisoformat(b.at)).total_seconds()
    except (TypeError, ValueError):
        return float("inf")


def sift(plays) -> tuple[list[Play], list[tuple[Play, str]]]:
    """(the plays that count, [(play, why not)]), newest first, each with what the coach saw in it."""
    known, good, out = looks.shared(), [], []
    plays = [p if p.look else replace(p, look=known.of(p.at)) for p in sorted(plays, key=lambda p: p.at, reverse=True)]
    # if the counter of players is never found in your videos, that doesn't tell the Practice Range from a match
    tells = any(p.look and p.look["kind"] == looks.MATCH for p in plays)
    for i, p in enumerate(plays):
        kind = p.look["kind"] if p.look else ""
        if p.look and p.look.get("ghosts") and len(p.look["kills"]) < 2:
            out.append((p, "These were your killer's view of earlier kills"))
        elif p.look and p.look.get("bots"):
            out.append((p, "Against bots"))
        elif kind == looks.ELSEWHERE and tells:
            out.append((p, "Not in a match"))
        elif kind == looks.REPLAY and any(q.hero == p.hero and abs(q.kills - p.kills) <= 1 and 0 < _seconds_after(p, q) <= REPLAYED
                                          and not (q.look and q.look["kind"] == looks.REPLAY) for q in plays[i + 1:]):
            out.append((p, "The Play of the Match showed a clip again that already counts"))
        elif any(_same(p, q) for q in good[-3:]):
            pass
        else:
            good.append(p)
    return good, out


def rank(plays) -> Rank:
    """The best third of your newest plays. A third, not a fixed number: keeping more clips must not raise it."""
    good, out = sift(plays)
    new = tuple(good[:LAST])
    out = tuple(x for x in out if not good[LAST:] or x[0].at > new[-1].at)
    best = tuple(sorted(new, key=lambda p: -p.beats)[:math.ceil(len(new) / 3)])
    if len(new) < PLACEMENTS:
        return Rank(None, new, best, out)
    mean = sum(p.beats for p in best) / len(best)
    # an average player's best third beats well over half of all plays; this puts that player at exactly 50%, and
    # leaves room below for one good play to still make a difference
    average = 1 - (len(best) + 1) / (2 * (len(new) + 1))
    return Rank(to_sr(mean ** (math.log(0.5) / math.log(average))), new, best, out)


# ---- "Which clip is better?" -------------------------------------------------------------
def pair(plays, asked, rnd=None) -> tuple[Play, Play] | None:
    """Two clips to compare: about as good as each other, but for different reasons, so your answer says most.
    asked: pairs of captured_at that were already compared."""
    import random
    rnd, done = rnd or random.Random(), {frozenset(x) for x in asked}
    good = [p for p in sift(plays)[0] if p.look and p.look["kind"] != looks.REPLAY][:60]
    w, best = looks.shared().weights, []
    rows = [(p, score._row(f := p.features), math.log(score.value(f, w))) for p in good]
    for i, (p, a, x) in enumerate(rows):
        for q, b, y in rows[i + 1:]:
            if frozenset((p.at, q.at)) not in done:
                far = math.sqrt(sum((score.WEIGHTS[k] * (m - n)) ** 2 for k, m, n in zip(score.FEATURES, a, b)))
                best.append((far - 1.2 * abs(x - y) + .1 * rnd.random(), p, q))
    if not best:
        return None
    _, p, q = max(best, key=lambda t: t[0])
    return (p, q) if rnd.random() < .5 else (q, p)
