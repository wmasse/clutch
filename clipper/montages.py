"""Your finished montages: finding them, moving them between folders, renaming and deleting them.

A montage is a folder with its video, thumbnails and texts in it. A folder of montages is a real folder on disk, so
Windows shows the same thing CLUTCH does and there is no list to lose:

    Videos\\Montages\\<montage>                in no folder
    Videos\\Montages\\<folder>\\<montage>
    <any other place you moved one to>\\<montage>

No Qt in here."""
from __future__ import annotations

import errno
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

MUSIC = "Music"                         # the songs live beside the montages
LEFT_BY_MAKER = ("plan.json", "kills.jpg")  # what the montage maker writes before there's a video
NAME_LENGTH = 60
BUSY = "It's open in another program. Close it there, then try again."


class Refused(Exception):
    """It can't be done, in words for the person who asked. Nothing has changed."""


@dataclass(frozen=True)
class Montage:
    path: Path       # its own folder
    place: Path      # the folder that is in
    video: Path
    thumb: Optional[Path]
    seconds: float   # 0 = not known
    size: int        # everything in it
    when: float      # when the video was made

    @property
    def name(self) -> str:
        return self.path.name


def video_in(d: Path) -> Optional[Path]:
    """The montage's video, if this folder is a finished montage. A folder that only happens to have a video in it
    isn't one: people keep all sorts of things beside their montages."""
    main = d / f"{d.name} (1080p60).mp4"
    if main.is_file():
        return main
    found = sorted(d.glob("*(1080p60).mp4"))  # renamed in Windows
    return found[0] if found else None


def _subfolders(d: Path) -> list[Path]:
    try:
        return [Path(e.path) for e in os.scandir(d) if e.is_dir(follow_symlinks=False) and not e.name.startswith((".", "~"))]
    except OSError:
        return []


def _read(d: Path, video: Path) -> Optional[Montage]:
    try:
        files = [(e.name, e.stat()) for e in os.scandir(d) if e.is_file()]
        when = video.stat().st_mtime
    except OSError:  # moved or deleted while we looked
        return None
    seconds = 0.0
    try:
        seconds = float(json.loads((d / "plan.json").read_text(encoding="utf-8")).get("seconds") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    thumbs = sorted(n for n, _ in files if n.lower().startswith("thumbnail") and n.lower().endswith((".jpg", ".png")))
    return Montage(d, d.parent, video, d / thumbs[0] if thumbs else None, seconds, sum(s.st_size for _, s in files), when)


def find(place: Path, busy: str = "") -> list[Montage]:
    """The montages right inside a folder. busy: the one being made now, which isn't finished."""
    out = []
    for d in _subfolders(place):
        if d.name != busy and (video := video_in(d)) and (m := _read(d, video)):
            out.append(m)
    return out


def folders(root: Path, busy: str = "") -> list[Path]:
    """Your folders, by name: everything beside the montages that isn't one, the music, or what a montage that failed
    left behind."""
    return sorted((d for d in _subfolders(root)
                   if d.name.lower() != MUSIC.lower() and d.name != busy and not video_in(d)
                   and not any((d / f).exists() for f in LEFT_BY_MAKER)), key=lambda d: d.name.casefold())


def taken(root: Path, name: str, places: Iterable[Path] = ()) -> bool:
    """Is there a folder or a finished montage with this name anywhere? Clips remember the montages they are in by
    name, so two may not share one."""
    if name.lower() == MUSIC.lower() or video_in(root / name):
        return True
    mine = folders(root)
    return any(d.name.lower() == name.lower() for d in mine) or any(video_in(d / name) for d in [*mine, *places])


# =============================================================================== changing things
def _why(e: OSError) -> str:
    if isinstance(e, PermissionError):
        return BUSY
    if e.errno == errno.ENOSPC or getattr(e, "winerror", 0) == 112:
        return "There isn't enough room on that drive."
    return e.strerror or str(e)


def _listing(d: Path) -> dict[str, int]:
    return {str(p.relative_to(d)): p.stat().st_size for p in d.rglob("*") if p.is_file()}


def move(src: Path, place: Path) -> Path:
    """Put a montage in another folder, also on another drive. It's either moved whole or still where it was."""
    dst = place / src.name
    if place == src.parent:
        return src
    if place == src or src in place.parents:
        raise Refused("A montage can't go inside itself.")
    if not src.is_dir():
        raise Refused("It isn't there any more.")
    if not place.is_dir():
        raise Refused(f"The folder {place.name or place} can't be reached.")
    if video_in(place):
        raise Refused(f"{place.name} is a montage, not a folder.")
    if dst.exists():
        raise Refused(f"There is already something called {src.name} in {place.name or place}.")
    try:
        os.rename(src, dst)
        return dst
    except OSError as e:
        if e.errno != errno.EXDEV and getattr(e, "winerror", 0) != 17:
            raise Refused(_why(e)) from e
    return _across(src, dst)


def _across(src: Path, dst: Path) -> Path:
    """To another drive: copy, compare, and only then let go of the first one."""
    part = dst.with_name(f"~{dst.name}.part")
    aside = src.with_name(f"~{src.name}.moved")
    try:
        os.rename(src, aside)  # nothing may be using it, or half of it would stay behind later
        os.rename(aside, src)
        shutil.rmtree(part, ignore_errors=True)  # from a copy that was cut off
        shutil.copytree(src, part)
        if _listing(part) != _listing(src):
            raise OSError("the copy isn't complete")
        os.rename(part, dst)
    except (OSError, shutil.Error) as e:
        shutil.rmtree(part, ignore_errors=True)
        raise Refused(_why(e) if isinstance(e, OSError) and not isinstance(e, shutil.Error) else
                      "It couldn't be copied there.") from e
    shutil.rmtree(src, ignore_errors=True)  # the whole copy is safe by now
    return dst


def check_name(root: Path, name: str, old: Optional[Path] = None) -> str:
    """A folder name as it can be used, or Refused with what's wrong with it."""
    name = " ".join(name.split())
    if not name:
        raise Refused("Give it a name.")
    if len(name) > NAME_LENGTH:
        raise Refused(f"That's too long: {NAME_LENGTH} characters at most.")
    if bad := next((c for c in name if c in '<>:"/\\|?*' or ord(c) < 32), ""):
        raise Refused(f"Windows doesn't allow {bad} in a name.")
    if name[-1] == "." or name[0] in ".~":
        raise Refused("A name can't start with . or ~, or end with a dot.")
    if name.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"{d}{n}" for d in ("COM", "LPT") for n in range(1, 10))}:
        raise Refused("Windows keeps that name for itself. Choose another.")
    if name.lower() == MUSIC.lower():
        raise Refused("Your songs are in the Music folder. Choose another name.")
    there = root / name
    if there.exists() and not (old and there.name.lower() == old.name.lower()):
        raise Refused(f"There is already a montage called {name}." if video_in(there) else
                      f"There is already a folder called {name}.")
    return name


def renamed(p, old: Path, new: Path) -> str:
    """Where a file of a montage is now that the montage is `new` instead of `old`."""
    p = Path(p)
    if not p.is_relative_to(old):
        return str(p)
    inside = p.relative_to(old)
    if inside.name.startswith(f"{old.name} ("):  # 92 (1080p60).mp4, 92 (phone).mp4
        inside = inside.with_name(new.name + inside.name[len(old.name):])
    return str(new / inside)


def rename(d: Path, name: str) -> Path:
    """Give a montage another name: its folder, and the videos in it that are called after it. All of it, or nothing."""
    new, done = d.with_name(name), []
    if not d.is_dir():
        raise Refused("It isn't there any more.")
    try:
        os.rename(d, new)
        done.append((d, new))
        for f in sorted(new.iterdir()):
            to = Path(renamed(d / f.name, d, new))
            if to != f and f.is_file():
                os.rename(f, to)
                done.append((f, to))
    except OSError as e:
        for was, now in reversed(done):
            try:
                os.rename(now, was)
            except OSError:
                pass  # the montage still works: any video in it that ends in (1080p60).mp4 is found
        raise Refused(_why(e)) from e
    return new


def delete(d: Path, room: int) -> None:
    """To the Windows Recycle Bin, whole. room: the most that one takes on this drive (store.recycle_room)."""
    from send2trash import send2trash
    if not d.is_dir():
        raise Refused("It isn't there any more.")
    aside = d.with_name(f"~{d.name}.moved")
    try:
        if sum(_listing(d).values()) >= room:
            raise Refused("It doesn't fit in this drive's Recycle Bin, so it would be gone for good. You can delete it in Windows.")
        os.rename(d, aside)  # nothing may be using it, or half of it would stay behind
        os.rename(aside, d)
        send2trash(str(d))
    except OSError as e:
        raise Refused(_why(e)) from e
    if d.exists():
        raise Refused("Windows didn't take it.")


def new_folder(root: Path, name: str) -> Path:
    d = root / check_name(root, name)
    try:
        d.mkdir(parents=True)
    except OSError as e:
        raise Refused(_why(e)) from e
    return d


def rename_folder(root: Path, d: Path, name: str) -> Path:
    new = root / check_name(root, name, d)
    try:
        os.rename(d, new)
    except OSError as e:
        raise Refused(_why(e)) from e
    return new


def remove_folder(root: Path, d: Path) -> int:
    """Take a folder away. Its montages go back beside the others; returns how many did. Nothing is ever deleted: if
    there's anything else in it, it stays."""
    inside = find(d)
    others = [p.name for p in d.iterdir() if p not in {m.path for m in inside} and p.name.lower() != "desktop.ini"]
    if others:
        raise Refused(f"There are other things in it too, like {others[0]}. Take those out in Windows first.")
    if clash := next((m.name for m in inside if (root / m.name).exists()), ""):
        raise Refused(f"There is already something called {clash} outside it.")
    for m in inside:
        move(m.path, root)
    try:
        (d / "desktop.ini").unlink(missing_ok=True)
        d.rmdir()
    except OSError as e:
        raise Refused(_why(e)) from e
    return len(inside)
