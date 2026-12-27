"""Turns what your display showed into what happened: deaths, fights, ultimates, shots."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

from . import place
from .scan import Track, steady

FIGHT_GAP = 15.0       # seconds without anyone dying: the fight is over
LIFE_GAP = 6.0         # you can't die twice within this
TRADE = 5.0            # an enemy who falls this soon after you was a trade
ULT_WINDOW = 10.0      # what an ultimate brought is counted for this long
STAYED = 4.0           # you died this long after the fight was already lost
BURST = 1.3            # from nearly full health to dead within this: a one-shot, or as good as one
FULL = 70              # percent of your health that is nearly full
WAYS_OUT = (1495, 1593)  # where the tile of a grapple or a lunge is, see reads.ESCAPE
PRESSED = 1.0          # a new shot, not the next bullet of a burst
QUIET = 8.0            # this long without losing health, or nearly full health again: the next hit is a new danger
CROSS = 60             # degrees between two hits that come from different sides
SPENT = 12.0           # an ability used this long before a death still matters to it
OPENING = .35          # a shot after a pause this long is one you aimed for, not part of a burst


@dataclass
class Death:
    t: float
    us: Optional[int] = None        # alive on both teams right before, you included
    them: Optional[int] = None
    fight: int = -1                 # which fight it belongs to
    order: int = 0                  # the how-manieth of your team to fall in it
    first: bool = False             # nobody on either team had fallen yet
    traded: bool = False
    stayed: float = 0.0             # seconds the fight was already lost (two or more down) before you died
    ult: Optional[int] = None
    ready: int = 0                  # abilities that were ready
    slots: int = 0                  # and how many could be read
    waits: list = field(default_factory=list)  # [(where on screen, seconds left)] for each
    hp_before: Optional[float] = None  # share of your health 3 s earlier
    scoped: float = 0.0             # share of the last 3 s spent looking through a scope
    killer: int = -1                # the same number for the same hero, -1 unknown
    alive_for: float = 0.0          # how long you had lived
    # the seconds that led to it
    burst: Optional[bool] = None    # from nearly full health to dead within BURST seconds; None: couldn't be read
    low_for: float = 0.0            # seconds you were under half your health without getting back above it
    low_shots: int = 0              # and how often you fired in that time
    since_kill: Optional[float] = None  # seconds since your last final blow in this fight
    kills: int = 0                  # your final blows in this fight before it
    ahead_for: float = 0.0          # seconds your team had been ahead in players
    opened: Optional[int] = None    # where the first hit of the ones that killed you came from: 0 ahead, 180 behind
    warned: float = 0.0             # seconds from that first hit until you died
    held: float = 0.0               # seconds you had been watching the same place when it hit (place.py)
    held_shots: int = 0             # and the shots you fired there
    fled: bool = False              # the last of those was used while you were being hit, to get away
    pause: float = 0.0              # seconds nobody hit you while you were nearly dead, before the end
    escaped_at: float = 0.0         # your health then, in percent
    overtime: bool = False          # it was overtime: somebody had to stay
    crossfire: int = 0              # the most sides you were being hit from at the same moment
    spent: list = field(default_factory=list)  # [(where on screen, seconds before the death)] abilities used shortly before


@dataclass
class Fight:
    start: float
    end: float
    lost: int = 0                   # how many of yours and theirs fell
    won_: int = 0
    first: str = ""                 # "us", "them" or "" (at the same moment)
    you_first: bool = False         # you got the opening kill
    you_died: bool = False
    kills: int = 0                  # your final blows
    result: str = "even"            # won, lost, even
    ult_ready: bool = False         # yours was ready when it began
    ult_used: bool = False


@dataclass
class Ult:
    ready: float
    used: Optional[float] = None
    kills: int = 0
    held: float = 0.0               # seconds you were alive with it ready
    fights: int = 0                 # fights that began and ended while you held it
    ahead: Optional[int] = None     # players ahead (+) or behind (-) when you used it
    lost: bool = False              # you changed heroes, or the round ended


@dataclass
class Match:
    seconds: float = 0.0
    size: int = 0                   # players in a team
    alive: float = 0.0              # seconds you were alive and playing
    deaths: list = field(default_factory=list)
    fights: list = field(default_factory=list)
    ults: list = field(default_factory=list)
    kills: list = field(default_factory=list)      # times
    ours: list = field(default_factory=list)       # when someone of your team fell, you included
    theirs: list = field(default_factory=list)
    shots: list = field(default_factory=list)      # [(time, shots used, scoped)]
    read: dict = field(default_factory=dict)       # share of the game each thing could be read
    hurt: float = 0.0               # share of the time alive under a third of your health
    lines: list = field(default_factory=list)      # [(time, us, them)] whenever it changes, for the picture
    health: list = field(default_factory=list)     # [(time, percent)] whenever it changed by 5 or more
    hits: list = field(default_factory=list)       # [(time, percent of your health lost, [degrees])]
    used: list = field(default_factory=list)       # [(time, where on screen, its cooldown)] abilities

    def to_dict(self) -> dict:
        return asdict(self)


def _drops(times: list, values: list) -> list[float]:
    """When the number went down, once for each step."""
    out, last, at = [], None, -1e9
    for t, v in zip(times, values):
        if v is None:
            continue
        if last is not None and v < last and t - at <= 12:
            out += [t] * (last - v)
        last, at = v, t
    return out


def _your_deaths(tr: Track) -> tuple[list[float], list[tuple[float, float]]]:
    """(when you died, [(from, to)] you were alive)."""
    deaths, lives = [], []
    since = last = None      # since when you're alive, and when that was last seen
    gone = 0
    for i, (t, hp, dead) in enumerate(zip(tr.t, tr.hp, tr.dead)):
        if dead or hp == 0:
            if any(h for x, h in zip(tr.t[i + 1:i + 16], tr.hp[i + 1:i + 16]) if x - t <= 1.5):
                continue  # your health is back right after: it was read wrong
            gone += 1
            if gone >= 2 and since is not None:
                if last - since >= 1.5 and (not deaths or last - deaths[-1] > LIFE_GAP):
                    deaths.append(round(last, 1))
                    lives.append((since, last))
                since = None
        elif hp:
            gone = 0
            if since is not None and t - last > 20:  # a menu, or the next round
                lives.append((since, last))
                since = None
            since = t if since is None else since
            last = t
    if since is not None:
        lives.append((since, last))
    return deaths, lives


def _merge(tr: Track, found: list[float], noted: list[float], near: float = 3.0) -> list[float]:
    """Deaths noted live, unless your health shows that you went on living."""
    out = list(found)
    for t in noted:
        if sum(bool(hp) for x, hp in zip(tr.t, tr.hp) if t + .6 <= x <= t + 4) >= 3:
            continue
        if all(abs(t - x) > near for x in found):
            out.append(t)
    return sorted(out)


def _at(times: list, values: list, t: float, back: float = 2.0):
    """The last value seen up to t."""
    best = None
    for x, v in zip(times, values):
        if x > t:
            break
        if v is not None and t - x <= back:
            best = v
    return best


def shots(tr: Track) -> list[tuple[float, int, bool]]:
    """Each time the magazine went down: (time, how much, scoped). A reload only goes up."""
    out, last = [], None
    n = len(tr.t)
    for i, a in enumerate(tr.ammo):
        if a is None:
            continue
        after = next((x for x in tr.ammo[i + 1:i + 3] if x is not None), a) if i + 1 < n else a
        if last is not None and a != last and after > max(a, last):
            continue  # one odd reading
        if last is not None and 0 < last - a <= 15 and after <= a:
            out.append((tr.t[i], last - a, any(tr.scoped[max(0, i - 3):i + 1])))
        last = a
    return out


def build(tr: Track, seconds: float, kills: list[float], noted_deaths: list[float] = ()) -> Match:
    m = Match(seconds=round(seconds, 1), kills=sorted(kills))
    if not tr.t:
        return m
    us, them = steady(tr.t, tr.us, 2.5), steady(tr.t, tr.them, 2.5)
    ult = steady(tr.t, tr.ult, 2.0)
    counts = [v for v in us if v]
    m.size = max((v for v in set(counts) if counts.count(v) >= .02 * len(counts)), default=0)
    found, lives = _your_deaths(tr)
    deaths = _merge(tr, found, list(noted_deaths))
    m.alive = round(sum(b - a for a, b in lives), 1)
    m.ours, m.theirs = _drops(tr.t, us), _drops(tr.t, them)
    m.shots = shots(tr)
    playing = [i for i, h in enumerate(tr.hp) if h is not None]
    looked = max(1, len(playing))
    m.read = {"health": round(len(playing) / max(1, len(tr.t) / 2), 3),
              "alive": round(sum(us[i] is not None and them[i] is not None for i in playing) / looked, 3),
              "ult": round(sum(tr.ult[i] is not None for i in playing) / looked, 3),
              "ammo": round(sum(a is not None for a in tr.ammo) / max(1, len(tr.ammo)), 3)}
    share = [tr.hp[i] / tr.hp_max[i] for i in playing if tr.hp_max[i] and tr.hp[i]]
    m.hurt = round(sum(s < 1 / 3 for s in share) / max(1, len(share)), 3)
    was = None
    for t, a, b in zip(tr.t, us, them):
        if a is not None and b is not None and (a, b) != was:
            m.lines.append((round(t, 1), a, b))
            was = (a, b)
    m.health, m.used = _course(tr), _used(tr)
    m.hits = _hits(tr, m.health)
    _fights(m, deaths)
    _deaths(m, tr, us, them, ult, deaths, lives)
    _ults(m, tr, us, them, ult, lives)
    return m


def _course(tr: Track) -> list[tuple[float, int]]:
    """Your health over time. A value that is gone again with the next look was read wrong."""
    got = [(t, round(100 * h / full)) for t, h, full in zip(tr.t, tr.hp, tr.hp_max) if h is not None and full]
    out: list[tuple[float, int]] = []
    for i, (t, v) in enumerate(got):
        if 0 < i < len(got) - 1 and got[i + 1][0] - got[i - 1][0] <= 1:
            a, b = got[i - 1][1], got[i + 1][1]
            if abs(v - a) >= 15 and abs(v - b) >= 15 and (v - a) * (v - b) > 0:
                continue
        if not out or abs(v - out[-1][1]) >= 5 or t - out[-1][0] >= 3:
            out.append((round(t, 1), min(100, v)))
    return out


def _apart(a: float, b: float) -> float:
    return abs((a - b + 180) % 360 - 180)


def _hits(tr: Track, health: list) -> list[tuple[float, int, list[int]]]:
    """Each time you lost health, and from where. A direction counts when it was seen twice in a row just then: red
    things in the game world can look like the marks around the crosshair for a moment."""
    out = []
    for (_, before), (t, now) in zip(health, health[1:]):
        if before - now < 5:
            continue
        near = [d for x, d in zip(tr.t, tr.hits) if t - .35 <= x <= t + .25]
        ways: list[int] = []
        for one, two in zip(near, near[1:]):
            for d in one:
                if any(_apart(d, e) <= 25 for e in two) and all(_apart(d, w) > 35 for w in ways):
                    ways.append(d)
        out.append((t, before - now, ways))
    return out


def _used(tr: Track) -> list[tuple[float, int, int]]:
    """Abilities that went from ready to waiting: (when, where on screen, its cooldown give or take a second). The
    number has to go on counting down, or it was read wrong."""
    seen: dict[int, list] = {}
    for t, some in zip(tr.t, tr.slots):
        for x, left in some or ():
            seen.setdefault(next((k for k in seen if abs(k - x) <= 24), x), []).append((t, left))
    out = []
    for x, all_ in seen.items():
        for (a, was), (t, left), (b, then) in zip(all_, all_[1:], all_[2:]):
            if t - a <= 1.5 and left >= 3 and left > was + 1 and b - t <= 4 and abs(left - (b - t) - then) <= 1.5:
                out.append((round(t, 1), x, left))
    return sorted(out)


def aimed(shots: list) -> list[float]:
    """Times of the shots that were aimed: through the scope, or the first after a pause."""
    out, last = [], -1e9
    for t, _, scoped in shots:
        if scoped or t - last >= PRESSED:
            out.append(t)
        last = t
    return out


def _before_death(m: Match, x: Death, tr: Track) -> None:
    """How it came about."""
    d = x.t
    near = [(t, v) for t, v in m.health if t <= d + .3 and v > 0]
    was = [v for t, v in near if d - BURST - 2 <= t <= d - BURST] or [v for t, v in near if t < d - BURST][-1:]
    late = [v for t, v in near if t > d - BURST]
    if was:
        x.burst = max([was[-1], *late]) >= FULL
    since = None
    for t, v in reversed(near):
        if v >= 50:
            break
        since = t
    if since is not None and d - since <= 30:
        x.low_for = round(d - since, 1)
        x.low_shots = sum(since <= t <= d for t in _presses(m.shots))
    f = m.fights[x.fight] if x.fight >= 0 else None
    mine = [k for k in m.kills if (f.start - 2 if f else d - 15) <= k < d - .1]
    x.kills = len(mine)
    x.since_kill = round(d - mine[-1], 1) if mine else None
    since = d
    for t, a, b in reversed(m.lines):
        if t > d - .5:
            continue
        if a <= b:
            break
        since = t
    x.ahead_for = round(d - since, 1)
    _where_from(m, x)
    x.spent = [(where, round(d - t, 1)) for t, where, _ in m.used if 0 <= d - t <= SPENT]
    moved = max((t for t, where, _ in m.used if t <= d and any(abs(where - at) <= 24 for at in WAYS_OUT)), default=0.0)
    x.held = place.held(tr.scenes, d, x.t - max(x.warned, .4), moved)
    x.held_shots = sum(x.t - x.warned - x.held - .5 <= s <= x.t for s in aimed(m.shots)) if x.held else 0
    _pause(m, x)
    x.overtime = sum(o for t, o in zip(tr.t, tr.overtime) if d - 3 <= t <= d) >= 3
    x.fled = any(0 <= d - ago - t <= 4 for _, ago in x.spent[-1:] for t, _, _ in m.hits)


def _pause(m: Match, x: Death) -> None:
    """You'd got away nearly dead, and then were hit again."""
    hits = [t for t, _, _ in m.hits if x.t - 10 <= t <= x.t + .5]
    for a, b in zip(hits, hits[1:]):
        left = [v for t, v in m.health if a - .05 <= t < b - .05]
        if b - a >= 2 and b - a > x.pause and left and max(left) < 45 and not any(b <= t < x.t and v >= 50 for t, v in m.health):
            x.pause, x.escaped_at = round(b - a, 1), left[-1]


def _where_from(m: Match, x: Death) -> None:
    """Your view turns between two hits, so only the first one, and hits at the same moment, say something."""
    last = [h for h in m.hits if x.t - 30 <= h[0] <= x.t + .4]
    run: list = []
    for h in reversed(last):
        if run and (run[0][0] - h[0] > QUIET or any(h[0] < t < run[0][0] and v >= 90 for t, v in m.health)):
            break
        run.insert(0, h)
    if not run:
        return
    x.warned = round(max(0.0, x.t - run[0][0]), 1)
    x.opened = run[0][2][0] if len(run[0][2]) == 1 else None
    for _, _, ways in run:
        apart: list[int] = []
        for w in ways:
            if all(_apart(w, a) >= CROSS for a in apart):
                apart.append(w)
        x.crossfire = max(x.crossfire, len(apart))


def _presses(shots: list) -> list[float]:
    """When you started to fire: a burst counts once."""
    out, last = [], -1e9
    for t, _, scoped in shots:
        if scoped or t - last >= OPENING:
            out.append(t)
        last = t
    return out


def _all_back(m: Match, a: float, b: float) -> bool:
    """Both teams were complete again for a moment between a and b."""
    return any(a < t < b - 1 and us >= m.size and them >= m.size for t, us, them in m.lines)


def _fights(m: Match, deaths: list[float]) -> None:
    ours = list(m.ours)
    for d in deaths:  # yours counts even if the counter couldn't be read then
        if all(abs(d - x) > 2.5 for x in ours):
            ours.append(d)
    m.ours = sorted(ours)
    falls = sorted([(t, "us") for t in m.ours] + [(t, "them") for t in m.theirs])
    groups: list[list] = []
    for f in falls:
        if groups and f[0] - groups[-1][-1][0] <= FIGHT_GAP and not _all_back(m, groups[-1][-1][0], f[0]):
            groups[-1].append(f)
        else:
            groups.append([f])
    for g in groups:
        f = Fight(g[0][0], g[-1][0], sum(x[1] == "us" for x in g), sum(x[1] == "them" for x in g))
        f.kills = sum(f.start - 1.5 <= k <= f.end + 1.5 for k in m.kills)
        f.you_died = any(f.start - 2.5 <= d <= f.end + 2.5 for d in deaths)
        both = {x[1] for x in g if x[0] - g[0][0] < .5}
        f.first = g[0][1] if len(both) == 1 else ""
        f.you_first = f.first == "them" and any(abs(k - f.start) <= 1.2 for k in m.kills)
        lead = f.won_ - f.lost
        if len(g) >= 2:
            f.result = "won" if lead >= 2 else "lost" if lead <= -2 else "even"
        m.fights.append(f)


def _deaths(m: Match, tr: Track, us, them, ult, deaths, lives) -> None:
    from .killer import group
    names = group([p for _, p in tr.killers])
    for d in deaths:
        x = Death(d)
        x.us, x.them = _at(tr.t, us, d - .8), _at(tr.t, them, d - .8)
        x.ult = _at(tr.t, ult, d, 3)
        for i, f in enumerate(m.fights):
            if f.start - 2.5 <= d <= f.end + 2.5:
                x.fight = i
                before = [t for t in m.ours if f.start <= t < d - 1.0]
                x.order = len(before) + 1
                x.first = x.us is not None and x.us >= m.size and not before and not any(f.start <= t < d - 1.0 for t in m.theirs)
        x.traded = any(d - .5 <= t <= d + TRADE for t in m.theirs)
        if x.us is not None and x.them is not None and x.them - x.us >= 2:
            since = d
            for t, a, b in reversed(m.lines):
                if t > d:
                    continue
                if b - a < 2:
                    break
                since = t
            x.stayed = round(d - since, 1)
        near = [i for i, t in enumerate(tr.t) if d - 1.2 <= t <= d and tr.slots[i]]
        if near:
            s = max((tr.slots[i] for i in near[-3:]), key=len)
            x.slots, x.ready, x.waits = len(s), sum(not left for _, left in s), [list(w) for w in s]
        old = [i for i, t in enumerate(tr.t) if d - 3.4 <= t <= d - 2.6 and tr.hp[i] and tr.hp_max[i]]
        if old:
            x.hp_before = round(tr.hp[old[0]] / tr.hp_max[old[0]], 2)
        last = [tr.scoped[i] for i, t in enumerate(tr.t) if d - 3 <= t <= d]
        x.scoped = round(sum(last) / len(last), 2) if last else 0.0
        who = [(t - d, names[i]) for i, (t, _) in enumerate(tr.killers) if 0 <= t - d <= 9]
        x.killer = who[-1][1] if who else -1
        _before_death(m, x, tr)
        x.alive_for = round(next((d - a for a, b in lives if a <= d <= b + 1), 0.0), 1)
        m.deaths.append(x)


def _ults(m: Match, tr: Track, us, them, ult, lives) -> None:
    now: Optional[Ult] = None
    low = 0
    for i, (t, v) in enumerate(zip(tr.t, ult)):
        if v is None:
            continue
        if v == 100 and now is None:
            now, low = Ult(round(t, 1)), 0
        elif now and v < 100:
            low += 1
            if low < 3:
                continue
            used = tr.t[max(0, i - 2)]
            # it empties at once when you use it. Changing heroes keeps none of it either, but happens while dead
            alive = any(a <= used <= b for a, b in lives)
            now.used, now.lost = (round(used, 1), False) if alive else (None, True)
            end = used
            now.held = round(sum(max(0.0, min(b, end) - max(a, now.ready)) for a, b in lives), 1)
            now.fights = sum(now.ready < f.start and f.end < end - 1 and f.lost + f.won_ >= 2 for f in m.fights)
            if now.used is not None:
                now.kills = sum(used - 1 <= k <= used + ULT_WINDOW for k in m.kills)
                a, b = _at(tr.t, us, used), _at(tr.t, them, used)
                now.ahead = a - b if a is not None and b is not None else None
            m.ults.append(now)
            now = None
        elif v == 100:
            low = 0
    if now:
        now.held = round(sum(max(0.0, b - max(a, now.ready)) for a, b in lives), 1)
        now.fights = sum(now.ready < f.start and f.lost + f.won_ >= 2 for f in m.fights)
        m.ults.append(now)
    for f in m.fights:
        f.ult_ready = any(u.ready <= f.start and (u.used is None or u.used >= f.start - 2) for u in m.ults)
        f.ult_used = any(u.used is not None and f.start - 5 <= u.used <= f.end + 2 for u in m.ults)
