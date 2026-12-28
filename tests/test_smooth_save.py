"""Saving a clip leaves the game alone: no program started for it, nothing in its way, no noise if you say so."""
import errno
import os
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from clipper import editing, gui, recorder, settings as S, store, winutil
from test_shell import looked, win  # noqa: F401 - fixtures


@pytest.fixture
def pops(win, monkeypatch):  # noqa: F811
    out = []
    monkeypatch.setattr(win.toast, "pop", lambda title, sub="", *a: out.append((title, sub)))
    monkeypatch.setattr(winutil, "beep", lambda *a: out.append(("beep", a)))
    monkeypatch.setattr(gui, "threading", SimpleNamespace(Thread=lambda target, args=(), **k: SimpleNamespace(
        start=lambda: target(*args) if target is winutil.beep else None)))
    win.s["general"]["sound_on_clip"] = False
    return out


def clip(win, label="Triple"):  # noqa: F811
    req = SimpleNamespace(kills=3, headshots=0, label=label, start=1.0, end=2.0, marks=[])
    win.on_event("clip", {"req": req, "hero": "Ana", "path": str(win.store.review_dir / "a.mp4")})


def state(win, name):  # noqa: F811
    win.on_event("state", {"state": name})


def test_the_pop_up_shows_right_away_in_a_fight(win, pops):  # noqa: F811
    """Late, it looks as if the clip was missed, and you save it again by hand. (It isn't what makes a game stutter.)"""
    state(win, "watching")
    clip(win)
    assert [p[0] for p in pops] == ["Triple kill"] and "ready to review" in pops[0][1]
    win.on_event("death", {"kills": 3, "t": 5.0})
    state(win, "waiting")
    assert len(pops) == 1  # said once
    win.s["general"]["toast_on_clip"] = False
    clip(win)
    assert len(pops) == 1


def test_a_clip_that_was_not_saved_is_said_at_once(win, pops):  # noqa: F811
    state(win, "watching")
    win.on_event("error", {"msg": f"{gui.NOT_SAVED}: the disk is full"})
    assert [p[0] for p in pops] == ["Clip not saved"]


@pytest.mark.parametrize("on", [True, False])
def test_the_sound_switch_covers_every_sound(win, pops, monkeypatch, on):  # noqa: F811
    tray = []
    monkeypatch.setattr(win.tray, "showMessage", lambda *a: tray.append(a), raising=False)
    win.s["general"].update(sound_on_clip=on, minimize_to_tray=True)
    win.runner = SimpleNamespace(paused=False)
    clip(win)
    win.toggle_pause()
    win.toggle_pause()
    win.close()
    win.runner = None
    beeps = [p for p in pops if p[0] == "beep"]
    assert len(beeps) == (3 if on else 0) and len(tray) == on  # Windows plays a sound with the tray's message
    assert ("CLUTCH is still clipping" in [p[0] for p in pops]) == (not on)


def test_settings_from_before_keep_sounds_off():
    s = S._merge(S.DEFAULTS, {"general": {"sound_on_clip": False, "toast_on_clip": True}})
    assert s["general"]["sound_on_clip"] is False


def test_the_switch_is_the_first_thing_in_app():
    from clipper import settings_page
    rows = next(sec[2] for sec in settings_page.FIELDS if sec[0] == "App")
    assert rows[0][1:3] == ("sound_on_clip", "Sounds")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows priorities")
def test_a_copy_to_another_drive_lets_the_game_go_first(tmp_path, monkeypatch):
    import ctypes
    k, nt = ctypes.WinDLL("kernel32"), ctypes.WinDLL("ntdll")
    k.GetCurrentThread.restype = ctypes.c_void_p

    def disk_priority():  # of this thread: 2 is normal, 0 waits for everyone else (GetThreadPriority doesn't say)
        n = ctypes.c_ulong(99)
        nt.NtQueryInformationThread(ctypes.c_void_p(k.GetCurrentThread()), 22, ctypes.byref(n), 4, None)
        return n.value
    seen, before, rename, copy = [], [], os.rename, store.shutil.copy2

    def other_drive(a, b):
        if not str(a).endswith(".moving"):
            raise OSError(errno.EXDEV, "another drive")
        rename(a, b)
    monkeypatch.setattr(store.os, "rename", other_drive)
    monkeypatch.setattr(store.shutil, "copy2",
                        lambda a, b: (seen.append(disk_priority()), copy(a, b)))
    (tmp_path / "a.mp4").write_bytes(b"clip")

    def work():
        before.append(disk_priority())  # 2, unless the tests themselves run in the background
        recorder._move_with_retry(tmp_path / "a.mp4", tmp_path / "to" / "b.mp4")
        seen.append(disk_priority())
    t = threading.Thread(target=work)
    t.start()
    t.join()
    assert (tmp_path / "to" / "b.mp4").read_bytes() == b"clip" and not (tmp_path / "a.mp4").exists()
    assert seen == [0, *before] and before[0] > 0  # and back to normal afterwards


def test_reading_a_new_clip_runs_below_the_game(tmp_path, monkeypatch):
    flags = []
    monkeypatch.setattr(editing.subprocess, "run",
                        lambda *a, **k: flags.append(k["creationflags"]) or SimpleNamespace(stderr=""))
    assert recorder._about(tmp_path / "a.mp4") == {}
    assert flags[0] & editing._LOW


@pytest.mark.parametrize("flags", [[], ["-movflags", "+faststart"], ["-movflags", "+frag_keyframe+empty_moov"]])
def test_no_program_is_started_to_read_a_new_clip(tmp_path, monkeypatch, flags):
    p = tmp_path / "a.mp4"
    subprocess.run([editing.ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "testsrc=s=64x64:r=30:d=2", "-f", "lavfi",
                    "-i", "sine=d=2", "-map", "0", *["-map", "1"] * 5, *flags, str(p)], check=True)
    info = editing.probe(p)
    told = editing.quick_look(p)
    if "empty_moov" in str(flags):  # this kind doesn't say its length at the start
        assert told is None and recorder._about(p, True)["duration"] == pytest.approx(2, abs=.1)
        return
    assert told == (pytest.approx(info.duration, abs=.02), 5)
    monkeypatch.setattr(editing.subprocess, "run", lambda *a, **k: pytest.fail("started a program"))
    assert recorder._about(p, True) == {"duration": pytest.approx(2, abs=.1), "audio_tracks": recorder.AUDIO_TRACKS}


def test_damaged_files_do_not_confuse_it(tmp_path):
    p = tmp_path / "a.mp4"
    for data in (b"", b"clip", b"\0" * 64, b"\0\0\0\x08moov", b"\0\0\0\x10moov\0\0\0\x08mvhd", b"\0\0\0\x01moov" + b"\0" * 8):
        p.write_bytes(data)
        assert editing.quick_look(p) is None
