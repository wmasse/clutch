"""What you do again and again, over many games. One game can go wrong in any way; what comes back is worth working on.

Counts the same reads a single review uses, so a pattern can always be checked at the moments it came from. Matches
are what counts. Clips are cut around your kills, so they show your deaths after kills and hardly any others: they
only help while there are few matches, and never for the trend.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Callable, Optional

from . import reads
from .advice import ABOUT_DEATHS, ENOUGH, SAY, many
from .reports import VERSION

GAMES = 3               # matches before anything counts as settled
TIMES, IN = 3, 2        # a pattern: at least this often, in at least this many videos
SHARE = .2              # and in this share of the deaths (or games) it could have happened in
SHOWN = 10              # games in the trend
MOMENTS = 8
PLACE = "place"         # all the reads about where you stood, together
WORDS = {"won": "going too far after a won fight", "unused": "leaving too late", "spent": "no way out left",
         "line": "too long on one line", "side": "hit from the side or behind", "cross": "open to several of them",
         "alone": "there before your team"}


@dataclass
class _Game:
    key: str
    when: str
    clip: bool
    deaths: list
    reads: dict = field(default_factory=dict)   # key -> [Read]
    fights: int = 0
    opened: int = 0                             # of those, the ones that began with your kill
    hero: Callable[[float], str] = lambda t: ""   # who you played at a time


def _hero_at(r: dict) -> Callable[[float], str]:
    heroes, main = r.get("heroes") or [], r.get("hero") or ""
    return lambda t: next((h["hero"] for h in reversed(heroes) if h["t"] <= t), main)


def _game(r: dict, hero: str) -> Optional[_Game]:
    m = r.get("match")
    if not m or r.get("practice") or r.get("v", VERSION) < VERSION:  # an older one didn't look for all of this
        return None
    at = _hero_at(r)
    clip = r.get("kind") == "clip" or m.get("alive", 0) < ENOUGH
    g = _Game(r["key"], r.get("captured_at") or "", clip, [d for d in m["deaths"] if not hero or at(d["t"]) == hero], hero=at)
    found = [x for d in g.deaths for x in reads.of_death(d, at(d["t"]))]
    if not clip:
        found += [x for x in reads.of_play(m, at) if not hero or at(x.t) == hero]
        mine = [f for f in m["fights"] if not hero or at(f["start"]) == hero]
        g.fights, g.opened = len(mine), sum(f["you_first"] for f in mine)
        if hero and not any(h == hero for h in {at(0.0), *(x["hero"] for x in r.get("heroes") or [])}):
            return None
    for x in found:
        g.reads.setdefault(x.key, []).append(x)
    return g


def _inside(clip: dict, spans: list) -> bool:
    """This clip was cut from a match that has been reviewed too."""
    end = _stamp(clip.get("captured_at"))
    return any(a <= end <= b + 5 for a, b in spans)


def _stamp(when) -> float:
    try:
        return datetime.fromisoformat(when).timestamp()
    except (TypeError, ValueError):
        return 0.0


def habits(reports: list[dict], hero: str = "", picture: Optional[Callable] = None) -> dict:
    """reports: finished reviews in any order. picture(report key, n) gives the kill cam's picture of a killer's name.

    {"matches", "clips": how many of each it's based on, "need": what's missing for a sure answer ("" when nothing is),
     "items": [...], the strongest first}"""
    full = [r for r in reports if r.get("kind") != "clip"]
    spans = [(_stamp(r.get("captured_at")), _stamp(r.get("captured_at")) + r.get("seconds", 0)) for r in full]
    games = [g for r in reports if not (r.get("kind") == "clip" and _inside(r, spans)) and (g := _game(r, hero))]
    games.sort(key=lambda g: g.when, reverse=True)
    matches, clips = [g for g in games if not g.clip], [g for g in games if g.clip and g.deaths]
    out = {"matches": len(matches), "clips": len(clips), "need": _need(len(matches)), "items": []}
    use = matches if len(matches) >= GAMES else matches + clips
    items = [i for k in SAY if (i := _item(k, use, matches))]
    if place := _place(use, matches):
        items.append(place)
    if picture and (again := _again(use, picture)):
        items.append(again)
    items += [i for f in (_trades, _openings) if (i := f(matches))]
    out["items"] = sorted(items, key=lambda i: (i["good"], -i.pop("weight")))
    return out


def _need(n: int) -> str:
    if n >= GAMES:
        return ""
    left = GAMES - n
    return f"{left} more full match{'' if left == 1 else 'es'} and patterns become reliable. Until then this is a first look."


def _item(k: str, use: list[_Game], matches: list[_Game]) -> Optional[dict]:
    about = k in ABOUT_DEATHS
    hit = [(g, x) for g in use for x in g.reads.get(k, [])]
    where = {g.key for g, _ in hit}
    of = sum(len(g.deaths) for g in use) if about else sum(not g.clip for g in use)
    n = len(hit) if about else len(where)
    if len(hit) < TIMES or len(where) < IN or not of or n < SHARE * of:
        return None
    s = SAY[k]
    seen = f"{n} of your {many(of, 'death')}, in {_in(where, use)}." if about else \
        f"{len(hit)} times, in {n} of {of} match{'' if of == 1 else 'es'}."
    return _made(k, s.title, seen, s.why, s.do, s.drill, s.source, s.position, n, of, hit, matches,
                 sum(x.cost for _, x in hit) / max(1, len(use)), unit="deaths" if about else "matches")


def _in(where: set, use: list[_Game]) -> str:
    games = sum(not g.clip and g.key in where for g in use)
    clips = len(where) - games
    bits = ([f"{games} match" + ("" if games == 1 else "es")] if games else []) + ([many(clips, "clip")] if clips else [])
    return " and ".join(bits)


def _share(g: _Game, keys: tuple) -> float:
    """The part of a game's deaths these were in, or whether it happened at all when it isn't about deaths."""
    if not all(k in ABOUT_DEATHS for k in keys):
        return float(any(g.reads.get(k) for k in keys))
    return len({x.t for k in keys for x in g.reads.get(k, [])}) / len(g.deaths) if g.deaths else 0.0


def _made(k, title, seen, why, do, drill, source, position, n, of, hit, matches, weight, keys=(), good=False, unit="deaths") -> dict:
    keys = keys or (k,)
    trend = [[_label(g.when), round(_share(g, keys), 2)] for g in reversed(matches[:SHOWN])] if len(matches) >= 2 else []
    hit = sorted(hit, key=lambda p: (p[0].when, p[1].cost), reverse=True)
    return {"key": k, "title": title, "seen": seen, "why": why, "do": do, "drill": drill, "source": source, "good": good,
            "count": n, "of": of, "unit": unit, "position": position, "change": _change(matches, keys) if not good else "", "trend": trend,
            "moments": [[g.key, round(x.fix_at or x.t, 1), x.words] for g, x in hit[:MOMENTS]], "weight": weight}


def _label(when: str) -> str:
    try:
        d = datetime.fromisoformat(when)
        return f"{d:%b} {d.day}"
    except (TypeError, ValueError):
        return ""


def _change(matches: list[_Game], keys: tuple) -> str:
    """Your last three matches against those before. Only said when the difference is clear."""
    if len(matches) < 6 or not all(k in ABOUT_DEATHS for k in keys):
        return ""
    def share(games):
        deaths = sum(len(g.deaths) for g in games)
        return (sum(round(_share(g, keys) * len(g.deaths)) for g in games) / deaths if deaths else 0.0), deaths
    (new, a), (old, b) = share(matches[:3]), share(matches[3:SHOWN])
    if min(a, b) < 8 or abs(new - old) < .2:
        return ""
    return f"{'Getting better' if new < old else 'Getting worse'}: {100 * new:.0f}% of the deaths in your last 3 matches, " \
           f"{100 * old:.0f}% before."


def _only(hero: str, use: list[_Game]) -> list[_Game]:
    """These games with nothing but your deaths on this hero."""
    return [replace(g, deaths=[d for d in g.deaths if g.hero(d["t"]) == hero],
                    reads={k: [x for x in xs if g.hero(x.t) == hero] for k, xs in g.reads.items()}) for g in use]


def _place(use: list[_Game], matches: list[_Game]) -> Optional[dict]:
    """Your position is the common thread, whatever the single deaths looked like. Before there are enough matches one
    game says little about the next, and a tank's game nothing about a sniper's: then it's about one hero, so far."""
    if len(matches) >= GAMES:
        return _stood(use, matches)
    heroes = sorted({g.hero(d["t"]) for g in use for d in g.deaths})
    found = [i for h in heroes if (i := _stood(_only(h, use), [], h, True))]
    return max(found, key=lambda i: i["count"], default=None)


def _stood(use: list[_Game], matches: list[_Game], hero: str = "", early: bool = False) -> Optional[dict]:
    keys = tuple(k for k, s in SAY.items() if s.position and k in ABOUT_DEATHS)
    first: dict = {}    # one read for each death, the costliest
    for g in use:
        for k in keys:
            for x in g.reads.get(k, []):
                if (g.key, x.t) not in first or first[g.key, x.t][1].cost < x.cost:
                    first[g.key, x.t] = (g, x)
    of, n, where = sum(len(g.deaths) for g in use), len(first), {k for k, _ in first}
    kinds = Counter(x.key for _, x in first.values()).most_common()
    if n < 5 or len(where) < IN or n < .5 * of or len(kinds) < 2 or early and 2 * n == of:
        return None
    parts = [f"{WORDS[k]} ({c})" for k, c in kinds[:5]]
    return _made(
        PLACE, (f"On {hero}, position" if hero else "Position") + " cost you most so far" if early else "You're often out of position",
        f"In {n} of your {many(of, 'death')}{f' on {hero}' if hero else ''} the way it went points to where you stood: "
        + (", ".join(parts[:-1]) + " and " + parts[-1]) + ".",
        "These deaths look different, but they share a cause that comes before any aiming: too much could see you, or "
        "you couldn't get away once it did.",
        "Before you take a spot, ask three things: who can see me here, what will I hide behind, and how do I leave? If one "
        "has no answer, it's the wrong spot.",
        "Three questions at every new spot: who sees me, what covers me, how do I leave?",
        "", True, n, of, list(first.values()), matches, 1.15 * sum(x.cost for _, x in first.values()) / max(1, len(use)), keys)


def _again(use: list[_Game], picture: Callable) -> Optional[dict]:
    """The same enemy hero, game after game: the kill cam writes a hero's name the same way every time."""
    from .killer import alike
    groups: list = []       # [picture, report key, n, [(game, death)]]
    for g in use:
        for d in g.deaths:
            if d.get("killer", -1) < 0:
                continue
            mine = next((x for x in groups if (g.key, d["killer"]) in x[2]), None)
            if mine is None and (p := picture(g.key, d["killer"])) is not None:
                mine = next((x for x in groups if alike(x[0], p)), None)
                if mine is None:
                    groups.append(mine := [p, [g.key, d["killer"]], set(), []])
                mine[2].add((g.key, d["killer"]))
            if mine is not None:
                mine[3].append((g, d))
    if not groups:
        return None
    best, known = max(groups, key=lambda x: len(x[3])), sum(len(x[3]) for x in groups)
    n, where = len(best[3]), {g.key for g, _ in best[3]}
    if n < 4 or len(where) < IN or n < .25 * known:
        return None
    hit = [(g, reads.Read("again", d["t"], "", "Killed by them", max(0.0, d["t"] - 6))) for g, d in best[3]]
    made = _made("again", "One hero gets you in game after game", f"{n} of {many(known, 'death')} in {_in(where, use)} were "
                 "to the hero shown here.", "It's the way they reach you that works against you, whoever plays them.",
                 "Look back at how they got to you: from above, from the side, or straight on? When you see them in the "
                 "first seconds of a match, choose spots that close that way, and take your risks right after their jump "
                 "or dash.", "See them on the scoreboard: play the first fight for them.", "", False, n, known, hit, [],
                 1.4 * n / max(1, len(use)))
    return {**made, "picture": best[1]}


def _trades(matches: list[_Game]) -> Optional[dict]:
    hit = [(g, reads.Read("g_trade", d["t"], "", "A fair trade", max(0.0, d["t"] - 5))) for g in matches for d in g.deaths
           if reads.good_trade(d)]
    of = sum(len(g.deaths) for g in matches)
    if len(matches) < GAMES or len(hit) < 4 or len(hit) < .3 * of:
        return None
    return _made("g_trade", "You rarely die for nothing", f"{len(hit)} of your {many(of, 'death')} came with a kill for your side.",
                 "", "", "", "", False, len(hit), of, hit, [], len(hit) / of, good=True)


def _openings(matches: list[_Game]) -> Optional[dict]:
    fights, n = sum(g.fights for g in matches), sum(g.opened for g in matches)
    if len(matches) < GAMES or fights < 12 or n < .25 * fights:
        return None
    return _made("g_first", "You open fights for your team", f"You got the first kill in {n} of {fights} fights.", "", "", "",
                 "", False, n, fights, [], [], n / fights, good=True, unit="fights")
