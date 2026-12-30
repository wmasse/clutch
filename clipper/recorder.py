"""Recording backends. OBS replay buffer is the recommended one (it lets us rename/move the file)."""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import NamedTuple, Optional

from .combo import ClipRequest
from .detect import safe_name
from .settings import Damaged, manual_seconds, read_json, set_aside, write_json

log = logging.getLogger("clutch.recorder")


class RecorderError(Exception):
    pass


def format_name(template: str, req: ClipRequest, hero: str, when: datetime) -> str:
    name = template.format(
        date=when.strftime("%Y-%m-%d"), time=when.strftime("%H-%M-%S"),
        label=req.label, kills=req.kills, headshots=req.headshots,
        score=f"{req.score:.1f}", hero=safe_name(hero or "Unknown"),
    )
    return safe_name(name)


def _wait_until_stable(p: Path, timeout: float = 20.0) -> bool:
    last, stable_since, t0 = -1, None, time.time()
    while time.time() - t0 < timeout:
        try:
            size = p.stat().st_size
        except OSError:
            size = -1
        if size > 0 and size == last:
            stable_since = stable_since or time.time()
            if time.time() - stable_since >= 1.0:
                return True
        else:
            stable_since = None
        last = size
        time.sleep(0.25)
    return False


def _move_with_retry(src: Path, dst: Path, tries: int = 20) -> Path:
    """To dst, or the nearest free name. If it can't, the clip is still where it was, and the error says where."""
    from .store import free_path, move_file
    why = "another program is using it"
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(tries):
            free = free_path(dst.parent, dst.name[:-len(dst.suffix)] if dst.suffix else dst.name, dst.suffix)
            try:
                move_file(Path(src), free, quietly=True)
                return free
            except (PermissionError, FileExistsError):
                time.sleep(0.5)
    except OSError as e:
        why = e.strerror or str(e)
    raise RecorderError(f"The clip couldn't be moved to {dst.parent}: {why}. It's safe in {src}")


def _who(hero: str) -> dict:
    """hero_unsure: nobody has said who it is, so the hero scan may still file the clip under its hero."""
    return {"hero": hero} if hero and hero != "Unknown" else {"hero": "Unknown", "hero_unsure": True}


def _markers(req: ClipRequest, saved_at: float) -> list[dict]:
    return [{"t_from_end": round(t - saved_at, 3), "hs": bool(hs)} for t, hs in getattr(req, "marks", [])]


def _about(video: Path, tracks: bool = False) -> dict:
    """What the file itself says: its length in seconds and, if `tracks`, which sound is on which track.
    Empty if it can't be read."""
    from .editing import EditError, probe, quick_look
    known = quick_look(video) if video.suffix.lower() == ".mp4" else None
    if not known:
        try:
            info = probe(video)
        except (EditError, OSError):
            return {}
        known = info.duration, info.audio_streams
    out = {"duration": round(known[0], 2)} if known[0] > 0 else {}
    if tracks and known[1] == len(AUDIO_TRACKS):
        out["audio_tracks"] = AUDIO_TRACKS
    return out


def on_disk(path: Path) -> dict:
    """What a file holds that is about to be written again: {} if there's none, or if it's damaged (then it's
    set aside first). OSError if it can't be read now: writing would lose what's in it."""
    for wait in (0.05, 0.1, 0.2, None):
        try:
            return read_json(path)
        except FileNotFoundError:
            return {}
        except Damaged:
            set_aside(path)
            return {}
        except OSError:
            if wait is None:
                raise
            time.sleep(wait)
    return {}


def write_sidecar(video: Path, meta: dict) -> Path:
    """OSError if it can't be written or the details already there can't be read now. Those are then unchanged."""
    side = video.with_suffix(".json")
    # The montage maker tags clips while CLUTCH is open, so the tag on disk beats the copy in memory.
    if "montages" in (old := on_disk(side)):
        meta["montages"] = old["montages"]
    write_json(side, meta)
    return side


def read_sidecar(video: Path) -> dict:
    """For showing. Before writing something back, use store.details: it says when the file can't be read."""
    try:
        return read_json(video.with_suffix(".json"))
    except (OSError, Damaged):
        return {}


def _describe_clip(video: Path, meta: dict) -> None:
    """The clip is already safe, so failing to write its details must not look like losing it."""
    try:
        write_sidecar(video, meta)
    except OSError as e:
        log.warning("no details for %s: %s", video.name, e)


def set_montages(video: Path, names: list[str]) -> list[str]:
    """Which montages a clip has been used in. An empty list means it hasn't been used."""
    side, names = video.with_suffix(".json"), list(dict.fromkeys(names))
    write_json(side, {**on_disk(side), "montages": names})
    return names


OBS_HELP = {
    # OBS WebSocket status codes -> what to actually do about it
    501: "OBS's replay buffer isn't running. CLUTCH starts it automatically; if this keeps happening, "
         "press 'Start Replay Buffer' in OBS's Controls panel.",
    604: "The Replay Buffer is turned off in OBS. In OBS: Settings > Output > tick 'Enable Replay Buffer' "
         "(30 s), click Apply.",
    600: "OBS couldn't find what CLUTCH asked for. Restart OBS and try again.",
    207: "OBS isn't ready yet (still starting up). Give it a few seconds.",
}


def friendly_obs_error(e: Exception) -> str:
    code = getattr(e, "code", None)
    if code is None:  # obsws puts the code in the message: "...returned code 604. With message: ..."
        import re
        m = re.search(r"code (\d+)", str(e))
        code = int(m.group(1)) if m else None
    if code in OBS_HELP:
        return OBS_HELP[code]
    if isinstance(e, (ConnectionError, OSError)) or "refused" in str(e).lower():
        return ("Can't reach OBS. Make sure OBS is open and Tools > WebSocket Server Settings > "
                "'Enable WebSocket server' is ticked.")
    return f"OBS said: {e}"


# Clip sound: one OBS audio track per source. Track 1 stays the full mix, because that's the one
# Discord, YouTube and other players use.
AUDIO_TRACKS = ["all", "game", "discord", "mic", "music"]
AUDIO_NAMES = {"all": "All sound", "game": "Game", "discord": "Discord", "mic": "Mic", "music": "Spotify"}
APP_CAPTURES = {  # track -> (OBS source name, "title:class:program" it listens to)
    "game": ("CLUTCH Game sound", "Overwatch:TankWindowClass:Overwatch.exe"),
    "discord": ("CLUTCH Discord sound", "Discord:Chrome_WidgetWin_1:Discord.exe"),
    "music": ("CLUTCH Spotify sound", "Spotify:Chrome_WidgetWin_1:Spotify.exe"),
}
APP_KIND = "wasapi_process_output_capture"

OWN_SCENE, OWN_CAPTURE = "CLUTCH", "CLUTCH Overwatch"
HD_HEIGHT, HD_FPS = 1080, 60
HD_BUFFER_MB = 1024  # upper limit on OBS's replay memory; 30 s of 1080p60 normally needs far less
BUFFER_MB_S = 10     # the same limit for longer replays, for each second: 2 to 3 times what 1080p60 needs
SPARE = 10           # OBS keeps up to 4 s less than you set, and it may still be busy with a clip when you ask for one
OWN = "CLUTCH"       # our own section in OBS's profile: what the replay length was before CLUTCH made it longer


class RecordClock(NamedTuple):
    """OBS's own recording clock: how much is in the recording at time `at` (time.monotonic())."""
    active: bool
    paused: bool
    seconds: float
    at: float


class OBSRecorder:
    can_rename = True
    _lock = threading.RLock()  # one connection, several threads: a request and its answer stay together
    _saving = threading.RLock()  # the replay buffer isn't restarted while a clip is being saved
    split_audio = False  # True once OBS is recording the tracks above
    usual = 0  # OBS only remembers more than this many seconds for your own clips: the others stay this long. 0 = it doesn't

    def __init__(self, cfg: dict):
        try:
            import obsws_python  # noqa: F401
        except ImportError as e:
            raise RecorderError("obsws-python is not installed (pip install obsws-python)") from e
        self.cfg = cfg
        self.cl = None
        self._connect()
        if cfg.get("auto_start_replay_buffer", True):
            try:
                self.ensure_buffer()
            except RecorderError:
                pass  # e.g. buffer not enabled yet: the health check keeps retrying and reports it

    def _connect(self) -> None:
        import obsws_python as obs
        # it logs a whole traceback each time OBS isn't there, and the password at INFO; we say what's wrong ourselves
        logging.getLogger("obsws_python").setLevel(logging.CRITICAL)
        try:
            self.cl = obs.ReqClient(host=self.cfg["obs_host"], port=int(self.cfg["obs_port"]),
                                    password=self.cfg["obs_password"] or None, timeout=4)
        except Exception as e:  # noqa: BLE001 - obsws raises a few different types
            self.cl = None
            raise RecorderError(friendly_obs_error(e)) from e

    def _req(self, name: str, *args):
        """Call an OBS request; reconnect once if OBS was restarted since we connected."""
        with self._lock:
            for attempt in (1, 2):
                if self.cl is None:
                    self._connect()
                try:
                    return getattr(self.cl, name)(*args)
                except Exception as e:  # noqa: BLE001
                    is_request_error = "code" in str(e) and "returned" in str(e)
                    if attempt == 1 and not is_request_error:
                        self.close()
                        self.cl = None
                        continue
                    raise RecorderError(friendly_obs_error(e)) from e

    def ensure_buffer(self) -> bool:
        """Start the replay buffer if it's stopped. Returns True if we had to start it."""
        if self._req("get_replay_buffer_status").output_active:
            return False
        self._req("start_replay_buffer")
        t0 = time.time()
        while time.time() - t0 < 4:  # OBS accepts the request even when it then fails to start
            if self._req("get_replay_buffer_status").output_active:
                return True
            time.sleep(0.25)
        raise RecorderError(
            "OBS won't start its replay buffer. Close OBS's Settings window if it's open, then press "
            "'Start Replay Buffer' in OBS's Controls panel: if it fails, OBS shows the reason "
            "(often the encoder: try Settings > Output > Encoder 'x264' or 'NVENC').")

    # ---- first-time setup (obs_setup.py) ---------------------------------
    def scene(self) -> str:
        return self._req("get_current_program_scene").current_program_scene_name

    def busy(self) -> bool:
        return bool(self._req("get_record_status").output_active or self._req("get_stream_status").output_active)

    def own_scene(self) -> bool:
        """A scene of CLUTCH's own with Overwatch in it, and OBS showing it. Your scenes aren't touched. Returns True if
        something had to be made."""
        def there() -> bool:
            return OWN_SCENE in {s["sceneName"] for s in self._req("get_scene_list").scenes}

        def item() -> Optional[int]:
            return next((i["sceneItemId"] for i in self._req("get_scene_item_list", OWN_SCENE).scene_items
                         if i["sourceName"] == OWN_CAPTURE), None)

        def make(done, *request) -> None:
            """An OBS that has just opened is busy: it can do it and answer too late, and the second try then fails."""
            try:
                self._req(*request)
            except RecorderError:
                until = time.monotonic() + 10
                while not done():
                    if time.monotonic() > until:
                        raise
                    time.sleep(.3)

        made = False
        if not there():
            make(there, "create_scene", OWN_SCENE)
            made = True
        if item() is None:
            if OWN_CAPTURE in {i["inputName"] for i in self._req("get_input_list").inputs}:
                make(item, "create_scene_item", OWN_SCENE, OWN_CAPTURE, True)
            else:
                make(item, "create_input", OWN_SCENE, OWN_CAPTURE, "game_capture", {
                    "capture_mode": "window", "window": "Overwatch:TankWindowClass:Overwatch.exe",
                    "priority": 2,  # match by program, so it finds Overwatch whatever the window's title
                    "capture_cursor": False}, True)
            v = self._req("get_video_settings")
            self._req("set_scene_item_transform", OWN_SCENE, item(), {  # fills the picture at any resolution
                "boundsType": "OBS_BOUNDS_SCALE_INNER", "boundsAlignment": 0, "positionX": 0.0, "positionY": 0.0,
                "alignment": 5, "boundsWidth": float(v.base_width), "boundsHeight": float(v.base_height)})
            made = True
        if self.scene() != OWN_SCENE:
            self._req("set_current_program_scene", OWN_SCENE)
        return made

    def replay_ready(self, encoder: str = "", seconds: int = 30) -> int:
        """Switch the replay buffer on in OBS's settings and start it. encoder: record with the graphics card, if OBS
        still uses the processor and the card can do it. Returns how many seconds it keeps."""
        def of(key: str) -> str:
            return self._req("get_profile_parameter", section, key).parameter_value or ""

        simple = self._req("get_profile_parameter", "Output", "Mode").parameter_value != "Advanced"
        section = "SimpleOutput" if simple else "AdvOut"
        was_on = of("RecRB").lower() in ("true", "1")
        changed = not was_on and self._profile(section, "RecRB", "true")
        kept = self._replay_length(section)[1]
        if kept < seconds:
            kept, changed = seconds, self._profile(section, "RecRBTime", str(seconds)) or changed
        before = ""
        if simple and encoder and of("RecEncoder") in ("", "x264"):
            before = of("RecEncoder") or "x264"
            changed |= self._profile(section, "RecEncoder", encoder)
        if simple and of("RecQuality") in ("", "Stream"):  # the stream's quality is too low, and only one sound track
            changed |= self._profile(section, "RecQuality", "Small")
        if changed:
            if was_on:  # OBS won't even say if it runs while it's off in its settings
                self._stop_buffer()
            self._reload_profile()
        for left in (3, 2, 1, 0):
            try:
                self.ensure_buffer()
                break
            except RecorderError:
                if not left:
                    raise
                if left == 1 and before:
                    self._profile(section, "RecEncoder", before)  # the card can't after all
                self._reload_profile()
        return kept

    # ---- separate sound tracks ------------------------------------------
    def _set_tracks(self, name: str, wanted: set[int]) -> bool:
        cur = self._req("get_input_audio_tracks", name).input_audio_tracks
        want = {str(i): i in wanted for i in range(1, 7)}
        if {k: bool(v) for k, v in cur.items()} == want:
            return False
        self._req("set_input_audio_tracks", name, want)
        return True

    def _profile(self, section: str, key: str, value: str) -> bool:
        if self._req("get_profile_parameter", section, key).parameter_value == value:
            return False
        self._req("set_profile_parameter", section, key, value)
        return True

    def setup_audio_tracks(self) -> bool:
        """Give the game, Discord, mic and Spotify a sound track each. Safe to run every time: it only
        changes what isn't set up yet. Returns True if it had to change something."""
        no = {key: i for i, key in enumerate(AUDIO_TRACKS, 1)}
        special = self._req("get_special_inputs")
        desktop = [n for n in (special.desktop1, special.desktop2) if n]
        mics = [n for n in (special.mic1, special.mic2, special.mic3, special.mic4) if n]
        ours = {name for name, _ in APP_CAPTURES.values()}
        inputs = {i["inputName"]: i for i in self._req("get_input_list").inputs}
        scene = self._req("get_current_program_scene").current_program_scene_name
        in_scene = {i["sourceName"] for i in self._req("get_scene_item_list", scene).scene_items}
        changed = False
        for key, (name, window) in APP_CAPTURES.items():
            if name not in inputs:
                self._req("create_input", scene, name, APP_KIND, {"window": window, "priority": 2}, True)
                changed = True
            elif name not in in_scene:  # you switched scenes in OBS
                self._req("create_scene_item", scene, name, True)
                changed = True
            # with no desktop sound in OBS, the full mix has to come from these
            changed |= self._set_tracks(name, {no[key]} if desktop else {no[key], no["all"]})
        for name in desktop:
            changed |= self._set_tracks(name, {no["all"]})
        for name in mics:
            changed |= self._set_tracks(name, {no["all"], no["mic"]})
        for name in inputs:
            if name in ours or name in desktop or name in mics:
                continue
            try:
                changed |= self._set_tracks(name, {no["all"]})  # e.g. a media source: full mix only
            except RecorderError:
                pass  # no sound of its own
        mask = str(2 ** len(AUDIO_TRACKS) - 1)
        simple = self._req("get_profile_parameter", "Output", "Mode").parameter_value != "Advanced"
        changed |= self._profile("SimpleOutput" if simple else "AdvOut", "RecTracks", mask)
        # "Same as stream" can only record one track, so use OBS's next step up. OBS reads this one only
        # when a profile loads, and its replay buffer won't start until then.
        if simple and self._req("get_profile_parameter", "SimpleOutput", "RecQuality").parameter_value == "Stream":
            self._stop_buffer()
            self._profile("SimpleOutput", "RecQuality", "Small")
            self._reload_profile()
            changed = True
        return changed

    def _reload_profile(self) -> None:
        """Hop to a temporary profile and back: the only way to make OBS re-read its output settings."""
        current, temp = self._req("get_profile_list").current_profile_name, "CLUTCH refresh"
        if temp not in self._req("get_profile_list").profiles:
            self._req("create_profile", temp)
            time.sleep(1)
        for _ in range(5):
            self._req("set_current_profile", current)
            time.sleep(1)
            if self._req("get_profile_list").current_profile_name == current:
                break
        self._req("remove_profile", temp)
        time.sleep(0.5)

    def prepare_audio(self) -> bool:
        """Turn separate sound tracks on (or back off). Returns True if OBS had to be changed."""
        self.split_audio = False
        if self._req("get_record_status").output_active or self._req("get_stream_status").output_active:
            return False  # never interrupt a recording or stream: next start does it
        if self.cfg.get("split_audio", True):
            changed = self.setup_audio_tracks()
            self.split_audio = True
        else:
            mask = str(2 ** len(AUDIO_TRACKS) - 1)
            changed = False
            for sec in ("SimpleOutput", "AdvOut"):
                if self._req("get_profile_parameter", sec, "RecTracks").parameter_value == mask:
                    changed |= self._profile(sec, "RecTracks", "1")
        if changed:
            self.restart_buffer()
        return changed

    def prepare_video(self) -> str:
        """Make OBS save clips at the screen's resolution (up to 1080p) and 60 fps. OBS's own default is
        720p30. Never lowers anything. Returns the new quality ("1080p60") if OBS had to be changed."""
        if not self.cfg.get("hd_video", True):
            return ""
        if self._req("get_record_status").output_active or self._req("get_stream_status").output_active:
            return ""  # never interrupt a recording or stream: next start does it
        v = self._req("get_video_settings")
        height = min(HD_HEIGHT, v.base_height)
        width = round(v.base_width * height / v.base_height / 2) * 2
        num, den = v.fps_numerator, v.fps_denominator
        if v.output_height >= height:  # already sharp enough
            width, height = v.output_width, v.output_height
        if num / den < HD_FPS - 1:     # 59.94 counts as 60
            num, den = HD_FPS, 1
        if (width, height, num, den) == (v.output_width, v.output_height, v.fps_numerator, v.fps_denominator):
            return ""
        self._stop_buffer()  # OBS refuses video changes while anything is recording
        try:
            self._req("set_video_settings", num, den, v.base_width, v.base_height, width, height)
            # Bigger clips need more room, or OBS quietly keeps less than the full 30 s.
            sec = "AdvOut" if self._req("get_profile_parameter", "Output", "Mode").parameter_value == "Advanced" \
                else "SimpleOutput"
            size = self._req("get_profile_parameter", sec, "RecRBSize").parameter_value
            if int(size or 0) < HD_BUFFER_MB:
                self._profile(sec, "RecRBSize", str(HD_BUFFER_MB))
        finally:
            if self.cfg.get("auto_start_replay_buffer", True):
                self.ensure_buffer()
        return f"{height}p{round(num / den)}"

    def _replay_length(self, section: str) -> tuple[int, int]:
        """How many seconds OBS keeps now, and how many without CLUTCH's change for your own clips."""
        def number(sec: str, key: str) -> int:
            text = str(self._req("get_profile_parameter", sec, key).parameter_value or "")
            return int(text) if text.isdigit() else 0

        now, before = number(section, "RecRBTime"), number(OWN, section + "Before")
        # if it isn't what CLUTCH made it, you changed it in OBS since: then that's your choice
        return now, before if 0 < before < now == number(OWN, section + "Raised") else now

    def prepare_length(self, change: bool = True) -> bool:
        """Make OBS remember enough for the clips you save yourself, and no more than before once that isn't needed.
        False: it has to change, but not during a recording or stream. Nothing is ever changed if you never chose
        a length."""
        section = "AdvOut" if self._req("get_profile_parameter", "Output", "Mode").parameter_value == "Advanced" \
            else "SimpleOutput"
        now, before = self._replay_length(section)
        want = manual_seconds(self.cfg)
        need = max(before, want + SPARE) if want else before
        if change and need != now:
            if self.busy():
                change = False
            else:
                with self._saving:
                    if need > before:  # first, so that it's never raised without a word about what it was
                        self._profile(OWN, section + "Before", str(before))
                        size = str(self._req("get_profile_parameter", section, "RecRBSize").parameter_value or "")
                        room = max(HD_BUFFER_MB, need * BUFFER_MB_S)
                        if int(size if size.isdigit() else 0) < room:
                            self._profile(section, "RecRBSize", str(room))
                    self._profile(OWN, section + "Raised", str(need if need > before else 0))
                    self._profile(section, "RecRBTime", str(need))
                    if self._req("get_replay_buffer_status").output_active:
                        self.restart_buffer()  # it only looks at its length when it starts
                log.info("OBS remembers %d s now, was %d s", need, now)
                now = need
        self.usual = max(before, int(self.cfg.get("replay_buffer_seconds") or 0)) if now > before else 0
        return need == now

    def picture(self):
        """What OBS is recording right now, tiny and grey (None if it can't say), and its skipped/total frames."""
        import base64
        import cv2
        import numpy as np
        st = self._req("get_stats")
        try:
            scene = self._req("get_current_program_scene").current_program_scene_name
            data = self._req("get_source_screenshot", scene, "jpg", 160, 90, 60).image_data.split(",", 1)[1]
            img = cv2.imdecode(np.frombuffer(base64.b64decode(data), np.uint8), cv2.IMREAD_GRAYSCALE)
        except (RecorderError, IndexError, ValueError):
            img = None
        return img, int(st.output_skipped_frames), int(st.output_total_frames)

    def _stop_buffer(self) -> None:
        if self._req("get_replay_buffer_status").output_active:
            self._req("stop_replay_buffer")
            t0 = time.time()
            while time.time() - t0 < 10 and self._req("get_replay_buffer_status").output_active:
                time.sleep(0.2)
            time.sleep(0.5)

    def restart_buffer(self) -> None:
        """Track changes only apply when the replay buffer starts."""
        self._stop_buffer()
        self.ensure_buffer()

    def _last(self) -> Optional[str]:
        try:
            return self._req("get_last_replay_buffer_replay").saved_replay_path
        except RecorderError:
            return None

    def _shorten(self, whole: Path, req: ClipRequest) -> Path:
        """Only the part that was asked for, in place of the whole replay. If there's less than that, or it can't be
        cut, it's the whole one: too long is better than no clip."""
        from . import editing
        want = req.seconds or self.usual
        have = _about(whole).get("duration", 0.0) if want else 0.0
        if not have:
            return whole
        # it may have waited for another clip: what you asked for ended before the replay does
        late = self.asked_at - req.end if req.seconds else 0.0
        end = have - late if 1 < late < have - 1 else have
        start = max(0.0, end - want)
        if start < 0.1 and end == have:
            return whole
        part = whole.with_name(f"{whole.stem} part{whole.suffix}")
        try:
            # kills are placed by counting pictures, and an exact cut has some hidden ones: only for your own clips
            editing.keep_part(whole, part, start, end, exact=bool(req.seconds))
        except (editing.EditError, OSError) as e:
            log.warning("kept the whole replay: %s", e)
            part.unlink(missing_ok=True)
            return whole
        for _ in range(20):
            try:
                whole.unlink(missing_ok=True)
                break
            except OSError:  # a virus scanner is looking at it
                time.sleep(0.25)
        return part

    def save(self, req: ClipRequest, hero: str) -> Optional[Path]:
        with self._saving:
            return self._save(req, hero)

    def _save(self, req: ClipRequest, hero: str) -> Optional[Path]:
        if self.ensure_buffer():
            raise RecorderError("OBS's replay buffer was stopped, so there was nothing to save for this one. "
                                "CLUTCH has started it again: your next clips will save.")
        before, frames = self._last(), self._frames()
        self.asked_at = time.monotonic()  # nothing after this is sure to be in the clip
        self._req("save_replay_buffer")
        saved_at = time.monotonic()  # the replay ends (about) now: kill markers are measured back from here
        path = None
        t0 = time.time()
        while time.time() - t0 < 15:
            cur = self._last()
            if cur and cur != before and Path(cur).exists():
                path = Path(cur)
                break
            time.sleep(0.2)
        written = time.monotonic() - saved_at
        if path is None:
            raise RecorderError("OBS didn't report a saved replay. Check OBS's replay buffer is running.")
        _wait_until_stable(path)
        whole, path = path, self._shorten(path, req)
        now = datetime.now()
        review = Path(self.cfg["review_dir"])
        dst = review / (format_name(self.cfg["filename"], req, hero, now) + path.suffix)
        final = _move_with_retry(path, dst)
        about, marks = _about(final, self.split_audio), _markers(req, saved_at)
        if path != whole and "duration" in about:
            marks = [m for m in marks if -m["t_from_end"] <= about["duration"]]
        meta = {**req.to_dict(), **_who(hero), "markers": marks, "captured_at": now.isoformat(timespec="seconds")}
        _describe_clip(final, {**meta, **about})
        self._log_save(path, final, written, frames)
        return final

    def _frames(self) -> Optional[tuple[int, int]]:
        """Frames OBS couldn't draw and couldn't record in time so far. None if it can't say."""
        try:
            st = self._req("get_stats")
            return int(st.render_skipped_frames), int(st.output_skipped_frames)
        except (RecorderError, AttributeError, TypeError, ValueError):
            return None

    def _log_save(self, src: Path, dst: Path, written: float, before: Optional[tuple[int, int]]) -> None:
        """For when saving a clip makes a game stutter: what this save did, step by step, in the log."""
        try:
            size, now = dst.stat().st_size / 1e6, self._frames()
            late = f", OBS missed {now[0] - before[0]} + {now[1] - before[1]} frames" if before and now else ""
            log.info("saved in %.1f s: OBS wrote %.0f MB to %s in %.1f s%s%s", time.monotonic() - self.asked_at, size,
                     src.drive, written, f", copied to {dst.drive}" if src.drive != dst.drive else "", late)
        except OSError:
            pass

    def toggle_record(self) -> tuple[bool, str]:
        """Start/stop a full OBS recording. Returns (now_recording, saved_path_if_stopped)."""
        if self._req("get_record_status").output_active:
            resp = self._req("stop_record")
            return False, getattr(resp, "output_path", "") or ""
        self._req("start_record")
        return True, ""

    def record_clock(self) -> RecordClock:
        """OBS counts the frames it has written, so pauses and a slow start are already left out."""
        before = time.monotonic()
        st = self._req("get_record_status")
        return RecordClock(bool(st.output_active), bool(st.output_paused), st.output_duration / 1000,
                           (before + time.monotonic()) / 2)

    def record_folder(self) -> str:
        return self._req("get_record_directory").record_directory or ""

    def close(self) -> None:
        try:
            if self.cl:
                self.cl.disconnect()
        except Exception:  # noqa: BLE001
            pass


class HotkeyRecorder:
    """Presses another recorder's 'save clip' hotkey (ShadowPlay, Game Bar, AMD ReLive...)."""
    can_rename = False

    def __init__(self, cfg: dict):
        import keyboard
        self.keyboard = keyboard
        self.cfg = cfg

    def save(self, req: ClipRequest, hero: str) -> Optional[Path]:
        watch = Path(self.cfg["import_dir"]) if self.cfg.get("import_dir") else None
        exts = {".mp4", ".mkv", ".mov"}
        before = {p for p in watch.rglob("*") if p.suffix.lower() in exts} if watch and watch.exists() else set()
        self.asked_at = time.monotonic()
        self.keyboard.send(self.cfg["hotkey"])
        saved_at = time.monotonic()
        if not watch:
            return None
        t0 = time.time()
        while time.time() - t0 < 20:  # pull the new file into the review queue so it can be kept/deleted
            new = [p for p in watch.rglob("*") if p.suffix.lower() in exts and p not in before]
            if new:
                src = max(new, key=lambda p: p.stat().st_mtime)
                _wait_until_stable(src)
                now = datetime.now()
                dst = Path(self.cfg["review_dir"]) / (format_name(self.cfg["filename"], req, hero, now) + src.suffix)
                final = _move_with_retry(src, dst)
                _describe_clip(final, {**req.to_dict(), **_who(hero), "markers": _markers(req, saved_at),
                                       "captured_at": now.isoformat(timespec="seconds"), **_about(final)})
                return final
            time.sleep(0.5)
        return None

    def close(self) -> None:
        pass


class NullRecorder:
    can_rename = False

    def __init__(self, cfg: dict):
        pass

    def save(self, req: ClipRequest, hero: str) -> Optional[Path]:
        return None

    def close(self) -> None:
        pass


def make_recorder(cfg: dict):
    return {"obs": OBSRecorder, "hotkey": HotkeyRecorder}.get(cfg["backend"], NullRecorder)(cfg)
