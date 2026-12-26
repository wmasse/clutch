"""Clip files on disk: review inbox -> keep (Saved/<Hero>/) or bin (restorable, then the Recycle Bin)."""
from __future__ import annotations

import errno
import hashlib
import os
import json
import shutil
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from .detect import safe_name
from .recorder import read_sidecar, write_sidecar
from .settings import DATA_DIR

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
                "TeamWipe": "TEAM WIPE", "Manual": "MANUAL CLIP"}.get(lbl, (lbl or self.path.stem).upper())

    @property
    def montages(self) -> list[str]:
        """Names of the montages this clip was used in."""
        return self.meta.get("montages") or []

    @property
    def when(self) -> datetime:
        try:
            return datetime.fromisoformat(self.meta["captured_at"])
        except (KeyError, ValueError):
            return datetime.fromtimestamp(self.path.stat().st_mtime)


def _videos(folder: Path, recursive: bool = False) -> list[Path]:
    if not folder.exists():
        return []
    it = folder.rglob("*") if recursive else folder.glob("*")
    return [p for p in it if p.suffix.lower() in VIDEO_EXT and p.is_file()]


def move_file(src: Path, dst: Path) -> None:
    """Move, or fail leaving only the original. shutil.move copies a file that's in use and then can't
    delete it, so every retry would leave one more duplicate."""
    try:
        os.rename(src, dst)
        return
    except OSError as e:
        if getattr(e, "winerror", None) != 17 and e.errno != errno.EXDEV:  # 17: another drive
            raise
    try:
        shutil.copy2(src, dst)
        src.unlink()
    except OSError:
        if src.exists():
            dst.unlink(missing_ok=True)
        raise


def free_path(folder: Path, stem: str, suffix: str, mine: Optional[Path] = None) -> Path:
    """A name no other clip has. Clips are told apart by name without the file type, because that's what
    their details file is called too. `mine`: the clip being renamed, whose own name is fine."""
    def taken(p: Path) -> bool:
        if mine and p.stem.lower() == mine.stem.lower() and p.parent == mine.parent:
            return False
        return any(p.with_name(f"{p.name[:-len(suffix)]}{x}").exists() for x in (*VIDEO_EXT, suffix, ".json"))
    dst, n = folder / f"{stem}{suffix}", 1
    while taken(dst):
        dst = folder / f"{stem} ({n}){suffix}"
        n += 1
    return dst


def folder_problem(folder: Path) -> str:
    """'' if clips can go in this folder (made if needed), else what's wrong with it."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        return ""
    except OSError as e:
        return f"Can't use the clip folder {folder}: {e.strerror or e}. Choose another one in Settings."


def _drop(side: Path) -> None:
    try:
        side.unlink(missing_ok=True)
    except OSError:
        pass  # held by another program for a moment; free_path won't let a new clip inherit it


def _move_thumb(old: Path, new: Path) -> None:
    try:
        os.replace(thumb_path(old), thumb_path(new))
    except OSError:
        pass  # made again when needed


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

    def update(self, settings: dict) -> None:
        self.review_dir = Path(settings["recorder"]["review_dir"])
        self.save_dir = Path(settings["recorder"]["save_dir"])
        self.bin_dir = self.review_dir.parent / "Recently deleted"
        self.problem = folder_problem(self.review_dir) or folder_problem(self.save_dir)

    def review_clips(self) -> list[ClipItem]:
        items = [ClipItem(p, read_sidecar(p)) for p in _videos(self.review_dir)]
        return sorted(items, key=lambda c: c.path.stat().st_mtime, reverse=True)

    def saved_clips(self) -> list[ClipItem]:
        items = [ClipItem(p, read_sidecar(p)) for p in _videos(self.save_dir, recursive=True)]
        for it in items:  # folder name is the source of truth for the hero
            if it.path.parent != self.save_dir:
                it.meta.setdefault("hero", it.path.parent.name)
        return sorted(items, key=lambda c: c.path.stat().st_mtime, reverse=True)

    def keep(self, item: ClipItem, hero: str, title: str = "") -> Path:
        self._free(item.path)
        hero = hero or "Unknown"
        folder = self.save_dir / safe_name(hero)
        folder.mkdir(parents=True, exist_ok=True)
        stem = safe_name(title) if title.strip() else item.path.stem
        dst = free_path(folder, stem, item.path.suffix)
        if "montages" in (tag := read_sidecar(item.path)):  # may have been tagged since it was loaded
            item.meta["montages"] = tag["montages"]
        move_file(item.path, dst)
        meta = {**item.meta, "hero": hero, "kept_at": datetime.now().isoformat(timespec="seconds")}
        if title.strip():
            meta["title"] = title.strip()
        write_sidecar(dst, meta)
        _drop(item.path.with_suffix(".json"))  # only once the details are safe in their new place
        _move_thumb(item.path, dst)
        return dst

    def swap_in_trim(self, kept: Path, trimmed: Path, full_dur: float, start: float, end: float) -> Path:
        """Replace a just-kept clip with its trimmed version. The untrimmed original goes to Recently
        deleted, and kill markers are shifted to the new end. If anything fails the original stays."""
        self._free(kept)
        meta = read_sidecar(kept)
        new = kept if kept.suffix.lower() == ".mp4" else free_path(kept.parent, kept.stem, ".mp4", kept)
        ready = kept.with_name(f"{kept.stem}.trimming")  # not a video name, so no list picks it up
        shutil.move(str(trimmed), str(ready))            # may cross drives: do the slow part first
        try:
            binned = self._bin(ClipItem(kept, meta), "trimmed")
        except OSError:
            ready.unlink(missing_ok=True)
            raise
        try:
            os.rename(ready, new)
        except OSError:
            self.restore(binned)
            ready.unlink(missing_ok=True)
            raise
        shift, length = full_dur - end, end - start
        meta["markers"] = [{**m, "t_from_end": round(m["t_from_end"] + shift, 3)}
                           for m in meta.get("markers", []) if -length <= m["t_from_end"] + shift <= 0]
        meta["trimmed"] = True
        thumb_path(new).unlink(missing_ok=True)  # made again from the shorter clip
        write_sidecar(new, meta)
        return new

    def rename(self, item: ClipItem, title: str) -> Path:
        """Give a clip a new name, on screen and on disk."""
        self._free(item.path)
        title = title.strip()
        old, stem = item.path, safe_name(title).rstrip(". ") or item.path.stem
        dst = free_path(old.parent, stem, old.suffix, old)
        if dst.name != old.name:
            os.rename(old, dst)
            for src, new in ((old.with_suffix(".json"), dst.with_suffix(".json")), (thumb_path(old), thumb_path(dst))):
                try:
                    os.replace(src, new)
                except OSError:
                    pass  # the details are written again below, and a thumbnail is remade when needed
        item.meta["title"] = title
        write_sidecar(dst, item.meta)
        return dst

    def retag(self, item: ClipItem, hero: str) -> Path:
        """Move an already-saved clip to another hero folder."""
        if hero == item.hero:
            return item.path
        return self.keep(item, hero, item.meta.get("title", ""))

    # ---- deleting, and getting clips back --------------------------------
    def _bin(self, item: ClipItem, reason: str) -> ClipItem:
        """Move a clip and its details to Recently deleted. The video goes first: it's what matters."""
        self._free(item.path)
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        dst = free_path(self.bin_dir, item.path.stem, item.path.suffix)
        meta = {**item.meta, **read_sidecar(item.path)}
        meta["binned"] = {"at": datetime.now().isoformat(timespec="seconds"), "from": str(item.path), "reason": reason}
        move_file(item.path, dst)
        write_sidecar(dst, meta)
        _drop(item.path.with_suffix(".json"))
        _move_thumb(item.path, dst)
        return ClipItem(dst, meta)

    def discard(self, item: ClipItem) -> Optional[ClipItem]:
        """Clip to Recently deleted; returns it there. None if it was already gone, which is fine."""
        try:
            return self._bin(item, "deleted")
        except FileNotFoundError:
            if item.path.exists():
                raise
            return None

    def binned_clips(self) -> list[ClipItem]:
        items = [ClipItem(p, read_sidecar(p)) for p in _videos(self.bin_dir)]
        return sorted(items, key=binned_at, reverse=True)

    def restore(self, item: ClipItem) -> Path:
        """Put a binned clip back where it was. Never replaces a clip that has taken its name."""
        info = item.meta.get("binned") or {}
        want = Path(info["from"]) if info.get("from") else self.review_dir / item.path.name
        if want.parent != self.review_dir and self.save_dir not in want.parents:
            want = self.review_dir / want.name  # the folders were changed since
        want.parent.mkdir(parents=True, exist_ok=True)
        stem = f"{want.stem} (full)" if info.get("reason") == "trimmed" and want.exists() else want.stem
        dst = free_path(want.parent, stem, item.path.suffix)
        move_file(item.path, dst)
        meta = {k: v for k, v in {**item.meta, **read_sidecar(item.path)}.items() if k != "binned"}
        write_sidecar(dst, meta)
        _drop(item.path.with_suffix(".json"))
        _move_thumb(item.path, dst)
        return dst

    def purge_binned(self, days: float) -> int:
        """Clips binned more than `days` ago go to the Windows Recycle Bin. Never deleted for good here."""
        from send2trash import send2trash
        done = 0
        for it in self.binned_clips():
            if (datetime.now() - binned_at(it)).total_seconds() < days * 86400:
                continue
            for p in (it.path, it.path.with_suffix(".json")):
                try:
                    if p.exists():
                        send2trash(str(p))
                except OSError:
                    break  # in use: next time
            else:
                thumb_path(it.path).unlink(missing_ok=True)
                done += 1
        return done

    def hero_counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for it in self.saved_clips():
            out[it.hero] = out.get(it.hero, 0) + 1
        return out


def binned_at(item: ClipItem) -> datetime:
    try:
        return datetime.fromisoformat(item.meta["binned"]["at"])
    except (KeyError, TypeError, ValueError):
        return datetime.fromtimestamp(item.path.stat().st_ctime)


def thumb_path(video: Path) -> Path:
    h = hashlib.sha1(str(video).lower().encode()).hexdigest()[:16]
    return THUMBS / f"{h}.jpg"


def make_thumb_async(video: Path, done: Callable[[str, str], None]) -> None:
    """Grab a frame ~60% in (usually the action) and cache it as a jpg; done(video, thumb) on finish."""
    tp = thumb_path(video)
    if tp.exists():
        done(str(video), str(tp))
        return

    def work():
        import cv2
        THUMBS.mkdir(parents=True, exist_ok=True)
        cap = cv2.VideoCapture(str(video), cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, 1])  # it may use every core
        try:
            n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            if n > 0:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(n * 0.6))
            ok, frame = cap.read()
        finally:
            cap.release()
        if ok and frame is not None:
            h, w = frame.shape[:2]
            frame = cv2.resize(frame, (320, max(1, int(320 * h / w))), interpolation=cv2.INTER_AREA)
            cv2.imwrite(str(tp), frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
            done(str(video), str(tp))

    threading.Thread(target=work, daemon=True).start()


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
    import time
    cutoff = time.time() - days * 86400
    return [c for c in store.review_clips() if c.path.stat().st_mtime < cutoff]
