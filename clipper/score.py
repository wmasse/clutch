"""How good a play is. One score, used by the Rank page, "Best plays" in the Library and the montage's own choice.

It starts from the numbers CLUTCH saved while you played: the kills, the headshots and how fast they came. Once the
coach has watched the clip (coach/play.py) it also knows what the kill count can't tell: how many were left on both
teams, how much health you had, how far you flicked, and that some "kills" weren't any.

A play is a handful of features; its score is e^(sum of weight x feature). Where a feature isn't known it takes its
average, so a clip nobody has watched yet is neither helped nor hurt. The weights are a judgement from how others pick
highlights: kills count most, then being outnumbered, headshots, opening the fight; an ultimate's kills and tidying up
after a won fight count less. Your answers to "Which clip is better?" move them (learn).

To say "harder than 83% of plays" the score is put next to modelled plays (modelled), not other players' clips.
"""
from __future__ import annotations

import math
import random
from functools import lru_cache

import numpy as np

from .hero_profiles import HERO_PROFILE, _key

KILLS = (0.0, 1.0, 2.0, 3.6, 5.8, 8.5, 12.0)     # what 0 to 6 kills are worth
FEATURES = ("kills", "heads", "fast", "outnumbered", "ahead", "opener", "low", "flick", "ult", "env", "died")
WEIGHTS = {"kills": 1.0, "heads": .45, "fast": .25, "outnumbered": .30, "ahead": -.15, "opener": .15, "low": .15,
           "flick": .30, "ult": -.50, "env": .20, "died": -.05}
AVERAGE = {"kills": 1.0, "heads": .15, "fast": .5, "outnumbered": .20, "ahead": .9, "opener": .2, "low": .10,
           "flick": .03, "ult": 0.0, "env": 0.0, "died": .15}
EAT = 1.5                      # an ultimate you ate is worth this many kills
SLOWEST, FASTEST = 6.0, 1.0    # seconds between two kills that earn nothing and everything for speed

# how many of an average player's kills are headshots
NO_HEADSHOTS = {_key(h) for h in ("Brigitte", "Junkrat", "Moira", "Pharah", "Reinhardt", "Sigma", "Symmetra",
                                  "Winston", "Zarya")}
HEADSHOTS = {"sniper": 0.25, "precision": 0.30}
USUAL, WIDOWMAKER = 0.15, 0.50


def headshot_share(hero: str) -> float:
    k = _key(hero)
    if k in NO_HEADSHOTS:
        return 0.0
    return WIDOWMAKER if k == "widowmaker" else HEADSHOTS.get(HERO_PROFILE.get(k, ""), USUAL)


def _worth(n: float) -> float:
    if n >= len(KILLS) - 1:
        return KILLS[-1] + (n - len(KILLS) + 1) * (KILLS[-1] - KILLS[-2])
    i = int(n)
    return KILLS[i] + (KILLS[i + 1] - KILLS[i]) * (n - i)


def _low(health) -> float | None:
    return None if health is None else 1.0 if health <= 10 else .7 if health <= 25 else .35 if health <= 40 else 0.0


def _mean(values) -> float | None:
    v = [x for x in values if x is not None]
    return sum(v) / len(v) if v else None


def _odds(ks: list, size: int) -> list:
    """(more of them, more of us) at each kill, None where it wasn't read. Being ahead through your own kills in this
    very play is no head start, so those count as if they still stood."""
    out = []
    for i, k in enumerate(ks):
        us, them = k["us"], k["them"]
        out.append((min(3, max(0, them - us)), min(5, max(0, us - min(size or 6, them + i)))) if us and them else None)
    return out


def features(hero: str, kills: int, headshots: int, seconds: float, ult_kills: int = 0, look: dict | None = None,
             env_kills: int = 0, eats: int = 0) -> dict:
    """What a play is made of. look is what the coach saw at each kill; its kills replace the saved ones, because it
    leaves out the ones that weren't yours. Anything unknown is left out."""
    ks = (look or {}).get("kills") or []
    if ks:
        kills, headshots, seconds = len(ks), sum(k["head"] for k in ks), ks[-1]["t"] - ks[0]["t"]
    n, share = max(1, kills), headshot_share(hero)
    f = {"kills": math.log(max(.5, _worth(kills + EAT * eats))), "ult": min(ult_kills, n) / n, "env": min(env_kills, n) / n,
         "heads": min(headshots, n) / n * (1 - share) if share else 0.0}
    f["fast"] = 0.0 if n < 2 else min(1.0, max(0.0, (SLOWEST - seconds / (n - 1)) / (SLOWEST - FASTEST)))
    if ks:
        size = look.get("size") or 0
        if any(odds := [o for o in _odds(ks, size) if o]):
            f["outnumbered"], f["ahead"] = _mean(o[0] for o in odds), _mean(o[1] for o in odds)
        first = ks[0]
        if size and first["us"] and first["them"]:
            f["opener"] = float(first["them"] == size and first["us"] >= size - 1)
        if (m := _mean(_low(k["health"]) for k in ks)) is not None:
            f["low"] = m
        f["flick"] = sum(min(30, k["flick"]) / 30 for k in ks) / n
        f["died"] = float(look.get("died") is not None)
    return f


def _row(f: dict) -> list[float]:
    return [f.get(k, AVERAGE[k]) for k in FEATURES]


def value(f: dict, weights: dict = WEIGHTS) -> float:
    return math.exp(sum(weights[k] * x for k, x in zip(FEATURES, _row(f))))


# ---- "harder than 83% of plays" ----------------------------------------------------------
AT_LEAST = (1.0, 0.75, 0.20, 0.05, 0.01)   # share of plays with at least 2, 3, 4, 5, 6 kills
GAP = 4.0                                  # seconds a kill may take on average and still be one play
ODDS = ((-4, .04), (-3, .08), (-2, .18), (-1, .26), (0, .26), (1, .12), (2, .05), (3, .01))  # them less us, first kill
PLAYS = 3000


def model(share: float, n: int, rnd: random.Random):
    """Plays of an average player: (kills, seconds, headshots, look). Estimates, not measurements of real players."""
    values, chances = zip(*ODDS)
    for _ in range(n):
        u = rnd.random()
        kills = 1 + sum(u < p for p in AT_LEAST)
        seconds = GAP * (kills - 1) * rnd.random() ** (1 / (kills - 1))
        heads = [rnd.random() < share for _ in range(kills)]
        odds, size = rnd.choices(values, chances)[0], 6
        them = min(size, max(kills, size - rnd.choice((0, 0, 1, 2)) + min(0, odds)))
        us, rows = min(size, max(1, them - odds)), []
        health = 100 if rnd.random() < .6 else rnd.randint(1, 99)
        for i in range(kills):
            flick = rnd.randint(8, 40) if rnd.random() < .08 else 0
            rows.append({"t": seconds * i / (kills - 1), "head": heads[i], "us": us, "them": max(1, them - i),
                         "health": health, "flick": flick})
            us = max(1, us - (rnd.random() < .3))
        yield kills, seconds, sum(heads), {"size": size, "kills": rows, "died": 1.0 if rnd.random() < .15 else None}


@lru_cache(maxsize=8)
def _modelled(share: float, watched: bool) -> np.ndarray:
    hero = {0.0: "Reinhardt", USUAL: "Mei", WIDOWMAKER: "Widowmaker", .25: "Hanzo", .30: "Cassidy"}[share]
    return np.array([_row(features(hero, k, h, s, 0, look if watched else None))
                     for k, s, h, look in model(share, PLAYS, random.Random(1))])


@lru_cache(maxsize=32)
def _ladder(share: float, watched: bool, weights: tuple) -> np.ndarray:
    return np.sort(_modelled(share, watched) @ np.array(weights))


def beats(hero: str, f: dict, weights: dict = WEIGHTS) -> float:
    """Better than this share (0-1) of modelled plays with the same kind of hero, known just as well."""
    rows = _ladder(headshot_share(hero), "flick" in f, tuple(weights[k] for k in FEATURES))
    x = math.log(value(f, weights))
    n = len(rows)
    if x >= rows[-1 - n // 200]:  # past the best of them: ever closer to 1
        top = rows[-1 - n // 200]
        return 1 - .005 * math.exp(-(x - top) * 4)
    lo, hi = np.searchsorted(rows, x, "left"), np.searchsorted(rows, x, "right")
    return float(lo + hi) / 2 / n


# ---- learning from you -------------------------------------------------------------------
SURE = 6.0         # how far apart two scores are when you'd nearly always agree (log scale)


def learn(choices: list) -> dict:
    """[(features of the better clip, of the other)] -> your weights. The built-in ones are the starting point: a few
    answers move them a little, and only what you keep choosing moves them far."""
    d = np.array([[a - b for a, b in zip(_row(x), _row(y))] for x, y in choices], float).reshape(-1, len(FEATURES))
    w0 = np.array([WEIGHTS[k] for k in FEATURES])
    sd = np.maximum(.08, .5 * np.abs(w0))
    sd[0] = .2  # more kills always stay better
    w = w0.copy()
    for _ in range(25 if len(d) else 0):
        p = 1 / (1 + np.exp(-np.clip(SURE * d @ w, -30, 30)))
        slope = SURE * d.T @ (1 - p) - (w - w0) / sd ** 2
        bend = SURE ** 2 * (d.T * (p * (1 - p))) @ d + np.diag(1 / sd ** 2)
        step = np.linalg.solve(bend, slope)
        w += step
        if np.abs(step).max() < 1e-6:
            break
    w = np.clip(w, w0 - 2.5 * sd, w0 + 2.5 * sd)
    return {k: float(x) for k, x in zip(FEATURES, w)}


def agrees(choices: list, weights: dict) -> int:
    """With how many of your answers these weights agree."""
    return sum(value(a, weights) > value(b, weights) for a, b in choices)


# ---- in words ------------------------------------------------------------------------------
def _s(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def reasons(hero: str, kills: int, headshots: int, seconds: float, ult_kills: int = 0, look: dict | None = None,
            env_kills: int = 0, eats: int = 0) -> tuple[list[str], list[str]]:
    """What speaks for a play and what against it, most telling first."""
    ks = (look or {}).get("kills") or []
    if ks:
        kills, headshots, seconds = len(ks), sum(k["head"] for k in ks), ks[-1]["t"] - ks[0]["t"]
    good, bad = [], []
    if kills:
        good.append(_s(kills, "kill") + (f" in {seconds:.1f} s" if kills > 1 else ""))
    if eats:
        good.append(f"ate {_s(eats, 'ultimate')}")
    even = [k for k in ks if k["us"] and k["them"]]
    if even:
        worst = max(even, key=lambda k: k["them"] - k["us"])
        if worst["them"] > worst["us"]:
            good.append(f"{worst['us']} against {worst['them']}")
        elif ks[0]["us"] and ks[0]["them"] == look.get("size") and ks[0]["us"] >= look["size"] - 1:
            good.append("opened the fight")
        odds = _odds(ks, look.get("size") or 0)
        if _mean(o and o[1] for o in odds) >= 1.5:
            k, _ = max(((k, o[1]) for k, o in zip(ks, odds) if o), key=lambda x: x[1])
            bad.append(f"already {k['us']} against {k['them']}")
    low = [k["health"] for k in ks if k["health"] is not None]
    if low and min(low) <= 25:
        good.append(f"{max(1, min(low))}% health")
    if headshots:
        good.append(_s(headshots, "headshot"))
    if ks and max(k["flick"] for k in ks) >= 15:
        good.append(f"{max(k['flick'] for k in ks)}° flick")
    if env_kills:
        good.append(_s(env_kills, "environmental kill"))
    if ult_kills:
        bad.append(f"{ult_kills} with ultimate")
    if kills > 1 and seconds / (kills - 1) > 5:
        bad.append("far apart")
    return good, bad
