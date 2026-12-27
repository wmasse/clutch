"""Reads a game the way a good coach does: not "you died", but what kind of situation it was, and when it could
still have gone another way. Each read is one moment; advice.py counts them in a game, habits.py over many games.

The ideas come from coaches and top players reviewing games in public (Spilo, ioStux, WizardHyeong, Coach Dan, nVesko,
2020-26, read in December 2026) and are put in our own words. Where they disagree with common advice, theirs is used:
  - a one-for-one trade is fine for a hero who kills in one shot; dying as such is not the mistake
  - an ultimate you still had when you died isn't one either: holding it is only wrong when it cost you a fight
  - an angle is worth keeping while they avoid it, and worth leaving after a shot or two once they answer it
The limits below without a source are ours, set on real recordings.

Only what the screen showed is used. It can't show the map, so a read about your position says what gave it away:
where the hits came from, how long you looked down one line, whether your way out was ready.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .match import aimed

# The way out a hero has: its name, where its tile is on a 1080p screen, its cooldown
ESCAPE = {"Widowmaker": ("Grappling Hook", 1495, 10), "Hanzo": ("Lunge", 1593, 4)}
SNIPERS = ("Widowmaker", "Hanzo", "Ashe", "Ana")
SIDE, BEHIND = 55, 115      # degrees away from where you looked
REACT = 1.5                 # seconds: with less than this nobody gets away
HELD = 5.0                  # seconds scoped in on one line
STAYED = 4.0                # seconds in a fight that was already lost
IDLE = 7.0                  # seconds from your opening kill to your next shot
GAP = 9.0                   # seconds without a shot in the middle of a fight
TRADED = 3.0                # you got one just before you died


@dataclass
class Read:
    key: str
    t: float                # the moment it went wrong
    seen: str               # what happened, as one or two sentences
    words: str              # a few words for the button that jumps there
    fix_at: float = 0.0     # when the better decision was still open
    cost: float = 1.0       # how much it hurt, to put them in order


def way_out(d: dict, hero: str) -> bool | None:
    """Was your way out ready when you died? None: it couldn't be read, or this hero's isn't known."""
    if hero not in ESCAPE:
        return None
    near = [left for x, left in d.get("waits") or [] if abs(x - ESCAPE[hero][1]) <= 24]
    return near[0] == 0 if near else None


def off(deg: float | None) -> float:
    return 0.0 if deg is None else abs((deg + 180) % 360 - 180)


def side(deg: float) -> str:
    if off(deg) >= BEHIND:
        return "behind you"
    return "your right" if deg < 180 else "your left"


def score_of(d: dict) -> str:
    return f"{d['us']} against {d['them']}" if d.get("us") is not None and d.get("them") is not None else ""


def lead(d: dict) -> int:
    return d["us"] - d["them"] if d.get("us") is not None and d.get("them") is not None else 0


def good_trade(d: dict) -> bool:
    """You took one with you, and your team wasn't clearly ahead: that's fine, and coaches say so."""
    since = d.get("since_kill")
    return lead(d) < 2 and (bool(d.get("traded")) or since is not None and since <= TRADED)


def of_death(d: dict, hero: str) -> list[Read]:
    """Everything there is to say about one death, the most important first."""
    t, out = d["t"], []
    warned, burst, us = d.get("warned") or 0.0, d.get("burst"), score_of(d)
    ready, name = way_out(d, hero), ESCAPE.get(hero, ("", 0, 0))[0]
    first_hit = t - warned
    if good_trade(d):
        return []

    last = d.get("overtime")  # leaving would have given the point away
    if lead(d) >= 2 and d.get("ahead_for", 0) >= 2 and not last:
        since = d.get("since_kill")
        after = "" if since is None else ", right after your last kill" if since < 1.5 else f", {since:.0f} s after your last kill"
        low = f" You had been under half health for {d['low_for']:.0f} s." if d.get("low_for", 0) >= 2.5 else ""
        out.append(Read("won", t, f"You died {us}{after}, in a fight that was already won.{low}",
                        f"Died {us}", max(0.0, t - max(3.0, min(d.get("ahead_for", 0), 10.0))), 2.4))
    if ready and warned >= REACT and not last:
        out.append(Read("unused", t, f"{name} was ready for all of the {warned:.0f} seconds between the first hit and "
                        "your death." + (f" The first hit came from {side(d['opened'])}." if off(d.get("opened")) >= SIDE else ""),
                        f"{name} ready for {warned:.0f} s", first_hit, 2.2 + min(1.0, warned / 8)))
    if d.get("stayed", 0) >= STAYED and not last:
        out.append(Read("lost", t, f"You died {us}, {d['stayed']:.0f} seconds after your team was two down.",
                        f"Died {us}", max(0.0, t - d["stayed"]), 2.0))
    spent = next((ago for x, ago in d.get("spent") or [] if hero in ESCAPE and abs(x - ESCAPE[hero][1]) <= 24
                  and ago >= .8), None)
    if ready is False and spent is not None and (d.get("since_kill") is None or d["since_kill"] > spent):
        before = "to get away, and stayed close enough to be finished" if warned >= spent else \
            "to get away from an earlier attack, and didn't have it for this one" if d.get("fled") else \
            "before this attack began"
        out.append(Read("spent", t, f"You used {name} {spent:.0f} seconds earlier, {before}.",
                        f"{name} used {spent:.0f} s before", max(0.0, t - spent), 1.9 if warned < spent and not d.get("fled") else 1.4))
    if d.get("held", 0) >= HELD:
        n = d.get("held_shots", 0)
        shots = f" and fired {n} shots from it" if n > 1 else " and fired once" if n else " without firing"
        out.append(Read("line", t, f"You looked down the same line for {d['held']:.0f} seconds{shots}, "
                        + ("then died in an instant." if burst else "then got hit there."),
                        f"Same line for {d['held']:.0f} s", max(0.0, t - d["held"] / 2), 2.0 if n >= 2 or burst else 1.6))
    if off(d.get("opened")) >= SIDE:
        out.append(Read("side", t, f"The first hit came from {side(d['opened'])}"
                        + (" while you were scoped in." if d.get("scoped", 0) >= .5 else "."),
                        f"Hit from {side(d['opened'])}", max(0.0, first_hit - 2), 1.7))
    if d.get("crossfire", 0) >= 3:
        out.append(Read("cross", t, f"At one moment you were being hit from {d['crossfire']} sides.",
                        f"Hit from {d['crossfire']} sides", max(0.0, first_hit - 2), 1.8))
    if d.get("pause", 0) >= 2 and not (out and out[0].key == "won"):
        out.append(Read("low", t, f"You had got away with {d['escaped_at']:.0f}% health left, and nobody hit you for "
                        f"{d['pause']:.0f} seconds. Then they could see you again.",
                        f"Back in view on {d['escaped_at']:.0f}%", max(0.0, t - d["pause"]), 2.15))
    elif d.get("low_for", 0) >= 3 and d.get("low_shots", 0) >= 1 and not last and not (out and out[0].key == "won"):
        end = f", at the end with {100 * d['hp_before']:.0f}% left" if 0 < (d.get("hp_before") or 0) <= .3 else ""
        out.append(Read("low", t, f"You fought on for {d['low_for']:.0f} seconds under half health{end}.",
                        f"{d['low_for']:.0f} s under half health", max(0.0, t - d["low_for"]), 2.1))
    if d.get("first") and d.get("since_kill") is None:
        out.append(Read("alone", t, "You were the first to fall, with both teams complete and no kill for it.",
                        "First to fall", max(0.0, first_hit - 3), 1.9))
    if 0 < d.get("alive_for", 0) <= 15 and lead(d) <= -1 and not last:
        out.append(Read("trickle", t, f"You were back for {d['alive_for']:.0f} seconds, and went in {us}.",
                        f"Back for {d['alive_for']:.0f} s", max(0.0, t - d["alive_for"]), 1.9))
    return sorted(out, key=lambda r: -r.cost)


def _until(m: dict, t: float) -> float:
    """How long you lived on after t."""
    return min([d["t"] for d in m["deaths"] if d["t"] >= t] + [m["seconds"]])


def of_play(m: dict, hero_at: Callable[[float], str]) -> list[Read]:
    """What you did with the time you were alive: after a kill, during a fight, with your ultimate."""
    out, shots = [], aimed(m.get("shots") or [])
    read = (m.get("read") or {}).get("ammo", 0) >= .6
    for f in m["fights"]:
        end = min(_until(m, f["start"]), f["end"])
        if f["you_first"] and read:
            kill = next((k for k in m["kills"] if abs(k - f["start"]) <= 2), f["start"])
            after = next((s for s in shots if s > kill + .5), None)
            upto = min(_until(m, kill), kill + 27)
            wait = (after if after is not None and after <= upto else upto) - kill
            if wait >= IDLE:
                out.append(Read("idle", kill, f"You got the first kill, and your next shot came {wait:.0f} seconds later."
                                if after is not None and after <= upto else
                                f"You got the first kill, and didn't shoot again in the {wait:.0f} seconds after it.",
                                f"{wait:.0f} s without a shot", kill + 2, 1.5))
        if read and hero_at(f["start"]) in SNIPERS and end - f["start"] >= GAP:
            mine = [f["start"], *(s for s in shots if f["start"] < s < end), end]
            a, b = max(zip(mine, mine[1:]), key=lambda p: p[1] - p[0])
            if b - a >= GAP and not any(r.key == "idle" and abs(r.t - a) < 3 for r in out) and _healthy(m, a, b):
                out.append(Read("quiet", a, f"{b - a:.0f} seconds of this fight went by without a shot from you.",
                                f"{b - a:.0f} s without a shot", a + 3, 1.0 + min(1.0, (b - a) / 20)))
    for u in m["ults"]:
        t = u["used"]
        hero = hero_at(t if t is not None else u["ready"])
        if t is None:
            continue
        if u["ahead"] is not None and u["ahead"] >= 2:
            out.append(Read("over", t, f"You used your ultimate when your team was already {u['ahead']} players up.",
                            f"Used {u['ahead']} up", t, 1.3))
        elif u["ahead"] is not None and u["ahead"] <= -2:
            out.append(Read("late", t, f"You used your ultimate {-u['ahead']} players down.", f"Used {-u['ahead']} down", t, 1.6))
        if hero == "Widowmaker" and read:
            inside = [s for s in shots if t < s <= min(t + 15, _until(m, t))]
            first = inside[0] - t if inside else 15.0
            if _until(m, t) - t >= 6 and (first >= 4 or len(inside) <= 2):
                out.append(Read("sight", t, f"Your first shot came {first:.0f} seconds into Infra-Sight, "
                                f"and there were {len(inside)} in all." if inside else
                                "Infra-Sight ran without a shot from you.",
                                f"{len(inside)} shots in Infra-Sight", t - 2, 1.5))
    for u in m["ults"]:
        lost = [f for f in m["fights"] if f["ult_ready"] and not f["ult_used"] and f["result"] == "lost"
                and u["ready"] <= f["start"] and (u["used"] is None or u["used"] > f["end"])]
        for f in lost:
            out.append(Read("kept", f["start"], "This fight was lost with your ultimate ready from start to end.",
                            "Ready, not used", f["start"], 1.7))
    return out


def _healthy(m: dict, a: float, b: float) -> bool:
    """You could have been shooting: not low, and neither far behind nor far ahead."""
    if any(a <= t <= b and v < 50 for t, v in m.get("health") or []):
        return False
    gap = [us - them for t, us, them in m["lines"] if t <= a][-1:] + [us - them for t, us, them in m["lines"] if a < t <= b]
    return not any(x <= -2 for x in gap) and min(gap, default=0) < 2


def all_of(m: dict, hero_at: Callable[[float], str]) -> list[Read]:
    return [r for d in m["deaths"] for r in of_death(d, hero_at(d["t"]))] + of_play(m, hero_at)
