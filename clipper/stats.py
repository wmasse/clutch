"""Lifetime stats: kills/headshots CLUTCH saw, clips captured/kept/deleted, per day and per hero.

Kept in data/stats.json. Writes are batched (call flush() on a timer / at exit), so a kill
during a fight never waits on the disk.

A clip's hero is sometimes found later, from its picture. What was counted without a hero for such a clip waits
under "unnamed" (by the clip's captured_at, which it keeps wherever it goes) until name() gives it to the hero.

"plays" holds the numbers of clips you kept, for your rank (rank.py): deleting one later to free up room costs nothing.
"answers" is what you said to "Which clip is better?": it moves what a good clip is for you (score.py).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

from .rank import Play
from .settings import DATA_DIR, Damaged, read_json, set_aside, write_json

STATS_PATH = DATA_DIR / "stats.json"
FIELDS = ("kills", "headshots", "clips", "kept", "deleted", "deaths", "ult_kills")


def known(hero: str | None) -> bool:
    return bool(hero) and hero != "Unknown"


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def tidy(d: dict) -> tuple[dict, bool]:
    """Stats with every part in place, and whether anything had to be left out because it made no sense."""
    odd, out = False, {k: v for k, v in d.items() if k not in ("days", "heroes", "best", "best_life", "since", "unnamed", "plays", "answers")}
    for part in ("days", "heroes"):
        out[part] = {}
        rows = d.get(part, {})
        if not isinstance(rows, dict):
            odd, rows = True, {}
        for name, row in rows.items():
            good = {f: n for f, n in row.items() if _number(n)} if isinstance(row, dict) else {}
            odd = odd or good != row
            out[part][name] = good
    for part in ("best", "best_life"):
        best = d.get(part, {})
        ok = isinstance(best, dict) and all(_number(best.get(f, 0)) for f in ("kills", "headshots"))
        odd = odd or not ok
        if ok and (best or part == "best"):
            out[part] = best
        elif part == "best":
            out[part] = {}
    rows = d.get("unnamed", {})
    good = {k: r for k, r in rows.items() if isinstance(r, dict) and isinstance(r.get("counts"), dict)
            and all(f in FIELDS and _number(n) and n > 0 for f, n in r["counts"].items())} if isinstance(rows, dict) else {}
    odd = odd or good != rows
    if good:
        out["unnamed"] = good
    rows = d.get("plays", {})
    good = {k: r for k, r in rows.items() if isinstance(r, list) and len(r) == 5 and isinstance(r[0], str)
            and all(_number(n) and 0 <= n < 1e6 for n in r[1:])} if isinstance(rows, dict) else {}
    odd = odd or good != rows
    if good:
        out["plays"] = good
    rows = d.get("answers", [])
    good = [r for r in rows if isinstance(r, list) and len(r) == 4 and all(isinstance(x, str) for x in r[:2])
            and all(isinstance(f, dict) and all(isinstance(v, (int, float)) and abs(v) < 1e3 for v in f.values())
                    for f in r[2:])] if isinstance(rows, list) else []
    odd = odd or good != rows
    if good:
        out["answers"] = good
    since = d.get("since")
    out["since"] = since if isinstance(since, str) else date.today().isoformat()
    return out, odd


def combine(a: dict, b: dict, how) -> dict:
    """Two sets of stats as one. `how` joins two numbers: add them up, or max to fill in what's missing."""
    (a, _), (b, _) = tidy(a), tidy(b)
    out = {**b, **a, "since": min(a["since"], b["since"])}
    for part in ("days", "heroes"):
        out[part] = {name: {f: how(a[part].get(name, {}).get(f, 0), b[part].get(name, {}).get(f, 0))
                            for f in {**b[part].get(name, {}), **a[part].get(name, {})}}
                     for name in {**b[part], **a[part]}}
    for part in ("best", "best_life"):
        rows = [d[part] for d in (a, b) if d.get(part)]
        if rows:
            out[part] = max(rows, key=lambda r: (r.get("kills", 0), r.get("headshots", 0)))
    # filling in from a backup (max): what it still had without a hero may have been given to one since
    waiting = {**({} if how is max else b.get("unnamed", {})), **a.get("unnamed", {})}
    out.pop("unnamed", None)
    if waiting:
        out["unnamed"] = waiting
    out.pop("plays", None)
    if plays := {**b.get("plays", {}), **a.get("plays", {})}:
        out["plays"] = plays
    out.pop("answers", None)
    if answers := {frozenset(r[:2]): r for r in [*b.get("answers", []), *a.get("answers", [])]}:
        out["answers"] = list(answers.values())
    return out


class Stats:
    AFTER = 2.0    # a headshot, an ultimate or your death is seen up to this many seconds after the clip's last kill
    WAITING = 300  # clips without a hero to remember
    ANSWERS = 300  # to "Which clip is better?"
    PLAYS = 300    # kept plays to remember for your rank: about 20 KB

    def __init__(self, path: Path | None = None):
        self.path = path or STATS_PATH
        self.dirty = False
        self._loose: list[tuple[float, str]] = []  # (engine time, field) counted without a hero, not in a clip yet
        self._best: dict | None = None  # the best combo, if the last clip was it
        self._life: tuple[float, dict] | None = None  # the death without a hero that ended your best life
        self.reload()

    def reload(self) -> None:
        """Read the file again (after a backup was restored). What wasn't written yet is dropped: flush() first."""
        self._unread = False  # the file is there but was in use: what you do meanwhile is added to it later
        try:
            self.d = self._read()
        except OSError:
            self.d, self._unread = tidy({})[0], True

    def _read(self) -> dict:
        try:
            d, odd = tidy(read_json(self.path))
        except FileNotFoundError:
            return tidy({})[0]
        except Damaged:
            d, odd = tidy({})[0], True
        if odd:
            set_aside(self.path)
        return d

    # ---- recording ----------------------------------------------------
    def add(self, field: str, hero: str = "", n: int = 1, day: date | None = None,
            t: float | None = None) -> None:
        k = (day or date.today()).isoformat()
        dd = self.d["days"].setdefault(k, {})
        dd[field] = dd.get(field, 0) + n
        if known(hero):
            hh = self.d["heroes"].setdefault(hero, {})
            hh[field] = hh.get(field, 0) + n
        elif t is not None:
            self._loose = [*self._loose[-400:], (t, field)]
        self.dirty = True

    def clip(self, hero: str, kills: int, headshots: int, label: str) -> None:
        self.add("clips", hero)
        b, self._best = self.d["best"], None
        if kills > b.get("kills", 0) or (kills == b.get("kills", 0) and headshots > b.get("headshots", 0)):
            self.d["best"] = {"kills": kills, "headshots": headshots, "label": label, "hero": hero,
                              "when": datetime.now().isoformat(timespec="minutes")}
            self._best = self.d["best"]

    def unnamed_clip(self, key: str, path: str, req) -> None:
        """After clip() for one without a hero: remember what was counted for it, until name()."""
        counts = {"clips": 1}
        if self._best is not None and self._best is self.d["best"]:
            self._best["clip"] = key
        if req.marks:  # a clip you asked for yourself has no plays of its own
            mine = [(t, f) for t, f in self._loose
                    if req.start - .01 <= t <= req.end + (.01 if f == "kills" else self.AFTER)]
            self._loose = [x for x in self._loose if x not in mine]
            for _, f in mine:
                counts[f] = counts.get(f, 0) + 1
            if self._life and (self._life[0], "deaths") in mine and self.d.get("best_life") is self._life[1]:
                self.d["best_life"]["clip"] = key
        waiting = self.d.setdefault("unnamed", {})
        waiting[key] = {"path": path, "counts": counts}
        for old in list(waiting)[:-self.WAITING]:
            del waiting[old]
        self.dirty = True

    def waiting_for(self, path: str, captured_at: str = "") -> str | None:
        """The key of this clip if its hero isn't in the stats yet. The path only helps while the clip can't be read."""
        waiting = self.d.get("unnamed", {})
        if captured_at:
            return captured_at if captured_at in waiting else None
        return next((k for k in reversed(list(waiting)) if waiting[k].get("path") == path), None)

    def name(self, key: str | None, hero: str) -> bool:
        """This clip's hero is known now: what was counted for it is that hero's. Only once; the totals stay."""
        if not known(hero) or key not in self.d.get("unnamed", {}):
            return False
        row = self.d["heroes"].setdefault(hero, {})
        for f, n in self.d["unnamed"].pop(key)["counts"].items():
            row[f] = row.get(f, 0) + n
        if not self.d["unnamed"]:
            del self.d["unnamed"]
        for part in ("best", "best_life"):
            best = self.d.get(part) or {}
            if best.get("clip") == key:
                del best["clip"]
                best["hero"] = hero
        self.dirty = True
        return True

    def play(self, p: Play | None) -> None:
        """A play you kept, for your rank. Again with other details (you corrected the hero): those replace it."""
        plays = self.d.get("plays", {})
        row = p and [p.hero, p.kills, p.headshots, round(p.seconds, 2), p.ult_kills]
        if not row or plays.get(p.at) == row:
            return
        plays[p.at] = row
        self.d["plays"] = {k: plays[k] for k in sorted(plays)[-self.PLAYS:]}
        self.dirty = True

    def plays(self) -> list[Play]:
        return [Play(at, *row) for at, row in self.d.get("plays", {}).items()]

    def answer(self, better: Play, other: Play) -> None:
        """You said which of two clips is the better one."""
        def part(f: dict) -> dict:
            return {k: round(v, 3) for k, v in f.items()}
        rows = [r for r in self.d.get("answers", []) if {r[0], r[1]} != {better.at, other.at}]
        self.d["answers"] = [*rows, [better.at, other.at, part(better.features), part(other.features)]][-self.ANSWERS:]
        self.dirty = True

    def answers(self) -> list[list]:
        """[[captured_at of the better clip, of the other, features of the better one, of the other]]"""
        return list(self.d.get("answers", []))

    def forget_answers(self) -> None:
        if self.d.pop("answers", None):
            self.dirty = True

    def death(self, hero: str, kills: int, t: float | None = None) -> None:
        self.add("deaths", hero, t=t)
        if kills > self.d.setdefault("best_life", {}).get("kills", 0):
            self.d["best_life"] = {"kills": kills, "hero": hero, "when": datetime.now().isoformat(timespec="minutes")}
            self._life = (t, self.d["best_life"]) if t is not None and not known(hero) else None

    def flush(self) -> bool:
        """Write what's new. False if that didn't work: nothing is lost, and the next flush tries again."""
        if not self.dirty:
            return True
        try:
            if self._unread:
                self.d, self._unread = combine(self.d, self._read(), lambda x, y: x + y), False
            write_json(self.path, self.d, indent=1)
        except OSError:
            return False
        self.dirty = False
        return True

    # ---- reading ------------------------------------------------------
    def total(self, field: str) -> int:
        return sum(v.get(field, 0) for v in self.d["days"].values())

    def last_days(self, field: str, n: int = 14) -> list[tuple[date, int]]:
        today = date.today()
        out = []
        for i in range(n - 1, -1, -1):
            d = today - timedelta(days=i)
            out.append((d, self.d["days"].get(d.isoformat(), {}).get(field, 0)))
        return out

    def top_heroes(self, field: str = "kills", n: int = 8) -> list[tuple[str, int]]:
        rows = [(h, v.get(field, 0)) for h, v in self.d["heroes"].items() if v.get(field, 0)]
        return sorted(rows, key=lambda r: -r[1])[:n]

    def keep_rate(self) -> float | None:
        kept, deleted = self.total("kept"), self.total("deleted")
        return kept / (kept + deleted) if kept + deleted else None

    def hs_rate(self) -> float | None:
        k = self.total("kills")
        return self.total("headshots") / k if k else None
