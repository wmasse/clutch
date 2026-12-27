"""Clip files on disk: review inbox -> keep (Saved/<Hero>/) or bin (restorable, then the Recycle Bin)."""
from __future__ import annotations

import errno
import hashlib
import os
import shutil
import sys
import time
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from .detect import safe_name
from .recorder import read_sidecar
from .settings import DATA_DIR, Damaged, read_json, set_aside, write_json
from .winutil import background

VIDEO_EXT = {".mp4", ".mkv", ".mov", ".flv", ".webm"}
THUMBS = DATA_DIR / "thumbs"


@dataclass
class ClipItem:
    path: Path
    meta: dict

    @property
    def hero(self) -> str:
        return self.meta.get("hero") or "Unknown"

    @property
    def title(self) -> str:
        if self.meta.get("title"):
            return self.meta["title"]
        lbl = self.meta.get("label")
        return {"Double": "DOUBLE KILL", "Triple": "TRIPLE KILL", "Quad": "QUAD KILL", "Penta": "PENTA KILL",
                "TeamWipe": "TEAM WIPE", "Manual": "MANUAL CLIP", "UltEat": "ATE AN ULTIMATE"}.get(lbl, (lbl or self.path.stem).upper())

    @property
    def montages(self) -> list[str]:
        """Names of the montages this clip was used in."""
        return self.meta.get("montages") or []

    @property
    def when(self) -> datetime:
        try:
            return datetime.fromisoformat(self.meta["captured_at"])
        except (KeyError, TypeError, ValueError):
            return datetime.fromtimestamp(_mtime(self.path))


def _videos(folder: Path, recursive: bool = False) -> list[Path]:
    out = []
    try:
        for p in folder.rglob("*") if recursive else folder.glob("*"):
            if p.suffix.lower() in VIDEO_EXT and p.is_file():
                out.append(p)
    except OSError:
        pass  # the drive went away meanwhile: what was found so far
    return out


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0  # it went away while the list was being made


def _age(p: Path) -> float:
    """Seconds since anything happened to this file."""
    s = p.stat()
    return time.time() - max(s.st_mtime, s.st_ctime)


def move_file(src: Path, dst: Path, quietly: bool = False) -> None:
    """Move, or fail leaving only the original. shutil.move copies a file that's in use and then can't
    delete it, so every retry would leave one more duplicate. quietly: you may be playing, so a copy to another
    drive lets the game use the disk first."""
    try:
        os.rename(src, dst)
        return
    except OSError as e:
        if getattr(e, "winerror", None) != 17 and e.errno != errno.EXDEV:  # 17: another drive
            raise
    part = dst.with_name(f"{dst.name}.moving")  # not a video name: half a copy never looks like a clip
    try:
        with background() if quietly else nullcontext():
            shutil.copy2(src, part)
            with open(part, "rb+") as f:
                os.fsync(f.fileno())  # really on the other drive before the original goes
        if part.stat().st_size != src.stat().st_size:
            raise OSError(errno.EIO, "The copy isn't complete", str(dst))
        os.rename(part, dst)
    except OSError:
        _drop(part)
        raise
    try:
        src.unlink()
    except OSError:
        if src.exists():
            dst.unlink(missing_ok=True)
        raise


# ---- names -----------------------------------------------------------------------------
RESERVED = {"con", "prn", "aux", "nul", "conin$", "conout$", *(f"{d}{n}" for d in ("com", "lpt") for n in "0123456789¹²³")}


def fit_name(stem: str, folder: Path) -> str:
    """A name Windows takes in this folder: no device names, no dot or space at the end, not too long."""
    room = max(12, min(120, 238 - len(str(folder))))  # 260 for the whole path, less the file type and " (12)"
    stem = stem[:room].rstrip(". ") or "Clip"
    head, dot, rest = stem.partition(".")
    return f"{head.rstrip()}_{dot}{rest}" if head.strip().lower() in RESERVED else stem


def free_path(folder: Path, stem: str, suffix: str, mine: Optional[Path] = None) -> Path:
    """A name no other clip has. Clips are told apart by name without the file type, because that's what
    their details file is called too. `mine`: the clip being renamed, whose own name is fine unless another
    video has it as well: then it gets one of its own."""
    if mine and _shared(mine):
        mine = None
    def taken(p: Path) -> bool:
        if mine and p.stem.lower() == mine.stem.lower() and p.parent == mine.parent:
            return False
        return any(p.with_name(f"{p.name[:-len(suffix)]}{x}").exists() for x in (*VIDEO_EXT, suffix, ".json"))
    stem = fit_name(stem, folder)
    dst, n = folder / f"{stem}{suffix}", 1
    while taken(dst):
        dst = folder / f"{stem} ({n}){suffix}"
        n += 1
    return dst


# ---- drives ----------------------------------------------------------------------------
def drive_there(path: Path) -> bool:
    try:
        return not path.anchor or os.path.exists(path.anchor)
    except OSError:
        return False


class DriveAway(OSError):
    """The clip isn't gone: the drive it's on isn't connected."""

    def __init__(self, path: Path):
        super().__init__(errno.ENODEV, "Drive not connected", str(path))
        self.drive = path.drive or path.anchor

    def __str__(self) -> str:
        return f"Drive {self.drive} isn't connected. Connect it and try again."


def recycle_room(path: Path) -> int:
    """The biggest file, in bytes, that Windows puts in the Recycle Bin from this drive. 0: it would delete it for
    good (USB sticks, network drives, or the bin turned off)."""
    if sys.platform != "win32":
        return 1 << 62
    import ctypes
    import winreg
    k = ctypes.windll.kernel32
    if k.GetDriveTypeW(path.anchor) != 3:  # DRIVE_FIXED
        return 0
    name = ctypes.create_unicode_buffer(64)
    if not k.GetVolumeNameForVolumeMountPointW(path.anchor, name, 64):
        return 0
    key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume" + "\\" + name.value[10:].strip("\\")
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as h:
            if winreg.QueryValueEx(h, "NukeOnDelete")[0]:
                return 0
            return int(winreg.QueryValueEx(h, "MaxCapacity")[0]) << 20
    except (OSError, ValueError, TypeError):
        return 1 << 62  # never changed on this drive: Windows uses its own defaults


def folder_problem(folder: Path) -> str:
    """'' if clips can go in this folder (made if needed), else what's wrong with it."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        return ""
    except OSError as e:
        return f"Can't use the clip folder {folder}: {e.strerror or e}. Choose another one in Settings."


def _drop(side: Path) -> None:
    for wait in (0.02, 0.1, None):
        try:
            side.unlink(missing_ok=True)
            return
        except OSError:  # held by another program for a moment; free_path won't let a new clip inherit it
            if wait:
                time.sleep(wait)


def _move_thumb(old: Path, new: Path) -> None:
    try:
        os.replace(thumb_path(old), thumb_path(new))
    except OSError:
        pass  # made again when needed


def details(path: Path, known: dict) -> dict:
    """A clip's details. What's on disk beats `known`, the copy in memory: the hero scan and the montage maker
    write there while a list is open. OSError if they can't be read now: writing would lose them."""
    side = path.with_suffix(".json")
    try:
        return {**known, **read_json(side)}
    except FileNotFoundError:
        return dict(known)
    except Damaged:
        set_aside(side, move=True)
        return dict(known)


def _shared(path: Path) -> bool:
    """Does another video have the same name but for its file type? Then the details file is that one's too.
    CLUTCH doesn't make such pairs any more, but older versions and people can."""
    return any(x != path.suffix.lower() and path.with_suffix(x).exists() for x in VIDEO_EXT)


def hero_known(meta: dict) -> dict:
    """The hero is settled: found, or chosen by you, Unknown included. Says so instead of leaving it out, or an
    older copy of the details (in memory, in a backup) would bring the mark back."""
    return {**meta, "hero_unsure": False} if meta.get("hero_unsure") else meta


def _relocate(src: Path, dst: Path, meta: dict, anyway: bool = False) -> None:
    """Move a clip and its details. The details go first, so whenever this is interrupted they're next to the
    video. `anyway`: with no room for new details, move the clip with the ones it has. Details that are another
    video's too stay where they are, and this clip gets a copy."""
    shared = _shared(src)
    old, new = src.with_suffix(".json"), dst.with_suffix(".json")
    if src.parent == dst.parent and src.stem.lower() == dst.stem.lower():  # the same details file
        if src.name != dst.name:
            os.rename(src, dst)
            if old.exists():
                os.rename(old, new)
            _move_thumb(src, dst)
        write_json(new, meta)
        return
    try:
        write_json(new, meta, new=True)
        wrote = True
    except FileExistsError:
        raise
    except OSError:
        if not anyway or shared:
            raise
        wrote = False
    try:
        move_file(src, dst)
    except OSError:
        if wrote:
            _drop(new)
        raise
    if wrote:
        if not shared:
            _drop(old)
    else:
        try:
            os.rename(old, new)
        except OSError:
            pass  # none, or on another drive: it stays where it was
    _move_thumb(src, dst)


class InUse(OSError):
    """The clip is being read by a montage that's still being made."""

    def __str__(self) -> str:
        return "This clip is in the montage being made right now. Try again when it's done."


class ClipStore:
    def __init__(self, settings: dict):
        self.in_montage: set[Path] = set()  # clips that must stay where they are for now
        self.problem = ""                   # why the clip folders can't be used, if they can't
        self.update(settings)

    def _free(self, path: Path) -> None:
        if path in self.in_montage:
            raise InUse()
        if not drive_there(path):
            raise DriveAway(path)

    @staticmethod
    def folders(settings: dict) -> tuple[Path, Path, Path]:
        """Review, Saved and Recently deleted."""
        review = Path(settings["recorder"]["review_dir"])
        return review, Path(settings["recorder"]["save_dir"]), review.parent / "Recently deleted"

    def update(self, settings: dict) -> None:
        self.review_dir, self.save_dir, self.bin_dir = self.folders(settings)
        problems = [folder_problem(d) for d in (self.review_dir, self.save_dir)]  # makes both if it can
        self.problem = self.offline() or problems[0] or problems[1]

    def offline(self) -> str:
        """'' or, in words, that a clip drive isn't connected now. Its clips aren't gone, only out of sight."""
        away = {d.drive or d.anchor for d in (self.review_dir, self.save_dir) if not drive_there(d)}
        return (f"Drive {' and '.join(sorted(away))} isn't connected, so the clips on it aren't shown. They'll be back "
                "when you connect it.") if away else ""

    @staticmethod
    def _items(videos: list[Path]) -> list[ClipItem]:
        out = []
        for p in videos:
            meta = read_sidecar(p)
            out.append(ClipItem(p, meta if isinstance(meta, dict) else {}))
        return sorted(out, key=lambda c: _mtime(c.path), reverse=True)

    def review_clips(self) -> list[ClipItem]:
        return self._items(_videos(self.review_dir))

    def saved_clips(self) -> list[ClipItem]:
        # the other two folders can be inside this one, and their clips aren't saved clips
        inside = [d for d in (self.review_dir, self.bin_dir) if self.save_dir in d.parents]
        items = self._items([p for p in _videos(self.save_dir, recursive=True)
                             if not any(d in p.parents for d in inside)])
        for it in items:  # folder name is the source of truth for the hero
            if it.path.parent != self.save_dir:
                it.meta.setdefault("hero", it.path.parent.name)
        return items

    # ---- whose clip it is ------------------------------------------------
    def unsure(self, item: ClipItem) -> bool:
        """May the hero scan name this clip? Not if you've said who it is. Clips from before there was a mark for
        that count as unsure in Review, but in the Library they stay as they are."""
        return item.hero == "Unknown" and bool(item.meta.get("hero_unsure", item.path.parent == self.review_dir))

    def unsure_clips(self, kept: bool) -> list[ClipItem]:
        """Clips in Review, and with `kept` in the Library too, whose hero nobody knows yet."""
        clips = self.review_clips() + (self._items(_videos(self.save_dir / "Unknown")) if kept else [])
        return [c for c in clips if self.unsure(c)]

    def file_hero(self, path: Path, hero: str) -> Optional[Path]:
        """The hero scan found out who it is: name a clip in Review, or move one you kept to its hero's folder.
        Returns where it is now; None if it's gone, or you've settled its hero meanwhile."""
        try:
            with open(path, "rb"):  # Windows doesn't let it be moved meanwhile
                item = ClipItem(path, details(path, {}))
                if not self.unsure(item):
                    return None
                if path.parent == self.review_dir:
                    write_json(path.with_suffix(".json"), hero_known({**item.meta, "hero": hero}))
                    return path
            return self.keep(item, hero, item.meta.get("title", ""))
        except FileNotFoundError:
            if path.exists():
                raise
            self._free(path)  # its drive may have gone just now
            return None

    def keep(self, item: ClipItem, hero: str, title: str = "", chosen: bool = False) -> Path:
        """`chosen`: you picked this hero yourself. Any hero but Unknown settles it anyway."""
        self._free(item.path)
        old = details(item.path, item.meta)
        if (hero or "Unknown") == "Unknown" and not chosen:
            hero = old.get("hero") or "Unknown"  # the hero scan may have found out just now
        chosen = chosen or hero != "Unknown"
        folder = self.save_dir / fit_name(safe_name(hero), self.save_dir)
        folder.mkdir(parents=True, exist_ok=True)
        stem = safe_name(title) if title.strip() else item.path.stem
        dst = free_path(folder, stem, item.path.suffix, item.path)
        meta = {**old, "hero": hero,
                "kept_at": datetime.now().isoformat(timespec="seconds")}
        if title.strip():
            meta["title"] = title.strip()
        _relocate(item.path, dst, hero_known(meta) if chosen else meta)
        return dst

    def swap_in_trim(self, kept: Path, trimmed: Path, full_dur: float, start: float, end: float) -> Path:
        """Replace a just-kept clip with its trimmed version. The untrimmed original goes to Recently
        deleted, and kill markers are shifted to the new end. If anything fails the original stays."""
        self._free(kept)
        meta = details(kept, {})
        new = (kept if kept.suffix.lower() == ".mp4" and not _shared(kept)
               else free_path(kept.parent, kept.stem, ".mp4", kept))
        ready = new.with_suffix(".trimming")             # not a video name, so no list picks it up
        shutil.move(str(trimmed), str(ready))            # may cross drives: do the slow part first
        try:
            binned = self._bin(ClipItem(kept, meta), "trimmed")
        except OSError:
            ready.unlink(missing_ok=True)
            raise
        shift, length = full_dur - end, end - start
        meta["markers"] = [{**m, "t_from_end": round(m["t_from_end"] + shift, 3)}
                           for m in meta.get("markers", []) if -length <= m["t_from_end"] + shift <= 0]
        meta["trimmed"], meta["duration"] = True, round(length, 2)
        try:
            write_json(new.with_suffix(".json"), meta)  # first: recover() can finish the rest after a crash
            os.rename(ready, new)
        except OSError:
            _drop(new.with_suffix(".json"))
            self.restore(binned)
            _drop(ready)
            raise
        thumb_path(new).unlink(missing_ok=True)  # made again from the shorter clip
        return new

    def rename(self, item: ClipItem, title: str) -> Path:
        """Give a clip a new name, on screen and on disk."""
        self._free(item.path)
        title = title.strip()
        old, stem = item.path, safe_name(title).rstrip(". ") or item.path.stem
        dst = free_path(old.parent, stem, old.suffix, old)
        meta = {**details(old, item.meta), "title": title}
        _relocate(old, dst, meta)
        item.meta.update(meta)
        return dst

    def retag(self, item: ClipItem, hero: str) -> Path:
        """Move an already-saved clip to another hero folder."""
        if hero == item.hero:
            if self.unsure(item):  # you say it's Unknown
                self._free(item.path)
                write_json(item.path.with_suffix(".json"), hero_known(details(item.path, item.meta)))
            return item.path
        return self.keep(item, hero, item.meta.get("title", ""), chosen=True)

    # ---- deleting, and getting clips back --------------------------------
    def _bin(self, item: ClipItem, reason: str) -> ClipItem:
        """Move a clip and its details to Recently deleted."""
        self._free(item.path)
        if not drive_there(self.bin_dir):
            raise DriveAway(self.bin_dir)
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        dst = free_path(self.bin_dir, item.path.stem, item.path.suffix)
        meta = details(item.path, item.meta)
        meta["binned"] = {"at": datetime.now().isoformat(timespec="seconds"), "from": str(item.path), "reason": reason}
        _relocate(item.path, dst, meta, anyway=True)
        return ClipItem(dst, meta)

    def discard(self, item: ClipItem) -> Optional[ClipItem]:
        """Clip to Recently deleted; returns it there. None if it was already gone, which is fine. A clip on a
        drive that isn't connected isn't gone: DriveAway."""
        try:
            return self._bin(item, "deleted")
        except FileNotFoundError:
            if item.path.exists():
                raise
            self._free(item.path)  # the drive may have gone just now
            return None

    def binned_clips(self) -> list[ClipItem]:
        return sorted(self._items(_videos(self.bin_dir)), key=binned_at, reverse=True)

    def restore(self, item: ClipItem) -> Path:
        """Put a binned clip back where it was. Never replaces a clip that has taken its name."""
        self._free(item.path)
        meta = details(item.path, item.meta)
        info = meta.pop("binned", None) or item.meta.get("binned")
        info = info if isinstance(info, dict) else {}
        want = Path(info["from"]) if isinstance(info.get("from"), str) else self.review_dir / item.path.name
        if want.parent != self.review_dir and self.save_dir not in want.parents:
            want = self.review_dir / want.name  # the folders were changed since
        if not drive_there(want):
            raise DriveAway(want)
        want.parent.mkdir(parents=True, exist_ok=True)
        stem = f"{want.stem} (full)" if info.get("reason") == "trimmed" and want.exists() else want.stem
        dst = free_path(want.parent, stem, item.path.suffix)
        if time.time() - _mtime(item.path) > 86400:  # or the clean-up of old review clips takes it again
            meta["restored_at"] = datetime.now().isoformat(timespec="seconds")
        _relocate(item.path, dst, meta, anyway=True)
        return dst

    def purge_binned(self, days: float) -> int:
        """Clips binned more than `days` ago go to the Windows Recycle Bin. Never deleted for good here, and only
        clips CLUTCH put there: anything without the date it was deleted stays."""
        done = 0
        for it in self.binned_clips():
            at = _stamp(it)
            if at is None or (datetime.now() - at).total_seconds() < days * 86400 or it.path in self.in_montage:
                continue
            try:
                if not _recycle(it.path) or not (_shared(it.path) or _recycle(it.path.with_suffix(".json"))):
                    continue
            except OSError:
                continue  # in use: next time
            thumb_path(it.path).unlink(missing_ok=True)
            done += 1
        return done

    def recover(self) -> int:
        """Finish what a crash or power cut interrupted; returns how many clips that brought back. Call it at
        start-up, off the UI thread. Leaves anything younger than an hour alone: it may still be busy."""
        done = 0
        for folder in (self.review_dir, self.save_dir, self.bin_dir):
            try:
                left = [p for p in folder.rglob("*") if p.suffix in (".trimming", ".moving") and _age(p) > 3600]
            except OSError:
                continue
            for p in left:
                try:
                    if p.suffix == ".trimming" and not any(p.with_suffix(x).exists() for x in VIDEO_EXT):
                        os.rename(p, p.with_suffix(".mp4"))  # the original was already in Recently deleted
                        done += 1
                    else:
                        _recycle(p)  # an unfinished copy: the clip itself is still where it was
                except OSError:
                    pass
        return done

    def hero_counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for it in self.saved_clips():
            out[it.hero] = out.get(it.hero, 0) + 1
        return out


def _stamp(item: ClipItem) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(item.meta["binned"]["at"]).replace(tzinfo=None)
    except (KeyError, TypeError, ValueError):
        return None


def binned_at(item: ClipItem) -> datetime:
    """When it was deleted. Now, if that isn't known: such a clip stays until you do something with it."""
    return _stamp(item) or datetime.now()


def _recycle(p: Path) -> bool:
    """To the Windows Recycle Bin. False if this drive has none, and the file stays."""
    from send2trash import send2trash
    if p.exists():
        if p.stat().st_size >= recycle_room(p):
            return False
        send2trash(str(p))
    return True


def thumb_path(video: Path) -> Path:
    h = hashlib.sha1(str(video).lower().encode()).hexdigest()[:16]
    return THUMBS / f"{h}.jpg"


def folder_size(folder: Path) -> int:
    try:
        return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
    except OSError:
        return 0


def fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def old_review_clips(store: "ClipStore", days: int) -> list[ClipItem]:
    """Review clips you never got to, older than `days` (0 = never clean up)."""
    if days <= 0:
        return []
    def last(c: ClipItem) -> float:
        try:
            return max(_mtime(c.path), datetime.fromisoformat(c.meta["restored_at"]).timestamp())
        except (KeyError, TypeError, ValueError, OSError):
            return _mtime(c.path)
    now = time.time()
    return [c for c in store.review_clips() if 0 < last(c) < now - days * 86400]
