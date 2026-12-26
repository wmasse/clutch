"""Lifetime stats: kills/headshots CLUTCH saw, clips captured/kept/deleted, per day and per hero.

Kept in data/stats.json. Writes are batched (call flush() on a timer / at exit), so a kill
during a fight never waits on the disk.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from .settings import DATA_DIR

STATS_PATH = DATA_DIR / "stats.json"
FIELDS = ("kills", "headshots", "clips", "kept", "deleted", "deaths", "ult_kills")


class Stats:
    def __init__(self, path: Path | None = None):
        self.path = path or STATS_PATH
        self.dirty = False
        try:
            self.d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.d = {}
        self.d.setdefault("since", date.today().isoformat())
        self.d.setdefault("days", {})
        self.d.setdefault("heroes", {})
        self.d.setdefault("best", {})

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

    def flush(self) -> None:
        if not self.dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d, indent=1), encoding="utf-8")
        tmp.replace(self.path)  # atomic: a crash mid-write can't corrupt your stats
        self.dirty = False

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
