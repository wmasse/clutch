"""Full recordings (Alt+R) with your plays marked on them.

While OBS records, SessionLog notes your kills, deaths and heroes with their place in the recording. That place
comes from OBS's own clock, so pauses don't shift it. When the recording ends, a details file is written beside
it, in the same shape as a clip's. Everything noted so far is also on disk in data/recordings, so it survives
CLUTCH or OBS closing halfway.

For the pages: list_recordings, best_moments, moment_between and Cutter. No names of other players in any of it.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from . import settings as paths  # DATA_DIR is looked up each time: tests move it
from .bots import all_bots
from .combo import ClipRequest, ComboTracker, Kill
from .hero_profiles import ProfileWatcher, profile_for

log = logging.getLogger("clutch.sessions")
Emit = Callable[[str, dict], None]

KIND = "recording"       # meta["kind"] of a full recording; clips have none
NEAR = 20.0              # a recording's file is made within this many seconds of its start
GIVE_UP_DAYS = 30        # how long to keep looking for a recording that can't be found
_writing = threading.Lock()  # one thread at a time turns notes into details files


def _dir() -> Path:
    return paths.DATA_DIR / "recordings"


def _read(p: Path) -> dict:
    try:
        return paths.read_json(p)
    except (OSError, paths.Damaged):
        return {}


def _write(p: Path, d: dict) -> None:
    paths.write_json(p, d, indent=0)


# ---- while recording ------------------------------------------------------
class SessionLog:
    """kill, death and hero come from the detection thread and only add to a list. Asking OBS and writing to
    disk happen on this class's own thread, which sleeps unless something happens during a recording."""

    def __init__(self, recorder: Callable[[], object], emit: Optional[Emit] = None):
        self._recorder = recorder
        self.emit = emit or (lambda kind, data: None)
        self.live: Optional[dict] = None     # the recording being made
        self._new: deque = deque(maxlen=256)  # plays not placed yet; the last few when nothing records
        self._kills: list[tuple[dict, Kill]] = []  # headshot, ultimate... are only known a moment later
        self._hero = ""
        self._zero = self._zero_at = 0.0     # when the recording began on our clock, and when OBS last said so
        self._ending: Optional[tuple] = None  # (when, seconds) of a stop OBS may still be busy with
        self._loaded = False
        self._lock = threading.RLock()
        self._wake: "queue.Queue[bool]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._work, name="clipper-session", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._wake.put(False)

    def _work(self) -> None:
        while self._wake.get():
            self.sync()

    # ---- from the detection thread
    def _note(self, *play) -> None:
        self._new.append(play)
        if self.live is not None:
            self._wake.put(True)

    def kill(self, t: float, kill: Kill, hero: str) -> None:
        self._note("kill", t, kill, hero)

    def death(self, t: float) -> None:
        self._note("death", t)

    def eat(self, t: float) -> None:
        """You ate an ultimate."""
        self._note("eat", t)

    def hero(self, t: float, name: str) -> None:
        if name != self._hero and name != "Unknown":  # Unknown only means it wasn't seen for a while
            self._hero = name
            self._note("hero", t, name)

    def clip(self, t: float, seconds: float) -> None:
        """The last `seconds` before t were saved as a clip while you played."""
        self._note("clip", t, seconds)

    # ---- keeping up with OBS
    def sync(self) -> None:
        """Ask OBS how the recording stands and place the new plays in it. Also finds recordings started or
        stopped in OBS itself. Never raises."""
        rec = self._recorder()
        if not hasattr(rec, "record_clock"):
            return
        with self._lock:
            try:
                self._sync(rec)
            except Exception as e:  # noqa: BLE001 - marks are extra: they must never stop a clip from saving
                log.warning("recording marks: %s", e)

    def _sync(self, rec) -> None:
        from .recorder import RecorderError
        self._load()
        try:
            now = rec.record_clock()
        except RecorderError:  # OBS doesn't answer: its last word is still good for a moment
            if self.live and time.monotonic() - self._zero_at < 30:
                self._place(self._zero, False)
                self._save()
            return
        if self._ending:
            at, seconds = self._ending
            if now.active and now.at - at < NEAR and now.seconds >= seconds:
                return  # still finishing the one that was just stopped
            self._ending = None
        if self.live and not now.active:
            self._finish()
        elif self.live and self._is_another(now):
            if self._zero_at:  # plays from before the new one belong to the old one
                self._place(self._zero, False, now.at - now.seconds)
            self._finish()
        if not now.active:
            return
        self._zero, self._zero_at = now.at - now.seconds, now.at
        if not self.live:
            self._begin(rec, now)
        self._place(self._zero, now.paused)
        self.live.update(seconds=now.seconds, seen=time.time())
        if not self.live["file"]:
            found = _made_at(self.live["folder"], self.live["started"])
            self.live["file"] = str(found or "")
        self._save()

    def _load(self) -> None:
        """The recording that was being made when CLUTCH closed, if any."""
        from .recorder import on_disk
        if not self._loaded:
            self.live = on_disk(_dir() / "live.json") or None
            self._loaded = True

    def _is_another(self, now) -> bool:
        """Stopped and started again in OBS since we last looked?"""
        if now.seconds < self.live["seconds"] - 0.5:
            return True
        began = time.time() - now.seconds
        if began - self.live["started"] < 3:
            return False
        # Less was recorded than time went by: a pause, or a new recording, which has a new file.
        found = _made_at(self.live["folder"], began, 3)
        return bool(found and self.live["file"] and found != Path(self.live["file"])
                    and _made(found) > self.live["seen"])

    def _begin(self, rec, now) -> None:
        try:
            folder = rec.record_folder()
        except Exception:  # noqa: BLE001 - then only the file name OBS gives at the end can tell
            folder = ""
        self.live = {"started": time.time() - now.seconds, "ours": False, "seconds": now.seconds,
                     "seen": time.time(), "folder": folder, "file": "", "heroes": [], "kills": [], "deaths": [], "clips": []}
        self._kills = []
        # found up to 15 s late when started in OBS: the plays since then are still in the list
        heroes = [p for p in self._new if p[0] == "hero"]
        before = [p[2] for p in heroes if p[1] <= self._zero]
        hero = before[-1] if before else "" if heroes else self._hero
        if hero:
            self.live["heroes"].append({"t": 0.0, "hero": hero})

    def _place(self, zero: float, paused: bool, until: float = float("inf")) -> None:
        while self._new and self._new[0][1] < until:
            what, t, *more = self._new.popleft()
            at = round(t - zero, 2)
            if at < 0:
                continue  # before the recording
            if what == "hero":
                heroes = self.live["heroes"]
                if not heroes or heroes[-1]["hero"] != more[0]:
                    heroes.append({"t": at, "hero": more[0]})
            elif paused:
                continue
            elif what == "death":
                self.live["deaths"].append(at)
            elif what == "eat":
                self.live.setdefault("eats", []).append(at)
            elif what == "clip":
                self.live.setdefault("clips", []).append([max(0.0, round(at - more[0], 2)), at])
            else:
                mark = {"t": at, "hero": more[1]}
                self.live["kills"].append(mark)
                self._kills.append((mark, more[0]))

    def _save(self) -> None:
        for mark, kill in self._kills:
            mark.update(hs=bool(kill.headshot), env=bool(kill.env), ult=bool(kill.ult), bot=kill.bot)
        self._kills = self._kills[-20:]
        _write(_dir() / "live.json", self.live)

    # ---- the end of a recording
    def started(self) -> None:
        """You pressed the key: OBS needs a moment before it really records."""
        with self._lock:
            self._ending = None
        for _ in range(20):
            self.sync()
            with self._lock:
                if self.live:
                    self.live["ours"] = True  # written with the next save
                    return
            time.sleep(0.2)

    def stopped(self, path: str) -> None:
        """You pressed the key again, and OBS says this is the file."""
        with self._lock:
            if self.live:
                self._ending = (time.monotonic(), self.live["seconds"])
                self._finish(path)

    def lost(self) -> None:
        """OBS is closed."""
        with self._lock:
            try:
                self._load()
            except OSError as e:
                log.warning("recording marks: %s", e)  # in use: next time
            if self.live:
                self._finish()

    def _finish(self, path: str = "") -> None:
        try:
            self._save()
            live = self.live
            if live["ours"] or live["kills"] or live["deaths"]:  # else you recorded something that isn't your game
                waiting = _dir() / f"wait-{int(live['started'] * 1000)}.json"
                _write(waiting, {**live, "last": path})
                threading.Thread(target=self._describe, args=(waiting,), name="clipper-recording",
                                 daemon=True).start()
            (_dir() / "live.json").unlink(missing_ok=True)
        except OSError as e:
            log.warning("recording marks: %s", e)
        self.live, self._kills = None, []

    def _describe(self, waiting: Path) -> None:
        try:
            for video in _describe(waiting, wait=True):
                self.emit("recording", {"path": str(video)})
        except Exception as e:  # noqa: BLE001 - the notes stay: list_recordings tries again
            log.warning("recording details: %s", e)


# ---- which file is it? ----------------------------------------------------
def _made(p: Path) -> float:
    st = p.stat()
    return getattr(st, "st_birthtime", st.st_ctime)


def _recordings_in(folder) -> list[tuple[float, Path]]:
    """Videos in OBS's folder with when they were made, oldest first. Not the saved replays."""
    from .store import VIDEO_EXT
    out = []
    try:
        for p in Path(folder).iterdir() if folder else ():
            if p.suffix.lower() in VIDEO_EXT and not p.name.lower().startswith("replay"):
                out.append((_made(p), p))
    except OSError:
        pass
    return sorted(out)


def _made_at(folder, when: float, near: float = NEAR) -> Optional[Path]:
    close = [(abs(made - when), p) for made, p in _recordings_in(folder) if abs(made - when) <= near]
    return min(close)[1] if close else None


def _now_called(video: Path) -> Optional[Path]:
    """The recording, or what OBS remuxed it to if the original is gone."""
    from .store import VIDEO_EXT
    names = [video, *(video.with_suffix(x) for x in (".mp4", *sorted(VIDEO_EXT))),
             video.with_name(f"{video.stem}_remuxed.mp4")]
    return next((p for p in names if p.is_file()), None)


def _length(video: Path) -> float:
    """Seconds, or 0 when the file can't say: OBS was closed before it finished it."""
    from .recorder import _about
    return _about(video).get("duration", 0.0)


def _parts(d: dict) -> list[tuple[Path, float, float]]:
    """(file, where it begins in the recording, its length). More than one when OBS splits long recordings."""
    last = _now_called(Path(d["last"])) if d.get("last") else None
    first = _now_called(Path(d["file"])) if d.get("file") else None
    if last and abs(_made(last) - d["started"]) <= NEAR:
        first = last
    first = first or _made_at(d["folder"], d["started"])
    if not first:
        if not last:
            return []
        n = _length(last)
        return [(last, max(0.0, d["seconds"] - n) if n else 0.0, n)]
    out = [(first, 0.0, _length(first))]
    for made, p in _recordings_in(first.parent):
        prev, at, n = out[-1]
        if not n or at + n > d["seconds"] - 10:
            break
        if p != prev and p.suffix == first.suffix and abs(made - prev.stat().st_mtime) <= 5:
            out.append((p, at + n, _length(p)))
    return out


def _details(d: dict, video: Path, begin: float, length: float) -> dict:
    """The same shape as a clip's details, plus each mark's own time from the start."""
    # an unfinished file can't say how long it is: OBS's last word, or a play noted just after it
    length = length or max(0.0, max([d["seconds"], *(k["t"] for k in d["kills"]), *d["deaths"]]) - begin)
    eats = [round(t - begin, 2) for t in d.get("eats", []) if begin <= t <= begin + length + 0.5]
    marks = [{"t": round(k["t"] - begin, 2), "t_from_end": round(min(0.0, k["t"] - begin - length), 3),
              "hs": bool(k.get("hs")), "hero": k.get("hero") or "Unknown",
              **{x: True for x in ("env", "ult") if k.get(x)}, **({"bot": k["bot"]} if k.get("bot") else {})}
             for k in d["kills"] if begin <= k["t"] <= begin + length + 0.5]
    heroes = [{"t": round(max(0.0, h["t"] - begin), 2), "hero": h["hero"]}
              for i, h in enumerate(d["heroes"])
              if h["t"] <= begin + length and (i + 1 == len(d["heroes"]) or d["heroes"][i + 1]["t"] > begin)]
    played = Counter()
    for h, after in zip(heroes, [*heroes[1:], {"t": length}]):
        played[h["hero"]] += max(0.0, after["t"] - h["t"])
    most = Counter(m["hero"] for m in marks if m["hero"] != "Unknown") or played
    return {"kind": KIND, "file": video.name, "label": "Recording", "manual": True,
            "hero": most.most_common(1)[0][0] if most else "Unknown",
            "kills": len(marks), "headshots": sum(m["hs"] for m in marks),
            "env_kills": sum("env" in m for m in marks), "ult_kills": sum("ult" in m for m in marks),
            "markers": marks, "heroes": heroes, **({"eats": eats, "ult_eats": len(eats)} if eats else {}),
            "deaths": [round(t - begin, 2) for t in d["deaths"] if begin <= t <= begin + length + 0.5],
            "clips": [[round(max(0.0, a - begin), 2), round(b - begin, 2)] for a, b in d.get("clips", [])
                      if b > begin and a < begin + length],
            "duration": round(length, 2),
            "captured_at": datetime.fromtimestamp(d["started"] + begin).isoformat(timespec="seconds")}


def _describe(waiting: Path, wait: bool) -> list[Path]:
    """Notes -> a details file beside the recording. If the recording can't be found or isn't finished, the
    notes stay for next time. Returns the videos that got one."""
    from .recorder import _wait_until_stable, read_sidecar, write_sidecar
    if wait:  # OBS answers before it has finished the file
        d = _read(waiting)
        for name in (d.get("last"), d.get("file")):
            if name and Path(name).exists():
                _wait_until_stable(Path(name), 60)
                break
    with _writing:
        d = _read(waiting)
        if not d:
            return []
        parts = _parts(d)
        if not parts:
            if time.time() - d["seen"] > GIVE_UP_DAYS * 86400:
                waiting.unlink(missing_ok=True)
            return []
        if not wait and any(abs(time.time() - p.stat().st_mtime) < 3 for p, _, _ in parts):
            return []
        done = []
        for video, begin, length in parts:
            old = read_sidecar(video)
            if old and old.get("kind") != KIND:
                log.warning("%s already has details from something else", video.name)
                continue
            write_sidecar(video, _details(d, video, begin, length))
            _remember(video.parent)
            done.append(video)
        waiting.unlink(missing_ok=True)
        return done


def _folders() -> list[str]:
    return list(_read(_dir() / "folders.json").get("folders", []))


def _remember(folder: Path) -> None:
    from .recorder import on_disk
    known = on_disk(_dir() / "folders.json").get("folders", [])
    if str(folder) not in known:
        _write(_dir() / "folders.json", {"folders": [*known, str(folder)]})


# ---- for the pages --------------------------------------------------------
def list_recordings() -> list:
    """Your full recordings as store.ClipItem, newest first, from every folder OBS has used. Reads the disk and
    may finish details left over from a crash, so call it off the UI thread."""
    from .store import ClipItem
    for waiting in sorted(_dir().glob("wait-*.json")):
        try:
            _describe(waiting, wait=False)
        except Exception as e:  # noqa: BLE001
            log.warning("recording details: %s", e)
    out = []
    for folder in _folders():
        for side in Path(folder).glob("*.json"):
            meta = _read(side)
            if meta.get("kind") != KIND:
                continue
            video = _now_called(side.with_name(meta.get("file") or side.with_suffix(".mp4").name))
            if video:
                out.append(ClipItem(video, meta))
    return sorted(out, key=lambda r: r.when, reverse=True)


@dataclass
class Moment:
    """A piece of a recording worth a clip. start and end: what to cut, in seconds from the recording's start."""
    start: float
    end: float
    hero: str
    req: ClipRequest  # the same thing the live rules make: kills, headshots, label, reason, marks

    @property
    def kills(self) -> int:
        return self.req.kills

    @property
    def headshots(self) -> int:
        return self.req.headshots

    @property
    def label(self) -> str:
        return self.req.label


def _kills(rec) -> list[tuple[Kill, str]]:
    return sorted(((Kill(float(m["t"]), bool(m.get("hs")), bool(m.get("env")), bool(m.get("ult")),
                         str(m.get("bot") or "")),
                    m.get("hero") or "Unknown") for m in rec.meta.get("markers") or [] if "t" in m),
                  key=lambda k: k[0].t)


def _eats(rec) -> list[float]:
    return sorted(float(t) for t in rec.meta.get("eats") or [])


def _hero_at(rec, t: float) -> str:
    return next((h["hero"] for h in reversed(rec.meta.get("heroes") or []) if h["t"] <= t), "Unknown")


def _moment(rec, req: ClipRequest, hero: str, settings: dict) -> Moment:
    p, length = profile_for(hero, settings), rec.meta.get("duration") or req.end + 60
    start, end = min([req.start, *req.eats]), max([req.end, *req.eats])
    return Moment(max(0.0, start - p.before), min(length, end + p.after), hero, req)


def best_moments(rec, settings: dict, limit: int = 10) -> list[Moment]:
    """The plays your clip rules would have saved, best first. Uses the rules as they are set now, so a recording
    made with other rules can be looked at again."""
    from .engine import next_clip
    combo = ComboTracker({**settings["combo"],
                          "headshot_link_seconds": settings["detection"]["headshot_link_seconds"]})
    extra, kills, out = ProfileWatcher(settings), _kills(rec), []
    settle = max(40.0, settings["combo"]["max_combo_seconds"] + 10)  # by then every rule has made up its mind
    eats = _eats(rec) if settings.get("profiles", {}).get("eat") else []
    plays = sorted([k.t for k, _ in kills] + eats)
    i, t, hero = 0, 0.0, "Unknown"
    while plays and t < plays[-1] + settle:
        coming = min([*(k.t for k, _ in kills[i:i + 1]), *eats[:1]], default=None)
        if not combo.active and not combo.recent and not extra.kills and not extra.eats:  # nothing left to decide
            if coming is None:
                break
            t = max(t, coming)
        while eats and eats[0] <= t:
            extra.add_eat(eats.pop(0))
        while i < len(kills) and kills[i][0].t <= t:
            k, hero = kills[i]
            combo.add_elim(k.t)
            live = combo.add_kill(k.t)
            live.headshot, live.env, live.ult, live.bot = k.headshot, k.env, k.ult, k.bot
            extra.add_kill(live)
            i += 1
        req = next_clip(combo, extra, hero, t)
        if req:
            who = Counter(h for k, h in kills if req.start <= k.t <= req.end and h != "Unknown")
            hers = who.most_common(1)[0][0] if who else _hero_at(rec, req.eats[0]) if req.eats else "Unknown"
            out.append(_moment(rec, req, hers, settings))
        coming = min([*(k.t for k, _ in kills[i:i + 1]), *eats[:1]], default=None)
        t = min(t + 0.1, coming) if coming is not None else t + 0.1
    return sorted(out, key=lambda m: (-m.kills, -m.req.score, -m.req.env_kills - m.req.ult_kills - len(m.req.eats),
                                      m.start))[:limit]


def already_clip(rec, moment: Moment) -> bool:
    """Is this play in a clip already: one saved while you played, or one cut from the recording?"""
    return any(a - 0.5 <= moment.req.start and moment.req.end <= b + 0.5 for a, b in rec.meta.get("clips") or [])


def _note_clip(rec, moment: Moment) -> None:
    """Remember that this piece has been made into a clip."""
    from .recorder import on_disk
    span = [round(moment.start, 2), round(moment.end, 2)]
    side = rec.path.with_suffix(".json")
    try:
        meta = on_disk(side)
        if meta.get("kind") == KIND:  # else it has another name than its details: only for now, then
            _write(side, {**meta, "clips": [*(meta.get("clips") or []), span]})
    except OSError as e:
        log.warning("%s: %s", side.name, e)
    rec.meta["clips"] = [*(rec.meta.get("clips") or []), span]


def moment_between(rec, start: float, end: float) -> Moment:
    """A piece you picked yourself on the timeline."""
    start, end = max(0.0, min(start, end)), max(start, end)
    inside = [(k, h) for k, h in _kills(rec) if start <= k.t <= end]
    who = Counter(h for _, h in inside if h != "Unknown")
    ks = [k for k, _ in inside]
    req = ClipRequest(start, end, len(ks), sum(k.headshot for k in ks), 0.0, manual=True,
                      marks=[(k.t, k.headshot) for k in ks], env_kills=sum(k.env for k in ks),
                      ult_kills=sum(k.ult for k in ks), eats=[t for t in _eats(rec) if start <= t <= end],
                      bots=all_bots(ks))
    return Moment(start, end, who.most_common(1)[0][0] if who else rec.hero, req)


def cut_moment(rec, moment: Moment, settings: dict, progress: Optional[Callable[[float], None]] = None) -> Path:
    """Copy a moment into a new clip in Review, with its marks. Blocking: use Cutter from the app. The recording
    itself isn't touched. Raises editing.EditError or OSError."""
    from . import editing
    from .recorder import AUDIO_TRACKS, _about, format_name, write_sidecar
    from .store import free_path, move_file
    video = _now_called(rec.path)
    if not video:
        raise editing.EditError("This recording isn't there any more.")
    review = Path(settings["recorder"]["review_dir"])
    making = review / ".making"  # not in Review's list until it's finished
    making.mkdir(parents=True, exist_ok=True)
    for old in making.glob("*.mp4"):  # CLUTCH was closed halfway through one
        if time.time() - old.stat().st_mtime > 3600:
            old.unlink(missing_ok=True)
    tmp = making / f"{time.time_ns()}.mp4"
    try:
        begin = _cut(video, tmp, moment.start, moment.end, progress)
        about = _about(tmp, tracks=True)
        length = about.get("duration")
        if not length:
            raise editing.EditError("This part of the recording can't be read.")
        try:
            when = datetime.fromisoformat(rec.meta["captured_at"])
        except (KeyError, TypeError, ValueError):
            when = datetime.now()
        when += timedelta(seconds=moment.start)
        meta = {**moment.req.to_dict(), "hero": moment.hero or "Unknown",
                "markers": [{"t_from_end": round(min(0.0, t - begin - length), 3), "hs": bool(hs)}
                            for t, hs in moment.req.marks if t >= begin],
                "captured_at": when.isoformat(timespec="seconds"), **about,
                "from_recording": {"file": video.name, "start": round(begin, 2), "end": round(begin + length, 2)}}
        if not settings["recorder"].get("split_audio", True):
            meta.pop("audio_tracks", None)
        dst = free_path(review, format_name(settings["recorder"]["filename"], moment.req, moment.hero, when), ".mp4")
        side = write_sidecar(dst, meta)  # details first: Review must not see the clip without them
        try:
            move_file(tmp, dst)
        except OSError:
            side.unlink(missing_ok=True)
            raise
        return dst
    finally:
        tmp.unlink(missing_ok=True)
        try:
            making.rmdir()
        except OSError:
            pass


def _cut(src: Path, dst: Path, start: float, end: float, progress) -> float:
    """Returns where in src the clip really begins. Copying costs next to nothing and begins a little early;
    it only encodes when the file can't be copied, such as one OBS never finished."""
    from . import editing
    try:
        begin = editing.export_trim_instant(src, dst, start, end, progress, all_tracks=True)
        if start - begin <= 10:
            return begin
    except editing.Cancelled:
        raise
    except editing.EditError as e:
        log.info("can't copy from %s (%s): encoding", src.name, e)
    editing._run(["-ss", f"{start:.3f}", "-i", str(src), "-t", f"{end - start:.3f}", "-map", "0:v:0", "-map", "0:a?",
                  *editing._x264(18), "-c:a", "aac", "-b:a", "160k", str(dst)], end - start, progress)
    return start


class Cutter:
    """Cuts moments one at a time in the background, below normal priority. Waits while a game is in front, and
    gives way (then starts that one again) if you go back to it. Emits, from its own thread:
        "cutting" {recording, moment, held}   it's being made, or (held) waits until you leave the game
        "cut" {recording, moment, path, error}   the new clip, or why there is none"""

    WAIT = 5.0  # seconds between looks at whether you're still playing; only while something is waiting

    def __init__(self, settings: dict, emit: Optional[Emit] = None):
        self.s = settings
        self.emit = emit or (lambda kind, data: None)
        self._jobs: list[tuple] = []
        self._lock = threading.Lock()
        self._busy = False
        self._cancel = threading.Event()

    def add(self, rec, moment: Moment) -> bool:
        """False if exactly this one is already waiting."""
        with self._lock:
            if any(r.path == rec.path and (m.start, m.end) == (moment.start, moment.end) for r, m in self._jobs):
                return False
            self._jobs.append((rec, moment))
            if not self._busy:
                self._busy = True
                self._cancel.clear()
                threading.Thread(target=self._work, name="clipper-cut", daemon=True).start()
        return True

    @property
    def waiting(self) -> int:
        """How many are still to do, the one being made included."""
        return len(self._jobs)

    def cancel(self) -> None:
        with self._lock:
            self._jobs.clear()
            self._cancel.set()

    def playing(self) -> bool:
        from .winutil import foreground_process_name
        return foreground_process_name().lower() in {p.lower() for p in self.s["general"]["process_names"]}

    def _step(self, _done: float) -> None:
        from .editing import Cancelled
        if self._cancel.is_set() or self.playing():
            raise Cancelled()

    def _work(self) -> None:
        from .editing import Cancelled
        told = None
        while True:
            with self._lock:
                self._cancel.clear()
                if not self._jobs:
                    self._busy = False
                    return
                job = self._jobs[0]
            about, held = {"recording": str(job[0].path), "moment": job[1]}, self.playing()
            if told != (job[1], held):  # say it once, not every few seconds
                told = (job[1], held)
                self.emit("cutting", {**about, "held": held})
            if held:
                self._cancel.wait(self.WAIT)
                continue
            path = error = ""
            try:
                path = str(cut_moment(*job, self.s, self._step))
            except Cancelled:
                continue  # dropped, or you went back to the game: the list says which
            except Exception as e:  # noqa: BLE001
                error = str(e)
                log.warning("cutting from %s: %s", job[0].path.name, e)
            with self._lock:
                if job in self._jobs:
                    self._jobs.remove(job)
            if path:
                _note_clip(*job)
            self.emit("cut", {**about, "path": path, "error": error})
