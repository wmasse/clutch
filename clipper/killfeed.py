"""Tells your final blows apart from assists and other players' kills.

Overwatch's kill feed (top right) lists the player who landed the final blow on the left of each line.
A new line with your name on the left is your final blow. It counts at once when a banner under the
crosshair confirms it, and after a moment on its own when the banner was hidden (effects, kill cam).
Assists and kill cams show a banner but no such line. Turrets and mechs do have one, only smaller, and
don't count: the game leaves them out of its own multi-kills too.

Lines are told apart by where your name starts: they are right-aligned, so that depends on the victim's
name and stays the same for as long as the line is up.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from . import devicekill, eat, headshot
from .detect import frac_to_px, imread


@dataclass
class Line:
    slot: int
    born: float
    seen: float
    final_blow: bool = False      # counted
    x: int | None = None          # where your name starts (720p)
    hits: int = 1                 # frames it was seen in
    back: float = 0.0             # when it was last seen again after being out of sight
    solo: bool = False            # may count without a banner
    read: float = 1.0             # how clearly your name was read on it, at best
    banner: bool = False          # a banner confirmed it
    kill: object = field(default=None, repr=False)
    env_hits: int = 0             # frames the environmental kill icon was seen on it
    env_pictured: bool = False
    ult_looks: int = 0            # frames checked for the ultimate's disc, and how many had it
    ult_hits: int = 0
    small: int = 0                # frames it looked like a turret's or mech's line, less those it didn't
    device: bool = False          # it is one: never counts
    eat_hits: int = 0             # frames it looked like an eaten ultimate's line
    eat_looks: int = 0
    eaten: bool = False
    theirs: int = 0               # looks at which your name was on the other team's colour, less those it wasn't
    bot_looks: int = 0            # frames the victim's name was read in, and the bots it was read as
    bot_reads: list = field(default_factory=list)


class KillFeed:
    BASE_H = 720               # the name picture is taken from 720p frames
    FIRST, PITCH = 26, 28      # y of the name in the top line, and the distance between lines (720p)
    MIN_SCORE = 0.70
    VICTIM_SCORE = 0.79  # yours scores 0.83 or more there, and the BOT of STANDARD BOT 0.73 for a short name
    PROBE = 0.52               # places worth a closer look (the name rarely sits on whole pixels)
    KNOWN_SCORE = 0.60         # enough to keep following a line that was already read clearly
    CLEAR = 0.78               # without a banner, it has to be read this clearly once (real ones reach 0.86, others 0.73)
    SAME_X = 3                 # the same line's name never moves sideways more than this
    VICTIM_EDGE = 45           # a name ending this close to the right edge (720p) is the victim's
    LIFE = 7.0                 # a line fades out 7.4-7.7 s after it appears
    GONE = 7.6                 # no line has been seen for longer than 7.5 s
    LOST = 1.5                 # remember a line this long when something bright hides it
    PAIR = 1.5                 # a banner and its feed line appear within this many seconds
    SOLO_HITS, SOLO_AGE = 5, 0.35  # a line this steady counts without a banner
    DEATH_HITS = 4             # frames your name has to be on the victim's side
    DEATH_AGAIN = 9.5          # you can't normally respawn and die again sooner; a repeat shows up about 8 s after
    DEAD = 3                   # while you wait to respawn the whole list sits this many lines lower
    DEVICE_LOOKS = 3           # this many looks at a small line settle that it's a turret or a mech
    BLINK = 0.1                # not seen for longer than this: it was out of sight
    KILL_CAM = 20.0            # this long after a death the feed may be your killer's, with your kills on it again
    THEIRS = 28                # colours (Lab a and b) further apart than this are two teams
    BREAK = 1.5                # not looking for this long (paused, alt-tabbed): what's there may be old

    def __init__(self, name_png: Path, region):
        self.region = region
        self.name = imread(name_png, cv2.IMREAD_GRAYSCALE) if Path(name_png).exists() else None
        self.lines: list[Line] = []
        self._name_x: dict[int, int] = {}  # where your name starts on each line (720p)
        self._name_score: dict[int, float] = {}  # how well it was read
        self._name_y: dict[int, float] = {}  # and its middle, in the region image (720p)
        self._cand: dict[int, tuple[int, int | None]] = {}  # slot -> (frames in a row, name x)
        self._shifted = [] if self.name is None else [
            cv2.warpAffine(self.name, np.float32([[1, 0, dx], [0, 1, dy]]), self.name.shape[::-1],
                           borderMode=cv2.BORDER_REPLICATE) for dx, dy in ((.5, 0), (0, .5), (.5, .5))]
        self._ink = self._extent(self.name)
        self._last_t: float | None = None
        self._watching_since = 0.0
        self._banners: list[float] = []
        self._died = 0            # frames in a row with you as the victim
        self._death_at = self._death_born = float("-inf")
        self._mine: tuple[float, float] | None = None  # the colour behind your name
        self.unmatched = 0        # banners in a row without one of your lines

    @property
    def ready(self) -> bool:
        return self.name is not None

    @property
    def death_at(self) -> float:
        """When the feed last showed that you died."""
        return self._death_at

    @property
    def in_sight(self) -> bool:
        """Was your name in the last frame, as the killer or the victim?"""
        return bool(self._name_x) or self._died > 0

    def rename(self, other: "KillFeed") -> None:
        """You turn out to play under another name. Banners of the last moments are kept: they're for its lines."""
        self.name, self._shifted, self._ink = other.name, other._shifted, other._ink
        self.lines, self._cand, self._name_x, self._name_y, self._name_score = [], {}, {}, {}, {}
        self._died = self.unmatched = 0
        self._mine = None

    @staticmethod
    def _extent(name: np.ndarray | None) -> tuple[int, int] | None:
        """Where the letters start and end in the picture of your name."""
        if name is None:
            return None
        f = name.astype(np.float32)
        lo, hi = np.percentile(f, 20), np.percentile(f, 97)
        cols = np.flatnonzero((f > (lo + hi) / 2).sum(axis=0) >= 2)
        return (int(cols[0]), int(cols[-1]) + 1) if len(cols) else None

    def _whole_name(self, img: np.ndarray, x: int, y: int) -> bool:
        """Is what was found here a whole name, with nothing written right beside it? The HOST in GHOST looks
        enough like a short name to pass for it, and gave a kill that never happened (Dec 27)."""
        if self._ink is None:
            return True
        a, b = self._ink
        rows = img[y + 2:y + self.name.shape[0] - 2].astype(np.float32)
        mine = rows[:, x + a:x + b]
        lo, hi = np.percentile(mine, 20), np.percentile(mine, 97)
        for beside in (rows[:, max(0, x + a - 4):max(0, x + a - 1)], rows[:, x + b + 1:x + b + 4]):
            if beside.size and ((beside - lo) / max(hi - lo, 20) > .5).sum(axis=0).max() >= 3:
                return False
        return True

    def slots(self, feed_gray: np.ndarray, screen_w: int, screen_h: int) -> list[int]:
        """Which feed lines (0 = newest, on top) have your name on the killer's side."""
        k = self.BASE_H / screen_h
        x0, y0, _, _ = frac_to_px(self.region, screen_w, screen_h)
        img = feed_gray
        if k != 1.0:
            img = cv2.resize(img, (max(1, round(img.shape[1] * k)), max(1, round(img.shape[0] * k))),
                             interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
        th, tw = self.name.shape
        if img.shape[0] < th or img.shape[1] < tw:
            return []
        limit = screen_w * k - x0 * k - self.VICTIM_EDGE - tw
        res = cv2.matchTemplate(img, self.name, cv2.TM_CCOEFF_NORMED)
        res[~np.isfinite(res)] = 0.0
        out, weak, ys, scores = {}, [], {}, {}
        victim = False
        for _ in range(8):
            _, score, _, (x, y) = cv2.minMaxLoc(res)
            if score < self.PROBE:
                break
            # the name lands between pixels on most lines, which costs up to 0.15: try half-pixel steps too
            near = img[max(0, y - 1):y + th + 2, max(0, x - 1):x + tw + 2]
            if score < 0.9 and self._shifted:
                fine = max(float(cv2.matchTemplate(near, n, cv2.TM_CCOEFF_NORMED).max()) for n in self._shifted)
                score = max(score, fine if np.isfinite(fine) else 0.0)
            res[max(0, y - 9):y + 10, max(0, x - 40):x + 41] = 0.0
            row = (y + y0 * k - self.FIRST) / self.PITCH
            fits = (row > -0.4 and abs(row - round(row)) < 0.3 and score >= self.KNOWN_SCORE
                    and self._whole_name(img, x, y))
            victim |= fits and x > limit and score >= max(self.MIN_SCORE, self.VICTIM_SCORE)
            if x <= limit and fits:
                slot = max(0, round(row))
                if score >= self.MIN_SCORE:
                    out.setdefault(slot, x)
                    ys.setdefault(slot, y + th / 2)
                    scores.setdefault(slot, score)
                else:
                    weak.append((slot, x, y + th / 2, score))
        for slot, x, mid, score in weak:  # only good enough for a line we know and can't see clearly elsewhere
            if (slot not in out and all(abs(x - o) > self.SAME_X for o in out.values())
                    and any(ln.x is not None and abs(ln.x - x) <= self.SAME_X and 0 <= slot - ln.slot <= 2
                            for ln in self.lines)):
                out[slot], ys[slot], scores[slot] = x, mid, score
        self._name_x, self._name_y, self._name_score = out, ys, scores
        self._died = self._died + 1 if victim else 0
        return sorted(out)

    def _same(self, a: int | None, b: int | None) -> bool:
        return a is None or b is None or abs(a - b) <= self.SAME_X

    def _weight(self, ln: Line, t: float) -> float:
        if t - ln.born < self.LIFE:
            return 1.0
        if ln.x is None:
            return 0.5
        return 1.0 if t - ln.born < self.GONE else -0.2  # too old: more likely a new line in its place

    def _fit(self, slots: list[int], shift: int, t: float) -> float:
        """How well the known lines explain what's visible if they all moved down by `shift`.
        New lines push the others down together. A line due to fade counts less (unless we know where its
        name starts), another line's name in its place counts against it, and an unknown line below a
        known one is unlikely because new lines arrive on top."""
        known = {ln.slot + shift: ln for ln in self.lines}
        hit = [s for s in slots if s in known and self._same(known[s].x, self._name_x.get(s))]
        wrong = sum(1 for s in slots if s in known and s not in hit)
        return (sum(self._weight(known[s], t) for s in hit) - 0.6 * wrong
                - 0.4 * sum(1 for s in slots if hit and s not in known and s > min(hit)))

    def _slid_up(self, slots: list[int], t: float, blink: float) -> bool:
        """A full feed slides up a line for half a second and hides its top one. Without this, every line
        would look new. One line that is now on top may just as well be a new kill, so that isn't enough."""
        up = [s for s in slots if any(ln.slot == s + 1 and ln.x is not None and self._name_x.get(s) is not None
                                      and self._same(ln.x, self._name_x[s]) and t - ln.seen <= blink
                                      for ln in self.lines)]
        return len(up) == len(slots) and (len(up) >= 2 or up[:1] > [0])

    def whole_line(self, ln: Line, feed_bgr: np.ndarray | None, screen_h: int) -> np.ndarray | None:
        """A line right of your name, in its full height: HALF rows (720p) up and down from the name's middle."""
        if feed_bgr is None or ln.x is None or ln.slot not in self._name_y:
            return None
        k, half = screen_h / self.BASE_H, devicekill.HALF
        top = round((self._name_y[ln.slot] - half) * k)
        line = feed_bgr[max(0, top):top + round(2 * half * k), int((ln.x + self.name.shape[1]) * k):]
        if top < 0 and line.size:  # the top line: what's cut off is above it
            line = cv2.copyMakeBorder(line, -top, 0, 0, 0, cv2.BORDER_CONSTANT)
        return line

    def _looks_small(self, ln: Line, feed_bgr: np.ndarray | None, screen_h: int) -> bool:
        line = self.whole_line(ln, feed_bgr, screen_h)
        return line is not None and (devicekill.is_small(line) or eat.is_eat(eat.measure(line)))

    def _panel(self, ln: Line, feed_bgr: np.ndarray, screen_h: int) -> tuple[float, float] | None:
        """The colour behind your name on this line."""
        k, (a, b) = screen_h / self.BASE_H, self._ink or (0, self.name.shape[1])
        mid = self._name_y.get(ln.slot)
        if mid is None or ln.x is None:
            return None
        part = feed_bgr[max(0, round((mid - 6) * k)):round((mid + 6) * k), round((ln.x + a) * k):round((ln.x + b) * k)]
        if part.size < 60:
            return None
        lab = cv2.cvtColor(part, cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
        lab = lab[lab[:, 0] <= np.percentile(lab[:, 0], 50)]  # not the letters
        return float(np.median(lab[:, 1])) - 128, float(np.median(lab[:, 2])) - 128

    def _of_kill_cam(self, ln: Line, t: float, feed_bgr: np.ndarray | None, screen_h: int) -> bool:
        """The kill cam shows the feed as your killer saw it: your own last kills come in again, with your name on
        the other team's colour (Dec 27: two kills that never happened, and a clip of them)."""
        if feed_bgr is None or t - self._death_at > self.KILL_CAM or ln.seen != t:
            return ln.theirs > 0
        if (now := self._panel(ln, feed_bgr, screen_h)) is not None:
            far = (now[0] > 25 if self._mine is None  # yours is blue unless you changed it, theirs red
                   else np.hypot(now[0] - self._mine[0], now[1] - self._mine[1]) > self.THEIRS)
            ln.theirs += 1 if far else -1
        return ln.theirs > 0

    def fresh(self, ln: Line) -> bool:
        """Did this line come in while CLUTCH was watching? Else what it tells may be old."""
        return ln.born - self._watching_since > 0.5

    def _alive(self, ln: Line, t: float) -> bool:
        """Could this line still be on screen (or just hidden by something bright)?"""
        if ln.x is None:
            return t - ln.seen <= (0.3 if t - ln.born >= self.LIFE else self.LOST)
        if t - ln.born < self.GONE:
            return True
        # Too old to be the same line. If it went out of sight as it faded, what's here now is another kill
        # with a victim's name just as long; if it never did, it isn't a feed line at all.
        return t - ln.seen <= 0.3 and ln.back < ln.born + self.LIFE

    def update(self, slots: list[int], banners: int, t: float, feed_bgr: np.ndarray | None = None,
               screen_h: int = BASE_H) -> list[Line]:
        """Feed it this frame's lines and new banners; returns the lines that are new final blows.
        With the picture they were read from, it also tells turrets and mechs from players."""
        if self._last_t is None or t - self._last_t > self.BREAK:
            self._watching_since = t
        blink = max(self.BLINK, 1.5 * (t - (self._last_t or t)))  # missing one frame isn't being out of sight
        self._last_t = t
        xs = {s: self._name_x.get(s) for s in slots}
        cand = {}
        for s in slots:
            n, x = self._cand.get(s, (0, None))
            cand[s] = (n + 1 if self._same(x, xs[s]) else 1, xs[s])
        self._cand = cand

        self.lines = [ln for ln in self.lines if self._alive(ln, t)]
        was = {id(ln): ln.slot for ln in self.lines}
        shift = max((0, 1, 2, 3, 4, 5, -self.DEAD), key=lambda k: self._fit(slots, k, t))  # the first of equals
        if self._fit(slots, shift, t) <= 0 and self._slid_up(slots, t, blink):
            shift = -1
        here: dict[int, Line] = {}
        if self._fit(slots, shift, t) > 0:
            for ln in self.lines:
                ln.slot += shift
                if ln.slot in xs and self._same(ln.x, xs[ln.slot]):
                    here[ln.slot] = ln
        for s in slots:  # a line that was hidden while others came in: find it again by its name's place
            if s not in here and xs[s] is not None:
                old = [ln for ln in self.lines if ln.x is not None and was[id(ln)] <= s and self._same(ln.x, xs[s])
                       and all(ln is not h for h in here.values())]
                if old:
                    here[s] = max(old, key=lambda ln: ln.slot)
                    here[s].slot = s
        for s, ln in here.items():
            if t - ln.seen > blink:
                ln.back = t
            ln.seen = t
            ln.hits += 1
            ln.read = max(ln.read, self._name_score.get(s, 1.0))
            if ln.x is None:
                ln.x = xs[s]
        top = min((s for s, ln in here.items()), default=99)
        for s in slots:
            if s not in here and cand[s][0] >= 2:  # seen twice: a real new line
                self.lines.append(Line(s, t, t, x=xs[s], hits=2, read=self._name_score.get(s, 1.0),
                                       solo=s < top and t - self._watching_since > 0.5))
        self._banners = [b for b in self._banners if t - b <= self.PAIR] + [t] * banners
        self.unmatched += banners
        new = []
        for ln in self.lines:
            if ln.final_blow or ln.device or t - ln.born > self.PAIR:
                continue
            if ln.seen == t:
                ln.small += 1 if self._looks_small(ln, feed_bgr, screen_h) else -1
                ln.device = ln.small >= self.DEVICE_LOOKS
            if self._of_kill_cam(ln, t, feed_bgr, screen_h):
                continue
            if ln.small > 0:  # looks like a turret: wait until that's settled
                continue
            if self._banners:
                self._banners.pop(0)
                ln.banner = True
            elif not (ln.solo and ln.x is not None and ln.hits >= self.SOLO_HITS and ln.seen == t
                      and ln.read >= self.CLEAR and t - ln.born >= self.SOLO_AGE):
                continue
            ln.final_blow = True
            self.unmatched = 0
            if feed_bgr is not None and t - self._death_at > self.KILL_CAM and ln.seen == t:
                self._mine = self._panel(ln, feed_bgr, screen_h) or self._mine
            new.append(ln)
        return new

    def death(self, t: float) -> bool:
        """True once when the feed says you died. The same death can show again about 8 s later, just after its
        line is due to fade (seen in real matches on Dec 26), so nothing counts until DEATH_AGAIN has passed."""
        if self._died < self.DEATH_HITS:
            return False
        new = t - self._death_at > 2.0 and t - self._death_born > self.DEATH_AGAIN  # not the same death again
        self._death_at = t
        if new:
            self._death_born = t
        return new

    @staticmethod
    def red_share(patch_bgr: np.ndarray) -> float:
        """How much of the patch is crimson: the headshot crosshair is, a normal kill's arrow isn't."""
        if patch_bgr.size == 0:
            return 0.0
        h, s, v = cv2.split(cv2.cvtColor(patch_bgr, cv2.COLOR_BGR2HSV))
        return float((((h >= 165) | (h <= 5)) & (s >= 120) & (v >= 90)).mean())

    def headshot_on(self, ln: Line, feed_bgr: np.ndarray | None, screen_h: int) -> bool:
        """Is the headshot crosshair on this line, in whatever colour? For players whose enemies aren't red."""
        line = self.whole_line(ln, feed_bgr, screen_h)
        return line is not None and headshot.on_line(line)

    def after_name(self, ln: Line, feed_bgr: np.ndarray, screen_h: int) -> np.ndarray:
        """The part of a line right of your name: portraits, icons, arrow and victim."""
        k = screen_h / self.BASE_H
        th, tw = self.name.shape[:2]
        y = (self.FIRST + self.PITCH * ln.slot + th / 2 - self.region[1] * self.BASE_H) * k
        return feed_bgr[max(0, int(y - 13 * k)):max(0, int(y + 13 * k)), int((ln.x + tw) * k):-max(1, int(20 * k))]

    def mark_slot(self, x: float, y: float, screen_h: int) -> int:
        """The line a headshot mark belongs to, or -1 if it isn't just right of your name and portrait."""
        slot = self.slot_at(y, screen_h)
        if slot not in self._name_x:
            return -1
        gap = x * self.BASE_H / screen_h - self._name_x[slot] - self.name.shape[1]
        return slot if 15 <= gap <= 75 else -1

    def slot_at(self, y: float, screen_h: int) -> int:
        """Feed line at this y (screen pixels, inside the region image)."""
        k = self.BASE_H / screen_h
        return round((y * k + self.region[1] * self.BASE_H - self.FIRST) / self.PITCH)