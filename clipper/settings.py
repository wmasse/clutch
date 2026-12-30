"""Settings: defaults merged with settings.json (written by the app's Settings dialog)."""
from __future__ import annotations

import copy
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)  # running as the built CLUTCH.exe
# Installed exe: data lives next to CLUTCH.exe. From source: next to app.py.
APP_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent.parent
RES_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))  # bundled read-only assets (icon)
DATA_DIR = APP_DIR / "data"
SETTINGS_PATH = DATA_DIR / "settings.json"
CALIBRATION_PATH = DATA_DIR / "calibration.json"
TEMPLATES_DIR = DATA_DIR / "templates"

_VIDEOS = Path(os.path.expanduser("~")) / "Videos"

DEFAULTS: dict = {
    "general": {
        "only_when_overwatch_focused": True,
        "process_names": ["Overwatch.exe"],
        "fps": 15,
        "monitor": 1,                 # mss monitor index (1 = primary)
        "sound_on_clip": True,           # every sound CLUTCH makes, whatever the name says
        "toast_on_clip": True,
        # Global keybinds (work in game). Alt + first letter of what it does.
        "manual_clip_hotkey": "alt+c",   # Clip: save the last ~30 s right now
        "record_hotkey": "alt+o",        # OBS: start/stop a full recording. Not alt+r: NVIDIA shows its statistics then
        "keep_last_hotkey": "alt+k",     # Keep: keep the newest clip without leaving the game
        "delete_last_hotkey": "alt+x",   # X: bin the newest clip
        "toggle_hotkey": "alt+p",        # Pause / resume auto clipping
        "voice_clip": False,             # "Clutch, clip that" does what manual_clip_hotkey does. Opens the microphone
        "start_watching_on_launch": True,
        "check_updates": True,           # ask GitHub once a day if there's a newer CLUTCH
        "setup_done": False,             # first launch opens the Setup wizard
        "minimize_to_tray": True,
        "start_with_windows": False,     # sign-in starts CLUTCH hidden in the tray
        "bin_days": 7,                   # deleted clips can be restored this long, then go to the Recycle Bin
        "start_at_action": True,         # clips start playing just before the first kill
        "review_cleanup_days": 0,        # unreviewed clips older than this go to the Recycle Bin (0 = never)
    },
    "combo": {
        "min_kills": 3,               # kills needed inside the window...
        "window_seconds": 8.0,        # ...this many seconds
        "count_assists": False,       # 2 final blows + an assist in one streak is a clip too
        "skip_bots": True,            # nothing is clipped by itself in the Practice Range or against AI heroes
        "min_headshots": 0,           # also require this many headshot kills in the combo
        "min_score": 0.0,             # alt trigger: score threshold (0 = off)
        "kill_points": 1.0,
        "headshot_bonus": 0.75,
        "post_roll_seconds": 3.5,     # wait this long after the last kill before saving
        "max_combo_seconds": 30.0,    # never wait longer than this from the first kill
        "cooldown_seconds": 2.0,
    },
    "profiles": {                     # extra clips for some heroes, on top of the rule above
        "sniper": True, "precision": True, "burst": False, "support": False, "teamfight": False,
        "env": True,                  # any environmental kill, whichever hero
        "eat": True,                  # eating an ultimate with D.Va, Sigma or Orisa, even without a kill
        "flicks": False,              # not ready: the flick score still has to be tuned on real Widowmaker clips
    },
    "detection": {
        "kill_min_saturation": 110,   # how vivid the red kill banners must be (lower = more sensitive)
        "headshot_threshold": 0.75,
        "headshot_link_seconds": 0.8, # a headshot icon this close to a kill marks it as a headshot
        "confirm_frames": 2,          # a count change must hold this many frames
        "regions": {                  # fractions of the screen [x1, y1, x2, y2]
            "elim": [0.36, 0.50, 0.64, 0.88],   # red kill banners stack under the crosshair
            "killfeed": [0.68, 0.03, 1.0, 0.40],
            "hero": [0.70, 0.86, 0.97, 0.98],   # ability bar, used to recognise your hero
        },
        "hero_check_seconds": 2.0,
        "hero_min_score": 0.55,
    },
    "coach": {
        "auto_recordings": True,      # review a full recording by itself once you've left the game
        "auto_clips": True,           # and new clips, mostly to measure your aim
        "dpi": 0, "sens": 0.0, "scope": 0.0,  # your mouse and in-game sensitivity; 0 = not filled in
        "fov": 103,
    },
    "montages": {
        "sort": "Newest first",       # My montages: what comes first
        "places": [],                 # folders outside Videos\\Montages that you've put montages in
    },
    "heroes": {
        "manual_hero": "",            # set from the app; "" = auto-detect
        "extra": {},                  # {"Damage": ["New Hero"]} for heroes released after this build
    },
    "recorder": {
        "backend": "obs",             # "obs" | "hotkey" | "none"
        "obs_host": "localhost",
        "obs_port": 4455,
        "obs_password": "",
        "auto_start_replay_buffer": True,
        "launch_obs": True,           # open OBS (hidden in the tray) when CLUTCH starts
        "split_audio": True,          # game, Discord, mic and Spotify each get their own sound track
        "hd_video": True,             # raise OBS to 1080p60 (its default is 720p30)
        "replay_buffer_seconds": 30,  # what you set in OBS; used to warn about long combos
        "manual_clip_seconds": 0,     # how much Clip now saves (5-300). 0 = everything OBS remembers
        "hotkey": "alt+f10",          # for backend=hotkey (ShadowPlay alt+f10, Game Bar win+alt+g)
        "import_dir": "",             # backend=hotkey: folder that recorder saves to; new clips get pulled into Review
        "review_dir": str(_VIDEOS / "OW Clipper" / "Review"),
        "save_dir": str(_VIDEOS / "OW Clipper" / "Saved"),
        "export_dir": str(_VIDEOS / "OW Clipper" / "Exports"),  # trims, Discord and Shorts versions
        "discord_mb": 20,             # Discord upload limit: 20 free, 50 Nitro Basic, 500 Nitro
        "export_sounds": [],          # sounds picked in the last export, by name ([] = all)
        "filename": "{date}_{time}_{label}_{kills}K_{headshots}HS",
    },
}


MANUAL_MIN, MANUAL_MAX = 5, 300  # seconds. OBS keeps all of it in memory: about 1 GB for 5 minutes in 1080p60


def manual_seconds(recorder: dict) -> int:
    """How much of the past Clip now saves. 0 = everything OBS remembers, which is also what anything odd in the file
    means. Only OBS lets CLUTCH choose this."""
    n = recorder.get("manual_clip_seconds", 0)
    if recorder.get("backend", "obs") != "obs" or isinstance(n, bool) or not isinstance(n, (int, float)) or not n > 0:
        return 0
    return round(min(max(n, MANUAL_MIN), MANUAL_MAX))


# ---- small files that must survive a crash ------------------------------------------------
class Damaged(ValueError):
    """The file is there, but what's in it can't be used."""


def read_json(path: Path) -> dict:
    """What's in the file. FileNotFoundError: there is none. Damaged: it can't be used. Any other OSError: it's
    there but can't be read now, so nothing may be written over it."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError) as e:
        raise Damaged(f"{path.name} is damaged: {e}") from e
    if not isinstance(data, dict):
        raise Damaged(f"{path.name} is damaged")
    return data


def write_bytes(path: Path, data: bytes, new: bool = False) -> None:
    """All of it or none of it, also when the power goes or the disk is full. `new`: fail if the file exists."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"~{os.getpid():x}-{threading.get_ident():x}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())  # or the new name can reach the disk before what's in the file does
        for wait in (0.02, 0.05, 0.1, 0.2, None):  # OneDrive and virus scanners hold a file for a moment
            try:
                (os.rename if new else os.replace)(tmp, path)
                return
            except PermissionError:
                if wait is None:
                    raise
                time.sleep(wait)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def write_json(path: Path, data: dict, indent: int = 2, new: bool = False) -> None:
    write_bytes(path, json.dumps(data, indent=indent).encode("utf-8"), new)


def set_aside(path: Path, move: bool = False) -> Path:
    """Keep a damaged file as "name.broken.json", next to where it was. Never replaces an earlier one."""
    raw, n = path.read_bytes(), 0
    while True:
        dst = path.with_name(f"{path.stem}.broken{f' ({n})' if n else ''}{path.suffix}")
        if not dst.exists():
            break
        if dst.read_bytes() == raw:  # this one was set aside before
            if move:
                path.unlink()
            return dst
        n += 1
    if move:  # needs no room on the disk
        os.rename(path, dst)
    else:
        shutil.copy2(path, dst)
    return dst


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(out.get(k), dict):
            if isinstance(v, dict):  # anything else can't be a section: keep ours
                out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _read_patiently(path: Path) -> dict:
    """{} if there's no file or it's damaged (then it's set aside). OSError if it stays locked."""
    for wait in (0.1, 0.2, 0.4, None):
        try:
            return read_json(path)
        except FileNotFoundError:
            return {}
        except Damaged:
            try:
                set_aside(path)
            except OSError:
                pass  # it's still in its own place, and saving sets it aside first
            return {}
        except OSError:
            if wait is None:
                raise
            time.sleep(wait)
    return {}


def read_raw() -> dict:
    """What's in settings.json, without the defaults. OSError if it can't be read now: don't save then, or
    everything you ever set would go back to its default."""
    data = _read_patiently(SETTINGS_PATH)
    g = data.get("general")
    if isinstance(g, dict) and not g.get("alt_r_checked"):
        g["alt_r_checked"] = True  # once: if you choose alt+r yourself after this, it stays
        if str(g.get("record_hotkey", "")).replace(" ", "").lower() == "alt+r":
            g["record_hotkey"] = DEFAULTS["general"]["record_hotkey"]
    return data


def load_settings() -> dict:
    try:
        data = read_raw()
    except OSError:
        data = {}
    s = _merge(DEFAULTS, data)
    regions = load_calibration().get("regions")
    if isinstance(regions, dict):  # the kill-banner area is fixed; old calibrations of it are ignored
        s["detection"]["regions"].update({k: v for k, v in regions.items() if k != "elim"})
    return s


def _save(path: Path, data: dict) -> None:
    try:
        read_json(path)
    except FileNotFoundError:
        pass
    except Damaged:
        set_aside(path)
    write_json(path, data)


def save_settings(s: dict) -> None:
    """OSError if it can't be saved, or if the file that's there can't be read now. That file is then unchanged."""
    _save(SETTINGS_PATH, s)


def load_calibration() -> dict:
    try:
        return _read_patiently(CALIBRATION_PATH)
    except OSError:
        return {}


def save_calibration(cal: dict) -> None:
    _save(CALIBRATION_PATH, cal)
