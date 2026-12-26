"""Lifetime stats: kills/headshots CLUTCH saw, clips captured/kept/deleted, per day and per hero.

Kept in data/stats.json. Writes are batched (call flush() on a timer / at exit), so a kill
during a fight never waits on the disk.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

from .settings import DATA_DIR, Damaged, read_json, set_aside, write_json

STATS_PATH = DATA_DIR / "stats.json"
FIELDS = ("kills", "headshots", "clips", "kept", "deleted", "deaths", "ult_kills")


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def tidy(d: dict) -> tuple[dict, bool]:
    """Stats with every part in place, and whether anything had to be left out because it made no sense."""
    odd, out = False, {k: v for k, v in d.items() if k not in ("days", "heroes", "best", "best_life", "since")}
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
    return out


class Stats:
    def __init__(self, path: Path | None = None):
        self.path = path or STATS_PATH
        self.dirty = False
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
    def add(self, field: str, hero: str = "", n: int = 1, day: date | None = None) -> None:
        k = (day or date.today()).isoformat()
        dd = self.d["days"].setdefault(k, {})
        dd[field] = dd.get(field, 0) + n
        if hero and hero != "Unknown":
            hh = self.d["heroes"].setdefault(hero, {})
            hh[field] = hh.get(field, 0) + n
        self.dirty = True

    def clip(self, hero: str, kills: int, headshots: int, label: str) -> None:
        self.add("clips", hero)
        b = self.d["best"]
        if kills > b.get("kills", 0) or (kills == b.get("kills", 0) and headshots > b.get("headshots", 0)):
            self.d["best"] = {"kills": kills, "headshots": headshots, "label": label, "hero": hero,
                              "when": datetime.now().isoformat(timespec="minutes")}

    def death(self, hero: str, kills: int) -> None:
        self.add("deaths", hero)
        if kills > self.d.setdefault("best_life", {}).get("kills", 0):
            self.d["best_life"] = {"kills": kills, "hero": hero, "when": datetime.now().isoformat(timespec="minutes")}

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
