"""Per-hero clip rules. Pure logic: no GUI, no OBS, no screen reading.

Profiles only ADD clips to the global combo rule. A hero that isn't listed, or an Unknown one, gets the
global rule and nothing else. `ProfileWatcher` runs beside ComboTracker, which stays exactly as it is.
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field, replace
from typing import Iterable, Optional, Sequence

from .combo import EAT_REASON, ENV_REASON


@dataclass(frozen=True)
class Rule:
    kills: int                # this many kills...
    window: float             # ...within this many seconds
    headshots: int = 0        # of which headshots
    flick: bool = False       # and the last kill has to be a headshot flick

    def text(self) -> str:
        if self.flick:
            return "Flick headshot"
        what = f"{self.kills} headshots" if self.headshots >= self.kills else f"{self.kills} kills"
        extra = f", {self.headshots} by headshot" if 0 < self.headshots < self.kills else ""
        return f"{what} in {self.window:g} s{extra}"


@dataclass(frozen=True)
class Profile:
    key: str
    name: str
    rules: tuple = ()
    before: float = 6.0       # suggested trim: seconds kept before the first kill
    after: float = 4.0        # and after the last one
    flick_min: float = 0.5    # flick score (0-1) that counts


FLICK = Rule(1, 0.0, 1, flick=True)

PROFILES = {p.key: p for p in (
    Profile("standard", "Standard"),
    Profile("sniper", "Sniper", (FLICK, Rule(2, 8, 1)), before=5, after=3),
    Profile("precision", "Precision", (FLICK, Rule(2, 6, 2)), before=5, after=3, flick_min=0.6),
    Profile("burst", "Burst / dive", (Rule(2, 2.5),), before=6, after=3),
    Profile("teamfight", "Teamfight", (Rule(3, 12),), before=8, after=4),
    Profile("support", "Support", (Rule(2, 5),), before=8, after=4),
)}

_HEROES = {
    "sniper": "Ashe, Hanzo, Widowmaker",
    "precision": "Cassidy, Freja, Illari, Kiriko, Sojourn, Zenyatta",
    "burst": "Anran, Echo, Genji, Hudson, Shion, Sombra, Tracer, Vendetta, Venture",
    "teamfight": "Bastion, D.Mon, D.Va, Domina, Doomfist, Emre, Hazard, Junker Queen, Junkrat, Mauga, Mei, Orisa, "
                 "Pharah, Ramattra, Reaper, Reinhardt, Roadhog, Sierra, Sigma, Soldier: 76, Symmetra, Torbjörn, "
                 "Winston, Wrecking Ball, Zarya",
    "support": "Ana, Baptiste, Brigitte, Doctrine, Jetpack Cat, Juno, Lifeweaver, Lúcio, Mercy, Mizuki, Moira, "
               "Wuyang",
}


def _key(hero: str) -> str:
    """'Lúcio' = 'lucio', 'Soldier: 76' = 'Soldier 76'."""
    plain = unicodedata.normalize("NFKD", hero or "")
    return "".join(ch for ch in plain if ch.isalnum()).casefold()


HERO_PROFILE = {_key(h): k for k, names in _HEROES.items() for h in names.split(", ")}


def profile_for(hero: str, settings: Optional[dict] = None) -> Profile:
    """settings["profiles"] may hold:
        enabled: false                          only the global rule, for every hero
        sniper: false (or any profile key)      that profile adds nothing
        flicks: false                           no single-flick clips
        heroes: {"Widowmaker": "standard"}      another profile for one hero
        tweaks: {"sniper": {"flick_min": 0.7}}  other numbers for one profile
    Anything unreadable in there is ignored."""
    cfg = _dict((settings or {}).get("profiles"))
    if cfg.get("enabled", True) is False:
        return PROFILES["standard"]
    chosen = {_key(h): k for h, k in _dict(cfg.get("heroes")).items()}.get(_key(hero))
    p = PROFILES.get(chosen if isinstance(chosen, str) else "") or PROFILES[HERO_PROFILE.get(_key(hero), "standard")]
    if cfg.get(p.key, True) is False:
        return PROFILES["standard"]
    if cfg.get("flicks", True) is False:
        p = replace(p, rules=tuple(r for r in p.rules if not r.flick))
    tweaks = {}
    for name in ("before", "after", "flick_min"):
        try:
            tweaks[name] = max(0.0, float(_dict(_dict(cfg.get("tweaks")).get(p.key))[name]))
        except (KeyError, TypeError, ValueError):
            pass
    return replace(p, **tweaks) if tweaks else p


def _dict(v) -> dict:
    return v if isinstance(v, dict) else {}


def global_rule(settings: Optional[dict] = None) -> Rule:
    c = _dict((settings or {}).get("combo"))
    return Rule(int(c.get("min_kills", 3)), float(c.get("window_seconds", 8.0)), int(c.get("min_headshots", 0)))


def _meets(rule: Rule, kills: Sequence, scores: Sequence, flick_min: float) -> bool:
    last = kills[-1]
    if rule.flick:
        return bool(last.headshot and scores[-1] is not None and scores[-1] >= flick_min)
    inside = [k for k in kills if last.t - k.t <= rule.window]
    return len(inside) >= rule.kills and sum(bool(k.headshot) for k in inside) >= rule.headshots


def should_clip(hero: str, recent_kills: Iterable, flick_scores: Optional[Sequence] = None,
                settings: Optional[dict] = None) -> Optional[str]:
    """Why these kills deserve a clip ("2 kills in 8 s, 1 by headshot"), or None.
    recent_kills: combo.Kill-like objects (.t, .headshot), oldest first.
    flick_scores: one 0-1 score per kill, None where it wasn't measured."""
    kills = list(recent_kills)
    scores = list(flick_scores or [])
    scores += [None] * (len(kills) - len(scores))
    p = profile_for(hero, settings)
    for rule in (global_rule(settings), *p.rules):
        for n in range(1, len(kills) + 1):
            if _meets(rule, kills[:n], scores[:n], p.flick_min):
                return rule.text()
    return None


def flick_candidates(hero: str, recent_kills: Iterable, settings: Optional[dict] = None) -> list:
    """Kills worth a flick check. Empty for heroes without a flick rule, so they cost nothing."""
    if not any(r.flick for r in profile_for(hero, settings).rules):
        return []
    return [k for k in recent_kills if k.headshot]


@dataclass
class ProfileHit:
    hero: str
    kills: list
    reason: str                                  # "" = save, then keep it only if a flick is found
    to_check: list = field(default_factory=list)  # kills to run flick.score_clip on
    profile: Profile = PROFILES["standard"]
    eats: list = field(default_factory=list)      # the ultimates you ate, when that is what the clip is for

    @property
    def start(self) -> float:
        return self.kills[0].t if self.kills else self.eats[0]

    @property
    def end(self) -> float:
        return self.kills[-1].t if self.kills else self.eats[-1]

    def trim(self) -> tuple[float, float]:
        """Suggested clip start and end, on the kills' clock."""
        return self.start - self.profile.before, self.end + self.profile.after


class ProfileWatcher:
    """Finds the extra moments. Call add_kill with the same Kill object ComboTracker made (its headshot flag
    is set later), and tick every frame. A hit is held back until the global rule can no longer turn the
    same kills into a clip of its own, so one play is never saved twice and never cut in half."""

    LONGEST = 20.0  # save before the first kill can leave a 30 s replay buffer

    def __init__(self, settings: dict):
        self.s = settings
        self.kills: list = []
        self.eats: list[float] = []  # ultimates you ate that aren't in a clip yet

    def add_kill(self, kill) -> None:
        self.kills.append(kill)

    def add_eat(self, t: float) -> None:
        self.eats.append(t)

    def take_eats(self) -> list[float]:
        """For the clip that is being made now: they are in it."""
        eats, self.eats = self.eats, []
        return eats

    def tick(self, now: float, hero: str, global_busy: bool) -> Optional[ProfileHit]:
        """global_busy: ComboTracker.in_combo, or it returned a clip this frame."""
        if global_busy:
            self.kills.clear()  # those kills are in the global rule's clip
            return None
        p = profile_for(hero, self.s)
        window = max(p.after, global_rule(self.s).window)
        near = [k for k in self.kills if any(abs(k.t - e) <= window for e in self.eats)]
        hit = self._tick_kills(now, hero)
        if self.eats and not (hit and hit.reason) and (
                now - max([self.eats[-1], *(k.t for k in near)]) >= window or now - self.eats[0] >= self.LONGEST):
            return ProfileHit(hero, near, EAT_REASON, [], p, list(self.eats))
        return hit

    def _tick_kills(self, now: float, hero: str) -> Optional[ProfileHit]:
        if not self.kills:
            return None
        p = profile_for(hero, self.s)
        window = global_rule(self.s).window
        if now - self.kills[-1].t >= max(p.after, window):
            done, rest = self.kills, []
        elif now - self.kills[0].t >= self.LONGEST:  # a long run: settle the kills no global clip can use any more
            done = [k for k in self.kills if now - k.t > window]
            rest = self.kills[len(done):]
        else:
            return None
        env = any(k.env for k in done)  # worth a clip on any hero, even a single one
        reason = ENV_REASON if env else should_clip(hero, done, None, self.s) or ""
        check = [] if reason else flick_candidates(hero, done, self.s)
        if reason or check:
            self.kills = rest
            return ProfileHit(hero, done, reason, check, p)
        # nothing yet: keep what a longer rule (3 kills in 12 s) may still need
        reach = max([r.window for r in p.rules], default=0.0)
        self.kills = [k for k in done if now - k.t < reach] + rest
        return None
