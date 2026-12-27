"""What was going on at each of your kills in a clip, for its score (rank.py): how many were left on both teams, how
much health you had, how far you flicked. The kill count alone can't tell a 3 against 6 from tidying up after a won
fight. Also what a clip really shows: a match, the game's replay of your play, or the Practice Range."""
from __future__ import annotations

from .scan import Track, steady

VERSION = 1
MATCH, REPLAY, ELSEWHERE, UNREAD = "match", "replay", "elsewhere", "unread"
KILL_CAM = 20.0    # this long after a death, a kill next to a kill cam's picture is one of its repeats
FLICK = 8.0        # degrees


def kind_of(tr: Track, size: int) -> str:
    if sum(map(bool, tr.replay)) >= .3 * max(1, len(tr.t)):
        return REPLAY
    if size:
        return MATCH
    # your health shows but the counter of players never does: Practice Range, 1 against 1 and the like
    read = sum(h is not None for h in tr.hp) / max(1, len(tr.t) / 2)
    return ELSEWHERE if read >= .25 and sum(bool(u) for u in tr.us) < 3 else UNREAD


def _health(tr: Track, t: float) -> int | None:
    """Percent, the lowest that was read twice from shortly before the kill until just after it."""
    got = sorted(100 * h / m for x, h, m in zip(tr.t, tr.hp, tr.hp_max) if h and m and t - 1.2 <= x <= t + .5)
    return min(100, round(got[1] if len(got) > 2 else got[-1])) if got else None


def _before(times: list, values: list, t: float) -> int | None:
    return next((v for x, v in zip(reversed(times), reversed(values)) if t - 2.0 <= x <= t and v is not None), None)


def look(tr: Track, kills: list[float], heads: list[bool], aim: list[dict], size: int, deaths: list[float]) -> dict:
    """kills: when the shots landed. aim: aim.Shot dicts."""
    us, them = steady(tr.t, tr.us, 1.5), steady(tr.t, tr.them, 1.5)
    heads = list(heads) + [False] * (len(kills) - len(heads))
    seen = [x for x, d, r in zip(tr.t, tr.dead, tr.replay) if d and not r]
    out, ghosts = [], 0
    for i, t in enumerate(kills):
        if any(0 < t - d <= KILL_CAM for d in deaths) and any(abs(x - t) <= 1.0 for x in seen):
            ghosts += 1
            continue
        a, b = _before(tr.t, us, t - .1), _before(tr.t, them, t - .1)
        shot = next((s for s in aim if s["kill"] and -.3 <= t - s["t"] <= .6), None)
        flick = round(shot["size"]) if shot and shot["kind"] == "clean" and shot["size"] >= FLICK else 0
        out.append({"t": round(t, 2), "head": bool(heads[i]), "us": a, "them": b, "health": _health(tr, t),
                    "flick": flick})
    last = out[-1]["t"] if out else 0
    return {"v": VERSION, "kind": kind_of(tr, size), "size": size, "kills": out, "ghosts": ghosts,
            "died": next((round(d - last, 1) for d in deaths if out and -.5 <= d - last <= 3), None)}
