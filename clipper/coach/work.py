"""Makes one review, in a program of its own (CLUTCH.exe --coach VIDEO), so the window stays quick and everything is
given back when it ends. Says how far it is on lines that begin with @@."""
from __future__ import annotations

import copy
import json
import logging
import os
import sys
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import advice, aim, match, play, reports, scan
from ..bots import all_bots
from ..settings import load_settings

log = logging.getLogger("clutch.coach")
SMALL = 1500 << 20    # up to this size a copy is read
SEEN_LATE = .4        # a kill is noted about this long after the shot


class _Notes:
    """Finds your kills, deaths and heroes in a video CLUTCH didn't watch live, with the same eyes it uses live."""

    def __init__(self, settings: dict):
        from .. import engine
        s = copy.deepcopy(settings)
        s.setdefault("profiles", {}).update(env=False, eat=False)  # those keep pictures: nothing is saved from here
        engine.use = lambda *_: True  # nor is another account made the one in use
        self.kills, self.heads, self.deaths, self.heroes = [], [], [], []
        self.e = engine.Engine(s, self._told)
        self.ready = self.e.feed.ready
        self._t = 0.0

    def _told(self, kind: str, d: dict) -> None:
        if kind == "kill":
            self.kills.append(round(self._t, 2))
            self.heads.append(False)
        elif kind == "headshot" and self.heads:
            self.heads[-1] = True
        elif kind == "death":
            self.deaths.append(round(self._t, 2))
        elif kind == "hero" and d["hero"] != "Unknown":
            self.heroes.append({"t": 0.0 if not self.heroes else round(self._t, 2), "hero": d["hero"]})

    def look(self, img, t: float) -> None:
        self._t = t
        self.e.finder = None
        self.e.process_full_frame(img, t)


def review(video: Path, settings: dict, tell: Callable[[str, float], None] = lambda stage, p: None,
           stop: Callable[[], bool] = lambda: False) -> dict:
    from ..recorder import read_sidecar
    k, meta = reports.key(video), read_sidecar(video)
    given, video = video, _copy(video)
    info = scan.about(video)
    scan.check(info)
    known = bool(meta.get("markers") or "markers" in meta and not meta.get("manual"))  # your own clips: look for kills
    kind = "recording" if meta.get("kind") == "recording" else "clip" if "markers" in meta or meta.get("manual") else "video"
    notes = None if known else _Notes(settings)
    tr = scan.scan(video, info, lambda p: tell("Watching the game", .62 * p), stop, notes.look if notes else None)
    seconds = info.seconds or (tr.t[-1] if tr.t else 0.0)
    if known:
        kills = [m["t"] if "t" in m else seconds + m["t_from_end"] for m in meta["markers"]]
        heads = [bool(m.get("hs")) for m in meta["markers"]]
        deaths, heroes = meta.get("deaths") or [], meta.get("heroes") or []
    else:
        kills, heads, deaths, heroes = notes.kills, notes.heads, notes.deaths, notes.heroes
    kills = [round(max(0.0, t - SEEN_LATE), 2) for t in kills]
    main = meta.get("hero") or (Counter(h["hero"] for h in heroes).most_common(1) or [("Unknown", 0)])[0][0]

    def hero_at(t: float) -> str:
        return next((h["hero"] for h in reversed(heroes) if h["t"] <= t), main)

    if not any(tr.hp) and not any(u is not None for u in tr.ult):
        raise scan.CantRead("No Overwatch display was found in this video. The review needs your health and ultimate "
                            "on screen, at the usual size.")
    tell("Working out the fights", .63)
    against = all_bots(notes.e.victims) if notes else bool(meta.get("bots"))
    m = match.build(tr, seconds, kills, deaths).to_dict()
    fov = float((settings.get("coach") or {}).get("fov") or 103)
    chosen = aim.chosen(m["shots"], kills)
    measured = aim.measure(video, chosen, info.fps, kills, hero_at, fov,
                           lambda p: tell("Measuring your aim", .65 + .34 * p), stop) if chosen else []
    shots = [s.to_dict() for s in measured]
    clip = kind == "clip" or m["alive"] < advice.ENOUGH
    work, good = advice.pick(advice.clip_notes(m, shots, hero_at) if clip else advice.findings(m, hero_at))
    made = {"v": reports.VERSION, "key": k, "video": str(given), "name": given.name, "kind": kind,
            "captured_at": meta.get("captured_at") or datetime.fromtimestamp(given.stat().st_mtime).isoformat(timespec="seconds"),
            "made_at": datetime.now().isoformat(timespec="seconds"), "seconds": round(seconds, 1), "hero": main,
            "heroes": heroes, "label": meta.get("label", ""), "practice": m["size"] == 0, "match": m,
            "look": {**play.look(tr, kills, heads, shots, m["size"], [d["t"] for d in m["deaths"]]),
                     **({"bots": True} if against else {})} if kind == "clip" else None,
            "aim": shots, "figures": advice.figures(m),
            "work": [f.to_dict() for f in work], "good": [f.to_dict() for f in good],
            "calls": advice.calls(m, hero_at),
            "verdict": advice.clip_verdict(m, shots) if clip else advice.verdict(m, work, good)}
    _keep_killers(k, tr)
    reports.save(made)
    return made


def _copy(video: Path) -> Path:
    """A clip is read from a copy: while a video is open Windows won't let you move or delete it. The one who started
    this program throws the copy away (it chose the TEMP folder)."""
    import os
    import shutil
    import tempfile
    tmp = Path(tempfile.gettempdir())
    if not tmp.name.startswith("clutch-coach-") or video.stat().st_size > SMALL \
            or shutil.disk_usage(tmp).free < video.stat().st_size + (2 << 30):
        return video
    return Path(shutil.copyfile(video, os.path.join(tmp, f"video{video.suffix}")))


def _keep_killers(k: str, tr: scan.Track) -> None:
    """The name of each hero that killed you, as the kill cam wrote it."""
    import cv2
    from .killer import group, tidy
    pictures = [p for _, p in tr.killers]
    names = group(pictures)
    for n in set(names):
        best = max((p for p, x in zip(pictures, names) if x == n), key=lambda p: float(p.min(axis=2).max()))
        ok, png = cv2.imencode(".png", best[:, :tidy(best).shape[1] + 12])
        if ok:
            reports.folder().mkdir(parents=True, exist_ok=True)
            (reports.folder() / f"{k}-{n}.png").write_bytes(png.tobytes())


def listen(fd: int = 0) -> None:
    """CLUTCH writes w when you go into the game and g when you're back (coach/line.py). When CLUTCH itself is gone,
    nobody is left to say g: a review that waits then ends."""
    def hear() -> None:
        while True:
            try:
                got = os.read(fd, 1)
            except OSError:
                got = b""
            if got == b"w":
                scan.GO.clear()
            elif got == b"g":
                scan.GO.set()
            elif not got:
                if not scan.GO.is_set():
                    os._exit(1)
                return
    threading.Thread(target=hear, name="listen", daemon=True).start()


def main(args: list[str]) -> int:
    def say(**d) -> None:
        print("@@" + json.dumps(d), flush=True)
    last = [0.0]

    def tell(stage: str, p: float) -> None:
        if time.monotonic() - last[0] > .4 or p >= 1:
            last[0] = time.monotonic()
            say(stage=stage, pct=round(100 * p, 1))
    try:
        r = review(Path(args[0]), load_settings(), tell)
    except scan.CantRead as e:
        say(error=str(e), final=True)
        return 2
    except Exception as e:  # noqa: BLE001 - the page shows it, and the next video still gets its turn
        import traceback
        print(traceback.format_exc(), file=sys.stderr, flush=True)
        say(error=f"Something went wrong: {e}")
        return 1
    say(done=r["key"])
    return 0
