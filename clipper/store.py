"""Clip files on disk: review inbox -> keep (Saved/<Hero>/) or discard (Recycle Bin)."""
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


class ClipStore:
    def __init__(self, settings: dict):
        self.update(settings)

    def update(self, settings: dict) -> None:
        self.review_dir = Path(settings["recorder"]["review_dir"])
        self.save_dir = Path(settings["recorder"]["save_dir"])
        self.review_dir.mkdir(parents=True, exist_ok=True)
        self.save_dir.mkdir(parents=True, exist_ok=True)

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
        hero = hero or "Unknown"
        folder = self.save_dir / safe_name(hero)
        folder.mkdir(parents=True, exist_ok=True)
        stem = safe_name(title) if title.strip() else item.path.stem
        dst, n = folder / f"{stem}{item.path.suffix}", 1
        while dst.exists():
            dst = folder / f"{stem} ({n}){item.path.suffix}"
            n += 1
        move_file(item.path, dst)
        old_side = item.path.with_suffix(".json")
        if old_side.exists():
            if "montages" in (tag := read_sidecar(item.path)):  # may have been tagged since it was loaded
                item.meta["montages"] = tag["montages"]
            old_side.unlink()
        meta = {**item.meta, "hero": hero, "kept_at": datetime.now().isoformat(timespec="seconds")}
        if title.strip():
            meta["title"] = title.strip()
        write_sidecar(dst, meta)
        return dst

    def swap_in_trim(self, kept: Path, trimmed: Path, full_dur: float, start: float, end: float) -> Path:
        """Replace a just-kept clip with its trimmed version. The untrimmed original goes to the
        Recycle Bin (so it can be restored), and kill markers are shifted to the new end."""
        from send2trash import send2trash
        meta = read_sidecar(kept)
        new = kept.with_suffix(".mp4")
        send2trash(str(kept))
        shutil.move(str(trimmed), str(new))
        shift, length = full_dur - end, end - start
        meta["markers"] = [{**m, "t_from_end": round(m["t_from_end"] + shift, 3)}
                           for m in meta.get("markers", []) if -length <= m["t_from_end"] + shift <= 0]
        meta["trimmed"] = True
        thumb_path(new).unlink(missing_ok=True)  # made again from the shorter clip
        write_sidecar(new, meta)
        return new

    def rename(self, item: ClipItem, title: str) -> Path:
        """Give a clip a new name, on screen and on disk."""
        title = title.strip()
        old, stem = item.path, safe_name(title).rstrip(". ") or item.path.stem
        dst, n = old.with_name(f"{stem}{old.suffix}"), 1
        while dst.exists() and dst.name.lower() != old.name.lower():  # another clip has that name
            dst = old.with_name(f"{stem} ({n}){old.suffix}")
            n += 1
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

    def discard(self, item: ClipItem) -> bool:
        """Clip to the Recycle Bin. A clip that's already gone is fine; returns whether it was there."""
        from send2trash import send2trash
        was_there = item.path.exists()
        for p in (item.path, item.path.with_suffix(".json"), thumb_path(item.path)):
            if not p.exists():
                continue
            try:
                send2trash(str(p))
            except OSError:
                if p.exists():  # really couldn't delete it; otherwise someone else just did
                    raise
        return was_there

    def hero_counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for it in self.saved_clips():
            out[it.hero] = out.get(it.hero, 0) + 1
        return out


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
        cap = cv2.VideoCapture(str(video))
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
