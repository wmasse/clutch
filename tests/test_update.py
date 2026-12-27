import hashlib
import io
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from clipper import gui, settings as S, update as U  # noqa: E402
from test_shell import looked, win  # noqa: E402,F401


def answer(tag="v0.3.0", **more):
    return {"tag_name": tag, "draft": False, "prerelease": False, "assets": [
        {"name": U.NAME, "size": 10, "digest": "sha256:" + "a" * 64, "browser_download_url": f"{U.FILES}{tag}/{U.NAME}", **more}]}


def test_reads_githubs_answer():
    assert U.read(answer()) == U.Release("0.3.0", f"{U.FILES}v0.3.0/{U.NAME}", 10, "a" * 64)
    bad = [{}, [], None, answer("nightly"), {**answer(), "draft": True}, {**answer(), "prerelease": True},
           {**answer(), "assets": []}, answer(digest=None), answer(digest="md5:1"), answer(name="other.zip"),
           answer(browser_download_url="https://example.com/CLUTCH-windows.zip")]
    assert [U.read(d) for d in bad] == [None] * len(bad)


def test_only_a_higher_version_is_newer(monkeypatch):
    import json
    for tag, mine, expect in (("v0.10.0", "0.9.0", "0.10.0"), ("v0.3.0", "0.3.0", None), ("v0.2.0", "0.3.0", None),
                              ("v0.3.0", "", None)):
        monkeypatch.setattr(U, "_open", lambda url, tag=tag: io.BytesIO(json.dumps(answer(tag)).encode()))
        assert getattr(U.newer(mine), "version", None) == expect
    for broken in (b"<html>", b"[]"):
        monkeypatch.setattr(U, "_open", lambda url, b=broken: io.BytesIO(b))
        assert U.newer("0.1.0") is None
    monkeypatch.setattr(U, "_open", lambda url: (_ for _ in ()).throw(OSError("offline")))
    assert U.newer("0.1.0") is None


def zipped(files) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return b.getvalue()


GOOD = {"CLUTCH/CLUTCH.exe": "new", "CLUTCH/_internal/x.dll": "new"}


def offer(monkeypatch, data, **more):
    monkeypatch.setattr(U, "_open", lambda url: io.BytesIO(data))
    return U.Release(**{"version": "9.0", "url": U.FILES, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), **more})


def test_download(tmp_path, monkeypatch):
    seen = []
    new = U.fetch(offer(monkeypatch, zipped(GOOD)), tmp_path, seen.append)
    assert (new / "CLUTCH.exe").read_text() == "new" and seen[-1] == 1.0 and seen == sorted(seen)
    assert not (new.parent / U.NAME).exists()


@pytest.mark.parametrize("files, more", [(GOOD, {"sha256": "0" * 64}), (GOOD, {"size": 5}), (None, {}),
                                         ({"CLUTCH/CLUTCH.exe": "x"}, {}), ({**GOOD, "CLUTCH/data/settings.json": "x"}, {})])
def test_a_bad_download_leaves_nothing_behind(tmp_path, monkeypatch, files, more):
    data = zipped(files) if files else b"not a zip"
    with pytest.raises(U.UpdateError):
        U.fetch(offer(monkeypatch, data, **more), tmp_path)
    assert not list(tmp_path.iterdir())


def test_no_room_or_not_allowed(tmp_path, monkeypatch):
    rel = offer(monkeypatch, zipped(GOOD))
    with monkeypatch.context() as m:
        m.setattr(U.shutil, "disk_usage", lambda p: type("D", (), {"free": 3})())
        with pytest.raises(U.UpdateError, match="room"):
            U.fetch(rel, tmp_path)
    (tmp_path / "file").write_text("x")
    with pytest.raises(U.UpdateError, match="protected"):
        U.fetch(rel, tmp_path / "file")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows")
@pytest.mark.parametrize("locked", [False, True])
def test_the_swap(tmp_path, monkeypatch, locked):
    """The real helper, with a harmless Windows program as CLUTCH.exe."""
    app = tmp_path / "Mes jeux é & co" / "CLUTCH"
    (app / "_internal").mkdir(parents=True)
    (app / "data").mkdir()
    (app / "data" / "settings.json").write_text("mine")
    (app / "_internal" / "x.dll").write_text("old")
    exe = Path(os.environ["SystemRoot"]) / "System32" / "whoami.exe"
    shutil.copy2(exe, app / "CLUTCH.exe")
    monkeypatch.setattr(S, "DATA_DIR", app / "data")
    new = U.fetch(offer(monkeypatch, zipped({**GOOD, "CLUTCH/CLUTCH.exe": exe.read_bytes() + b"new"})), app)
    clutch = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(2)"])
    held = open(app / "_internal" / "x.dll") if locked else None
    try:
        U.install_after_exit(new, app, clutch.pid)
        time.sleep(1)
        assert (app / "_internal" / "x.dll").read_text() == "old"  # it waits for CLUTCH to close
        clutch.wait()
        end = time.monotonic() + 40
        while (app / "_update").exists() and time.monotonic() < end:
            time.sleep(.1)
    finally:
        if held:
            held.close()
    assert (app / "_internal" / "x.dll").read_text() == ("old" if locked else "new")
    assert (app / "CLUTCH.exe").read_bytes().endswith(b"new") != locked
    assert (app / "data" / "settings.json").read_text() == "mine"
    assert not (app / "_update").exists() and not (app / "_new").exists()
    why = U.last_result()
    assert ("still in place" in why) == locked and bool(why) == locked and U.last_result() == ""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows")
def test_the_swap_waits_for_a_virus_scanner(tmp_path):
    """It opens new files the moment they arrive. That made an install fail on Dec 26."""
    app, new = tmp_path / "CLUTCH", tmp_path / "new" / "CLUTCH"
    for d, says in ((app, "old"), (new, "new")):
        (d / "_internal").mkdir(parents=True)
        (d / "_internal" / "x.dll").write_text(says)
        (d / "CLUTCH.exe").write_text(says)
    script = Path(os.environ.get("CLUTCH_SWAP") or S.APP_DIR / "tools" / "swap.ps1")
    run = subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-New",
                            str(new), "-App", str(app), "-Previous", str(tmp_path / "before")],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    held, end = None, time.monotonic() + 30
    while held is None and run.poll() is None and time.monotonic() < end:
        try:
            held = open(app / "_new" / "_internal" / "x.dll", "rb")
        except OSError:
            time.sleep(.001)
    assert held
    time.sleep(1.5)
    held.close()
    said = run.communicate(timeout=40)[0]
    assert run.returncode == 0, said
    assert (app / "_internal" / "x.dll").read_text() == (app / "CLUTCH.exe").read_text() == "new"


def two(tmp_path, had="0.2.0"):
    """The CLUTCH you use, and a newer one you just unpacked."""
    exe = Path(os.environ["SystemRoot"]) / "System32" / "whoami.exe"
    old, new = tmp_path / "Mes jeux é" / "CLUTCH", tmp_path / "Downloads" / "CLUTCH"
    for d, says in ((old, "old"), (new, "new")):
        (d / "_internal").mkdir(parents=True)
        (d / "_internal" / "x.dll").write_text(says)
        (d / "CLUTCH.exe").write_bytes(exe.read_bytes() + says.encode())
    (old / "data").mkdir()
    (old / "data" / "settings.json").write_text("mine")
    (old / "data" / "seen_version.txt").write_text(had)
    return old, new


@pytest.mark.skipif(sys.platform != "win32", reason="Windows")
def test_a_new_copy_finds_the_one_you_use(tmp_path, monkeypatch):
    old, new = two(tmp_path)
    monkeypatch.setattr(U, "_found", lambda: ["", str(tmp_path / "gone" / "CLUTCH.exe"), str(new / "CLUTCH.exe"),
                                              str(old / "CLUTCH.exe")])
    assert U.one_you_use(new, "0.3.0") == old
    (new / "data" / "ui").mkdir(parents=True)  # opening it does this, before it can ask
    (new / "data" / "clutch.log").write_text("")
    assert U.one_you_use(new, "0.3.0") == old
    (new / "data" / "settings.json").write_text("{}")  # you chose to keep both, and set this one up
    assert U.one_you_use(new, "0.3.0") is None
    (new / "data" / "settings.json").unlink()
    assert U.one_you_use(new, "0.2.0") is None  # not newer
    assert U.one_you_use(old, "0.3.0") is None  # it's in use itself
    (new / "holiday.jpg").write_text("x")  # unpacked between your own files: those must never be copied along
    assert U.one_you_use(new, "0.3.0") is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows")
def test_the_new_copy_updates_the_one_you_use(tmp_path, monkeypatch):
    old, new = two(tmp_path)
    neighbour = tmp_path / "Downloads" / "holiday.jpg"
    neighbour.write_text("keep")
    with open(old / "CLUTCH.exe", "rb"):
        pass
    assert not U.in_use(old)
    ran = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1)"])
    helpers = tmp_path / "clutch-update-x"
    helpers.mkdir()
    monkeypatch.setattr(U.tempfile, "mkdtemp", lambda prefix: str(helpers))
    monkeypatch.setattr(U.os, "getpid", lambda: ran.pid)
    U.take_place_of(old, new)
    ran.wait()
    end = time.monotonic() + 40
    while helpers.exists() and time.monotonic() < end:
        time.sleep(.1)
    assert (old / "_internal" / "x.dll").read_text() == "new" and (old / "CLUTCH.exe").read_bytes().endswith(b"new")
    assert (old / "data" / "settings.json").read_text() == "mine"
    assert (old / "data" / "update.txt").read_text(encoding="utf-8-sig") == "OK"
    assert neighbour.read_text() == "keep" and (new / "CLUTCH.exe").exists() and not helpers.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows")
def test_a_clutch_that_is_open_is_noticed(tmp_path):
    app = tmp_path / "CLUTCH"
    app.mkdir()
    shutil.copy2(Path(os.environ["SystemRoot"]) / "System32" / "PING.EXE", app / "CLUTCH.exe")
    p = subprocess.Popen([str(app / "CLUTCH.exe"), "-n", "30", "127.0.0.1"], stdout=subprocess.DEVNULL)
    try:
        time.sleep(.3)
        assert U.in_use(app)
    finally:
        p.kill()
        p.wait()


@pytest.mark.parametrize("answers, steps, placed", [([False], [], 0), ([True], [], 1), ([True, True], ["open"], 1),
                                                    ([True, True, True], ["game", "open"], 1), ([True, False], ["open"], 0)])
def test_the_questions_it_asks(tmp_path, monkeypatch, answers, steps, placed):
    did, asked, left, now = [], [], list(steps), list(answers)
    monkeypatch.setattr(gui.update, "one_you_use", lambda *a: tmp_path)
    monkeypatch.setattr(gui.backup, "game_running", lambda s: left[:1] == ["game"])
    monkeypatch.setattr(gui.update, "in_use", lambda app: left[:1] == ["open"])
    monkeypatch.setattr(gui.update, "take_place_of", lambda *a: did.append(a))

    def confirm(_p, title, *a):
        asked.append(title)
        if len(asked) > 1:
            left.pop(0)
        return now.pop(0)
    monkeypatch.setattr(gui, "confirm", confirm)
    assert gui._update_the_one_you_use() == answers[0] and len(did) == placed and not now


def test_window_offers_it_and_asks_first(win, monkeypatch):  # noqa: F811
    rel, did = U.Release("9.0", U.FILES, 189_000_000, "a" * 64), []
    monkeypatch.setattr(gui, "FROZEN", True)
    monkeypatch.setattr(gui.update, "fetch", lambda *a: did.append("fetch") or Path("x/CLUTCH"))
    monkeypatch.setattr(gui.update, "install_after_exit", lambda *a: did.append("install"))
    monkeypatch.setattr(gui.QApplication, "quit", lambda: did.append("quit"))
    monkeypatch.setattr(win, "_shutdown", lambda: did.append("shutdown"))
    monkeypatch.setattr(gui.backup, "game_running", lambda s: False)
    monkeypatch.setattr(gui, "confirm", lambda *a: False)
    win.on_event("newer", {"release": rel})
    assert "9.0" in win.newer.text() and win.newer.isVisible()
    win.update_now()
    assert not did
    monkeypatch.setattr(gui, "confirm", lambda *a: True)
    with monkeypatch.context() as m:
        m.setattr(gui.backup, "game_running", lambda s: True)
        said = []
        m.setattr(gui.QMessageBox, "information", lambda *a: said.append(a[2]))
        win.update_now()
        assert not did and "Overwatch" in said[0]
    win.newer.dismiss()
    win.on_event("newer", {"release": rel})
    assert not win.newer.isVisible()  # you closed it
    monkeypatch.setattr(gui.common, "run_with_progress", lambda parent, title, fn: fn(lambda f: None))
    win.update_now()
    assert did == ["fetch", "install", "shutdown", "quit"]


def test_when_it_looks(win, monkeypatch, looked):  # noqa: F811
    def looks():
        looked.clear()
        win._update_at = -1e9
        win.look_for_update()
        return "clutch-update" in looked
    assert not looks()  # run from source
    monkeypatch.setattr(gui, "FROZEN", True)
    assert looks()
    looked.clear()
    win.look_for_update()
    assert not looked  # once a day
    win.gaming = True
    assert not looks()
    win.gaming = False
    win.s["general"]["check_updates"] = False
    assert not looks()


def test_check_for_updates_always_answers(win, monkeypatch):  # noqa: F811
    from clipper import settings_page
    page, pressed = win.settings_page, []
    monkeypatch.setattr(gui, "FROZEN", True)
    monkeypatch.setattr(settings_page, "FROZEN", True)
    monkeypatch.setattr(gui.threading, "Thread", lambda target, **k: type("Now", (), {"start": lambda _: target()})())
    monkeypatch.setattr(win, "_emit", win.on_event)
    monkeypatch.setattr(win, "update_now", lambda: pressed.append(1))
    said, rel = page.update_result.text, U.Release("9.0", U.FILES, 189_000_000, "a" * 64)
    have = gui.whatsnew.version()
    assert have in said()
    win.gaming, win.s["general"]["check_updates"] = True, False  # you asked, so it looks all the same

    def offline(_):
        raise U.UpdateError("Couldn't reach GitHub.")
    for found, words in ((lambda v: None, "newest"), (offline, "reach GitHub")):
        monkeypatch.setattr(U, "check", found)
        page.update_btn.click()
        assert words in said() and page.update_btn.isEnabled() and page.update_btn.text() == "Check for updates"
        assert win.newer.isHidden() and not pressed
    monkeypatch.setattr(U, "check", lambda v: rel)
    win._update_closed = "9.0"
    page.update_btn.click()
    assert "9.0" in said() and have in said() and not win.newer.isHidden() and not pressed
    assert page.update_btn.text() == "Update"
    page.update_btn.click()
    assert pressed == [1]


def test_check_says_why_it_doesnt_know(monkeypatch):
    for broken in (b"<html>", b"[]", b"{}"):
        monkeypatch.setattr(U, "_open", lambda url, b=broken: io.BytesIO(b))
        with pytest.raises(U.UpdateError):
            U.check("0.1.0")
    monkeypatch.setattr(U, "_open", lambda url: (_ for _ in ()).throw(OSError("offline")))
    with pytest.raises(U.UpdateError, match="internet"):
        U.check("0.1.0")
