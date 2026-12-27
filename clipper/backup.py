"""A small daily backup of what CLUTCH knows: clip details, stats, learned heroes and settings. Never the videos,
and never a password or sign-in: only the files named here go in, and secrets are taken out of the settings.

One zip a day in data/backups, the last 14 are kept. Nothing here touches the window, so call it from a worker.
"""
from __future__ import annotations

import io
import json
import os
import re
import threading
import time
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import settings as S
from . import store
from .stats import combine, tidy

KEEP = 14
KEEP_BEFORE = 3                     # the ones made just before a restore that overwrites
PICTURES_MAX = 6 * 1024 ** 2        # together; a hero snapshot is about 0.1 MB
ENTRY_MAX = 64 * 1024 ** 2          # nothing we ever write is near this, unpacked
PARTS = ("settings", "stats", "heroes", "clips")
SECRET = re.compile(r"pass(word|wd|phrase)|secret|token|credential|oauth|api_?key|client_?id|private_?key|webhook|cookie",
                    re.I)
NAME = re.compile(r"clutch-(before-restore-)?(\d{4}-\d\d-\d\d)_\d{6}( \d+)?\.zip")
PICTURE = re.compile(r"(heroes|templates|names)/[^/\\:]+\.png|player_name\.png")
_NOT_FILLED = {"binned", "kept_at", "restored_at", "trimmed"}  # about where a clip was then, not what's in it
_busy = threading.Lock()            # one backup or restore at a time


class BackupError(Exception):
    """In words for on the screen."""


class _Stopped(Exception):
    """A game started: leave it for later."""


@dataclass
class Backup:
    path: Path
    made_at: datetime
    size: int
    clips: int = 0
    heroes: int = 0
    before_restore: bool = False    # made by CLUTCH just before a restore that overwrote things


@dataclass
class Restored:
    clips: int = 0                  # clips that got details back
    clips_kept: int = 0             # already had them: nothing changed
    clips_missing: int = 0          # the video isn't there (any more)
    clips_changed: int = 0          # a different video has that name now: left alone
    clips_offline: int = 0          # on a drive that isn't connected: restore again when it is
    heroes: int = 0                 # pictures of heroes and calibration that came back
    settings: bool = False
    stats: bool = False
    need_obs_password: bool = False  # backups don't have it: ask for it again
    problems: list[str] = field(default_factory=list)


def folder() -> Path:
    return Path(S.DATA_DIR) / "backups"


def game_running(settings: dict) -> bool:
    from .winutil import process_running
    return any(process_running(n) for n in settings.get("general", {}).get("process_names") or [])


def scrub(v):
    """The same, without anything that could sign someone in."""
    if isinstance(v, dict):
        return {k: scrub(x) for k, x in v.items() if not SECRET.search(str(k))}
    return [scrub(x) for x in v] if isinstance(v, list) else v


# =============================================================================== making one
def due(today: Optional[date] = None) -> bool:
    """Whether there's no backup from today yet. Only looks at file names."""
    day = (today or date.today()).isoformat()
    return not any(m and not m[1] and m[2] == day for m in map(NAME.fullmatch, _names()))


def start_daily(settings: dict, busy: Optional[Callable[[], bool]] = None,
                done: Optional[Callable[[Optional[Path], str], None]] = None) -> bool:
    """Make today's backup on a background thread, if there isn't one and no game runs. Returns at once, True
    if it started. `busy` says whether to hold off (default: the game is running) and is asked again on the way.
    done(path, problem) is called ON THAT THREAD: (None, "") means a game started, so call again later."""
    if _busy.locked():
        return False
    settings = json.loads(json.dumps(settings))  # yours may change meanwhile

    def work():
        path, problem = None, ""
        try:
            if due() and not (busy or (lambda: game_running(settings)))():
                path = make(settings, busy or (lambda: game_running(settings)))
        except Exception as e:  # noqa: BLE001 - a failed backup must never disturb anything else
            problem = str(e)
        if done:
            done(path, problem)
    threading.Thread(target=work, name="clutch-backup", daemon=True).start()
    return True


def make(settings: dict, busy: Callable[[], bool] = lambda: False, _before: bool = False) -> Optional[Path]:
    """Make a backup now. None if busy() said to stop. Raises BackupError. Slow with many clips: not on the UI
    thread. Call Stats.flush() before, or the last seconds aren't in it."""
    with _busy:
        return _make(settings, busy, _before)


def _make(settings: dict, busy: Callable[[], bool], before: bool) -> Optional[Path]:
    try:
        last = next((c for c in map(_load_quietly, _paths()) if c), None)
        data = _collect(settings, last, busy)
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for name, b in data.items():
                z.writestr(name, b)
        if busy():
            return None
        stem = f"clutch-{'before-restore-' if before else ''}{datetime.now():%Y-%m-%d_%H%M%S}"
        path, n = folder() / f"{stem}.zip", 2
        while path.exists():
            path, n = folder() / f"{stem} {n}.zip", n + 1
        S.write_bytes(path, raw.getvalue(), new=True)
        _load(path)  # it can really be read back, before an older one goes
    except _Stopped:
        return None
    except (OSError, ValueError, zipfile.BadZipFile) as e:
        raise BackupError(f"Couldn't make a backup: {getattr(e, 'strerror', None) or e}") from e
    _prune()
    return path


def _collect(settings: dict, last: Optional[dict], busy: Callable[[], bool]) -> dict[str, bytes]:
    """What goes in the zip. What can't be read today comes from the last backup, so a drive that's away for a month
    or a damaged file doesn't push the last good copy out."""
    last, data, notes, had_password = last or {}, {}, [], False
    for name, path in (("settings.json", S.SETTINGS_PATH), ("stats.json", Path(S.DATA_DIR) / "stats.json"),
                       ("calibration.json", S.CALIBRATION_PATH)):
        try:
            d = S.read_json(path)
            if name == "settings.json":
                had_password = bool((d.get("recorder") or {}).get("obs_password"))
            data[name] = _dump(scrub(d) if name != "stats.json" else tidy(d)[0])
        except (OSError, S.Damaged, AttributeError):
            if name in last:
                data[name] = _dump(last[name])
                notes.append(f"{name} from an earlier backup")
                had_password = had_password or (name == "settings.json" and last["manifest.json"].get("had_password", False))
    settings_ok = "settings.json" in data and "settings.json from an earlier backup" not in notes

    room = PICTURES_MAX
    for rel, path in _pictures():
        try:
            if path.stat().st_size > room:
                notes.append(f"{rel} left out: too big")
                continue
            data[rel] = path.read_bytes()
            room -= len(data[rel])
        except OSError:
            if rel in last:
                data[rel] = last[rel]
    if not any(n.startswith("heroes/") for n in data):
        data.update({n: b for n, b in last.items() if n.startswith("heroes/")})

    clips, lost = _clips(settings, busy)
    have = {(c["in"], c["file"].lower()) for c in clips}
    gone = {r for r, d in _roots(settings).items()  # no drive, or suddenly nothing at all in Review or Saved
            if not store.drive_there(d) or r != "bin" and not any(c["in"] == r for c in clips)}
    for c in last.get("clips.json", {}).get("clips", []):
        key = (c["in"], c["file"].lower())
        if key not in have and (not settings_ok or c["in"] in gone or key in lost):
            clips.append(c)
    data["clips.json"] = _dump({"clips": clips})
    data["manifest.json"] = _dump({"version": 1, "made_at": datetime.now().isoformat(timespec="seconds"),
                                   "clips": len(clips), "heroes": sum(n.startswith("heroes/") for n in data),
                                   "had_password": had_password, "notes": notes})
    return data


def _dump(v) -> bytes:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "surrogatepass")


def _pictures() -> Iterable[tuple[str, Path]]:
    d = Path(S.DATA_DIR)
    yield "player_name.png", d / "player_name.png"
    for sub in ("templates", "heroes", "names"):
        for p in sorted((d / sub).glob("*.png")):
            yield f"{sub}/{p.name}", p


def _roots(settings: dict) -> dict[str, Path]:
    """Where clips are. Recently deleted and Review come first: Saved can be the folder around them."""
    review, saved, binned = store.ClipStore.folders(settings)
    return {"bin": binned, "review": review, "saved": saved}


def _walk(settings: dict) -> Iterable[tuple[str, Path, Path]]:
    seen: set[Path] = set()
    for name, root in _roots(settings).items():
        for p in store._videos(root, recursive=name == "saved"):
            if p not in seen:
                seen.add(p)
                yield name, root, p


def _clips(settings: dict, busy: Callable[[], bool]) -> tuple[list[dict], set]:
    """Every clip's details, and which clips have none that can be read now."""
    out, lost = [], set()
    for i, (name, root, p) in enumerate(_walk(settings)):
        if i % 50 == 49:
            if busy():
                raise _Stopped
            time.sleep(0.01)  # let the window have its turn
        rel = p.relative_to(root).as_posix()
        try:
            meta = S.read_json(p.with_suffix(".json"))
            out.append({"in": name, "file": rel, "size": p.stat().st_size, "meta": scrub(meta)})
        except (OSError, S.Damaged):
            lost.add((name, rel.lower()))
    return out, lost


def _names() -> list[str]:
    try:
        return [p.name for p in folder().iterdir()]
    except OSError:
        return []


def _paths(before: bool = False) -> list[Path]:
    """Newest first."""
    found = [(m[2] + n[-10:], n) for n in _names() if (m := NAME.fullmatch(n)) and bool(m[1]) == before]
    return [folder() / n for _, n in sorted(found, key=lambda f: f[1], reverse=True)]


def _prune() -> None:
    for p in _paths()[KEEP:] + _paths(True)[KEEP_BEFORE:]:
        try:
            p.unlink()
        except OSError:
            pass  # next time


# =============================================================================== looking and putting back
def backups() -> list[Backup]:
    """The backups that can be read, newest first. Reads each one: not on the UI thread."""
    out = []
    for before in (False, True):
        for p in _paths(before):
            try:
                with zipfile.ZipFile(p) as z:
                    m = json.loads(z.read("manifest.json"))
                out.append(Backup(p, datetime.fromisoformat(m["made_at"]), p.stat().st_size, int(m["clips"]),
                                  int(m["heroes"]), before))
            except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile):
                continue
    return sorted(out, key=lambda b: b.made_at, reverse=True)


def _load(path: Path) -> dict:
    """Everything in a backup, checked. Raises BackupError."""
    try:
        with zipfile.ZipFile(path) as z:
            out: dict = {}
            for info in z.infolist():
                if info.file_size > ENTRY_MAX:
                    raise ValueError("too big")
                if PICTURE.fullmatch(info.filename):
                    out[info.filename] = z.read(info)
                elif info.filename in ("manifest.json", "settings.json", "stats.json", "calibration.json", "clips.json"):
                    out[info.filename] = json.loads(z.read(info))
                    if not isinstance(out[info.filename], dict):
                        raise ValueError(info.filename)
        clips = out["clips.json"]["clips"]
        if out["manifest.json"]["version"] != 1:
            raise BackupError("This backup was made by a newer CLUTCH. Update CLUTCH first.")
        for c in clips:
            rel = Path(c["file"])
            if (c["in"] not in ("review", "saved", "bin") or not isinstance(c["meta"], dict) or rel.is_absolute()
                    or rel.drive or ".." in rel.parts or not isinstance(c["size"], int)):
                raise ValueError("clips.json")
        return out
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, NotImplementedError, RuntimeError) as e:
        raise BackupError(f"{Path(path).name} is damaged or isn't a CLUTCH backup.") from e


def _load_quietly(path: Path) -> Optional[dict]:
    try:
        return _load(path)
    except BackupError:
        return None


def restore(path: Path, settings: dict, overwrite: bool = False, parts: Iterable[str] = PARTS,
            progress: Callable[[float], None] = lambda f: None) -> Restored:
    """Put back what a backup has. By default only what's missing or damaged now; anything you have stays as it is.
    With overwrite=True the backup wins, after a backup of how things are now ("before restore").
    Videos are never touched. Not on the UI thread. Raises BackupError, before anything was changed.

    Before: win.stats.flush(). After: win.stats.reload(), then win.apply_settings()."""
    with _busy:
        data, parts, out = _load(path), set(parts), Restored()
        if overwrite and not _make(settings, lambda: False, True):
            raise BackupError("Couldn't make a backup of how things are now, so nothing was restored.")
        if "settings" in parts:
            settings = _attempt(out, "settings", lambda: _restore_settings(data, settings, overwrite, out)) or settings
        if "stats" in parts:
            _attempt(out, "stats", lambda: _restore_stats(data, overwrite, out))
        if "heroes" in parts:
            for name, b in data.items():
                if PICTURE.fullmatch(name):
                    _attempt(out, name, lambda n=name, b=b: _restore_picture(n, b, overwrite, out))
            _attempt(out, "calibration", lambda: _restore_calibration(data, overwrite, out))
        if "clips" in parts:
            _restore_clips(data["clips.json"]["clips"], settings, overwrite, out, progress)
        progress(1.0)
        return out


def _attempt(out: Restored, what: str, fn):
    try:
        return fn()
    except OSError as e:
        out.problems.append(f"{what}: {e.strerror or e}")


def _state(path: Path) -> tuple[str, dict]:
    """"" fine, "missing" or "damaged" (then it's set aside), and what's in it. OSError if it can't be read now."""
    try:
        return "", S.read_json(path)
    except FileNotFoundError:
        return "missing", {}
    except S.Damaged:
        S.set_aside(path)
        return "damaged", {}


def _restore_settings(data: dict, now: dict, overwrite: bool, out: Restored) -> Optional[dict]:
    if "settings.json" not in data:
        return None
    state, mine = _state(S.SETTINGS_PATH)
    if not state and not overwrite:
        return None
    new = scrub(data["settings.json"])
    password = next((p for d in (mine, now) if isinstance(d.get("recorder"), dict)
                     and (p := d["recorder"].get("obs_password"))), "")
    if password:  # the one on this PC stays
        new.setdefault("recorder", {})["obs_password"] = password
    S.write_json(S.SETTINGS_PATH, new)
    out.settings = True
    out.need_obs_password = bool(data["manifest.json"].get("had_password")) and not password
    return S.load_settings()


def _restore_stats(data: dict, overwrite: bool, out: Restored) -> None:
    if "stats.json" not in data:
        return
    path = Path(S.DATA_DIR) / "stats.json"
    state, mine = _state(path)
    old = tidy(data["stats.json"])[0]
    new = old if overwrite or state else combine(mine, old, max)  # never a lower number than you have now
    if new != mine:
        S.write_json(path, new, indent=1)
        out.stats = True


def _restore_picture(name: str, b: bytes, overwrite: bool, out: Restored) -> None:
    path = Path(S.DATA_DIR) / name
    have = path.exists() and path.stat().st_size > 0
    if have and (not overwrite or path.read_bytes() == b):
        return
    S.write_bytes(path, b)
    out.heroes += 1


def _restore_calibration(data: dict, overwrite: bool, out: Restored) -> None:
    if "calibration.json" in data:
        state, mine = _state(S.CALIBRATION_PATH)
        if state or overwrite and mine != data["calibration.json"]:
            S.write_json(S.CALIBRATION_PATH, data["calibration.json"])
            out.heroes += 1


def _restore_clips(clips: list[dict], settings: dict, overwrite: bool, out: Restored,
                   progress: Callable[[float], None]) -> None:
    roots = _roots(settings)
    here = [(name, p) for name, _, p in _walk(settings)]
    at = {(name, p.relative_to(roots[name]).as_posix().lower()): p for name, p in here}
    by_name: dict[str, list[Path]] = {}
    for _, p in here:
        by_name.setdefault(p.name.lower(), []).append(p)
    taken = {p for c in clips if (p := at.get((c["in"], c["file"].lower())))}
    for i, c in enumerate(clips):
        if i % 50 == 0:
            progress(i / len(clips))
        p = at.get((c["in"], c["file"].lower()))
        if p is None:  # moved since, for instance to another hero
            same = [q for q in by_name.get(Path(c["file"]).name.lower(), []) if q not in taken]
            p = same[0] if len(same) == 1 else None
        if p is None:
            if store.drive_there(roots[c["in"]]):
                out.clips_missing += 1
            else:
                out.clips_offline += 1
            continue
        _attempt(out, p.name, lambda: _restore_clip(p, c, p.parent == roots["bin"], overwrite, out))


def _restore_clip(p: Path, c: dict, in_bin: bool, overwrite: bool, out: Restored) -> None:
    if p.stat().st_size != c["size"]:  # trimmed since, or another clip with the same name
        out.clips_changed += 1
        return
    old, side = scrub(c["meta"]), p.with_suffix(".json")
    state, mine = _state(side)
    if not in_bin:
        old.pop("binned", None)
    elif state and isinstance(old.get("binned"), dict):  # its days in Recently deleted start again
        old["binned"] = {**old["binned"], "at": datetime.now().isoformat(timespec="seconds")}
    if state:
        new = old
    elif overwrite:  # which montages it's in and whether it's deleted are about now
        new = {**old, **{k: mine[k] for k in ("binned", "montages") if k in mine}}
    else:
        new = {**{k: v for k, v in old.items() if k not in _NOT_FILLED}, **mine}
    if new == mine:
        out.clips_kept += 1
        return
    S.write_json(side, new)
    out.clips += 1
