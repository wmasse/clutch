"""Sensitivity: what your settings mean on the mousepad, and whether your aim says anything about changing them.

The evidence is thin, so this is careful on purpose:
  - Boudaoud, Spjut, Kim (2022, arXiv 2203.12050): experienced FPS players did equally well anywhere from 20 to 80 cm
    for a full turn. A higher sensitivity did need more small corrections.
  - No study says how much overshooting calls for how much of a change. The numbers of shots asked for here come from
    how sure a share can be (100 shots: about 10 points either way, 200: 7), and the 10% step is a cautious habit.
  - Stopping a little short and correcting is what good aim looks like, so it's never called a fault by itself.
0.0066 degrees per count is Overwatch's turn rate at sensitivity 1, as all the calculators have it.
"""
from __future__ import annotations

import math
from typing import Optional

from .aim import CLEAN, OVER, UNDER, spread, summary

YAW = 0.0066
SOME, PLENTY = 100, 200        # flicks before a habit is described, and before a change is suggested
GAMES_SOME, GAMES_PLENTY = 3, 5
STEP = .10
BAND = (20, 80)                # cm for a full turn: the range that made no difference in the study
LOW, HIGH = 30, 55             # don't suggest lower when it's already this slow..., nor higher when this fast
SCOPE_1TO1 = 37.89             # Widowmaker and Ana: the aim moves as fast on screen as without the scope


def cm360(dpi: float, sens: float) -> Optional[float]:
    return round(360 * 2.54 / (dpi * sens * YAW), 1) if dpi and sens else None


def sens_for(dpi: float, cm: float) -> float:
    return round(360 * 2.54 / (dpi * cm * YAW), 2)


def one_to_one(scoped_vfov: float = 30.0, fov: float = 103.0) -> float:
    """The scoped setting where the picture moves as fast under the crosshair as without the scope."""
    hip = 2 * math.atan(math.tan(math.radians(fov / 2)) * 9 / 16)
    return round(100 * math.tan(math.radians(scoped_vfov / 2)) / math.tan(hip / 2), 2)


def tendency(shots: list[dict]) -> dict:
    """Do you go too far more often than you stop short? lean: "over", "under", "balanced" or "unknown"."""
    s = summary(shots)
    over, under = s["over"], s["under"]
    low, high = spread(over, over + under)
    s["lean"] = "unknown" if over + under < 20 else "over" if low > .5 else "under" if high < .5 else "balanced"
    s["games"] = len({x.get("video", "") for x in shots})
    bins = {}
    for name, a, b in (("small", 0, 8), ("medium", 8, 25), ("large", 25, 1e9)):
        some = [x for x in shots if x["kind"] in (CLEAN, OVER, UNDER) and a <= x["size"] < b]
        bins[name] = {"n": len(some), "over": sum(x["kind"] == OVER for x in some),
                      "under": sum(x["kind"] == UNDER for x in some)}
    s["bins"] = bins
    slow, clean = s.get("settle_fixed"), s.get("settle_clean")
    s["cost"] = round(slow - clean, 2) if slow is not None and clean is not None else 0.0
    return s


def advise(shots: list[dict], dpi: float = 0, sens: float = 0, scoped: bool = False, scope: float = 0) -> dict:
    """{"say": "wait" | "keep" | "lower" | "higher" | "slow down", "title", "text", "new": the setting to try}."""
    t = tendency(shots)
    n, games = t["flicks"], t["games"]
    cm = cm360(dpi, sens * scope / 100 if scoped else sens) if not scoped or scope else None
    what = "scoped sensitivity" if scoped else "sensitivity"
    out = {"tendency": t, "cm": cm, "new": None, "need": max(0, SOME - n), "need_games": max(0, GAMES_SOME - games)}

    def say(kind, title, text, new=None):
        return {**out, "say": kind, "title": title, "text": text, "new": new}

    if n < SOME or games < GAMES_SOME:
        left = [f"{out['need']} more flicks"] * bool(out["need"]) + [f"{out['need_games']} more videos"] * bool(out["need_games"])
        return say("wait", "Not enough shots yet",
                   f"{n} flicks from {games} {'video' if games == 1 else 'videos'} so far. Clutch needs "
                   f"{' and '.join(left)} before it says anything about your {what}. Guessing earlier would only send "
                   "you back and forth.")
    share = lambda k: round(100 * t[k] / n)  # noqa: E731
    facts = (f"In {n} flicks you went past where you fired {share('over')}% of the time, stopped short "
             f"{share('under')}% and got there in one movement {share('clean')}%.")
    if t["lean"] in ("unknown", "balanced"):
        return say("keep", f"Keep your {what}",
                   f"{facts} That's balanced: nothing here says it's too high or too low. Keeping it the same is what "
                   "makes your hand learn it.")
    sure = n >= PLENTY and games >= GAMES_PLENTY
    if t["lean"] == "over":
        b = t["bins"]
        near = all(x["over"] > x["under"] for x in (b["small"], b["medium"]) if x["n"] >= 15)
        if not near:
            return say("slow down", "It's your big flicks, not your sensitivity",
                       f"{facts} But it's mostly the long ones. With too high a sensitivity the short ones would go "
                       "too far as well. Turn towards where enemies come from earlier, so the last flick is shorter.")
        if t["cost"] < .04:
            return say("keep", f"Keep your {what}",
                       f"{facts} You go too far more often than not, but coming back costs you almost no time.")
        if cm and cm >= LOW:
            return say("slow down", "Slow the last bit down, not the setting",
                       f"{facts} At {cm:g} cm for a full turn yours is already on the slow side, so this is "
                       "more likely rushing. Aim to arrive just before the target, then finish the last bit.")
        if not sure:
            return say("keep", "You tend to go too far",
                       f"{facts} Clutch will suggest a change if it stays like this over {PLENTY} flicks and "
                       f"{GAMES_PLENTY} videos ({n} and {games} so far). Until then, keep your {what}.")
        now = scope if scoped else sens
        return say("lower", f"Try a slightly lower {what}",
                   f"{facts} It happens on short and long flicks alike, and coming back takes you about "
                   f"{t['cost'] * 1000:.0f} ms. That fits a {what} that's a little high, but it can also be rushing. "
                   "Try it for a week, change nothing else, and compare here.",
                   round(now * (1 - STEP), 2) if now else None)
    big = t["bins"]["large"]
    if sure and cm and cm >= HIGH and big["n"] >= 30 and big["under"] / big["n"] > .4:
        now = scope if scoped else sens
        return say("higher", f"Try a slightly higher {what}",
                   f"{facts} On long turns you need a second movement, and at {cm:g} cm for a full turn you may be "
                   "running out of room. Try it for a week and compare here.", round(now * (1 + STEP), 2) if now else None)
    return say("keep", f"Keep your {what}",
               f"{facts} Stopping just short and finishing with a small second movement is how accurate players aim. "
               "It isn't a sign that it's too low.")


def compare(before: list[dict], after: list[dict]) -> Optional[str]:
    """What a change did, once there's enough on both sides."""
    a, b = tendency(before), tendency(after)
    if min(a["flicks"], b["flicks"]) < SOME:
        return None
    x, y = (100 * s["clean"] / s["flicks"] for s in (a, b))
    lo, hi = spread(b["clean"], b["flicks"])
    sure = not lo <= a["clean"] / a["flicks"] <= hi
    words = f"One clean movement: {x:.0f}% before, {y:.0f}% since."
    if not sure:
        return f"{words} That's too close to call, so there's no reason to change again."
    return f"{words} {'The change suits you.' if y > x else 'It went better before: consider going back.'}"
