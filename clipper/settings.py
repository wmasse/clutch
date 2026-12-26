"""Settings: defaults merged with settings.json (written by the app's Settings dialog)."""
from __future__ import annotations

import copy
import json
import os
import sys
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
        "sound_on_clip": True,
        "toast_on_clip": True,
        # Global keybinds (work in game). Alt + first letter of what it does.
        "manual_clip_hotkey": "alt+c",   # Clip: save the last ~30 s right now
        "record_hotkey": "alt+r",        # Record: start/stop a full OBS recording
        "keep_last_hotkey": "alt+k",     # Keep: keep the newest clip without leaving the game
        "delete_last_hotkey": "alt+x",   # X: bin the newest clip
        "toggle_hotkey": "alt+p",        # Pause / resume auto clipping
        "start_watching_on_launch": True,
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


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_settings() -> dict:
    data = {}
    if SETTINGS_PATH.exists():
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
    s = _merge(DEFAULTS, data)
    cal = load_calibration()
    if cal.get("regions"):  # the kill-banner area is fixed; old calibrations of it are ignored
        s["detection"]["regions"].update({k: v for k, v in cal["regions"].items() if k != "elim"})
    return s


def save_settings(s: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=2), encoding="utf-8")
    tmp.replace(SETTINGS_PATH)


def load_calibration() -> dict:
    if CALIBRATION_PATH.exists():
        try:
            return json.loads(CALIBRATION_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    return {}


def save_calibration(cal: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CALIBRATION_PATH.write_text(json.dumps(cal, indent=2), encoding="utf-8")
