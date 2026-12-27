"""Finished reviews on disk, and every shot of all of them together. One small file for each video, in data/coach."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from ..settings import DATA_DIR

log = logging.getLogger("clutch.coach")
VERSION = 2             # raise it when reviews from before should be made again


def folder() -> Path:
    return DATA_DIR / "coach"


def key(video: Path) -> str:
    """The same for a clip that was moved to another folder or renamed by hand: its size and first and last bytes."""
    n = video.stat().st_size
    h = hashlib.sha1(str(n).encode())
    with open(video, "rb") as f:
        h.update(f.read(65536))
        if n > 131072:
            f.seek(-65536, os.SEEK_END)
            h.update(f.read(65536))
    return h.hexdigest()[:16]


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _read(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def path_of(k: str) -> Path:
    return folder() / f"{k}.json"


def save(report: dict) -> None:
    _write(path_of(report["key"]), report)


def load(k: str) -> dict:
    return _read(path_of(k)) if re.fullmatch(r"[0-9a-f]{16}", k or "") else {}


def forget(k: str) -> None:
    """Take a review away. The video isn't touched."""
    for p in (path_of(k), *folder().glob(f"{k}-*.png")):
        p.unlink(missing_ok=True)


def every() -> list[dict]:
    """All reviews, newest game first. Reads the disk: not on the UI thread."""
    out = [r for p in folder().glob("*.json") if re.fullmatch(r"[0-9a-f]{16}", p.stem)
           and (r := _read(p)).get("key") == p.stem]
    return sorted(out, key=lambda r: r.get("captured_at") or "", reverse=True)


# ---- your sensitivity over time -------------------------------------------
def sens_history() -> list[dict]:
    """[{"from": when, "dpi", "sens", "scope"}], oldest first."""
    h = _read(folder() / "sensitivity.json").get("history", [])
    return [x for x in h if isinstance(x, dict) and "from" in x]


def set_sens(dpi: float, sens: float, scope: float, now: Optional[str] = None) -> None:
    """Remember a change, so shots from before and after it can be told apart. The first entry counts for everything
    before it as well."""
    h, new = sens_history(), {"dpi": dpi, "sens": sens, "scope": scope}
    if h and all(h[-1].get(k) == v for k, v in new.items()):
        return
    at = now or datetime.now().isoformat(timespec="seconds")
    if h and _seconds_between(h[-1]["from"], at) < 900:  # still typing, or a mistake put right
        h[-1].update(new)
        if len(h) > 1 and all(h[-2].get(k) == v for k, v in new.items()):
            h.pop()
    else:
        h.append({"from": at, **new})
    _write(folder() / "sensitivity.json", {"history": h})


def _seconds_between(a: str, b: str) -> float:
    try:
        return abs((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds())
    except ValueError:
        return 1e9


def era(when: str, history: list[dict]) -> int:
    """Which of your settings were in use then."""
    return max((i for i, h in enumerate(history) if h["from"] <= when), default=0)


def shots(reports: list[dict], hero: str = "") -> list[dict]:
    """Every measured shot, with its video and when. The same moment can be in a clip and in the full recording:
    a clip's shots are left out when a recording from that time has been reviewed too."""
    spans = []
    for r in reports:
        if r.get("kind") == "recording" and r.get("aim"):
            a = _stamp(r.get("captured_at"))
            spans.append((a, a + r.get("seconds", 0)))
    out, seen = [], []
    for r in reports:
        if r.get("practice"):
            continue
        end = _stamp(r.get("captured_at"))
        if r.get("kind") == "clip":
            if any(a <= end <= b + 5 for a, b in spans):
                continue
        for s in r.get("aim") or []:
            at = end - r.get("seconds", 0) + s["t"] if r.get("kind") == "clip" else end + s["t"]
            if hero and s.get("hero") != hero:
                continue
            if r.get("kind") == "clip":  # two clips can overlap as well
                if any(abs(at - x) < .25 for x in seen):
                    continue
                seen.append(at)
            out.append({**s, "video": r["key"], "when": r.get("captured_at") or ""})
    return out


def _stamp(when) -> float:
    try:
        return datetime.fromisoformat(when).timestamp()
    except (TypeError, ValueError):
        return 0.0


def usual(reports: list[dict], but: str = "") -> dict:
    """Your own middle values over earlier games, to compare a game with. Empty with fewer than three."""
    games = [r["figures"] for r in reports if r.get("kind") != "clip" and r.get("key") != but and r.get("figures")
             and r["figures"].get("alive", 0) >= 150][:20]
    if len(games) < 3:
        return {}
    out = {}
    for k in ("kills10", "deaths10"):
        v = sorted(g[k] for g in games)
        out[k] = v[len(v) // 2]
    return out


def tidy_up() -> None:
    """Half-written files of a review that was stopped."""
    for p in folder().glob("*.tmp"):
        try:
            if time.time() - p.stat().st_mtime > 3600:
                p.unlink()
        except OSError:
            pass
