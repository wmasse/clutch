"""Pure combo logic: turns kill / headshot / bonus events into clip requests. No I/O."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .bots import all_bots

STREAK_GAP = 5.0  # in recordings the game carried a streak over 4.4 s and dropped it after 5.9 s

ENV_REASON = "Environmental kill"
EAT_REASON = "Ate an ultimate"
ASSIST_REASON = "Multi-kill with assists"
LABELS = {1: "Kill", 2: "Double", 3: "Triple", 4: "Quad", 5: "Penta", 6: "TeamWipe"}


@dataclass
class Kill:
    t: float
    headshot: bool = False
    env: bool = False            # environmental: knocked off the map
    ult: bool = False            # made with your ultimate
    bot: str = ""                # the training bot or AI hero it was, see bots.py


@dataclass
class Bonus:
    t: float
    name: str
    points: float = 0.0
    force_clip: bool = False


@dataclass
class ClipRequest:
    start: float
    end: float
    kills: int
    headshots: int
    score: float
    bonuses: list[str] = field(default_factory=list)
    manual: bool = False
    marks: list = field(default_factory=list)  # [(t, headshot)] per kill, same clock as start/end
    env_kills: int = 0
    ult_kills: int = 0
    reason: str = ""  # set when a hero profile asked for this clip, not the main rule
    eats: list = field(default_factory=list)  # when you ate an ultimate. Not kills: they change no count
    bots: bool = False  # it was against bots
    seconds: float = 0  # how much you asked for, counted back from `end`. 0 = everything the recorder has

    @property
    def label(self) -> str:
        if self.manual and self.kills == 0:
            return "Manual"
        if self.reason == ENV_REASON:
            return "EnvKill"
        if self.reason == EAT_REASON:
            return "UltEat"
        return LABELS.get(self.kills, f"{self.kills}K") if self.kills else (self.bonuses[0] if self.bonuses else "Clip")

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    def to_dict(self) -> dict:
        return {
            "label": self.label, "kills": self.kills, "headshots": self.headshots,
            "score": round(self.score, 2), "bonuses": self.bonuses, "manual": self.manual,
            "combo_seconds": round(self.duration, 2), **({"reason": self.reason} if self.reason else {}),
            **({"env_kills": self.env_kills} if self.env_kills else {}),
            **({"ult_kills": self.ult_kills} if self.ult_kills else {}),
            **({"ult_eats": len(self.eats)} if self.eats else {}),
            **({"bots": True} if self.bots else {}),  # then it does nothing for your rank
        }


class ComboTracker:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.recent: list[Kill] = []
        self.bonuses: list[Bonus] = []
        self.active: Optional[dict] = None
        self.cooldown_until = float("-inf")
        self.over = False  # a replay is on screen: nothing more to wait for
        # the game's own multi-kill streak: it goes on while eliminations (assists too) keep coming
        self.streak_start = self.streak_last = float("-inf")
        self.streak_elims = 0

    # ---- events -------------------------------------------------------
    def add_elim(self, t: float, count: int = 1) -> None:
        """Any elimination you got credit for. Keeps the streak going but isn't a kill by itself.
        count=0: the late banner of one already counted."""
        if t - self.streak_last > self.cfg.get("streak_gap_seconds", STREAK_GAP):
            self.streak_start, self.streak_elims = t, 0
        self.streak_last = t
        self.streak_elims += count

    def in_streak(self, t: float) -> list[Kill]:
        """Your kills in the streak that is running at time t."""
        if t - self.streak_last > self.cfg.get("streak_gap_seconds", STREAK_GAP):
            return []
        return [k for k in self.recent if k.t >= self.streak_start - 1.5]

    def add_kill(self, t: float) -> Kill:
        k = Kill(t)
        self.recent.append(k)
        if self.active:
            self.active["kills"].append(k)
            self.active["last"] = t
        return k

    def mark_headshot(self, t: float) -> bool:
        """Flag the most recent un-flagged kill within the link window as a headshot."""
        link = self.cfg.get("headshot_link_seconds", 0.8)
        for k in reversed(self.recent):
            if not k.headshot and abs(k.t - t) <= link:
                k.headshot = True
                return True
        return False

    def add_bonus(self, t: float, name: str, points: float = 0.0, force_clip: bool = False) -> None:
        b = Bonus(t, name, points, force_clip)
        self.bonuses.append(b)
        if self.active:
            self.active["bonuses"].append(b)
            self.active["last"] = t

    def forget(self, since: float) -> None:
        """Kills from then on turn out not to be yours: a replay had begun. A clip that's under way keeps its own."""
        if self.active is None:
            self.recent = [k for k in self.recent if k.t < since]

    # ---- evaluation ---------------------------------------------------
    def _score(self, kills: list[Kill], bonuses: list[Bonus]) -> float:
        c = self.cfg
        return (len(kills) * c["kill_points"]
                + sum(k.headshot for k in kills) * c["headshot_bonus"]
                + sum(b.points for b in bonuses))

    def _qualifies(self, kills: list[Kill], bonuses: list[Bonus]) -> bool:
        c = self.cfg
        if any(b.force_clip for b in bonuses):
            return True
        hs = sum(k.headshot for k in kills)
        if len(kills) >= c["min_kills"] and hs >= c["min_headshots"]:
            return True
        return c["min_score"] > 0 and self._score(kills, bonuses) >= c["min_score"]

    def tick(self, now: float) -> Optional[ClipRequest]:
        c = self.cfg
        if self.active is None:
            horizon = now - c["window_seconds"]
            # Overwatch's TRIPLE KILL allows about 5 s between kills, so three can take longer than the window
            streak = self.in_streak(now)
            self.recent = [k for k in self.recent if k.t >= horizon or k in streak]
            recent = [k for k in self.recent if k.t >= horizon]
            self.bonuses = [b for b in self.bonuses if b.t >= horizon]
            if now >= self.cooldown_until and (
                    self._qualifies(recent, self.bonuses)
                    or (streak and len(streak) >= c["min_kills"] and self._qualifies(streak, []))):
                times = [k.t for k in self.recent] + [b.t for b in self.bonuses]
                self.active = {"start": min(times), "last": max(times),
                               "kills": list(self.recent), "bonuses": list(self.bonuses), "reason": ""}
            elif (c.get("count_assists") and now >= self.cooldown_until and len(streak) >= 2
                  and self.streak_elims >= c["min_kills"]
                  and sum(k.headshot for k in streak) >= c["min_headshots"]):
                # the game calls it a triple, but an assist is one of the three
                self.active = {"start": streak[0].t, "last": max(streak[-1].t, self.streak_last),
                               "kills": list(streak), "bonuses": [], "reason": ASSIST_REASON}
            return None

        a = self.active
        if self.over or now - a["last"] >= c["post_roll_seconds"] or now - a["start"] >= c["max_combo_seconds"]:
            req = ClipRequest(
                start=a["start"], end=a["last"], kills=len(a["kills"]),
                headshots=sum(k.headshot for k in a["kills"]),
                score=self._score(a["kills"], a["bonuses"]),
                bonuses=[b.name for b in a["bonuses"]],
                marks=[(k.t, k.headshot) for k in a["kills"]],
                env_kills=sum(k.env for k in a["kills"]), ult_kills=sum(k.ult for k in a["kills"]),
                reason="" if len(a["kills"]) >= c["min_kills"] else a["reason"], bots=all_bots(a["kills"]),
            )
            self.active = None
            self.recent.clear()
            self.bonuses.clear()
            self.cooldown_until = now + c["cooldown_seconds"]
            return req
        return None

    @property
    def in_combo(self) -> bool:
        return self.active is not None


class SaveGate:
    """Stops the same moment being saved twice.

    A save normally holds the whole replay buffer, so two saves close together hold the same footage:
    Alt+C right after an auto-clip, the hotkey repeating while held, or a combo that ends just
    after a manual save. Not if the first one was made shorter: then what came before it is still missing. Times are on the same clock as the kills (time.monotonic()).
    """

    HELD = 0.7  # a key that is held down repeats faster than this

    def __init__(self, manual_gap: float = 2.0):
        self.manual_gap = manual_gap  # longer, and a kill since that save would be lost
        self.last_save = self.last_no = self.since = float("-inf")

    def check(self, req: ClipRequest, now: float) -> str:
        """'' if this request should be saved, else why not."""
        if req.manual:
            more = req.seconds and req.end - req.seconds < self.since - 1  # you asked for more than that clip has
            if now - self.last_save <= self.manual_gap and not more or now - self.last_no < self.HELD:
                self.last_no = now
                return "Already saved: that moment is in the clip you just saved."
        elif max([req.end, *req.eats]) <= self.last_save and req.start >= self.since:
            return "Already saved: this combo is in the clip you just saved."
        return ""

    def mark_saved(self, now: float, seconds: float = 0) -> None:
        """seconds: how much is in that clip, if it isn't everything the recorder had."""
        self.last_save, self.since = now, now - seconds if seconds else float("-inf")
