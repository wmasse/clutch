"""One evening with CLUTCH from start to finish: the real window, detection, recorder, files and pages together.

The game is drawn (tests/evening.py), or comes from one of the owner's recordings when they're on this PC: those are
only read. Everything CLUTCH writes goes to a temp folder. Time runs a few times faster than real."""
import copy
import json
import os
import sys
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path[:0] = [str(Path(__file__).resolve().parent.parent), str(Path(__file__).resolve().parent)]
import cv2  # noqa: E402
import send2trash  # noqa: E402
from PySide6.QtCore import QEvent, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from shiboken6 import isValid  # noqa: E402

import evening as V  # noqa: E402
from clipper import (backup, detect, engine, gui, library, montage_page as M, recorder, review_page,  # noqa: E402
                     sessions, settings as S, stats, store, widgets, winutil)
from clipper.recorder import read_sidecar  # noqa: E402

SPEED = 3
# Not 2.7 to 2.9 s apart: while the first banner goes away, CLUTCH takes a new one for it, and marks it ~0.1 s later.
TRIPLE = ((1.0, ""), (2.3, "hs"), (4.3, ""))
QUICK = ((.3, ""), (1.0, "hs"), (1.7, ""))
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows file locks")


def until(cond, secs=15):
    end = time.time() + secs
    while time.time() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return False


@pytest.fixture(scope="module")
def replay(tmp_path_factory):
    return V.make_clip(tmp_path_factory.mktemp("obs") / "replay.mp4")


class Evening:
    """One PC with CLUTCH on it. start() opens CLUTCH; quit() closes it; both can be done again."""

    def __init__(self, tmp, mp, replay, speed=SPEED, post_roll=1.5):
        self.tmp, self.mp, self.data = tmp, mp, tmp / "data"
        self.clock = V.Clock(speed)
        self.game, self.obs = V.Game(self.clock), V.OBS(tmp / "OBS", replay, self.clock)
        self.windows, self.events, self.pops, self.beeps, self.problems = [], [], [], [], []
        self.heavy = []  # work the window did while you were in the game
        self.data.mkdir()
        self._redirect(mp)
        s = copy.deepcopy(S.DEFAULTS)
        s["general"].update(setup_done=True, fps=15 * speed, minimize_to_tray=False)
        s["combo"]["post_roll_seconds"] = post_roll
        S.save_settings(s)
        self.teach()

    def _redirect(self, mp):
        for name, path in (("DATA_DIR", self.data), ("SETTINGS_PATH", self.data / "settings.json"),
                           ("CALIBRATION_PATH", self.data / "calibration.json"),
                           ("TEMPLATES_DIR", self.data / "templates")):
            mp.setattr(S, name, path)
        for m in (engine, gui, library, review_page, widgets, stats):
            mp.setattr(m, "DATA_DIR", self.data, raising=False)
        mp.setattr(engine, "TEMPLATES_DIR", self.data / "templates")
        mp.setattr(store, "THUMBS", self.data / "thumbs")
        mp.setattr(stats, "STATS_PATH", self.data / "stats.json")
        mp.setattr(M, "MONTAGES", self.tmp / "Montages")
        mp.setattr(M, "ENGINE", Path(__file__))  # there, but never started
        mp.setattr(M, "PYTHON", Path(sys.executable))
        mp.setattr(M.MontagePage, "make", lambda self: pytest.fail("a render was started"))
        d = copy.deepcopy(S.DEFAULTS)
        d["recorder"].update(review_dir=str(self.tmp / "Clips" / "Review"), save_dir=str(self.tmp / "Clips" / "Saved"),
                             export_dir=str(self.tmp / "Clips" / "Exports"))
        mp.setattr(S, "DEFAULTS", d)
        mp.setattr(gui, "DEFAULTS", d)
        # the outside world
        mp.setitem(sys.modules, "mss", type(sys)("mss"))
        sys.modules["mss"].mss = self.game.mss
        mp.setitem(sys.modules, "obsws_python", self.obs.module())
        mp.setattr(engine, "time", self.clock)
        mp.setattr(recorder, "time", self.clock)
        mp.setattr(engine, "queue", V.quick_queue(0.4))
        mp.setattr(sessions.Cutter, "WAIT", 0.3)
        mp.setattr(winutil, "foreground_process_name", lambda: "Overwatch.exe" if self.game.front else "explorer.exe")
        mp.setattr(winutil, "process_running", lambda n: self.obs.running if n == "obs64.exe" else self.game.front)
        mp.setattr(winutil, "launch_obs_hidden", self.obs.launch)
        mp.setattr(winutil, "beep", lambda kind="clip": self.beeps.append(kind))
        for name in ("starts_with_windows", "set_start_with_windows", "ensure_shortcuts"):
            mp.setattr(winutil, name, lambda *a, n=name: pytest.fail(n))
        mp.setattr(send2trash, "send2trash", lambda p: pytest.fail(f"to the Windows Recycle Bin: {p}"))
        mp.setattr(gui.MainWindow, "register_hotkeys", lambda self: None)  # they'd work in every program on this PC
        for box in ("warning", "critical", "information"):
            mp.setattr(gui.QMessageBox, box, lambda *a: self.problems.append(a[2]))
        mp.setattr(gui.QApplication, "quit", lambda: None)
        # what may not happen while you play
        for cls, name in ((widgets.Player, "load"), (widgets.ThumbHub, "_work")):
            real = getattr(cls, name)

            def spy(this, *a, _real=real, _name=f"{cls.__name__}.{name}", **k):
                if self.win and self.win.gaming:
                    self.heavy.append(_name)
                return _real(this, *a, **k)
            mp.setattr(cls, name, spy)

    def teach(self):
        """What the owner's PC has: their name, the headshot mark and a few heroes."""
        (self.data / "templates").mkdir()
        detect.imwrite(self.data / "player_name.png", V.name_picture())
        detect.imwrite(self.data / "templates" / "headshot.png", cv2.cvtColor(V.headshot_icon(), cv2.COLOR_BGR2GRAY))
        hd = detect.HeroDetector(self.data / "heroes", V.REGIONS["hero"])
        for i, h in enumerate(("Ana", "Mei", "Torbjörn")):
            hd.learn(h, V.bar(h, i))

    @property
    def win(self):
        return self.windows[-1] if self.windows else None

    def start(self, **recorder_settings):
        if recorder_settings:
            s = S.read_raw()
            s["recorder"].update(recorder_settings)
            S.save_settings(s)
        w = gui.MainWindow()
        self.windows.append(w)
        w.toast.pop = lambda title, sub="", *a: self.pops.append((title, sub))
        real = w.on_event
        w.bridge.event.disconnect()

        def listen(kind, d):
            if isValid(w):
                self.events.append((kind, d))
                real(kind, d)
        w.bridge.event.connect(listen)
        for page in (w.review, w.library.clip, w.matches.match):
            page.player.audio.setMuted(True)
        w.show()
        assert until(lambda: w.runner.recorder and self.obs.buffer and self.saw("recorder", ok=True)), self.events
        return w

    def quit(self):
        w = self.win
        w.quit()
        w.close()
        assert not w.runner._thread.is_alive()
        w.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def saw(self, kind, **want):
        return [d for k, d in self.events if k == kind and all(d.get(x) == v for x, v in want.items())]

    def in_game(self):
        self.game.front = True
        assert until(lambda: self.win.gaming)
        assert until(lambda: self.win.runner.engine.hero == self.game.hero), self.win.runner.engine.hero

    def leave_game(self):
        self.game.front = False
        assert until(lambda: not self.win.gaming)

    def clips(self):
        return self.win.store.review_clips()

    def titles(self):
        return [t for t, _ in self.pops]


@pytest.fixture
def pc(tmp_path, monkeypatch, replay):
    made = []

    def build(speed=SPEED, **k):
        made.append(Evening(tmp_path, monkeypatch, replay, speed, **k))
        return made[-1]
    q = QApplication.instance() or QApplication([])
    gui.T.Fonts.init()
    yield build
    for e in made:
        for w in e.windows:
            try:
                w._quitting = True
                if w.runner:
                    w.runner.stop()
                w.close()
                w.deleteLater()
            except RuntimeError:
                pass  # closed by the test
    q.sendPostedEvents(None, QEvent.DeferredDelete)
    q.processEvents()


def check_light(e):
    """What the window does while you play: next to nothing."""
    w = e.win
    assert not e.heavy, e.heavy
    assert w.review._loaded is None and w.review.player.player.source().isEmpty()
    assert w.library.clip.player.player.source().isEmpty() and w.matches.match.player.player.source().isEmpty()
    ticking = sorted(t.interval() for t in w.findChildren(QTimer) if t.isActive() and not t.isSingleShot())
    # look for new clips (skipped), write the stats, look for a new version (skipped), clean up
    assert ticking == [5000, 15000, 1800_000, 3600_000], ticking


def check_marks(marks, shown):
    """Each kill is marked when it was really on screen: CLUTCH believes a banner on the 2nd picture of it, or the
    3rd. Compared with the pictures it got, not with the script: a busy PC gives them late."""
    assert len(marks) == len(shown)
    for at, seen in zip(marks, shown):
        assert seen[0] - .05 <= at <= seen[2] + .05, (at, seen[:4])
    for (a, sa), (b, sb) in zip(zip(marks, shown), list(zip(marks, shown))[1:]):
        assert sb[0] - sa[2] - .01 <= b - a <= sb[2] - sa[0] + .01  # whatever the end of the clip was taken to be


# =============================================================================== the whole evening
def test_the_whole_evening(pc):
    e = pc(post_roll=S.DEFAULTS["combo"]["post_roll_seconds"])
    w = e.start()
    assert e.obs.profile["SimpleOutput", "RecTracks"] == "31" and e.obs.video.output_height == 1080
    w._go(1)
    w._go(0)
    e.in_game()
    began = e.game.play(*TRIPLE, (4.9, "assist"), (9.0, "died"))
    e.game.stalls = [(began + 2.2, .9)]  # the PC is too busy just when you get the second one
    for n in (1, 2, 3):
        assert until(lambda: len(e.saw("kill")) == n)
        check_light(e)
    assert until(lambda: e.saw("clip"))
    check_light(e)
    assert until(lambda: e.saw("death"))
    until(lambda: False, 1.5)  # long enough for the lines to leave the feed: they mustn't count again
    check_light(e)

    # ---- counted once, said once
    assert len(e.saw("kill")) == 3 and len(e.saw("headshot")) == 1 and len(e.saw("clip")) == 1
    assert len(e.obs.replays) == 1 and e.titles().count("Triple kill") == 1 and e.beeps == ["clip"]
    sub = next(sub for title, sub in e.pops if title == "Triple kill")
    assert "Ana" in sub and "3 kills" in sub
    assert not e.saw("error") and not e.problems and w.banner.isHidden()

    # ---- the clip in Review, and all of its details
    (it,) = e.clips()
    m = json.loads(it.path.with_suffix(".json").read_text(encoding="utf-8"))
    assert it.path.name.endswith("_Triple_3K_1HS.mp4") and not e.obs.replays[0].exists()
    assert (m["label"], m["kills"], m["headshots"], m["hero"], m["manual"]) == ("Triple", 3, 1, "Ana", False)
    assert m["audio_tracks"] == recorder.AUDIO_TRACKS and 15 < m["duration"] < 17 and m["captured_at"]
    assert m["score"] == 3.75 and [k["hs"] for k in m["markers"]] == [False, True, False]
    ago = [k["t_from_end"] for k in m["markers"]]
    assert all(-8.5 < t < -3 for t in ago)
    check_marks([e.obs.ended[0] + t for t in ago], [e.game.shown[i] for i in range(3)])
    assert ago[1] - ago[0] > 1.8  # that kill was on screen 0.8 s late, and so is its mark

    # ---- back at the desk: trim, keep
    e.leave_game()
    r = w.review
    assert until(lambda: r._loaded == it.path and r.player.player.duration() > 0)
    r.rename.setText("Sleep dart party")
    r.player.slider.set_trim(5000, 15000)
    r.keep()
    assert not e.problems and not e.clips() and "Saved" in e.titles()
    kept = e.data.parent / "Clips" / "Saved" / "Ana" / "Sleep dart party.mp4"
    assert kept.exists()
    k = read_sidecar(kept)
    assert k["trimmed"] and k["title"] == "Sleep dart party" and k["duration"] == pytest.approx(10, abs=.1)
    late = m["duration"] - 15
    assert [x["t_from_end"] for x in k["markers"]] == pytest.approx([t + late for t in ago], abs=.15)
    assert {x: k.get(x) for x in ("kills", "headshots", "hero", "captured_at", "audio_tracks", "score")} == \
           {x: m[x] for x in ("kills", "headshots", "hero", "captured_at", "audio_tracks", "score")}
    assert tracks_and_length(kept) == (5, pytest.approx(10, abs=.2))

    # ---- the Library finds it, and it can be marked as used
    w._go(1)
    g = w.library.grid
    for words, n in (("sleep dart", 1), ("ana", 1), ("3 kills", 1), ("zenyatta", 0)):
        g.search.setText(words)
        g._fill()
        assert len(g.shown()) == n, words
    g.search.clear()
    g._fill()
    g.used.setCurrentIndex(1)  # not used yet
    g._fill()
    assert len(g.shown()) == 1

    # ---- the Montage page picks it, then knows it's used
    w._go(2)
    page = w.montage_page
    assert page.currentIndex() == M.SETUP and page.chosen() == [kept]
    w._go(1)
    g._mark_used(g.shown()[0])
    assert read_sidecar(kept)["montages"] and not g.shown()
    g.clear_filters()
    assert len(g.shown()) == 1
    w._go(2)
    assert page.chosen() == []  # not by itself a second time
    page.unused.setChecked(True)
    assert not page._filtered()
    page.unused.setChecked(False)
    w._go(1)
    g.use_in_montage(g.shown())
    assert page.chosen() == [kept] and w.pages.currentIndex() == 2

    # ---- delete, undo
    w._go(1)
    g._delete(g.shown())
    assert not kept.exists() and not w.library.clips()
    assert w.stats.total("deleted") == 0  # it was kept once: that's what the keep rate says
    w.undo_delete()
    assert kept.exists() and read_sidecar(kept)["montages"] and w.stats.total("deleted") == 0
    before = read_sidecar(kept)
    assert "binned" not in before

    # ---- tomorrow
    totals = {f: w.stats.total(f) for f in stats.FIELDS}
    assert totals == dict(kills=3, headshots=1, clips=1, kept=1, deleted=0, deaths=1, ult_kills=0)
    e.quit()
    e.events.clear()
    w = e.start()
    assert {f: w.stats.total(f) for f in stats.FIELDS} == totals
    assert w.stats.d["heroes"]["Ana"]["kills"] == 3 and w.stats.d["best"]["label"] == "Triple"
    assert w.stats.d["best_life"]["kills"] == 3
    (again,) = w.library.clips()
    assert again.path == kept and read_sidecar(kept) == before and again.hero == "Ana"
    assert [b.meta["binned"]["reason"] for b in w.store.binned_clips()] == ["trimmed"]  # the full one, for 7 days
    assert not e.clips() and not e.problems
    until(lambda: False, .6)
    w.cleanup_review()  # the first quiet moment: today's backup, and nothing deleted
    assert until(lambda: backup.backups()) and backup.backups()[0].clips == 2
    assert kept.exists() and len(w.store.binned_clips()) == 1


def tracks_and_length(p):
    from clipper import editing
    i = editing.probe(p)
    return i.audio_streams, i.duration


# =============================================================================== a real recording
def _real_play():
    """A recording of at least three kills in which nobody else's banner shows: without the owner's taught name
    every banner counts. Only reads."""
    found = []
    for side in V.SAVED.rglob("*.json") if V.SAVED.exists() else ():
        m, video = read_sidecar(side), side.with_suffix(".mp4")
        ago = [k["t_from_end"] for k in m.get("markers") or []]
        if len(ago) >= 3 and -12 < min(ago) and max(ago) < -2 and video.exists() and m.get("hero", "Unknown") != "Unknown":
            found.append((video.stat().st_size, video, m, ago))
    for _, video, m, ago in sorted(found, key=lambda f: f[0])[:4]:
        length = recorder._about(video).get("duration", 0)
        first = max(0.0, length + min(ago) - 1.6)
        size, pics = V.film(video, first)
        eng = engine.Engine(copy.deepcopy(S.DEFAULTS))
        hits = []
        for i, img in enumerate(pics["elim"]):
            n = eng.kills.update(eng.bars.count(img, *size), i / 15)
            hits += [(i, first + i / 15 - length)] * n
        if len(hits) == len(ago) and all(abs(a - b) < .6 for a, b in zip(sorted(h for _, h in hits), sorted(ago))):
            return size, pics, m, hits
    return None


def test_a_real_recording(pc):
    e = pc()
    (e.data / "player_name.png").unlink()  # the drawn one: this is another player
    play = _real_play()
    if not play:
        pytest.skip("none of the owner's recordings here")
    size, pics, m, hits = play
    for p in (e.data / "heroes").glob("*.png"):
        p.unlink()
    hd = detect.HeroDetector(e.data / "heroes", V.REGIONS["hero"])
    hd.learn("Someone else", V.bar("Mei", 3))
    for img in pics["hero"]:
        try:
            hd.learn(m["hero"], cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
            break
        except ValueError:
            continue  # icons covered or on cooldown
    e.game.size = size
    e.game.film = e.clock.monotonic() + 1e6, 15, pics  # a black screen until it begins
    e.start()
    assert until(lambda: e.win.gaming)
    until(lambda: False, .5)
    e.game.film = e.clock.monotonic(), 15, pics
    assert until(lambda: e.saw("clip"))
    check_light(e)
    assert len(e.saw("kill")) == len(hits)
    e.leave_game()
    (it,) = e.clips()
    assert it.meta["kills"] == len(hits) == m["kills"] and it.hero == m["hero"]
    ago = [k["t_from_end"] for k in it.meta["markers"]]
    # the kill was believed on picture i, so the one before it showed the banner too
    check_marks([e.obs.ended[0] + t for t in ago],
                [[t for t, n in e.game.film_seen if n >= i - 1] for i, _ in hits])
    assert e.titles().count(f"{it.meta['label']} kill") == 1 and not e.problems


# =============================================================================== when things go wrong
def test_obs_closes_and_comes_back_mid_match(pc):
    e = pc()
    w = e.start(launch_obs=False)
    e.in_game()
    e.obs.close()
    assert until(lambda: e.saw("recorder", ok=False)) and "OBS" in w.banner.text()
    e.game.play(*QUICK)
    assert until(lambda: "Clip not saved" in e.titles() or e.saw("clip"))
    assert "Clip not saved" in e.titles(), "a clip that wasn't saved was announced as saved"
    assert not e.clips() and w.stats.total("clips") == 0
    e.obs.open()
    assert until(lambda: e.obs.buffer) and until(lambda: e.saw("recorder", ok=True)[1:])
    e.game.play(*QUICK)
    assert until(lambda: [d for d in e.saw("clip") if d["path"]])
    assert "Triple kill" not in e.titles()  # not over the game
    e.leave_game()
    assert len(e.clips()) == 1 and len(e.saw("kill")) == 6 and e.titles().count("Triple kill") == 1
    assert w.banner.isHidden()  # nor does it still say that OBS can't be reached


def test_obs_is_opened_again_by_itself(pc):
    e = pc()
    w = e.start()
    e.in_game()
    e.obs.close()
    assert until(lambda: e.obs.launches == 1 and len(e.saw("recorder", ok=True)) >= 2)
    e.game.play(*QUICK)
    assert until(lambda: e.saw("clip")) and len(e.clips()) == 1 and e.obs.launches == 1 and w.banner.isHidden()


@windows_only
def test_files_in_use_while_saving(pc):
    e = pc()
    w = e.start()
    e.in_game()
    e.obs.hold = 1.5  # nobody can move the new replay for 4.5 s of game time
    e.game.play(*QUICK)
    assert until(lambda: e.saw("clip"))
    (it,) = e.clips()
    assert it.meta["kills"] == 3 and len(it.meta["markers"]) == 3 and not e.saw("error")
    assert not list(e.obs.folder.glob("Replay*"))
    e.leave_game()
    assert until(lambda: w.review._loaded == it.path)
    with open(it.path, "rb"):  # another program has it open
        w.review.keep()
        assert e.problems and [c.path for c in e.clips()] == [it.path] and not w.library.clips()
        assert read_sidecar(it.path)["kills"] == 3 and w.stats.total("kept") == 0
    e.problems.clear()
    w.review.keep()
    assert not e.problems and not e.clips() and len(w.library.clips()) == 1 and w.stats.total("kept") == 1


def test_overwatch_closes_in_the_middle_of_it(pc):
    e = pc()
    e.start()
    e.in_game()
    e.game.play(*QUICK)
    assert until(lambda: len(e.saw("kill")) == 3)
    e.leave_game()
    assert not e.saw("clip")
    assert until(lambda: e.saw("clip"))
    (it,) = e.clips()
    assert it.meta["kills"] == 3 and it.hero == "Ana" and e.titles().count("Triple kill") == 1
    assert until(lambda: len(e.win.review.items) == 1)  # you're looking at the window: it shows up


def test_looking_away_for_a_moment_counts_nothing_twice(pc):
    e = pc()
    e.start()
    e.in_game()
    e.game.play((1, ""), (1.4, ""), (6, ""))
    assert until(lambda: len(e.saw("kill")) == 2)
    e.leave_game()
    e.in_game()
    assert until(lambda: e.saw("clip")) and len(e.saw("kill")) == 3
    assert [c.meta["kills"] for c in e.clips()] == [3]


@pytest.mark.parametrize("how", ["quit", "settings"])
def test_closing_or_saving_settings_while_a_clip_is_saved(pc, how):
    e = pc()
    w = e.start()
    e.in_game()
    e.game.play(*QUICK)
    assert until(lambda: e.obs.replays)
    if how == "settings":
        w.apply_settings()
        assert until(lambda: len(e.clips()) == 1 and e.clips()[0].meta.get("kills") == 3)
        assert until(lambda: e.saw("clip")) and not e.saw("error")
        return
    w.quit()  # after this the program ends, and its threads with it
    (it,) = e.clips()
    assert it.meta["kills"] == 3 and len(it.meta["markers"]) == 3 and it.hero == "Ana"
    assert stats.Stats(e.data / "stats.json").total("clips") == 1


def test_pausing(pc):
    e = pc()
    w = e.start()
    e.in_game()
    w.toggle_pause()
    assert until(lambda: e.saw("state", state="paused")) and e.beeps[-1] == "off"
    grabs = e.game.grabs
    e.game.play((.5, ""), (1.5, ""), (2.5, ""))
    until(lambda: False, 2)  # their banners are gone by then
    assert e.game.grabs == grabs and not e.saw("kill")
    w.toggle_pause()  # their lines are still in the feed, but they're old
    assert until(lambda: w.gaming)
    until(lambda: False, 1.5)
    assert not e.saw("kill") and not e.saw("clip")
    e.game.play(*QUICK)
    assert until(lambda: len(e.saw("kill")) == 3)
    w.toggle_pause()  # in the middle of it: what you did still gets saved
    assert until(lambda: e.saw("clip")) and len(e.saw("kill")) == 3
    assert [c.meta["kills"] for c in e.clips()] == [3]


@pytest.mark.parametrize("closed", [False, True])
def test_hero_found_after_the_clip(pc, monkeypatch, closed):
    """The ability bar said nothing while you played. The scan of the clip afterwards does, in the same evening or
    the next time CLUTCH starts. Only what it reads in the picture is pretended."""
    looked = []
    monkeypatch.setattr(detect.HeroDetector, "identify_clip", lambda self, p, *a, **k: looked.append(Path(p)) or "Mei")
    monkeypatch.setattr(engine.LiveRunner, "SCAN_WAIT", .2)
    e = pc()
    (e.data / "heroes" / "Ana.png").unlink()  # not taught yet, so the bar on screen is nobody's
    w = e.start()
    e.game.hero = "Unknown"
    e.in_game()
    e.game.play(*QUICK, (2.4, "died"))
    assert until(lambda: e.saw("clip"))
    assert e.saw("clip")[0]["hero"] == "Unknown" and not looked and not e.saw("relabeled")  # not while you play
    totals = {f: w.stats.total(f) for f in stats.FIELDS}
    assert totals == dict(kills=3, headshots=1, clips=1, kept=0, deleted=0, deaths=1, ult_kills=0)
    assert not w.stats.d["heroes"]
    if closed:
        e.quit()
        e.events.clear()
        e.game.front = False
        w = e.start()
    else:
        e.leave_game()
    assert until(lambda: e.saw("relabeled"))
    (it,) = e.clips()
    assert it.hero == "Mei" and looked == [it.path]
    for d in (w.stats.d, stats.Stats(e.data / "stats.json").d):
        assert d["heroes"] == {"Mei": {"kills": 3, "headshots": 1, "clips": 1, "deaths": 1}} and "unnamed" not in d
        assert d["best"]["hero"] == d["best_life"]["hero"] == "Mei"
    assert {f: w.stats.total(f) for f in stats.FIELDS} == totals and not e.problems


@pytest.mark.parametrize("watching", [False, True])
def test_clip_kept_before_its_hero_is_known(pc, monkeypatch, watching):
    """Kept in the middle of a match, without a hero. After the game it gets its hero, folder and stats: right away,
    or when you've closed it if you're watching it."""
    looked = []
    monkeypatch.setattr(detect.HeroDetector, "identify_clip", lambda self, p, *a, **k: looked.append(Path(p)) or "Mei")
    monkeypatch.setattr(engine.LiveRunner, "SCAN_WAIT", .2)
    monkeypatch.setattr(engine.LiveRunner, "LATER", .3)
    e = pc()
    (e.data / "heroes" / "Ana.png").unlink()
    w = e.start()
    e.game.hero = "Unknown"
    e.in_game()
    e.game.play(*QUICK)
    assert until(lambda: e.saw("clip"))
    w.review.refresh()
    w.review.rename.setText("Blizzard")
    w.review.keep()
    (kept,) = w.library.clips()
    assert kept.path.parent.name == "Unknown" and not looked and not w.stats.d["heroes"]
    w._go(1)
    if watching:
        w.library.open_clip([kept], 0)
    e.leave_game()
    if watching:
        assert until(lambda: looked)
        until(lambda: False, 1)
        assert kept.path.exists() and not e.saw("relabeled") and w.library.clip.player.player.duration() > 0
        w.library.clip.close_clip()
    assert until(lambda: e.saw("relabeled"))
    new = e.data.parent / "Clips" / "Saved" / "Mei" / "Blizzard.mp4"
    assert new.exists() and not kept.path.exists() and len(looked) == 1
    m = read_sidecar(new)
    assert (m["hero"], m["title"], m["kills"], len(m["markers"])) == ("Mei", "Blizzard", 3, 3)
    assert [(c.path, c.hero) for c in w.library.grid.shown()] == [(new, "Mei")]
    assert stats.Stats(e.data / "stats.json").d["heroes"] == {"Mei": {"kills": 3, "headshots": 1, "clips": 1}}
    assert w.stats.total("kept") == 1 and not e.problems and w.banner.isHidden()


# =============================================================================== a full recording
def test_a_full_recording(pc):
    e = pc(speed=1)  # its file is found by the clock on the wall
    w = e.start()
    e.in_game()
    w.toggle_record()
    assert until(lambda: e.saw("record", on=True)) and until(lambda: w.runner.session.live)
    began = e.obs.recording[1]
    e.game.play((.6, ""), (1.4, "hs"), (2.2, ""))
    assert until(lambda: e.saw("clip"))
    w.toggle_record()
    assert until(lambda: e.saw("recording")), e.events[-5:]
    (rec,) = sessions.list_recordings()
    assert rec.path == e.obs.recordings[0] and rec.meta["kills"] == 3 and rec.meta["hero"] == "Ana"
    assert [m["hs"] for m in rec.meta["markers"]] == [False, True, False]
    check_marks([began + m["t"] for m in rec.meta["markers"]], [e.game.shown[i] for i in range(3)])
    assert len(e.clips()) == 1 and not e.problems  # the clip of it was saved as always

    # ---- the Matches page: quiet while you play, there when you're back
    assert w.pages.currentIndex() == 0
    w._go(5)
    page = w.matches
    until(lambda: False, .3)
    assert not page.items and not page._reading and w.gaming
    assert w.banner.isHidden()
    e.leave_game()
    assert until(lambda: [r.path for r in page.items] == [rec.path])
    assert until(lambda: page.moments_of(page.items[0]))
    page.open_match(page.items[0])
    v = page.match
    assert until(lambda: v.player.player.duration() > 0)
    v.player.slider.set_trim(300, 1700)  # part of it: the whole play was a clip already
    e.game.front = True  # you go back in right away: it waits
    v.make_range()
    assert until(lambda: w.gaming) and v.player.player.source().isEmpty()
    until(lambda: False, .7)
    assert page.running and len(e.clips()) == 1
    e.leave_game()
    assert until(lambda: not page.running and len(e.clips()) == 2)
    (cut,) = [c for c in e.clips() if c.meta.get("from_recording")]
    assert cut.meta["from_recording"]["file"] == rec.path.name and cut.meta["duration"] == pytest.approx(1.4, abs=.5)
    assert rec.path.exists() and not e.problems and w.nav_btns[5].text() == "MATCHES"
