"""Detection engine (UI-agnostic) and the live capture loop.

Memory/CPU notes: the live loop never grabs a full frame. It grabs only the few small screen
regions the engine reads (elimination text, kill feed, and the ability bar every couple of
seconds), converts each to grayscale and drops it right after matching. Nothing is kept between frames.
"""
from __future__ import annotations

import logging
import queue
import sys
import threading
import time
import traceback
from collections import deque
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np

from . import bots, replayed, ultkill
from .combo import STREAK_GAP, ClipRequest, ComboTracker
from .detect import (TAUGHT_HEADSHOT, TAUGHT_HEADSHOT_H, TAUGHT_HEROES, HeroDetector, Interrupted, KillBarCounter,
                     KillTracker, RiseDetector, TemplateWatcher, crop, frac_to_px, imread)
from .eat import EATERS, EatWatcher
from .envkill import EnvKillWatcher
from .hero_profiles import ProfileWatcher
from .killfeed import KillFeed
from .names import Accounts, known, use
from .namefind import SAME, NameFinder, alike
from .recordcheck import RecordCheck
from .sessions import SessionLog
from .settings import DATA_DIR, TEMPLATES_DIR, load_calibration, manual_seconds

cv2.setNumThreads(1)  # no big OpenCV thread pool: we only match a few small crops

log = logging.getLogger("clutch.detect")
Emit = Callable[[str, dict], None]


BLIND_MSG = "CLUTCH can't see the screen, so it isn't clipping right now. It keeps trying."
HS_RED = 0.08  # share of crimson pixels a headshot mark needs
HERO_STALE = 60  # seconds without seeing the current hero before it is forgotten
HERO_SCAN = 3  # bump when hero detection improves, so Unknown review clips get another look


class SetupError(Exception):
    pass


def longest_play(settings: dict) -> float:
    """How long a play may run before it's saved. OBS remembers a few seconds less than its replay length, so a longer
    play would lose its first kill."""
    longest, rec = settings["combo"]["max_combo_seconds"], settings.get("recorder", {})
    if rec.get("backend") != "obs":
        return longest
    return min(longest, max(5.0, rec.get("replay_buffer_seconds", 30) - 6.0))


def next_clip(combo: ComboTracker, extra: ProfileWatcher, hero: str, t: float) -> Optional[ClipRequest]:
    """A clip from the main rule, or from this hero's profile when the main rule didn't take the kills."""
    req = combo.tick(t)
    hit = extra.tick(t, hero, combo.in_combo or req is not None)
    if req:
        req.eats = extra.take_eats()
    if req or not hit or not hit.reason:
        return req
    return ClipRequest(start=hit.start, end=hit.end, kills=len(hit.kills),
                       headshots=sum(k.headshot for k in hit.kills), score=combo._score(hit.kills, []),
                       marks=[(k.t, k.headshot) for k in hit.kills], reason=hit.reason,
                       env_kills=sum(k.env for k in hit.kills), ult_kills=sum(k.ult for k in hit.kills),
                       eats=extra.take_eats(), bots=bots.all_bots(hit.kills))


UNSEEN, UNSEEN_FOR = 6, 300.0  # this many kill banners and seconds without your name: look for a new one


class Engine:
    """Feed it {region_name: crop} + screen size + time; it emits events and clip requests.

    Kills: Overwatch's red kill banners under the crosshair are counted by colour/shape, so
    no calibration is needed. Headshots use a kill-feed icon that comes with CLUTCH, or your own from Setup.
    The "elim" crop is BGR (colour matters); all other crops are grayscale.
    """

    def __init__(self, settings: dict, emit: Optional[Emit] = None):
        self.s = settings
        self.emit = emit or (lambda kind, data: None)
        det = settings["detection"]
        self.regions: dict[str, list] = dict(det["regions"])
        cal = load_calibration()
        base_h = int(cal.get("screen_height", 1080))

        self.bars = KillBarCounter(min_sat=det.get("kill_min_saturation", 110), region=self.regions["elim"])
        # your name as it looks in the kill feed: with it, only your final blows count
        self.feed = KillFeed(DATA_DIR / "player_name.png", self.regions["killfeed"])
        self.finder = None if self.feed.ready else NameFinder(self.regions["killfeed"])
        self.accounts = Accounts(DATA_DIR, self.regions["killfeed"])  # your other names
        self._new_account = False  # the finder runs because your name is nowhere to be seen
        hs_tpl = TEMPLATES_DIR / "headshot.png"
        self.hs = (TemplateWatcher("headshot", hs_tpl, self.regions["killfeed"], det["headshot_threshold"], base_h)
                   if hs_tpl.exists() else None)
        if not self.hs and self.feed.ready:  # without your name, half of what it finds are teammates' headshots
            self.hs = TemplateWatcher("headshot", TAUGHT_HEADSHOT, self.regions["killfeed"], det["headshot_threshold"],
                                      TAUGHT_HEADSHOT_H)
        self.bonus: list[tuple[TemplateWatcher, dict, str]] = []
        for b in cal.get("bonus", []):
            try:
                w = TemplateWatcher(b["name"], TEMPLATES_DIR / b["template"], b["region"],
                                    b.get("threshold", 0.75), base_h)
            except FileNotFoundError:
                continue
            key = f"bonus:{b['name']}"
            self.regions[key] = b["region"]
            self.bonus.append((w, b, key))

        cf = det["confirm_frames"]
        self.kills = KillTracker(cf)
        self._name_warned = False
        self.rises = {w.name: RiseDetector(cf) for w in [self.hs] + [b[0] for b in self.bonus] if w}
        self.combo = ComboTracker({**settings["combo"], "headshot_link_seconds": det["headshot_link_seconds"],
                                   "max_combo_seconds": longest_play(settings)})
        self.env = EnvKillWatcher(DATA_DIR / "env_kill_samples") if settings.get("profiles", {}).get("env") else None
        self.eat = EatWatcher(DATA_DIR / "ult_eat_samples") if settings.get("profiles", {}).get("eat") else None
        self.skip_bots = settings["combo"].get("skip_bots", True)
        self.victims: deque = deque(maxlen=300)  # the latest, to tell afterwards whether they were bots
        self.replays = replayed.ReplayWatcher()
        self.replay = ""  # the game is showing one: what happens in it happened before
        self.extra = ProfileWatcher(settings)  # smaller plays that matter for some heroes
        self.hero_det = HeroDetector(DATA_DIR / "heroes", self.regions["hero"], det["hero_min_score"], TAUGHT_HEROES)
        self.manual_hero = settings["heroes"].get("manual_hero", "")
        self.auto_hero: str = ""
        self._next_hero_check = 0.0
        self._hero_seen: list[tuple[float, str, int]] = []  # (time, hero, points) of recent checks
        self._hero_at = float("-inf")  # when the current hero was last confirmed
        self._owed: list[float] = []  # kills read from the feed whose banner may still come
        self._streak_blows, self._streak_clipped = 0, False
        self.life_kills = 0  # final blows since you last died
        self.stats = {"kills": 0, "headshots": 0, "clips": 0}
        # Setup wizard: when on, send a preview of each detected kill + a kill-feed snapshot
        self.snapshots = False
        self.session: Optional[SessionLog] = None  # notes your plays while a full recording runs
        self._feed_snap_at: Optional[float] = None

    @property
    def hero(self) -> str:
        return self.manual_hero or self.auto_hero or "Unknown"

    def find_name(self, finder: NameFinder) -> None:
        """Look for a name: you changed it, or play on another account."""
        self.finder, self._new_account = finder, False

    def _guess_name(self) -> None:
        """Tell the window which name is probably yours. Those you've confirmed before aren't news."""
        have = [img for p in known(DATA_DIR) if (img := imread(p, cv2.IMREAD_GRAYSCALE)) is not None]
        finder = self.finder
        while finder and (guess := finder.guess()):
            if not any(alike(guess[0], img) >= SAME for img in have):
                self.emit("name_guess", {"img": guess[0], "sure": guess[1]})
                return
            finder.refuse(guess[0])

    def _whose_game(self, feed: np.ndarray, gray: np.ndarray, w: int, h: int, banners: int, t: float) -> list[int]:
        """Your lines in the kill feed, after checking whether you're on another of your accounts."""
        slots = self.feed.slots(gray, w, h)
        other = self.accounts.look(self.feed, gray, w, h, banners, t)
        if other:
            path, as_other = other
            try:
                there = use(DATA_DIR, path)
            except OSError as e:
                log.warning("another account's name couldn't be saved as the one in use: %s", e)
                there = True  # it still counts until CLUTCH closes
            if there:
                self.feed.rename(as_other)
                self.accounts.reload(DATA_DIR, self.regions["killfeed"], t)
                log.info("you're playing on another account: using that name now")
                self.emit("account", {})
                slots = self.feed.slots(gray, w, h)
        if self.feed.in_sight and self._new_account:  # you're not on a new account after all
            self.finder, self._new_account = None, False
            self.emit("name_seen", {})
        elif self.finder is None and self.feed.unmatched >= UNSEEN and t - self.accounts.seen > UNSEEN_FOR:
            self.finder, self._new_account = NameFinder(self.regions["killfeed"]), True
        return slots

    def _hero_since(self, t: float) -> float:
        """Last time the current hero was seen at all (even a single frame)."""
        return max((v[0] for v in self._hero_seen if v[1] == self.auto_hero), default=float("-inf"))

    def hero_for_clip(self, start: float, end: float) -> str:
        """The hero seen while the clip was being played. 'Unknown' (so the recording itself gets
        checked) rather than a hero left over from earlier."""
        if self.manual_hero:
            return self.manual_hero
        for back in (6, 20):  # the play itself first, then the rest of the clip
            name = self.hero_det.verdict([v[1:] for v in list(self._hero_seen) if start - back <= v[0] <= end])
            if name:
                return name
        return "Unknown"

    def wanted_regions(self, t: float) -> dict[str, list]:
        """Which regions to grab this frame (the hero bar only when a hero check is due)."""
        want = {"elim": self.regions["elim"]}
        if self.hs or self.feed.ready or self.finder or (self._feed_snap_at is not None and t >= self._feed_snap_at):
            want["killfeed"] = self.regions["killfeed"]
        for _, _, key in self.bonus:
            want[key] = self.regions[key]
        if not self.manual_hero and self.hero_det.prints and t >= self._next_hero_check:
            want["hero"] = self.regions["hero"]
        if self.replays.due(t, self.feed.death_at):
            want.update(replayed.REGIONS)
        return want

    @staticmethod
    def color_regions() -> set[str]:
        return {"elim", "killfeed", *replayed.REGIONS}

    def process(self, crops: dict[str, np.ndarray], screen_w: int, screen_h: int, t: float
                ) -> Optional[ClipRequest]:
        was, self.replay = self.replay, self.replays.update(crops, t)
        if self.replay and not was:
            log.info("%s on screen", self.replay)
            if self.replay == replayed.PLAY:  # its title was up a moment before it counted
                self.combo.forget(self.replays.since)
                self.extra.kills = [k for k in self.extra.kills if k.t < self.replays.since]
        self.combo.over = bool(self.replay)  # a clip that's under way ends here
        if self.replay == replayed.PLAY:  # all of it happened before, so nothing in it counts
            return self._ended(t)
        elim = crops["elim"]
        new_kills = elims = self.kills.update(self.bars.count(elim, screen_w, screen_h), t)
        was_combo = self.combo.in_combo
        feed = crops.get("killfeed")
        gray = cv2.cvtColor(feed, cv2.COLOR_BGR2GRAY) if feed is not None and (self.hs or self.feed.ready) else None
        if self.finder and feed is not None and self.finder.update(feed, screen_w, screen_h, elims, t):
            self._guess_name()
        blows = []
        if self.feed.ready and gray is not None:
            blows = self.feed.update(self._whose_game(feed, gray, screen_w, screen_h, elims, t), new_kills, t, feed, screen_h)
            if self.replay:  # a kill cam: only what's surely yours, like a bomb that lands after you died
                blows = [ln for ln in blows if ln.theirs < 0]
                elims = sum(ln.banner for ln in blows)
            new_kills = len(blows)
            if self.feed.unmatched >= 12 and not self.stats["kills"] and not self._name_warned:
                self._name_warned = True
                self.emit("warn", {"msg": "CLUTCH hasn't seen your name in the kill feed yet, so no kills are "
                                          "counted. On another account? Add its name in Settings > Setup and test."})
        self._note_streak(t)
        alone = sum(1 for ln in blows if not ln.banner)
        self._owed = [o for o in self._owed if t - o <= self.feed.PAIR]
        late = min(elims, len(self._owed))
        del self._owed[:late]
        self._owed += [t] * alone
        if elims or alone:
            self.combo.add_elim(t, elims - late + alone)
        for i in range(new_kills):
            kill = self.combo.add_kill(t)
            self.victims.append(kill)
            self.extra.add_kill(kill)
            if self.session:
                self.session.kill(t, kill, self.hero)
            self._streak_blows += 1
            self.life_kills += 1
            log.info("final blow (%s)%s", self.hero,
                     ", seen in the kill feed only" if blows and not blows[i].banner else "")
            if blows:
                blows[i].kill = kill
            self.stats["kills"] += 1
            self.emit("kill", {"t": t, "total": self.stats["kills"]})
        if new_kills and self.snapshots:
            self.emit("kill_preview", {"img": self.bars.annotate(elim, screen_w, screen_h)})
            self._feed_snap_at = t + 0.5  # kill feed entry appears a moment later

        if feed is not None and self._feed_snap_at is not None and t >= self._feed_snap_at:
            self._feed_snap_at = None
            self.emit("killfeed_snap", {"img": feed.copy(), "screen_h": screen_h})
        if self.hs and gray is not None and self.feed.ready:
            # the headshot mark has to be on one of your own lines
            fresh = [ln for ln in self.feed.lines if ln.kill and not ln.kill.headshot and t - ln.born < 2]
            marked = set()
            for m in (self.hs.find(gray, screen_h) if fresh else ()):
                th, tw = self.hs._tpl.shape[:2]
                if self.feed.red_share(feed[m.y:m.y + th, m.x:m.x + tw]) >= HS_RED:
                    marked.add(self.feed.mark_slot(m.x, m.y, screen_h))
            for ln in fresh:
                if ln.seen == t and (ln.slot in marked or self.feed.headshot_on(ln, feed, screen_h)):
                    ln.kill.headshot = True
                    self.stats["headshots"] += 1
                    self.emit("headshot", {"t": t, "total": self.stats["headshots"]})
        elif self.hs and gray is not None:
            for _ in range(self.rises["headshot"].update(len(self.hs.find(gray, screen_h)))):
                if self.combo.mark_headshot(t):
                    self.stats["headshots"] += 1
                    self.emit("headshot", {"t": t, "total": self.stats["headshots"]})

        if self.env and feed is not None and self.feed.ready:
            for ln in self.feed.lines:
                if (ln.kill and not ln.kill.env and ln.seen == t and ln.x is not None and t - ln.born < 2
                        and (whole := self.feed.whole_line(ln, feed, screen_h)) is not None
                        and self.env.check(ln, whole)):
                    ln.kill.env = True
                    log.info("environmental kill (%s)", self.hero)

        if self.eat and not self.replay and feed is not None and self.feed.ready and self.hero in EATERS:
            for ln in self.feed.lines:
                if (not ln.kill and ln.seen == t and ln.x is not None and t - ln.born < 2
                        and (whole := self.feed.whole_line(ln, feed, screen_h)) is not None
                        and self.eat.check(ln, whole, t, self.feed.fresh(ln))):
                    self.extra.add_eat(t)
                    if self.session:
                        self.session.eat(t)
                    log.info("ate an ultimate (%s)", self.hero)

        if feed is not None and self.feed.ready:
            for ln in self.feed.lines:
                if (ln.kill and ln.seen == t and ln.x is not None and ln.ult_looks < ultkill.FRAMES and t - ln.born < 2
                        and ultkill.check(ln, self.feed.after_name(ln, feed, screen_h))):
                    ln.kill.ult = True
                    log.info("ultimate kill (%s)", self.hero)
                    self.emit("ult_kill", {"t": t})
            if self.feed.death(t):
                log.info("you died, %d final blows this life", self.life_kills)
                self.emit("death", {"t": t, "kills": self.life_kills})
                if self.session:
                    self.session.death(t)
                self.life_kills = 0

        if feed is not None and self.feed.ready:  # also when bots are clipped: those clips don't count for your rank
            for ln in self.feed.lines:
                if (ln.kill and not ln.kill.bot and ln.seen == t and ln.x is not None and ln.bot_looks < bots.LOOKS
                        and (whole := self.feed.whole_line(ln, feed, screen_h)) is not None):
                    ln.kill.bot = bots.check(ln, whole, self.s["heroes"].get("extra"))

        for w, b, key in self.bonus:
            if key in crops and self.rises[w.name].update(len(w.find(crops[key], screen_h))):
                self.combo.add_bonus(t, b["name"], b.get("points", 0.0), b.get("force_clip", False))
                self.emit("bonus", {"t": t, "name": b["name"]})

        if "hero" in crops:
            self._next_hero_check = t + self.s["detection"]["hero_check_seconds"]
            name, _score, points = self.hero_det.look(crops["hero"])
            self._hero_seen = [v for v in self._hero_seen if t - v[0] < 60]
            if name:
                self._hero_seen.append((t, name, points))
            now = self.hero_det.verdict([v[1:] for v in self._hero_seen if t - v[0] < 9])
            if now:
                self._hero_at = t
            if now and now != self.auto_hero:
                self.auto_hero = now
                self.emit("hero", {"hero": now, "auto": True})
            elif self.auto_hero and t - max(self._hero_at, self._hero_since(t)) > HERO_STALE:
                self.auto_hero = ""  # not seen for a while: better Unknown than the previous hero
                self.emit("hero", {"hero": "Unknown", "auto": True})
        if self.session:
            self.session.hero(t, self.hero)

        return self._ended(t, was_combo)

    def _ended(self, t: float, was_combo: bool = True) -> Optional[ClipRequest]:
        """The clip that's finished now, if there is one."""
        req = self._tick(t)
        if req:
            self._streak_clipped = True
            log.info("clip: %s, %d kills, %d headshots%s", req.label, req.kills, req.headshots,
                     f" ({req.reason})" if req.reason else "")
        if self.combo.in_combo and not was_combo:
            self._streak_clipped = True
            self.emit("combo", {"kills": len(self.combo.active["kills"])})
        if req:
            self.stats["clips"] += 1
        return req

    def _note_streak(self, t: float) -> None:
        """When a multi-kill ends without a clip, write down why: it's the only trace of a missed one."""
        c = self.combo
        if not c.streak_elims or t - c.streak_last <= c.cfg.get("streak_gap_seconds", STREAK_GAP):
            return
        if c.streak_elims >= c.cfg["min_kills"] and not self._streak_clipped:
            log.info("no clip: %d eliminations in a row, %d of them your final blows (the rule needs %d)",
                     c.streak_elims, self._streak_blows, c.cfg["min_kills"])
        c.streak_elims = self._streak_blows = 0
        self._streak_clipped = c.in_combo

    def process_full_frame(self, bgr: np.ndarray, t: float) -> Optional[ClipRequest]:
        """Convenience for offline tuning on recorded video (full BGR frames)."""
        gray = None
        crops = {}
        for k, r in self.wanted_regions(t).items():
            if k in self.color_regions():
                crops[k] = crop(bgr, r)
            else:
                gray = gray if gray is not None else cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
                crops[k] = crop(gray, r)
        return self.process(crops, bgr.shape[1], bgr.shape[0], t)

    def _tick(self, t: float) -> Optional[ClipRequest]:
        req = next_clip(self.combo, self.extra, self.hero, t)
        if req and req.bots and self.skip_bots:
            log.info("no clip: %s with %d kills, against bots", req.label, req.kills)
            self.emit("bots", {"req": req})
            return None
        return req

    def tick_idle(self, t: float) -> Optional[ClipRequest]:
        """Advance timers when not grabbing frames (paused / game not focused)."""
        req = self._tick(t)
        if req:
            self.stats["clips"] += 1
        return req

    def finish(self, t: float) -> Optional[ClipRequest]:
        """CLUTCH is closing: the play that is still going on, if it already makes a clip."""
        return self.tick_idle(t + 60)  # as if nothing more happened

    def debug_scores(self) -> dict:
        out = {"kill_banner": round(self.bars.last_best, 2)}
        if self.hs:
            out["headshot"] = round(self.hs.last_best, 3)
        return out


def grab_region(sct, mon: dict, region, color: bool = False) -> np.ndarray:
    x1, y1, x2, y2 = frac_to_px(region, mon["width"], mon["height"])
    shot = np.asarray(sct.grab({"left": mon["left"] + x1, "top": mon["top"] + y1,
                                "width": x2 - x1, "height": y2 - y1}))
    return cv2.cvtColor(shot, cv2.COLOR_BGRA2BGR if color else cv2.COLOR_BGRA2GRAY)


def teach_hero_from_screen(settings: dict, hero: str) -> str:
    """Grab the ability bar right now and store it as this hero's fingerprint."""
    import mss
    det = settings["detection"]
    hd = HeroDetector(DATA_DIR / "heroes", det["regions"]["hero"], det["hero_min_score"])
    with mss.mss() as sct:
        mon = sct.monitors[min(settings["general"]["monitor"], len(sct.monitors) - 1)]
        img = grab_region(sct, mon, det["regions"]["hero"])
    return str(hd.learn(hero, img))


def _low_priority() -> None:
    """This thread only gets the time nobody else wants."""
    if sys.platform == "win32":
        import ctypes
        k = ctypes.WinDLL("kernel32")
        k.GetCurrentThread.restype = ctypes.c_void_p
        k.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
        k.SetThreadPriority(k.GetCurrentThread(), -2)


def _nobody_there(path: Path) -> bool:
    """The hero scan found nothing: write that down, so the clip isn't scanned at every start. False if it was
    moved, deleted or named meanwhile: then nothing is written."""
    from .recorder import write_sidecar
    from .store import details
    try:
        with open(path, "rb"):  # while it's open Windows won't let it be moved, so its details can't be left behind
            meta = details(path, {})
            if meta.get("hero", "Unknown") != "Unknown":
                return False
            write_sidecar(path, {**meta, "hero": "Unknown", "hero_scanned": HERO_SCAN})
            return True
    except FileNotFoundError:
        return False


class LiveRunner:
    """Background thread: grab regions -> engine -> recorder. Talks to the UI only via emit()."""

    def __init__(self, settings: dict, emit: Emit):
        self.s = settings
        self.emit = emit
        self.paused = False
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._saver: Optional[threading.Thread] = None
        self._scan = threading.Event()  # a clip has no hero yet
        # Set by the window: give a clip its hero with ClipStore.file_hero, unless it's in use. Returns where the
        # clip is now, or None to try again later. Without a window, clips you kept are left alone.
        self.file_clip: Optional[Callable[[Path, str], Optional[Path]]] = None
        self._saves: "queue.Queue[Optional[ClipRequest]]" = queue.Queue()
        self.engine: Optional[Engine] = None
        self.search: Optional[NameFinder] = None  # you asked for another name, and it isn't found yet
        self.recorder = None
        self._reload_heroes = threading.Event()
        self._watching = False       # Overwatch is in front right now
        self._check = RecordCheck()
        self._length_waits = False   # OBS has to remember more or less, but not during a recording
        self._bare = False           # the recorder was reached in a hurry: its sound and picture aren't set up yet
        self.session = SessionLog(lambda: self.recorder, emit)
        self._record_key = threading.Lock()
        self.recording_ok_at = 0.0  # when OBS was last seen recording a real, moving picture (time.time())

    # ---- control --------------------------------------------------------
    def start(self) -> None:
        self._stop.clear()
        self.session.start()
        self._thread = threading.Thread(target=self._run, name="clipper-capture", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop watching. A clip that is being saved goes on in the background: see finish_saves."""
        self._stop.set()
        self.session.stop()
        self._watching_over(5)

    def finish_saves(self, timeout: float) -> bool:
        """For quitting: stop watching, and wait until every clip that was asked for is in Review, a play that was
        still going on included. False if that takes longer than `timeout` seconds; call it again to wait on.
        Works before or after stop(), from any thread."""
        self._stop.set()
        until = time.monotonic() + timeout
        if not self._watching_over(timeout):
            return False
        if self._saver:
            self._saver.join(max(0.0, until - time.monotonic()))
            return not self._saver.is_alive()
        return True

    def _watching_over(self, timeout: float) -> bool:
        if not self._thread:
            return True
        self._thread.join(max(0.0, timeout))
        return not self._thread.is_alive()

    def clip_now(self) -> None:
        now = time.monotonic()
        want = manual_seconds(self.s["recorder"])
        length = want or self.s["recorder"].get("replay_buffer_seconds", 30)
        kills = [k for k in list(self.engine.victims if self.engine else ()) if now - k.t <= length]
        self._saves.put(ClipRequest(start=now, end=now, kills=0, headshots=0, score=0.0, manual=True,
                                    bots=bots.all_bots(kills), seconds=want))

    def toggle_record(self) -> None:
        def work():
            rec = self.recorder
            if not rec or not hasattr(rec, "toggle_record"):
                self.emit("error", {"msg": "Full recording needs the OBS recorder (Settings > Recording)."})
                return
            with self._record_key:  # pressed twice: one after the other
                try:
                    self.session.sync()  # the last marks, on the clock of the recording that may end now
                    on, path = rec.toggle_record()
                    self.emit("record", {"on": on, "path": path})
                except Exception as e:  # noqa: BLE001
                    self.emit("error", {"msg": f"OBS recording failed: {e}"})
                    return
                self.session.started() if on else self.session.stopped(path)
        threading.Thread(target=work, daemon=True).start()

    def set_manual_hero(self, hero: str) -> None:
        if self.engine:
            self.engine.manual_hero = hero

    def set_snapshots(self, on: bool) -> None:
        """Setup wizard: emit a preview of each detected kill and a kill-feed snapshot."""
        self._snapshots = on
        if self.engine:
            self.engine.snapshots = on

    def reload_heroes(self) -> None:
        self._reload_heroes.set()

    def find_name(self) -> None:
        """You asked for it. It goes on until you confirm a name or stop it, also when a setting is saved meanwhile:
        the window hands `search` to the next runner."""
        self.search = NameFinder(self.s["detection"]["regions"]["killfeed"])
        if self.engine:
            self.engine.find_name(self.search)

    def stop_finding(self) -> None:
        self.search = None
        if self.engine:
            self.engine.finder = None

    def not_my_name(self, picture: np.ndarray) -> Optional[np.ndarray]:
        """The next best guess, if there is one."""
        finder = self.search or (self.engine and self.engine.finder)
        if not finder:
            return None
        finder.refuse(picture)
        guess = finder.guess()
        return guess[0] if guess else None

    # ---- threads --------------------------------------------------------
    def _save_all(self) -> None:
        """Only this thread closes the recorder: it may still be saving when the watching has stopped."""
        try:
            self._save_worker()
        finally:
            if self.recorder:
                self.recorder.close()

    def _save_worker(self) -> None:
        from .combo import SaveGate
        last_health = ""
        gate, last_skip_note = SaveGate(), float("-inf")
        self.session.sync()  # CLUTCH was closed during a recording: carry on with it, or finish it
        while True:
            try:
                req = self._saves.get(timeout=15)
            except queue.Empty:
                # health check: if OBS was closed, reopen it in the tray; if its buffer stopped, restart it
                if self.s["recorder"]["backend"] == "obs" and not self._stop.is_set():
                    last_health = self._obs_health(last_health)
                continue
            if req is None:
                return
            why = gate.check(req, req.end)  # when it was asked for: it may have waited here for a slow save
            if why:
                now = time.monotonic()
                if now - last_skip_note > 3:  # a held hotkey fires many times: say it once
                    self.emit("warn", {"msg": why})
                last_skip_note = now
                continue
            hero = self.engine.hero_for_clip(req.start, time.monotonic()) if self.engine else "Unknown"
            buf = self.s["recorder"].get("replay_buffer_seconds", 30)
            if req.duration + 4 > buf:
                self.emit("warn", {"msg": f"Combo lasted {req.duration:.0f}s but the replay buffer is {buf}s: "
                                          "the start may be cut. Raise it in OBS."})
            asked = time.monotonic()
            try:
                if self.recorder is None:
                    self._reach_recorder()
                path = self.recorder.save(req, hero)
                asked = max(asked, getattr(self.recorder, "asked_at", 0.0))
                if path:
                    # with longer clips of your own OBS remembers more, but the others stay as long as they were
                    part = req.seconds or (buf if manual_seconds(self.s["recorder"]) else 0)
                    gate.mark_saved(asked, part)  # not now: a play that ended while OBS was writing isn't in this clip
                    self.session.clip(asked, part or buf)
                    if hero == "Unknown":
                        self._scan.set()
                self.emit("clip", {"req": req, "hero": hero, "path": str(path) if path else ""})
            except Exception as e:  # noqa: BLE001
                self.emit("error", {"msg": f"Saving clip failed: {e}"})

    # ---- naming the hero afterwards --------------------------------------
    SCAN_WAIT = 5.0  # seconds between looks at whether you're still playing; only while a clip has no hero
    LATER = 30.0     # until a clip that was in use is tried again

    def _scan_worker(self) -> None:
        """The live scan didn't always know the hero: look at those clips themselves. That takes seconds for each,
        so it has its own thread, and it waits while you play."""
        _low_priority()
        self._scan.set()  # clips an earlier version, or an evening that ended early, left as Unknown
        failed: set[Path] = set()
        found: dict[Path, str] = {}  # clips that are in use: the hero they get as soon as they aren't
        while True:
            self._scan.wait(self.LATER if found else None)
            while not self._stop.is_set() and self._playing():
                self._stop.wait(self.SCAN_WAIT)
            if self._stop.is_set():
                return
            self._scan.clear()
            try:
                self._name_heroes(failed, found)
            except Interrupted:  # you're playing again, or CLUTCH closes
                self._scan.set()
            except Exception:  # noqa: BLE001 - the clips are fine without
                log.exception("looking for heroes in clips")

    def _playing(self) -> bool:
        from .winutil import foreground_process_name
        return foreground_process_name().lower() in {p.lower() for p in self.s["general"]["process_names"]}

    def _busy(self) -> bool:
        return self._stop.is_set() or self._playing()

    def _name_heroes(self, failed: set, found: dict) -> None:
        """Once per clip: those in Review, and those you kept before they had been looked at. Raises Interrupted
        when there's something better to do."""
        from .store import ClipStore
        if not self.engine or not self.engine.hero_det.prints:
            return
        store = ClipStore(self.s)
        todo = [it.path for it in store.unsure_clips(kept=self.file_clip is not None)
                if it.meta.get("hero_scanned") != HERO_SCAN and it.path not in failed]
        for path in set(found) - set(todo):
            del found[path]
        for path in todo:
            if self._busy():
                raise Interrupted()
            try:
                hero = found.get(path) or self.engine.hero_det.identify_clip(path, stop=self._busy)
                if not hero:
                    if not _nobody_there(path):
                        self._scan.set()  # you kept or renamed it meanwhile: look where it is now
                    continue
                found[path] = hero
                now = (self.file_clip or store.file_hero)(path, hero)
            except Interrupted:
                raise
            except OSError as e:  # another program has it: later
                log.info("%s can't get its hero yet: %s", path.name, e)
                continue
            except Exception as e:  # noqa: BLE001
                log.warning("hero scan of %s: %s", path.name, e)
                failed.add(path)  # not again until CLUTCH restarts
                found.pop(path, None)
                continue
            if now:
                del found[path]
                self.emit("relabeled", {"count": 1, "clips": [{"path": str(now), "old": str(path), "hero": hero}]})
            elif not path.exists():
                self._scan.set()

    def _obs_autolaunch(self) -> bool:
        rc = self.s["recorder"]
        if not self.s["general"].get("setup_done") and not rc.get("obs_password"):
            return False  # Setup opens it, after switching its connection on: that only works while OBS is closed
        return (rc["backend"] == "obs" and rc.get("launch_obs", True)
                and rc.get("obs_host") in ("localhost", "127.0.0.1"))

    def _reach_recorder(self) -> None:
        """A clip is waiting and there's no recorder: OBS may have been opened a moment ago. Its replay goes on
        meanwhile, so this takes a second or two at most. Raises if it isn't there."""
        from .recorder import make_recorder
        rc, until = self.s["recorder"], time.monotonic() + 1.5
        while True:
            try:  # don't start the replay buffer here: one that has only just started would pass for a clip
                rec = make_recorder({**rc, "auto_start_replay_buffer": False})
                break
            except Exception:  # noqa: BLE001
                if time.monotonic() >= until or self._stop.is_set():
                    raise
                time.sleep(0.3)
        rec.split_audio = bool(rc.get("split_audio", True))  # the file itself says if it has the tracks
        if hasattr(rec, "prepare_length"):
            try:
                rec.prepare_length(change=False)
            except Exception as e:  # noqa: BLE001 - then the clip may be longer than you asked for
                log.info("OBS's replay length: %s", e)
        self.recorder, self._bare = rec, True

    def _connect_recorder(self) -> None:
        """Connect to the recorder. If OBS is closed (and that option is on), open it hidden in the
        tray with its replay buffer on first, then wait for it to accept connections. Raises on failure."""
        from . import winutil
        from .recorder import make_recorder
        rc = self.s["recorder"]
        launched = False
        if self._obs_autolaunch() and not winutil.process_running("obs64.exe"):
            why = winutil.launch_obs_hidden()
            if why:
                self.emit("warn", {"msg": why})
            else:
                launched = True
        deadline = time.time() + (30 if launched else 0)  # a fresh OBS needs a few seconds
        while True:
            try:
                self.recorder = make_recorder(rc)
                break
            except Exception:  # noqa: BLE001
                self.recorder = None
                if time.time() >= deadline or self._stop.is_set():
                    raise
                time.sleep(1)
        self._prepare_recorder()
        self.emit("recorder", {"ok": True, "backend": rc["backend"]})
        if launched:
            self.emit("warn", {"msg": "Opened OBS in the tray with the replay buffer on."})

    def _prepare_recorder(self) -> None:
        self._bare = False
        if hasattr(self.recorder, "prepare_audio"):
            for wait in (0, 2, 3):  # a fresh OBS answers "not ready" for a moment
                self._stop.wait(wait)
                try:
                    self.recorder.prepare_audio()
                    break
                except Exception as e:  # noqa: BLE001 - clips still record, just without separate sounds
                    why = str(e)
            else:
                self.emit("warn", {"msg": f"Clips will have one combined sound track for now. {why}"})
        if hasattr(self.recorder, "prepare_video"):
            for wait in (0, 2, 3):
                self._stop.wait(wait)
                try:
                    quality = self.recorder.prepare_video()
                    if quality:
                        self.emit("warn", {"msg": f"Clips now record in {quality}."})
                    break
                except Exception as e:  # noqa: BLE001 - clips still record, just at OBS's own quality
                    why = str(e)
            else:
                self.emit("warn", {"msg": f"Couldn't switch OBS to 1080p60, so clips keep its current quality. {why}"})
        self._prepare_length()

    def _prepare_length(self) -> None:
        """Your own clips may be longer than what OBS remembers now."""
        self._length_waits = False
        if not hasattr(self.recorder, "prepare_length"):
            return
        for wait in (0, 2, 3):
            self._stop.wait(wait)
            try:
                self._length_waits = not self.recorder.prepare_length()
                return
            except Exception as e:  # noqa: BLE001 - clips still save, just not as long
                why = str(e)
        self.emit("warn", {"msg": f"Couldn't change how much OBS remembers, so your own clips may be shorter. {why}"})

    def _obs_health(self, last: str) -> str:
        """Runs every 15 s while idle. Returns the current problem text ('' if all good)."""
        from . import winutil
        try:
            if self.recorder is None or (self._obs_autolaunch() and not winutil.process_running("obs64.exe")):
                self.recorder = None  # OBS was closed: the old connection is dead
                self._connect_recorder()
            elif self._bare:
                self._prepare_recorder()
            elif self._length_waits:  # OBS was recording or streaming: maybe it's done now
                self._prepare_length()
            if hasattr(self.recorder, "ensure_buffer") and self.recorder.ensure_buffer():
                self.emit("warn", {"msg": "OBS's replay buffer had stopped. CLUTCH started it again."})
            self.session.sync()
            why = self._look_at_recording()
            if why:
                if why != last:  # you're in the game: say it there, not only in the window
                    self.emit("warn", {"msg": why})
                    log.warning("recording check: %s", why)
                    self.emit("recorder", {"ok": False, "msg": why})
                return why
            self.emit("recorder", {"ok": True, "backend": "obs"})
            return ""
        except Exception as e:  # noqa: BLE001
            if (self.s["recorder"].get("obs_host") in ("localhost", "127.0.0.1")
                    and not winutil.process_running("obs64.exe")):
                self.session.lost()  # OBS closed, so its recording ended too
            if str(e) != last:  # report each new problem once, not every 15 s
                self.emit("recorder", {"ok": False, "msg": str(e)})
            return str(e)

    def _look_at_recording(self) -> str:
        """While you play: is OBS capturing a real, moving picture? Costs about 20 ms every 15 s, off the
        detection thread."""
        if not self._watching or not hasattr(self.recorder, "picture"):
            self._check.reset()
            return ""
        problem = self._check.look(*self.recorder.picture())
        if self._check.good:
            self.recording_ok_at = time.time()
        return problem

    def _run(self) -> None:
        self._saver = None
        try:
            self._connect_and_watch()
        finally:  # also when it's stopped while still connecting
            self._saves.put(None)  # nothing can ask for a clip any more, so the saving ends after the last one
            self._scan.set()
            if not self._saver and self.recorder:
                self.recorder.close()

    def _connect_and_watch(self) -> None:
        try:
            self.engine = Engine(self.s, self.emit)
            self.engine.snapshots = getattr(self, "_snapshots", False)
            self.engine.session = self.session
            if self.search:
                self.engine.find_name(self.search)
        except Exception as e:  # noqa: BLE001
            self.emit("error", {"msg": str(e), "fatal": True})
            return
        try:
            self._connect_recorder()
        except Exception as e:  # noqa: BLE001
            self.recorder = None
            self.emit("recorder", {"ok": False, "msg": str(e)})

        self._saver = threading.Thread(target=self._save_all, name="clipper-save", daemon=True)
        self._saver.start()
        threading.Thread(target=self._scan_worker, name="clipper-heroes", daemon=True).start()

        try:
            self._watch()
            req = self.engine.finish(time.monotonic())
            if req:
                self._saves.put(req)
        except Exception:  # noqa: BLE001
            log.exception("watching stopped")
            self.emit("error", {"msg": "Capture crashed:\n" + traceback.format_exc(), "fatal": True})

    RETRY, SLOW = 1.0, 5.0  # seconds between tries when the screen can't be read, and once that has been said
    BLIND = 30.0            # say so after this long

    def _watch(self) -> None:
        """Look at the screen until stop(). Windows refuses that now and then (lock screen, Ctrl+Alt+Del, a UAC
        question), so whatever goes wrong with one look, there's a next one, with a play in progress still going."""
        import mss
        from . import winutil
        g = self.s["general"]
        period = 1.0 / max(1, g["fps"])
        procs = {p.lower() for p in g["process_names"]}
        focus_ok, next_focus = True, 0.0
        last_state, next_dbg = None, 0.0
        sct = mon = None
        broken, told, noted = None, False, float("-inf")  # since when; it was said; it was last in the log
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                if self._reload_heroes.is_set():
                    self._reload_heroes.clear()
                    self.engine.hero_det.reload()
                if g["only_when_overwatch_focused"] and t0 >= next_focus:
                    next_focus = t0 + 1.0
                    focus_ok = winutil.foreground_process_name().lower() in procs
                state = "paused" if self.paused else ("watching" if focus_ok else "waiting")
                if state != last_state:
                    self._watching = state == "watching"
                    self.emit("state", {"state": state})
                    last_state = state

                if state == "watching":
                    if sct is None:
                        sct = mss.mss()
                        mon = sct.monitors[min(g["monitor"], len(sct.monitors) - 1)]
                    colored = self.engine.color_regions()
                    crops = {k: grab_region(sct, mon, r, k in colored)
                             for k, r in self.engine.wanted_regions(t0).items()}
                    req = self.engine.process(crops, mon["width"], mon["height"], t0)
                    del crops
                else:
                    req = self.engine.tick_idle(t0)
                if req:
                    self._saves.put(req)
                broken = None
                if state == "watching":
                    if told:
                        told = False
                        log.info("the screen can be read again")
                        self.emit("screen", {"ok": True})
                    if t0 >= next_dbg:
                        self.emit("scores", self.engine.debug_scores())
                        next_dbg = t0 + 1.0
                # idle states poll slowly: no point burning cycles while you're in menus / alt-tabbed
                wait = period if state == "watching" else 0.5
            except Exception:  # noqa: BLE001
                broken = t0 if broken is None else broken
                if t0 - noted >= 60:
                    noted = t0
                    log.exception("couldn't look at the screen; trying again")
                sct = self._close_screen(sct)  # the next look starts afresh
                try:
                    req = self.engine.tick_idle(t0)
                    if req:
                        self._saves.put(req)
                except Exception:  # noqa: BLE001 - it's in the log
                    pass
                if last_state == "watching" and not told and t0 - broken >= self.BLIND:
                    told = True
                    self.emit("screen", {"ok": False, "msg": BLIND_MSG})
                wait = self.SLOW if told else self.RETRY
            self._stop.wait(max(0.0, wait - (time.monotonic() - t0)))
        self._close_screen(sct)

    @staticmethod
    def _close_screen(sct) -> None:
        try:
            if sct is not None:
                sct.close()
        except Exception:  # noqa: BLE001 - it may be what broke
            pass
