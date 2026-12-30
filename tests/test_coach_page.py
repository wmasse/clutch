"""The Coach page and the line of videos behind it."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import ModuleType

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest  # noqa: E402
from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QLabel, QPushButton  # noqa: E402

from clipper import coach_board as B, coach_page as C  # noqa: E402
from clipper.coach import advice, line as L, reports  # noqa: E402
from test_coach import game  # noqa: E402
from test_matches_page import record, until  # noqa: E402
from test_overnight_bugs import win  # noqa: E402,F401


def flick(t, kind="clean", size=12.0, off=0.0, scoped=False, hero="Widowmaker", kill=False):
    return {"t": t, "kind": kind, "scoped": scoped, "size": size, "off": off, "top": 300.0, "settle": .1,
            "fixes": 0, "side": 0.0, "kill": kill, "hero": hero}


def report(video, when="2026-12-25T20:00:00", kind="recording", aim=(), **more):
    m = game()
    work, good = advice.pick(advice.findings(m, lambda t: "Widowmaker"))
    r = {"v": reports.VERSION, "key": reports.key(video), "video": str(video), "name": video.name, "kind": kind, "captured_at": when,
         "made_at": "2026-12-25T21:00:00", "seconds": 600.0, "hero": "Widowmaker", "heroes": [], "label": "",
         "practice": False, "match": m, "aim": list(aim), "figures": advice.figures(m),
         "work": [f.to_dict() for f in work], "good": [f.to_dict() for f in good],
         "verdict": advice.verdict(m, work, good), **more}
    reports.save(json.loads(json.dumps(r)))
    return r


@pytest.fixture
def page(win, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(reports, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(C.sessions, "list_recordings", lambda: [
        C.ClipItem(p, json.loads(p.with_suffix(".json").read_text())) for p in sorted((tmp_path / "M").glob("[ot][nw][eo].mp4"))])
    record(tmp_path / "M", "one", [100])
    record(tmp_path / "M", "two", [50, 90], day=24)
    (tmp_path / "M" / "two.mp4").write_bytes(b"y" * 4000)
    monkeypatch.setattr(L.Line, "playing", lambda self: False)
    p = win.coach
    monkeypatch.setattr(p.line, "_start", lambda v: (setattr(p.line, "now", v), p.line.changed.emit()))
    win.show()
    win._go(win.page_at("coach"))
    p.folder = tmp_path / "M"
    return p


def rows(p):
    """The videos on the board, matches first."""
    return p.list.entries


def card(p, i):
    return p.list.say(i)


def click(p, i, button=False):
    """The card itself, near its bottom left corner, or its button."""
    p.list.verticalScrollBar().setValue(0)
    r = p.list.visualRect(p.list.model().index(i))
    QTest.mouseClick(p.list.viewport(), Qt.LeftButton, pos=p.list.button_rect(i).center() if button else r.bottomLeft() + QPoint(12, -12))


def item(key, **more):
    return {"key": key, "title": f"Pattern {key}", "seen": "Seen in 3 of 4 matches.", "why": "It costs fights.", "do": "Wait for your team.",
            "drill": "Count to two.", "good": False, "count": 3, "of": 4, "position": False, "change": "", "trend": [],
            "moments": [], **more}


@pytest.fixture
def habits(monkeypatch):
    """Stands in for coach/habits.py: says what you put in it, and remembers what it was asked."""
    h = ModuleType("clipper.coach.habits")
    h.asked, h.says = [], {"matches": 0, "clips": 0, "need": "Record 3 matches first.", "items": []}
    h.habits = lambda found, hero="", picture=None: (h.asked.append((len(found), hero)), h.says)[1]
    monkeypatch.setitem(sys.modules, "clipper.coach.habits", h)
    monkeypatch.setattr(sys.modules["clipper.coach"], "habits", h, raising=False)
    return h


def texts(w):
    return " ".join(x.text() for x in w.findChildren(QLabel))


def test_videos_are_listed_and_a_review_opens(page):
    report(page.folder / "one.mp4")
    page.refresh()
    until(lambda: any(e.report for e in rows(page)))
    one, two = card(page, 0), card(page, 1)
    assert one.state == B.DONE and one.head == "You stay in fights that are gone" and not one.action
    assert one.figures == [("5", "kills"), ("4", "deaths"), ("2\u20133", "fights")] and one.fights == ["lost"] * 3 + ["won"] * 2
    assert "2 won, 3 lost" in one.spoken() and "You stay in fights that are gone" in one.spoken()
    assert two.state == B.TODO and two.action == "Review" and two.kicker == "Not reviewed yet"
    click(page, 0)
    assert page.views.currentIndex() == C.REVIEW and page.head.isHidden()
    said = texts(page.view.side)
    assert "You stay in fights that are gone" in said and "Learned from" not in said and "Counterwatch" not in said and "It can't tell where people stood" in said
    assert "None" not in said
    page.show_games()
    assert page.views.currentIndex() == C.GAMES and not page.head.isHidden()


def test_a_time_in_the_review_goes_to_that_moment(page, monkeypatch):
    report(page.folder / "one.mp4")
    page.refresh()
    until(lambda: any(e.report for e in rows(page)))
    page.press(rows(page)[0])
    went = []
    monkeypatch.setattr(page.view, "load", lambda: went.append(page.view._at))
    page.view.unload()
    page.view.side.findChildren(C.FindingCard)[0].times[0].click()
    decision = page.view.e.report["work"][0]["moments"][0][2]
    assert went == [decision - C.FindingCard.BEFORE]


def test_a_review_by_an_older_coach_is_made_again_once_and_stays_readable(page):
    report(page.folder / "one.mp4", v=reports.VERSION - 1)
    report(page.folder / "two.mp4")
    page.refresh()
    until(lambda: page.line.now)
    assert Path(page.line.now).name == "one.mp4" and page.line.left == 1
    page.press(next(e for e in rows(page) if e.report and e.path.name == "one.mp4"))
    assert page.views.currentIndex() == C.REVIEW and page.line.left == 1     # opens, and isn't taken out of the line
    page.line.drop()
    page.refresh()
    QTest.qWait(300)
    assert not page.line.left                                                # you stopped it: it stays stopped


def test_old_reviews_are_left_alone_when_you_turned_that_off(page):
    page.win.s["coach"]["auto_recordings"] = False
    report(page.folder / "one.mp4", v=reports.VERSION - 1)
    page.refresh()
    until(lambda: any(e.report for e in rows(page)))
    assert not page.line.left


def test_a_review_of_a_deleted_video_can_still_be_read(page):
    report(page.folder / "one.mp4")
    (page.folder / "one.mp4").unlink()
    page.refresh()
    until(lambda: any(e.report for e in rows(page)))
    e = next(e for e in rows(page) if e.report)
    assert e.path is None
    page.press(e)
    assert page.view.missing.isVisible() and not page.view.again.isVisible()


def test_pressing_review_puts_it_in_line_and_again_takes_it_out(page):
    until(lambda: len(rows(page)) == 3)  # and one clip
    click(page, 1, button=True)
    until(lambda: page.line.now)
    page.line.stage, page.line.pct = "Watching the game", 41.6
    page._line_changed()
    assert "left" in page.win.nav_btns[page.win.page_at("coach")].text()
    assert card(page, 1).action == "Cancel" and "42%" in card(page, 1).kicker and card(page, 1).head == "Watching the game"
    click(page, 1)  # beside the button: nothing is cancelled by accident
    assert page.line.left
    click(page, 1, button=True)
    assert not page.line.left and card(page, 1).action == "Review"


def test_a_double_click_does_not_take_it_out_again(page):
    until(lambda: len(rows(page)) == 3)  # and one clip
    at = page.list.button_rect(1).center()
    QTest.mouseClick(page.list.viewport(), Qt.LeftButton, pos=at)
    QTest.mouseDClick(page.list.viewport(), Qt.LeftButton, pos=at)
    assert page.line.left == 1


def test_waiting_says_what_it_waits_for(page):
    until(lambda: len(rows(page)) == 3)  # and one clip
    page.line.set_gaming(True)
    page.press(rows(page)[0])
    assert card(page, 0).state == B.WAITING and card(page, 0).head == "Starts when you leave the game"


def test_new_videos_are_reviewed_by_themselves_unless_you_dont_want_that(page):
    page.on_event("clip", {"path": "a.mp4"})
    page.on_event("recording", {"path": "b.mp4"})
    assert [j for j, _ in page.line.jobs] == ["b.mp4", "a.mp4"]
    assert page.line.jobs[1][1] > time.monotonic() + 5      # a clip is left alone for a moment
    page.line.drop()
    page.win.s["coach"].update(auto_clips=False, auto_recordings=False)
    page.on_event("clip", {"path": "a.mp4"})
    page.on_event("recording", {"path": "b.mp4"})
    assert not page.line.left


def test_what_went_wrong_is_said_at_the_video(page):
    until(lambda: len(rows(page)) == 3)  # and one clip
    page.line.failed.emit(str(rows(page)[0].path), "This video is too small.")
    page._line_changed()
    s = card(page, 0)
    assert s.state == B.FAILED and s.sub == "This video is too small." and s.action == "Try again" and s.sub in s.spoken()
    page.list.grab()


def test_aim_waits_for_enough_and_then_speaks(page):
    page.show_aim()
    until(lambda: page.reports is not None and page.aim.isVisible())
    assert "Not enough" in page.aim.hip.say.text()
    for i in range(6):  # 6 videos, 40 flicks each, nearly all too far
        p = page.folder / f"v{i}.mp4"
        p.write_bytes(bytes([i]) * 5000)
        report(p, f"2026-12-1{i}T20:00:00", aim=[
            {**flick(j * 3.0, "over" if j % 5 < 2 else "under" if j % 20 == 4 else "clean", 5.0 + j % 15, 2.0),
             "settle": .2 if j % 5 < 2 else .1} for j in range(40)])
    page.refresh()
    until(lambda: len(page.reports) == 6)
    page.aim.fields["dpi"].setValue(1600)
    page.aim.fields["sens"].setValue(6)
    assert page.aim.hip.advice["say"] == "lower" and page.aim.hip.advice["new"] == 5.4
    assert "5.4" in page.aim.hip.new.text() and "14.4 cm" in page.aim.cm.text()
    assert "Not enough" in page.aim.scoped.say.text() and len(page.aim.trend.points) == 6
    assert reports.sens_history()[-1]["sens"] == 6 and page.win.s["coach"]["dpi"] == 1600


# ---------------------------------------------------------------- the first screen
def many(page, n=160):
    """Clips made up in memory: nothing on disk."""
    more = [C.Entry(page.folder / f"c{i}.mp4", {"hero": "Ana", "kills": 2, "title": f"Clip {i}"}, "clip", "2026-12-20T10:00:00", f"c{i}")
            for i in range(n)]
    page.entries = [*page.entries, *more]
    page._fill()


def test_matches_come_first_and_clips_are_one_line(page):
    until(lambda: len(rows(page)) == 3)  # and one clip
    many(page)
    b = page.list
    kinds = [e.kind for e in b.entries[:len(b._rects)]]
    assert kinds[:2] == ["recording"] * 2 and set(kinds[2:]) == {"clip"} and 2 <= len(kinds[2:]) <= C.FEW_CLIPS
    assert len({r.top() for r in b._rects[2:]}) == 1
    assert page.all_btn.text() == "Review all 2 matches"
    page.review_all()
    assert page.line.left == 2  # never the clips
    page.line.drop()
    page.heads[1].all.click()
    assert page.filter.value() == "clip" and len(b._rects) == 161 and page.all_btn.text() == "Review all 161 clips"
    t = time.perf_counter()
    page._fill()
    b.grab()
    assert time.perf_counter() - t < 1.0


def test_the_keys_go_through_the_cards_and_open_one(page):
    until(lambda: len(rows(page)) == 3)  # and one clip
    many(page)
    b = page.list
    b.setFocus()
    b.setCurrentIndex(b.model().index(0))
    QTest.keyClick(b, Qt.Key_Down)
    assert b.currentIndex().row() == 1
    QTest.keyClick(b, Qt.Key_Down)
    assert b.current().kind == "clip" and b.verticalScrollBar().value() > 0
    QTest.keyClick(b, Qt.Key_Right)
    assert b.currentIndex().row() == 3
    QTest.keyClick(b, Qt.Key_End)
    assert b.currentIndex().row() == len(b._rects) - 1
    QTest.keyClick(b, Qt.Key_Home)
    assert b.currentIndex().row() == 0 and b.verticalScrollBar().value() == 0
    QTest.keyClick(b, Qt.Key_Return)
    assert page.line.left == 1


def test_a_new_list_leaves_the_page_where_it_was(page):
    until(lambda: len(rows(page)) == 3)  # and one clip
    many(page)
    page.filter.set_index(1)
    page.list.verticalScrollBar().setValue(500)
    page._fill()
    assert page.list.verticalScrollBar().value() == 500


def test_with_no_match_it_says_how_to_record_one(page):
    until(lambda: len(rows(page)) == 3)  # and one clip
    page.entries = []
    page._fill()
    said = texts(page.start)
    assert page.start.isVisible() and "Press Alt+O in a match to record it" in said and "clip" not in said.lower()
    page.win.s["general"]["record_hotkey"] = ""
    page._fill()
    assert "Choose a key" in texts(page.start)


def test_the_window_can_be_small_or_very_wide(page):
    until(lambda: len(rows(page)) == 3)  # and one clip
    many(page, 9)
    for w, h in ((960, 600), (2560, 1400)):
        page.win.resize(w, h)
        QTest.qWait(50)
        b = page.list
        assert all(0 <= r.left() and r.right() <= b.viewport().width() for r in b._rects)
        b.grab()


# ---------------------------------------------------------------- patterns
def test_the_strongest_pattern_is_on_top_and_a_moment_opens_that_game(page, habits, monkeypatch):
    r = report(page.folder / "one.mp4")
    habits.says = {"matches": 4, "clips": 1, "need": "", "items": [
        item("well", good=True), item("a", position=True, change="Less often than before", trend=[["Dec 1", .5], ["Dec 2", .25]],
                                      moments=[[r["key"], 95.0, "Died alone"], ["f" * 16, 5.0, "Gone"]]), item("b")]}
    page.refresh()
    until(lambda: "Pattern a" in texts(page.panel))
    said = texts(page.panel)
    assert page.panel.isVisible() and "Where you stand" in said and "Less often than before" in said and "3 of 4" in said
    assert "first look" not in said
    page.tabs.set_index(1)
    cards = page.habits.findChildren(C.PatternCard)
    assert page.views.currentIndex() == C.PATTERNS and len(cards) == 3 and "What you do well" in texts(page.habits)
    went = []
    monkeypatch.setattr(page.view, "jump", lambda t, *a: went.append(t))
    buttons = [b for b in cards[0].findChildren(QPushButton) if b.text()]
    buttons[0].click()
    assert page.views.currentIndex() == C.REVIEW and page.view.e.key == r["key"] and went == [95.0]
    page.go_back()
    assert page.views.currentIndex() == C.PATTERNS
    buttons[1].click()  # its review was deleted
    assert page.views.currentIndex() == C.PATTERNS and "isn't there any more" in page.notice.text()


def test_too_few_games_for_a_pattern_is_said(page, habits):
    page.refresh()
    until(lambda: "Record 3 matches first." in texts(page.panel))
    page.show_patterns()
    assert "Record 3 matches first." in page.habits.none.text.text() and page.habits.none.isVisible()


def test_a_pattern_from_few_games_says_so(page, habits):
    habits.says = {"matches": 1, "clips": 0, "need": "2 more full matches first.", "items": [item("a")]}
    page.refresh()
    until(lambda: "Pattern a" in texts(page.panel))
    assert "A first look at your games" in texts(page.panel) and "2 more full matches first." in texts(page.panel)


def test_the_list_does_not_wait_for_a_slow_disk(page, monkeypatch):
    slow = threading.Event()
    monkeypatch.setattr(C.looks.Looks, "add", lambda self, _r: slow.wait(20))
    report(page.folder / "one.mp4")
    page.refresh()
    try:
        until(lambda: any(e.report for e in rows(page)))
    finally:
        slow.set()


def test_patterns_of_one_hero(page, habits):
    report(page.folder / "one.mp4")
    page.refresh()
    until(lambda: page.reports)
    page.show_patterns()
    page.habits.hero.setCurrentIndex(1)
    assert habits.asked[-1] == (1, "Widowmaker")


def test_an_error_in_the_patterns_does_not_take_the_page_down(page, habits):
    def wrong(*_a):
        raise KeyError("x")
    habits.habits = wrong
    page.refresh()
    until(lambda: "couldn't be worked out" in texts(page.panel))
    assert len(rows(page)) == 3


# ---------------------------------------------------------------- the review
def finding(**more):
    return {"key": "x", "title": "Hold closer angles", "seen": "Seen.", "why": "Why.", "do": "Do.", "drill": "Drill.",
            "moments": [[100.0, "First to fall"]], "killer": -1, "good": False, **more}


def opened(page, **more):
    report(page.folder / "one.mp4", **more)
    page.refresh()
    until(lambda: any(e.report for e in rows(page)))
    page.press(rows(page)[0])
    return page.view.side


def test_the_main_point_is_bigger_and_starts_at_the_decision(page, monkeypatch):
    side = opened(page, work=[finding(fix_at=88.0), finding(moments=[[100.0, "a", 91.0], [200.0, "b"], [300.0, "c", None]])])
    went = []
    monkeypatch.setattr(page.view, "jump", lambda t, *a: went.append(t))
    main, next_ = side.findChildren(C.FindingCard)[:2]
    for c in main, next_:
        c.jump = page.view.jump
    title = next(x for x in main.findChildren(QLabel) if x.text() == "Hold closer angles")
    small = next(x for x in next_.findChildren(QLabel) if x.text() == "Hold closer angles")
    assert title.font().pixelSize() > small.font().pixelSize()
    assert "One rule for your next game" in texts(main) and "1:28" in main.fix.text() and "1:31" in next_.fix.text()
    for b in next_.times:
        b.click()
    assert went == [91.0, 200.0, 300.0]
    assert next_.more.isHidden()
    next_.toggle.click()
    assert not next_.more.isHidden() and "Why." in texts(next_.more)


def call(t, **more):
    return {"t": t, "fix_at": t - 8, "key": "x", "score": "4 against 6", "title": "Too far out", "seen": "Seen.", "do": "Do.",
            "good": False, "killer": -1, **more}


def test_every_death_has_its_own_note(page, monkeypatch):
    side = opened(page, calls=[call(50.0), call(90.0, good=True, do="", fix_at=None, score="")])
    went = []
    monkeypatch.setattr(page.view.player.player, "duration", lambda: 600_000, raising=False)
    monkeypatch.setattr(page.view.player.player, "setPosition", went.append, raising=False)
    bad, good = side.findChildren(C.CallRow)
    assert "Death by death" in texts(side) and "4 against 6" in texts(bad) and "Nothing to fix" in texts(good)
    assert bad.btn.text() == "Watch the decision" and good.btn.text() == "Watch it"
    bad.btn.click()
    good.btn.click()
    assert went == [40_000, 84_000]


@pytest.mark.parametrize("calls", [None, [], [call(20.0 * i) for i in range(25)]])
def test_no_deaths_or_a_lot_of_them(page, calls):
    side = opened(page, **({} if calls is None else {"calls": calls}))
    found = side.findChildren(C.DeathsCard)
    assert len(found) == bool(calls)
    if calls:
        assert sum(not r.isHidden() for r in found[0].rows) == C.DeathsCard.FIRST and "25" in found[0].all.text()
        found[0].all.click()
        assert not any(r.isHidden() for r in found[0].rows)


# ---------------------------------------------------------------- the line itself
@pytest.fixture
def line(page, tmp_path, monkeypatch):
    """A real one, with a small stand-in for the program."""
    fake = tmp_path / "app.py"
    fake.write_text("import sys, time, json, os\nv = sys.argv[2]\nprint('@@' + json.dumps({'stage': 'S', 'pct': 5}), flush=True)\n"
                    "open(os.path.join(os.environ['TEMP'], 'x'), 'w').close()\n"
                    "time.sleep(60 if 'slow' in v else 0)\n"
                    "print('@@' + json.dumps({'error': 'no'} if 'bad' in v else {'done': 'k'}), flush=True)\n")
    monkeypatch.setattr(L, "APP", fake)
    game_on = [False]
    monkeypatch.setattr(L.Line, "playing", lambda self: game_on[0])
    x = L.Line(lambda: {})
    x.game, x.out = game_on, []
    x.done.connect(lambda v, k: x.out.append((v[-8:], k)))
    x.failed.connect(lambda v, why: x.out.append((v[-8:], why)))
    for n in ("good", "slow", "bad1"):
        (tmp_path / f"{n}.mp4").write_bytes(b"v")
    yield x
    x.shutdown()


def test_one_after_the_other_also_when_one_fails(line, tmp_path):
    line.add(tmp_path / "bad1.mp4")
    line.add(tmp_path / "gone.mp4")
    line.add(tmp_path / "good.mp4")
    until(lambda: len(line.out) == 2, 20000)
    assert line.out == [("bad1.mp4", "no"), ("good.mp4", "k")] and not line.left


def test_going_back_to_the_game_pauses_it_and_it_goes_on_from_there(line, tmp_path):
    """The stand-in counts with the real scan.GO, and hears CLUTCH the way the real one does."""
    L.APP.write_text("import sys, time, json, os\n"
                     f"sys.path.insert(0, {str(Path(L.__file__).parents[2])!r})\n"
                     "from clipper.coach import scan, work\nwork.listen()\n"
                     "for i in range(1, 100000):\n    scan.GO.wait()\n"
                     "    print('@@' + json.dumps({'stage': str(os.getpid()), 'pct': i}), flush=True)\n    time.sleep(.02)\n")
    line.add(tmp_path / "slow.mp4")
    until(lambda: line.pct > 5, 20000)
    who, proc = line.stage, line._proc
    for _ in range(2):
        line.game[0] = True
        line._look()
        assert line.now and line.held and line.paused and line.left == 1
        QTest.qWait(300)
        at = line.pct
        line._look()  # still playing
        QTest.qWait(400)
        assert line.pct == at and proc.state() == proc.ProcessState.Running
        line.game[0] = False
        line._look()
        assert not line.held and not line.paused
        until(lambda: line.pct > at + 5, 20000)
        assert line.stage == who  # the same one, not a new one
    line.set_gaming(True)
    assert line.paused
    line.drop()  # you can still take it out while it waits
    assert not line.left and not line.out and not line.paused and proc.state() == proc.ProcessState.NotRunning


def test_a_paused_review_ends_when_clutch_is_gone():
    code = "from clipper.coach import scan, work\nimport time\nwork.listen()\nprint('up', flush=True)\ntime.sleep(30)"
    p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         cwd=Path(L.__file__).parents[2])
    assert p.stdout.readline().strip() == b"up"
    p.stdin.write(b"w")
    p.stdin.close()
    assert p.wait(10) == 1
    p.stdout.close()


def test_nothing_ticks_while_you_play(line, tmp_path):
    v = tmp_path / "a.mp4"
    v.write_bytes(b"x")
    line.set_gaming(True)
    line.add(v)
    assert line.held and line.left == 1 and not line._timer.isActive() and not line.now
    line.set_gaming(False)
    assert line._timer.isActive()
    line.shutdown()
