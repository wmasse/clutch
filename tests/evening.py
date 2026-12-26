"""A pretend evening for test_end_to_end.py: a game on a fake screen, a fake OBS, and a clock that runs faster.

Only the outside world is pretended here: the screen, OBS's answers, which program is in front, the pop-up's window
and the speakers. Everything of CLUTCH itself is the real thing."""
import base64
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace as NS

import cv2
import numpy as np

from clipper import editing as E
from clipper.detect import KillBarCounter, crop, frac_to_px
from test_hero_icons import bar

W, H = 1920, 1080
CRIMSON = (66, 35, 196)
REGIONS = {"elim": [0.36, 0.50, 0.64, 0.88], "killfeed": [0.68, 0.03, 1.0, 0.40], "hero": [0.70, 0.86, 0.97, 0.98]}


class Clock:
    """Stands in for the time module: the same, `speed` times as fast."""

    def __init__(self, speed: float):
        self.speed, self._mono, self._wall = speed, time.monotonic(), time.time()

    def monotonic(self) -> float:
        return self._mono + (time.monotonic() - self._mono) * self.speed

    def time(self) -> float:
        return self._wall + (time.time() - self._wall) * self.speed

    def sleep(self, s: float) -> None:
        time.sleep(s / self.speed)


def quick_queue(wait: float):
    """The queue module, for the thread that saves: it looks at OBS when idle this long, not after 15 s."""
    class Queue(queue.Queue):
        def get(self, block=True, timeout=None):
            return super().get(block, wait if timeout else timeout)
    return NS(Queue=Queue, Empty=queue.Empty)


# ---------------------------------------------------------------- the game
def name_picture() -> np.ndarray:
    """Your name in the kill feed, as it was taught (720p)."""
    word = np.full((15, 56), 110, np.uint8)
    cv2.putText(word, "PLAYER", (2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.42, 250, 1)
    return word


def headshot_icon() -> np.ndarray:
    img = np.full((27, 27, 3), 110, np.uint8)
    red = (50, 30, 215)
    cv2.circle(img, (13, 13), 8, red, 3)
    cv2.line(img, (13, 0), (13, 26), red, 3)
    cv2.line(img, (0, 13), (26, 13), red, 3)
    return img


class Game:
    """The screen. play([...]) starts a scene: kills are (seconds from now, "" | "hs" | "assist" | "died")."""

    def __init__(self, clock: Clock, hero: str = "Ana"):
        self.clock, self.hero = clock, hero
        self.front = True            # Overwatch is the program in front
        self.log: list[tuple[float, str]] = []
        self.film = None             # (when it began, frames a second, {region: [pictures]}) of a real recording
        self.grabs = 0
        self.shown: dict[int, list[float]] = {}  # kill -> when its banner was really on a picture CLUTCH took
        self.film_seen: list[tuple[float, int]] = []  # (when, which picture of the film) CLUTCH took
        self.stalls: list[tuple[float, float]] = []  # (when, how long) the PC is too busy to give a picture
        skull = cv2.resize(KillBarCounter().skull, None, fx=1.5, fy=1.5, interpolation=cv2.INTER_CUBIC)
        self._skull = np.clip((skull.astype(np.float32) - 85) / 150, 0, 1)[..., None]
        self._name = cv2.cvtColor(cv2.resize(name_picture(), None, fx=1.5, fy=1.5, interpolation=cv2.INTER_CUBIC),
                                  cv2.COLOR_GRAY2BGR)
        self._drawn = (None, None)
        self._empty = np.random.default_rng(0).integers(30, 90, (H, W, 3), dtype=np.uint8)
        x0, y0, x1, y1 = frac_to_px(REGIONS["killfeed"], W, H)
        self._empty[y0:y1, x0:x1] = 60
        x0, y0, x1, y1 = frac_to_px(REGIONS["hero"], W, H)
        self._empty[y0:y1, x0:x1] = cv2.resize(bar(hero, 7), (x1 - x0, y1 - y0))[..., None]

    def play(self, *kills) -> float:
        now = self.clock.monotonic()
        self.log += [(now + t, kind) for t, kind in kills]
        return now

    # what mss gives back
    def grab(self, box: dict) -> np.ndarray:
        self.grabs += 1
        while self.stalls and self.clock.monotonic() >= self.stalls[0][0]:
            self.clock.sleep(self.stalls.pop(0)[1])
        now = self.clock.monotonic()
        x, y, w, h = box["left"], box["top"], box["width"], box["height"]
        if self.film:
            began, fps, regions = self.film
            i = int((now - began) * fps)
            for r, pics in regions.items():
                x1, y1, x2, y2 = frac_to_px(REGIONS[r], self.size[0], self.size[1])
                if (x, y, w, h) == (x1, y1, x2 - x1, y2 - y1):
                    if r == "elim" and i >= 0:
                        self.film_seen.append((now, i))
                    img = pics[i] if 0 <= i < len(pics) else np.zeros_like(pics[0])
                    return cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)
            raise AssertionError(f"grabbed something else: {box}")
        if (x, y) == frac_to_px(REGIONS["elim"], W, H)[:2]:
            for i, (t, kind) in enumerate(self.log):
                if kind != "died" and 0 <= now - t < 2.7:
                    self.shown.setdefault(i, []).append(now)
        return cv2.cvtColor(self._frame(now)[y:y + h, x:x + w], cv2.COLOR_BGR2BGRA)

    size = (W, H)

    def _frame(self, now: float) -> np.ndarray:
        up = [(i, t, kind) for i, (t, kind) in enumerate(self.log) if t <= now]
        bars = [i for i, t, kind in up if kind != "died" and now - t < 2.7]
        lines = [(i, kind) for i, t, kind in reversed(up) if now - t < 7.4]
        state = (len(bars), tuple(lines))
        if self._drawn[0] != state:
            self._drawn = state, self._draw(len(bars), lines)
        return self._drawn[1]

    def _draw(self, bars: int, lines) -> np.ndarray:
        img = self._empty.copy()
        for i in range(bars):
            x, y = W // 2 - 110, 760 + i * 33
            cv2.rectangle(img, (x, y), (x + 220, y + 30), CRIMSON, -1)
            h, w = self._skull.shape[:2]
            spot = img[y + 1:y + 1 + h, x + 6:x + 6 + w]
            spot[:] = (spot * (1 - self._skull) + 255 * self._skull).astype(np.uint8)
        for slot, (i, kind) in enumerate(lines):
            y = round((26 + 28 * slot) * 1.5)
            cv2.rectangle(img, (W - 520, y - 8), (W - 20, y + 30), (110, 110, 110), -1)
            h, w = self._name.shape[:2]
            if kind == "died":  # your name on the victim's side
                img[y:y + h, W - 30 - w:W - 30] = self._name
            elif kind != "assist":
                x = W - 500 + (i * 27) % 110  # the names are right-aligned, so each line starts somewhere else
                img[y:y + h, x:x + w] = self._name
                if kind == "hs":
                    img[y - 2:y + 25, x + w + 45:x + w + 72] = headshot_icon()
        return img

    def mss(self):
        game = self

        class Screen:
            monitors = [{}, {"left": 0, "top": 0, "width": game.size[0], "height": game.size[1]}]

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def grab(self, box):
                return game.grab(box)
        return Screen()


# ---------------------------------------------------------------- OBS
def make_clip(path: Path, secs: int = 16) -> Path:
    """What OBS saves: a small picture and five sound tracks."""
    cmd = [E.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30"]
    for hz in (300, 700, 1500, 3000, 6000):
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=48000"]
    cmd += ["-map", "0:v"] + [a for i in range(1, 6) for a in ("-map", f"{i}:a")]
    subprocess.run([*cmd, "-t", str(secs), "-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", str(path)], check=True)
    return path


class OBS:
    """Answers like OBS Studio. open/close it, and look at what it was asked."""

    def __init__(self, folder: Path, clip: Path, clock: Clock):
        self.folder, self.clip, self.clock = folder, clip, clock
        folder.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.replays: list[Path] = []
        self.ended: list[float] = []  # when each of them ends
        self.recordings: list[Path] = []
        self.launches = 0
        self.hold = 0.0              # keep each new replay open this long, as a slow disk or virus scanner does
        self.asked: list[str] = []
        self.inputs: dict[str, dict] = {"Desktop Audio": {}, "Mic/Aux": {}}
        self.profile = {("Output", "Mode"): "Simple", ("SimpleOutput", "RecQuality"): "Small",
                        ("SimpleOutput", "RecTracks"): "1", ("SimpleOutput", "RecRBSize"): "512"}
        self.video = NS(base_width=1920, base_height=1080, output_width=1280, output_height=720, fps_numerator=30,
                        fps_denominator=1)
        self.frames = 0
        self.open()

    def open(self) -> None:
        self.running, self.buffer, self.recording = True, False, None
        self.session = object()      # connections from before are dead

    def close(self) -> None:
        self.running, self.buffer, self.recording = False, False, None

    def launch(self) -> str:
        self.launches += 1
        self.open()
        self.buffer = True
        return ""

    def module(self):
        return NS(ReqClient=lambda **k: Client(self))


class Client:
    """obsws_python.ReqClient"""

    def __init__(self, obs: OBS):
        if not obs.running:
            raise ConnectionRefusedError("refused")
        self._obs, self._session = obs, obs.session

    def disconnect(self) -> None:
        pass

    def __getattribute__(self, name):
        if name.startswith("_") or name == "disconnect":
            return object.__getattribute__(self, name)
        obs = self._obs
        fn = object.__getattribute__(self, name)

        def ask(*a):
            with obs.lock:
                if not obs.running or obs.session is not self._session:
                    raise ConnectionResetError("OBS is gone")
                obs.asked.append(name)
                return fn(obs, *a)
        return ask

    # replay buffer
    def get_replay_buffer_status(self, o):
        return NS(output_active=o.buffer)

    def start_replay_buffer(self, o):
        o.buffer = True

    def stop_replay_buffer(self, o):
        o.buffer = False

    def save_replay_buffer(self, o):
        p = o.folder / f"Replay {len(o.replays):03}.mp4"
        shutil.copyfile(o.clip, p)
        if o.hold:
            f = open(p, "rb")  # noqa: SIM115 - on Windows nobody can move it meanwhile
            threading.Timer(o.hold, f.close).start()
        o.replays.append(p)
        o.ended.append(o.clock.monotonic())

    def get_last_replay_buffer_replay(self, o):
        return NS(saved_replay_path=str(o.replays[-1]) if o.replays else "")

    # recording
    def get_record_status(self, o):
        return NS(output_active=bool(o.recording), output_paused=False,
                  output_duration=(o.clock.monotonic() - o.recording[1]) * 1000 if o.recording else 0)

    def start_record(self, o):
        p = o.folder / f"Evening {len(o.recordings)}.mp4"
        p.write_bytes(b"")
        o.recordings.append(p)
        o.recording = p, o.clock.monotonic()

    def stop_record(self, o):
        p, began = o.recording
        o.recording = None
        secs = o.clock.monotonic() - began
        subprocess.run([E.ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(o.clip), "-t", f"{secs:.2f}", "-c", "copy",
                        "-map", "0", str(p)], check=True)
        return NS(output_path=str(p))

    def get_record_directory(self, o):
        return NS(record_directory=str(o.folder))

    def get_stream_status(self, o):
        return NS(output_active=False)

    # picture and sound
    def get_stats(self, o):
        o.frames += 900
        return NS(output_skipped_frames=0, output_total_frames=o.frames)

    def get_source_screenshot(self, o, *a):
        img = np.random.default_rng(o.frames).integers(0, 255, (90, 160), dtype=np.uint8)  # it moves
        return NS(image_data="data:image/jpg;base64," + base64.b64encode(cv2.imencode(".jpg", img)[1]).decode())

    def get_current_program_scene(self, o):
        return NS(current_program_scene_name="Scene")

    def get_video_settings(self, o):
        return o.video

    def set_video_settings(self, o, num, den, bw, bh, w, h):
        o.video = NS(base_width=bw, base_height=bh, output_width=w, output_height=h, fps_numerator=num, fps_denominator=den)

    def get_special_inputs(self, o):
        return NS(desktop1="Desktop Audio", desktop2=None, mic1="Mic/Aux", mic2=None, mic3=None, mic4=None)

    def get_input_list(self, o):
        return NS(inputs=[{"inputName": n, "inputKind": "x"} for n in o.inputs])

    def create_input(self, o, scene, name, *a):
        o.inputs[name] = {}

    def get_scene_item_list(self, o, scene):
        return NS(scene_items=[{"sourceName": n} for n in o.inputs])

    def get_input_audio_tracks(self, o, name):
        return NS(input_audio_tracks=o.inputs[name] or {str(i): True for i in range(1, 7)})

    def set_input_audio_tracks(self, o, name, tracks):
        o.inputs[name] = tracks

    def get_profile_parameter(self, o, sec, key):
        return NS(parameter_value=o.profile.get((sec, key), ""))

    def set_profile_parameter(self, o, sec, key, value):
        o.profile[sec, key] = value


# ---------------------------------------------------------------- a real recording, only read
SAVED = Path(os.path.expanduser("~")) / "Videos" / "OW Clipper" / "Saved"


def film(video: Path, start: float):
    """The parts of the picture CLUTCH looks at, 15 a second from `start`: (size, {region: pictures})."""
    cap = cv2.VideoCapture(str(video), cv2.CAP_FFMPEG)
    try:
        fps, size = cap.get(cv2.CAP_PROP_FPS), (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
        i, due = int(max(0, start) * fps), 0.0
        cap.set(cv2.CAP_PROP_POS_FRAMES, i)
        out = {r: [] for r in REGIONS}
        n = 0
        while cap.grab():
            if n >= due:
                ok, f = cap.retrieve()
                if not ok:
                    break
                for r, box in REGIONS.items():
                    out[r].append(crop(f, box).copy())
                due += fps / 15
            n += 1
        return size, out
    finally:
        cap.release()
