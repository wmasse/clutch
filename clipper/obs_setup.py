"""Gets OBS ready for CLUTCH, so nobody has to look for switches in it: its connection (WebSocket server), the replay
buffer, a scene of CLUTCH's own with Overwatch in it, and the graphics card for recording. Your own scenes stay as they
are. It never closes OBS: the connection can only be switched on while OBS is closed, so then it asks you to."""
from __future__ import annotations

import os
import secrets
import sys
import time
from pathlib import Path
from typing import Callable

from . import winutil
from .settings import Damaged, read_json, write_bytes, write_json

DOWNLOAD = "https://obsproject.com/download"
PORT, WAIT, SETTLE = 4455, 45.0, 3.0
OBS = "obs64.exe"


class CantSetUp(Exception):
    """Why not, in words for you."""


class NoOBS(CantSetUp):
    pass


def folder() -> Path:
    """Where OBS keeps its settings."""
    return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "obs-studio"


def connection(where: Path, running: bool) -> tuple[int, str]:
    """Port and password of OBS's WebSocket server, after switching it on if it's off."""
    path = where / "plugin_config" / "obs-websocket" / "config.json"
    try:
        d = read_json(path)
    except (FileNotFoundError, Damaged):
        d = {}
    except OSError as e:
        raise CantSetUp(f"OBS's settings can't be read: {e}") from e
    port = d.get("server_port") if isinstance(d.get("server_port"), int) else PORT
    password = d.get("server_password") if isinstance(d.get("server_password"), str) else ""
    if d.get("server_enabled") is True:
        return port, password if d.get("auth_required", True) else ""
    if running:  # it would write its own settings over ours when it closes
        raise CantSetUp("OBS is open, and its connection for other programs is off. Close OBS (also in the tray, next "
                        "to the clock), then press Set up OBS again.")
    password = password or secrets.token_urlsafe(18)
    try:
        write_json(path, {**d, "alerts_enabled": bool(d.get("alerts_enabled", False)), "auth_required": True,
                          "first_load": False, "server_enabled": True, "server_password": password,
                          "server_port": port})
    except OSError as e:
        raise CantSetUp(f"OBS's settings can't be changed: {e}") from e
    return port, password


def skip_first_questions(where: Path) -> None:
    """An OBS that was never opened starts with a wizard of its own, and waits for you in it."""
    if (where / "global.ini").exists() or (where / "user.ini").exists():
        return
    try:
        write_bytes(where / "user.ini", b"[General]\r\nFirstRun=true\r\n", new=True)
    except OSError:
        pass  # then you get the wizard


def graphics_encoder() -> str:
    """OBS's name for recording with this PC's graphics card: far lighter on a game than the processor. '' = don't know."""
    if sys.platform != "win32":
        return ""
    import winreg
    root, names = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}", []
    for i in range(12):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"{root}\{i:04d}") as k:
                names.append(str(winreg.QueryValueEx(k, "DriverDesc")[0]).lower())
        except OSError:
            continue
    for word, encoder in (("nvidia", "nvenc"), ("radeon rx", "amd")):  # others are left alone
        if any(word in n for n in names):
            return encoder
    return ""


def set_up(cfg: dict, say: Callable[[str], None] = lambda text: None, wait: float = WAIT) -> dict:
    """All of it, in about 15 seconds. say(what it's doing now). Returns what to change in CLUTCH's recorder settings.
    Raises CantSetUp. Doing it twice changes nothing the second time."""
    from .recorder import OBSRecorder, RecorderError
    if not winutil.find_obs():
        raise NoOBS("OBS Studio isn't on this PC yet. It's free: press Get OBS, install it, then press Set up OBS.")
    running = winutil.process_running(OBS)
    say("Switching on OBS's connection…")
    port, password = connection(folder(), running)
    if not running:
        skip_first_questions(folder())
        say("Opening OBS…")
        if why := winutil.launch_obs_hidden(buffer=False):
            raise CantSetUp(why)
    new = {"backend": "obs", "obs_host": "localhost", "obs_port": port, "obs_password": password}
    began = time.monotonic()
    until, rec = began + (wait if not running else 3), None
    while rec is None:
        try:
            rec = OBSRecorder({**cfg, **new, "auto_start_replay_buffer": False})
            rec.scene()  # it can take connections before it can answer
        except RecorderError as e:
            rec = None
            if time.monotonic() >= until:
                raise CantSetUp(f"{e} You can also do it by hand: press Do it myself.") from e
            time.sleep(.5)
    if not running:  # it answers before it's done opening, and hangs if it has to make a scene then
        time.sleep(max(SETTLE, time.monotonic() - began))
    try:
        if rec.busy():
            raise CantSetUp("OBS is recording or streaming right now. Stop that first, then press Set up OBS again.")
        say("Making a CLUTCH scene…")
        rec.own_scene()
        say("Switching on the replay buffer…")
        new["replay_buffer_seconds"] = rec.replay_ready(graphics_encoder())
    except RecorderError as e:
        raise CantSetUp(str(e)) from e
    finally:
        rec.close()
    return new
