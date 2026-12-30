"""Screen-reading detection: template watchers, count-rise detection, hero fingerprinting."""
from __future__ import annotations

import logging
import subprocess
import sys
import time
import unicodedata
import zlib
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from .settings import write_bytes

log = logging.getLogger("clutch.detect")
_QUIET = 0x08004000 if sys.platform == "win32" else 0  # no console window, below-normal priority


class Interrupted(Exception):
    """A scan was told to stop before it was done."""


def _check(stop) -> None:
    if stop and stop():
        raise Interrupted()


ASSETS = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)) / "assets"
# What CLUTCH knows before you teach it anything. Only read; a picture of your own in the data folder comes first.
TAUGHT_HEROES = ASSETS / "taught" / "heroes"
TAUGHT_HEADSHOT, TAUGHT_HEADSHOT_H = ASSETS / "taught" / "headshot.png", 1080  # and the screen height it's from


def imread(path, flags=cv2.IMREAD_COLOR) -> Optional[np.ndarray]:
    """cv2.imread that works with accented paths on Windows (Lúcio, Torbjörn): cv2's own can't."""
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
    except OSError:
        return None
    return cv2.imdecode(data, flags) if data.size else None


def imwrite(path, img: np.ndarray, params=None) -> bool:
    """cv2.imwrite that works with accented paths on Windows, and never leaves half a picture behind."""
    ok, buf = cv2.imencode(Path(path).suffix or ".png", img, params or [])
    if ok:
        write_bytes(Path(path), buf.tobytes())
    return bool(ok)


def whole_png(path) -> bool:
    """False for a PNG that was cut short or damaged. cv2 opens many of those, with the rest left black."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return False
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return False
    at = 8
    while at + 12 <= len(data):
        n, kind = int.from_bytes(data[at:at + 4], "big"), data[at + 4:at + 8]
        if zlib.crc32(data[at + 4:at + 8 + n]) != int.from_bytes(data[at + 8 + n:at + 12 + n], "big"):
            return False
        if kind == b"IEND":
            return True
        at += 12 + n
    return False


def frac_to_px(region, w: int, h: int) -> tuple[int, int, int, int]:
    x1, y1, x2, y2 = region
    return int(x1 * w), int(y1 * h), max(int(x2 * w), int(x1 * w) + 1), max(int(y2 * h), int(y1 * h) + 1)


def crop(gray: np.ndarray, region) -> np.ndarray:
    h, w = gray.shape[:2]
    x1, y1, x2, y2 = frac_to_px(region, w, h)
    return gray[y1:y2, x1:x2]


@dataclass
class Match:
    x: int
    y: int
    score: float


class TemplateWatcher:
    """Finds every occurrence of a small template inside one screen region."""

    def __init__(self, name: str, template_path: Path, region, threshold: float, base_height: int):
        self.name = name
        self.region = region
        self.threshold = threshold
        tpl = imread(template_path, cv2.IMREAD_GRAYSCALE)
        if tpl is None:
            raise FileNotFoundError(f"Template for '{name}' not found: {template_path}")
        self.base_tpl = tpl
        self.base_height = base_height or 1080
        self._tpl = tpl
        self._scaled_for: Optional[int] = None
        self.last_best = 0.0

    def _prepare(self, screen_h: int) -> None:
        if self._scaled_for == screen_h:
            return
        s = screen_h / self.base_height
        if abs(s - 1.0) < 0.01:
            self._tpl = self.base_tpl
        else:
            th, tw = self.base_tpl.shape[:2]
            self._tpl = cv2.resize(self.base_tpl, (max(4, int(tw * s)), max(4, int(th * s))),
                                   interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
        self._scaled_for = screen_h

    def find(self, region_img: np.ndarray, screen_h: int) -> list[Match]:
        self._prepare(screen_h)
        th, tw = self._tpl.shape[:2]
        if region_img.shape[0] < th or region_img.shape[1] < tw:
            self.last_best = 0.0
            return []
        res = cv2.matchTemplate(region_img, self._tpl, cv2.TM_CCOEFF_NORMED)
        self.last_best = float(res.max()) if res.size else 0.0
        ys, xs = np.where(res >= self.threshold)
        if len(xs) == 0:
            return []
        cand = sorted(zip(res[ys, xs], xs, ys), reverse=True)
        kept: list[Match] = []
        for score, x, y in cand:  # greedy non-max suppression
            if all(abs(int(x) - m.x) > tw // 2 or abs(int(y) - m.y) > th // 2 for m in kept):
                kept.append(Match(int(x), int(y), float(score)))
            if len(kept) >= 12:
                break
        return kept


class KillBarCounter:
    """Counts Overwatch's kill banners (skull + name + score) that stack under the crosshair.

    A banner is recognised by its white skull icon sitting on crimson, in the strip where banners
    appear. Looking for red alone also counted red bots, enemy outlines and the glow behind "DOUBLE KILL".

    Overwatch can draw enemies in another colour and has colour-blind filters. So when skulls keep turning up
    that aren't on crimson, it goes by the white skull alone from then on (`other`), whatever is behind it.
    """

    # crimson banners sit at hue ~170 (OpenCV 0-180); orange effects are ~10, so they're excluded
    BASE_H = 720                 # working height: the skull template was taken from 720p frames
    TOP, BOTTOM = 0.66, 0.87     # where banners can appear (share of screen height)
    LEFT, RIGHT = 135, 12        # skull's left edge: this many 720p pixels left of the screen centre
    MIN_SCORE, MIN_RED = 0.79, 0.6
    # By the skull alone: 6,900 frames of real play had 2,601 at 0.83 or more, all banners, and nothing else over 0.75.
    MIN_SHAPE = 0.82
    LOOKS, SURE, SHARE = 90, 4, 0.12   # frames with a banner remembered, and how many aren't crimson before `other`

    def __init__(self, hue_lo: int = 155, hue_hi: int = 3, min_sat: int = 110, min_val: int = 80,
                 region=(0.36, 0.50, 0.64, 0.88)):
        self.hue_lo, self.hue_hi, self.min_sat, self.min_val = hue_lo, hue_hi, min_sat, min_val
        self.region = region
        self.last_best = 0.0
        self.skull = imread(ASSETS / "kill_skull.png", cv2.IMREAD_GRAYSCALE)
        if self.skull is None:
            raise FileNotFoundError("assets/kill_skull.png is missing: reinstall CLUTCH")
        self._bg = self.skull < 130  # the crimson part of the template
        self._crimson: deque[bool] = deque(maxlen=self.LOOKS)

    def mask(self, bgr: np.ndarray) -> np.ndarray:
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
        return ((h >= self.hue_lo) | (h <= self.hue_hi)) & (s >= self.min_sat) & (v >= self.min_val)

    @property
    def other(self) -> bool:
        """The banners aren't crimson for this player."""
        n = self._crimson.count(False)
        return n >= self.SURE and n > self.SHARE * len(self._crimson)

    def _find(self, picture: np.ndarray, least: float, red: Optional[np.ndarray] = None) -> list[Match]:
        th, tw = self.skull.shape
        res = cv2.matchTemplate(picture, self.skull, cv2.TM_CCOEFF_NORMED)
        res[~np.isfinite(res)] = 0.0
        out: list[Match] = []
        while len(out) < 8:
            _, score, _, (x, y) = cv2.minMaxLoc(res)
            if score < least:
                break
            res[max(0, y - th // 2):y + th // 2 + 1, max(0, x - tw // 2):x + tw // 2 + 1] = 0.0
            if red is None or red[y:y + th, x:x + tw][self._bg].mean() >= self.MIN_RED:
                out.append(Match(x, y, float(score)))
        return out

    def skulls(self, part: np.ndarray) -> list[Match]:
        """The banners' skulls in the strip where they appear (720p)."""
        found = self._find(cv2.cvtColor(part, cv2.COLOR_BGR2GRAY), self.MIN_SCORE, self.mask(part))
        if found and not self.other:
            self._crimson.append(True)
            return found
        # the darkest of the three colours: white stays white in it, and every other colour is dark
        shapes = self._find(part.min(axis=2), self.MIN_SHAPE)
        if found or shapes:
            self._crimson.append(bool(found))
        return shapes if self.other else found

    def bars(self, bgr: np.ndarray, screen_w: int, screen_h: int) -> list[tuple[int, int, int, int]]:
        """Returns (x1, y1, x2, y2) of each banner inside the region image."""
        self.last_best = 0.0
        if bgr.size == 0:
            return []
        k = self.BASE_H / screen_h
        ox, oy, _, _ = frac_to_px(self.region, screen_w, screen_h)
        cx = screen_w / 2 - ox  # screen centre inside the region image
        th, tw = self.skull.shape
        y0 = max(0, int(self.TOP * screen_h) - oy)
        y1 = min(bgr.shape[0], int(self.BOTTOM * screen_h) - oy)
        x0 = max(0, int(cx - self.LEFT / k))
        x1 = min(bgr.shape[1], int(cx - (self.RIGHT - tw) / k))
        part = bgr[y0:y1, x0:x1]
        if k != 1.0 and part.size:
            part = cv2.resize(part, (max(1, round(part.shape[1] * k)), max(1, round(part.shape[0] * k))),
                              interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
        if part.shape[0] < th or part.shape[1] < tw:
            return []
        out = []
        for m in self.skulls(part):
            x, y = m.x, m.y
            self.last_best = max(self.last_best, m.score)
            left = int(x0 + (x - 4) / k)  # banners are centred, so the right end mirrors the left
            out.append((max(0, left), int(y0 + (y - 1) / k), min(bgr.shape[1], int(2 * cx - left)),
                        int(y0 + (y + th + 1) / k)))
        return sorted(out, key=lambda b: b[1])

    def count(self, bgr: np.ndarray, screen_w: int, screen_h: int) -> int:
        return len(self.bars(bgr, screen_w, screen_h))

    def annotate(self, bgr: np.ndarray, screen_w: int, screen_h: int) -> np.ndarray:
        img = bgr.copy()
        for x1, y1, x2, y2 in self.bars(bgr, screen_w, screen_h):
            cv2.rectangle(img, (x1 - 3, y1 - 3), (x2 + 3, y2 + 3), (120, 230, 60), 2)
        return img


class KillTracker:
    """Turns 'banners visible now' into new kills.

    Every banner stays up about 2.7 s, so the kills counted in that time are exactly the ones that can
    still be on screen. Only banners beyond those are new: a banner hidden for a moment by an explosion
    isn't counted again, and a new kill still counts when an old banner leaves at the same time.
    """

    LIFETIME = 2.85

    def __init__(self, confirm_frames: int = 2):
        self.confirm = max(1, confirm_frames)
        self._recent: list[int] = []
        self._kills: list[float] = []

    def update(self, count: int, t: float) -> int:
        self._recent = (self._recent + [count])[-self.confirm:]
        self._kills = [k for k in self._kills if t - k < self.LIFETIME]
        if len(self._recent) < self.confirm:
            return 0
        new = max(0, min(self._recent) - len(self._kills))
        self._kills += [t] * new
        return new


class RiseDetector:
    """Turns a per-frame match count into 'N new things appeared' events, with debouncing.

    Overwatch stacks elimination notices, so the number visible going up means new kills.
    """

    def __init__(self, confirm_frames: int = 2):
        self.confirm = max(1, confirm_frames)
        self.stable = 0
        self._cand = 0
        self._n = 0

    def update(self, count: int) -> int:
        if count == self._cand:
            self._n += 1
        else:
            self._cand, self._n = count, 1
        if self._n >= self.confirm and count != self.stable:
            new = max(0, count - self.stable)
            self.stable = count
            return new
        return 0


class HeroDetector:
    """Recognises your current hero from the ability bar (bottom-right HUD).

    Only the icons are compared: the near-white ability tiles and the weapon. Everything around them
    is see-through, so comparing the whole corner mostly compares scenery (that's what made bright maps
    come out as Unknown). Abilities on cooldown turn dark, so any two matching icons are enough.
    Snapshots live in data/heroes/<Hero>.png and are taught from the app ("Teach hero"). `defaults` is a folder
    with the ones that come with CLUTCH: they stand in for heroes without a usable snapshot of your own.
    """

    W, H = 518, 130          # working size of the hero region (its size on a 1080p screen)
    TILE, PITCH = 64, 78     # ability tile width and spacing at that size
    PAIR_MIN, GAP = 0.75, 0.15   # mean of the two best icons, and its lead over the runner-up
    SINGLE_MIN, SINGLE_GAP = 0.90, 0.15  # or one ability icon that is nearly identical
    WEAPON_X = 381           # the weapon icon always sits here, whatever the abilities are doing
    WEAPON_MIN, WEAPON_GAP = 0.72, 0.20  # or the weapon icon on its own
    WEAK_MIN, WEAK_GAP = 0.66, 0.08      # a likely match: only counts when several frames agree
    STRONG, WEAK, NEEDED = 2, 1, 4       # points per frame, and points needed to name a hero

    def __init__(self, folder: Path, region, min_score: float = 0.55, defaults: Optional[Path] = None):
        self.folder = folder
        self.defaults = defaults
        self.region = region
        self.min_score = min_score  # kept for old settings files; icon matching has its own limits
        self.prints: dict[str, list] = {}   # hero -> [(kind, x, y, template)]
        self.unusable: list[str] = []       # snapshots with no readable icons (need teaching again)
        self.reload()

    @classmethod
    def _fit(cls, img: np.ndarray) -> np.ndarray:
        if img.shape[:2] == (cls.H, cls.W):
            return img
        shrink = img.shape[1] > cls.W
        return cv2.resize(img, (cls.W, cls.H), interpolation=cv2.INTER_AREA if shrink else cv2.INTER_CUBIC)

    @staticmethod
    def _detail(g: np.ndarray) -> np.ndarray:
        """Fine detail only: the weapon icon has no tile behind it, so drop the slow background changes."""
        g = g.astype(np.float32)
        return cv2.GaussianBlur(g, (0, 0), 1.0) - cv2.GaussianBlur(g, (0, 0), 9)

    @classmethod
    def _tiles(cls, g: np.ndarray) -> list[int]:
        """Left edges of the ready (near-white) ability tiles: both side borders are solid white."""
        cols = (g[0:44] > 188).mean(0)
        found = []
        for x in range(2, cls.W - cls.TILE - 8):
            left, right = cols[x + 1:x + 6].mean(), cols[x + 58:x + 63].mean()
            if min(left, right) <= 0.75:
                continue
            out_l = cols[max(0, x - 6):x - 1].mean() if x > 3 else 0.0
            score = min(left, right) - 0.7 * max(out_l, cols[x + 67:x + 72].mean())
            if score > 0.35:
                found.append((score, x))
        keep: list[int] = []
        for _, x in sorted(found, reverse=True):
            if all(abs(x - k) > 60 for k in keep):
                keep.append(x)
        return sorted(keep)

    @classmethod
    def icons(cls, img: np.ndarray) -> list:
        g = cls._fit(img)
        xs = cls._tiles(g)
        if not xs:
            return []
        parts = [("tile", x + 4, 0, g[0:42, x + 4:x + 60]) for x in xs]
        detail = cls._detail(g)
        x = xs[-1] + cls.PITCH + 4
        for wx in (x, cls.WEAPON_X):
            icon = detail[6:58, wx:wx + 76]
            if wx + 76 <= cls.WEAPON_X or (wx == cls.WEAPON_X and icon.std() > 6):
                parts.append(("weapon", wx, 6, icon))
        return parts

    def reload(self) -> None:
        self.prints.clear()
        self.unusable = []
        self._read_own()
        for hero, p in default_heroes(self.defaults).items():
            if hero in self.prints:
                continue
            img = imread(p, cv2.IMREAD_GRAYSCALE)
            parts = self.icons(img) if img is not None else []
            if parts:
                self.prints[hero] = parts
                if hero in self.unusable:
                    self.unusable.remove(hero)

    def _read_own(self) -> None:
        from .heroes import all_heroes
        if not self.folder.exists():
            return
        fix_garbled_names(self.folder)
        real = {safe_name(n): n for names in all_heroes().values() for n in names}  # "Soldier 76" -> "Soldier: 76"
        for p in self.folder.glob("*.png"):
            try:
                img = imread(p, cv2.IMREAD_GRAYSCALE) if whole_png(p) else None
                if img is None:
                    raise ValueError("cut short or damaged")
                parts = self.icons(img)
            except (cv2.error, ValueError) as e:
                log.warning("skipped the picture of %s, teach this hero again: %s", p.stem, e)
                self.unusable.append(real.get(p.stem, p.stem))
                continue
            if parts:
                self.prints[real.get(p.stem, p.stem)] = parts
            else:
                self.unusable.append(real.get(p.stem, p.stem))

    def learn(self, hero: str, region_img: np.ndarray) -> Path:
        """region_img: grayscale crop of the hero (ability bar) region."""
        if not self.icons(region_img):  # don't replace a good snapshot with a useless one
            raise ValueError("Couldn't see any ability icons. Be alive in a match or the practice range with "
                             "your abilities ready and nothing covering the bottom-right corner, then try again.")
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / f"{safe_name(hero)}.png"
        if not imwrite(path, region_img):
            raise OSError(f"Couldn't save the snapshot for {hero}")
        self.reload()
        return path

    def _scores(self, g: np.ndarray, detail: np.ndarray, shifts) -> dict[str, list[tuple[float, str]]]:
        """hero -> [(best match, kind)] for each of its icons."""
        out = {}
        for hero, parts in self.prints.items():
            found = []
            for kind, x, y, tpl in parts:
                src, best = (g if kind == "tile" else detail), 0.0
                h, w = tpl.shape
                for dx in shifts if kind == "tile" else (0,):
                    if x + dx < 0 or x + dx + w > self.W:
                        continue
                    area = src[max(0, y - 4):y + h + 4, max(0, x + dx - 5):x + dx + w + 5]
                    s = float(cv2.matchTemplate(area, tpl, cv2.TM_CCOEFF_NORMED).max())
                    if np.isfinite(s) and s <= 1.001:  # flat areas give nonsense
                        best = max(best, s)
                found.append((best, kind))
            out[hero] = found
        return out

    def look(self, region_img: np.ndarray) -> tuple[Optional[str], float, int]:
        """(hero, score, points) for one frame. A WEAK result needs other frames to agree."""
        if not self.prints or region_img.size == 0:
            return None, 0.0, 0
        g = self._fit(region_img)
        detail = self._detail(g)

        def pair(f):
            return sum(sorted((s for s, _ in f), reverse=True)[:2]) / 2 if len(f) > 1 else 0.0

        def single(kind):
            return lambda f: max((s for s, k in f if k == kind), default=0.0)

        rules = [(pair, self.PAIR_MIN, self.GAP, self.STRONG),
                 (single("tile"), self.SINGLE_MIN, self.SINGLE_GAP, self.STRONG),
                 (single("weapon"), self.WEAPON_MIN, self.WEAPON_GAP, self.STRONG),
                 (pair, self.WEAK_MIN, self.WEAK_GAP, self.WEAK)]
        # Some perks add an ability slot, which moves the other icons one place over (seen on Hanzo).
        # Look in the usual places first: it's quicker and is nearly always enough.
        top = 0.0
        for shifts, use in (((0,), rules[:3]), ((0, -self.PITCH, self.PITCH), rules)):
            scores = self._scores(g, detail, shifts)
            for rate, need, gap, points in use:
                ranked = sorted(((rate(f), h) for h, f in scores.items()), reverse=True)
                second = ranked[1][0] if len(ranked) > 1 else 0.0
                if rate is pair:
                    top = max(top, ranked[0][0])
                if ranked[0][0] >= need and ranked[0][0] - second >= gap:
                    return ranked[0][1], ranked[0][0], points
        return None, top, 0

    def identify(self, region_img: np.ndarray) -> tuple[Optional[str], float]:
        """The hero in this one frame, only when it's certain."""
        name, score, points = self.look(region_img)
        return (name if points >= self.STRONG else None), score

    @classmethod
    def verdict(cls, votes) -> Optional[str]:
        """votes: (hero, points) per frame. Needs several agreeing frames and a clear majority."""
        total: dict[str, int] = {}
        for name, points in votes:
            if name:
                total[name] = total.get(name, 0) + points
        if not total:
            return None
        best = max(total, key=total.get)
        return best if total[best] >= cls.NEEDED and total[best] > 0.6 * sum(total.values()) else None

    def identify_clip(self, video, samples: int = 14, stop=None) -> Optional[str]:
        """Work out the hero from a recorded clip, on one processor core. stop() is asked a few times a second;
        when it says yes, this raises Interrupted."""
        votes = []
        try:
            for g in self._keyframes(video, stop):
                votes.append(self.look(g)[0::2])
                _check(stop)
        except (OSError, subprocess.SubprocessError):
            votes = []
        return self.verdict(votes) or self._search_clip(video, samples, stop)

    def _keyframes(self, video, stop=None) -> np.ndarray:
        """The hero area from the frames that are stored whole, which are the quick ones to read."""
        from .editing import ffmpeg_exe
        x0, y0, x1, y1 = self.region
        w, h = self.W, self.H
        p = subprocess.Popen(
            [ffmpeg_exe(), "-v", "error", "-nostdin", "-threads", "1", "-skip_frame", "nokey", "-i", str(video), "-an",
             "-vf", f"crop=iw*{x1 - x0:.6f}:ih*{y1 - y0:.6f}:iw*{x0:.6f}:ih*{y0:.6f},scale={w}:{h}:flags=area,format=gray",
             "-fps_mode", "passthrough", "-f", "rawvideo", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_QUIET)
        end = time.monotonic() + 60
        try:
            while True:
                try:
                    out = p.communicate(timeout=0.3)[0]
                    break
                except subprocess.TimeoutExpired:
                    _check(stop)
                    if time.monotonic() > end:
                        raise
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()  # it lets go of the clip
        return np.frombuffer(out[:len(out) // (w * h) * w * h], np.uint8).reshape(-1, h, w)

    def _search_clip(self, video, samples: int, stop=None) -> Optional[str]:
        from .editing import shown_frames
        cap = cv2.VideoCapture(str(video), cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, 1])
        votes = []
        try:
            n = shown_frames(video, int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0), cap.get(cv2.CAP_PROP_FPS) or 0)
            for f in np.linspace(0.97, 0.05, samples) if n > 0 else ():  # the play is near the end
                _check(stop)
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(n * f))
                ok, frame = cap.read()
                if ok:
                    name, _, points = self.look(cv2.cvtColor(crop(frame, self.region), cv2.COLOR_BGR2GRAY))
                    votes.append((name, points))
                    best = self.verdict(votes)
                    if best and sum(p for h, p in votes if h == best) >= 6:
                        break
        finally:
            cap.release()
        return self.verdict(votes)


def default_heroes(folder: Optional[Path] = TAUGHT_HEROES) -> dict[str, Path]:
    """hero -> the picture that comes with CLUTCH. Its files have plain names (Lucio.png), so that no unzip program
    can garble them."""
    from .heroes import all_heroes
    if not folder:
        return {}
    files = ((n, folder / f"{ascii_name(n)}.png") for names in all_heroes().values() for n in names)
    return {n: p for n, p in files if p.exists()}


def fix_garbled_names(folder: Path) -> None:
    """Older builds saved 'Lúcio.png' as 'LÃºcio.png' (cv2 + Windows code page). Rename them back."""
    for p in folder.glob("*.png"):
        if p.name.isascii():
            continue
        try:
            fixed = p.name.encode("cp1252").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue  # already a proper name
        if fixed != p.name:
            dst = p.with_name(fixed)
            try:
                if dst.exists():  # a newer, correctly named snapshot wins
                    p.unlink()
                else:
                    p.rename(dst)
            except OSError:
                pass


def ascii_name(s: str) -> str:
    return unicodedata.normalize("NFKD", safe_name(s)).encode("ascii", "ignore").decode()


def safe_name(s: str) -> str:
    return "".join(ch for ch in s if ch.isalnum() or ch in " .-_").strip() or "Unknown"
