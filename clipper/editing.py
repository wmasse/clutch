"""Video edits with a bundled ffmpeg: trim, Discord-size, vertical Shorts/TikTok, montage.

Every export writes a NEW file next to the source (or where asked); the original clip is never
touched. All functions are blocking: call them from a worker thread. `progress` gets 0..1.
"""
from __future__ import annotations

import re
import subprocess
import threading
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Union

Progress = Optional[Callable[[float], None]]
Sounds = Optional[list[Union[int, tuple[int, float]]]]  # audio tracks, each at its own volume if it's (track, volume)
_NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW: no console flashing up over your game
_LOW = 0x00004000        # below-normal priority: the game goes first if you tab back in

KEY = 0.15  # aim this far past a keyframe, or ffmpeg can land on the one before it (in mkv it looks 0.13 s earlier)

# Discord's free upload limit (20 MB since August 2026). Settings > Discord upload limit changes it.
DISCORD_MB = 20


class EditError(Exception):
    pass


class Cancelled(EditError):
    """Raise it from a progress callback to stop an export: ffmpeg is ended before it reaches you again."""

    def __str__(self) -> str:
        return "Cancelled."


def ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as e:  # noqa: BLE001
        raise EditError("The video tool (ffmpeg) is missing from this CLUTCH install.") from e


@dataclass
class Probe:
    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool
    audio_streams: int = 0
    video_codec: str = ""
    pixels: str = ""       # "yuv420p" is what every player can show
    audio_codec: str = ""  # of the first sound track


def probe(path: Path) -> Probe:
    out = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", creationflags=_NO_WINDOW | _LOW).stderr
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
    if not m:
        raise EditError(f"Couldn't read {Path(path).name}: is it a video?")
    dur = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
    v = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", out)
    f = re.search(r"([\d.]+) fps", out)
    vc, ac = re.search(r"Video: (\w+)", out), re.search(r"Audio: (\w+)", out)
    px = re.search(r"Video:.*?\b(yuvj?\d\w*|nv12|p0\d\d\w*|gbr\w*)", out)
    return Probe(dur, int(v[1]) if v else 1920, int(v[2]) if v else 1080,
                 float(f[1]) if f else 60.0, "Audio:" in out, len(re.findall(r"Stream #.*Audio:", out)),
                 vc[1] if vc else "", px[1] if px else "", ac[1] if ac else "")


def _boxes(f, at: int, end: int):
    """(kind, where its content starts, where it ends) of each part of an mp4 between two places."""
    while at + 8 <= end:
        f.seek(at)
        head = f.read(16)
        size, body = int.from_bytes(head[:4], "big"), at + 8
        if size == 1:
            size, body = int.from_bytes(head[8:16], "big"), at + 16
        elif size == 0:
            size = end - at
        if size < body - at:
            return
        yield head[4:8], body, min(end, at + size)
        at += size


def quick_look(path: Path) -> tuple[float, int] | None:
    """(length in seconds, sound tracks) of an mp4, read here from a few hundred bytes. You may be playing, and
    probe() starts a program of 100 MB for this. None if the file doesn't say."""
    try:
        with open(path, "rb") as f:
            moov = next((b for b in _boxes(f, 0, f.seek(0, 2)) if b[0] == b"moov"), None)
            if not moov:
                return None
            seconds, sounds = 0.0, 0
            for kind, a, b in _boxes(f, *moov[1:]):
                if kind == b"mvhd":
                    f.seek(a)
                    d = f.read(32)
                    scale, length = (d[20:24], d[24:32]) if d[0] == 1 else (d[12:16], d[16:20])
                    seconds = int.from_bytes(length, "big") / max(1, int.from_bytes(scale, "big"))
                elif kind == b"trak":
                    for _, c, d in (x for x in _boxes(f, a, b) if x[0] == b"mdia"):
                        for _, h, _ in (x for x in _boxes(f, c, d) if x[0] == b"hdlr"):
                            f.seek(h + 8)
                            sounds += f.read(4) == b"soun"
            return (seconds, sounds) if 0 < seconds < 86400 else None
    except (OSError, IndexError):
        return None


def plays_anywhere(path: Path, info: Probe) -> bool:
    """Will Discord, phones and browsers all play this file as it is?"""
    return (Path(path).suffix.lower() in (".mp4", ".mov", ".m4v") and info.video_codec == "h264"
            and info.pixels in ("yuv420p", "yuvj420p") and info.audio_codec in ("", "aac", "mp3"))


def _run(args: list[str], total: float, progress: Progress) -> None:
    """Run ffmpeg, feeding progress from its -progress output."""
    cmd = [ffmpeg_exe(), "-hide_banner", "-y", "-nostdin", "-progress", "pipe:1", "-loglevel", "error"] + args
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         encoding="utf-8", errors="replace", creationflags=_NO_WINDOW | _LOW)
    assert p.stdout is not None and p.stderr is not None
    # read while it runs: a damaged video can give more error text than the pipe holds, and then ffmpeg waits for us
    errors: deque[str] = deque(maxlen=20)
    reader = threading.Thread(target=lambda: errors.extend(p.stderr), name="clutch-ffmpeg-errors", daemon=True)
    reader.start()
    try:
        for line in p.stdout:
            if progress and line.startswith("out_time_us=") and total > 0:
                us = line.split("=", 1)[1].strip()  # "N/A" until the first frame is out
                progress(max(0.0, min(1.0, int(us) / 1e6 / total)) if us.lstrip("-").isdigit() else 0.0)
        p.wait()
    except BaseException:  # cancelled: don't leave ffmpeg running, or holding the file
        p.kill()
        p.wait()
        raise
    finally:
        reader.join(5)
        p.stdout.close()
        if not reader.is_alive():
            p.stderr.close()
    if p.returncode != 0:
        last = next((e.strip() for e in reversed(errors) if e.strip()), f"exit code {p.returncode}")
        raise EditError(f"Video export failed: {last}")
    if progress:
        progress(1.0)


def _span(src: Probe, start: float, end: Optional[float]) -> tuple[float, float]:
    start = max(0.0, min(start, src.duration))
    end = src.duration if end is None else max(start + 0.1, min(end, src.duration))
    return start, end - start


def _x264(crf: int = 18) -> list[str]:
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p",
            "-movflags", "+faststart"]


def _nvenc(cq: int, kbps: int = 0) -> list[str]:
    """The graphics card's encoder at a steady quality, never above kbps."""
    cap = ["-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k"] if kbps else []
    return ["-c:v", "h264_nvenc", "-preset", "p4", "-tune", "hq", "-rc", "vbr", "-cq", str(cq), "-b:v", "0", *cap,
            "-rc-lookahead", "32", "-bf", "3", "-b_ref_mode", "middle", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart"]


_card: Optional[bool] = None  # can this PC's graphics card encode? None = not tried yet in this run


def _playing() -> bool:
    from .settings import DEFAULTS
    from .winutil import process_running
    return any(process_running(n) for n in DEFAULTS["general"]["process_names"])


def use_card() -> bool:
    """Encode on the graphics card? Tried out once (under a second), at the first export. Never while Overwatch runs:
    the game needs the card more."""
    global _card
    if _card is None or _card:
        if _playing():
            return False
    if _card is None:
        try:
            _card = subprocess.run([ffmpeg_exe(), "-hide_banner", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                                    "color=black:s=640x360:r=30:d=0.2", *_nvenc(20), "-f", "null", "-"],
                                   capture_output=True, timeout=15, creationflags=_NO_WINDOW | _LOW).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            _card = False
    return _card


def _encode(src: Path, info: Probe, args: list[str], crf: int, cq: int, dst: Path, dur: float,
            progress: Progress) -> None:
    """Run ffmpeg with the card's encoder if that's possible, else (or if it gives up) with the processor's: x264 at crf, or
    the card at cq, which looks at least as good at one less than crf but makes bigger files."""
    global _card
    if use_card():
        # never more than what the clip itself uses
        kbps = max(8000, int(Path(src).stat().st_size * 8 / 1000 / max(info.duration, 0.1)))
        try:
            return _run([*args, *_nvenc(cq, kbps), str(dst)], dur, progress)
        except Cancelled:
            raise
        except EditError:
            pass  # every encoder on it is taken, the driver was just updated, ...
        _run([*args, *_x264(crf), str(dst)], dur, progress)
        _card = False  # that worked, so it was the card: don't try again until CLUTCH restarts
        return
    _run([*args, *_x264(crf), str(dst)], dur, progress)


def _audio(info: Probe, kbps: int = 160) -> list[str]:
    return ["-c:a", "aac", "-b:a", f"{kbps}k"] if info.has_audio else ["-an"]


def _sound(info: Probe, sounds: Sounds) -> tuple[str, list[str]]:
    """Which sound goes into an export: None = the full mix (track 0), [] = silent, or the audio
    tracks to blend, as numbers or (number, volume) with 1.0 = as recorded. Returns (filter, -map arguments)."""
    if not info.has_audio or sounds == []:
        return "", []
    pairs = [s if isinstance(s, tuple) else (s, 1.0) for s in sounds or [0]]
    picked = [(i, v) for i, v in pairs if i < info.audio_streams] or [(0, 1.0)]
    if len(picked) == 1 and picked[0][1] == 1:
        return "", ["-map", f"0:a:{picked[0][0]}"]
    mix = "".join(f"[0:a:{i}]volume={v:.2f}[s{i}];" for i, v in picked if v != 1)
    mix += "".join(f"[s{i}]" if v != 1 else f"[0:a:{i}]" for i, v in picked)
    mix += f"amix=inputs={len(picked)}:duration=longest:normalize=0"
    if any(v > 1 for _, v in picked):
        mix += ",alimiter=limit=0.97:level=0:latency=1"  # louder than recorded, but never crackling
    return mix + "[snd]", ["-map", "[snd]"]


def with_sound(src: Path, dst: Path, sounds: Sounds, progress: Progress = None) -> Path:
    """A copy of the clip with only the chosen sounds. The picture is copied as it is."""
    info = probe(src)
    mix, amap = _sound(info, sounds)
    _run(["-i", str(src), *(["-filter_complex", mix] if mix else []), "-map", "0:v:0", *amap, "-c:v", "copy",
          *_audio(info, 192), "-movflags", "+faststart", str(dst)], info.duration, progress)
    return dst


def unique_path(p: Path) -> Path:
    if not p.exists():
        return p
    n = 2
    while True:
        q = p.with_name(f"{p.stem} ({n}){p.suffix}")
        if not q.exists():
            return q
        n += 1


def export_trim(src: Path, dst: Path, start: float, end: Optional[float], progress: Progress = None,
                sounds: Sounds = None, all_tracks: bool = False) -> Path:
    """Frame-accurate cut at full quality. all_tracks keeps every separate sound track."""
    info = probe(src)
    ss, dur = _span(info, start, end)
    mix, amap = ("", ["-map", "0:a?"]) if all_tracks else _sound(info, sounds)
    _encode(src, info, ["-ss", f"{ss:.3f}", "-i", str(src), "-t", f"{dur:.3f}",
                        *(["-filter_complex", mix] if mix else []), "-map", "0:v:0", *amap, *_audio(info)],
            18, 17, dst, dur, progress)
    return dst


def _keyframe(src: Path, start: float, after: bool = False) -> float:
    """Where the last whole picture before start is, or the first one after it."""
    seek = [] if after else ["-noaccurate_seek"]
    out = subprocess.run([ffmpeg_exe(), "-hide_banner", "-nostdin", "-ss", f"{start:.3f}", *seek, "-copyts",
                          "-skip_frame", "nokey", "-i", str(src), "-frames:v", "1", "-an", "-sn", "-vf", "showinfo",
                          "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                         creationflags=_NO_WINDOW | _LOW).stderr
    m = re.search(r"pts_time:([\d.]+)", out)
    if not m:
        raise EditError(f"Couldn't read {Path(src).name}.")
    zero = re.search(r"Duration:.*?start: ([\d.]+)", out)  # recordings don't always count from 0
    return float(m[1]) - (float(zero[1]) if zero else 0.0)


def lead_in(src: Path, start: float) -> float:
    """How many seconds too early an instant trim would begin: it can only start on a whole picture (a keyframe),
    and most frames only store what changed since the last one."""
    if start <= 0:
        return 0.0
    early = start - _keyframe(src, start)
    if early < -0.05:  # the one before is hidden: this clip was cut exactly, by keep_part
        raise EditError("This clip can't be cut there without encoding.")
    return max(0.0, early)


def keep_part(src: Path, dst: Path, start: float, end: float, exact: bool = True) -> Path:
    """Keep only this part, with every sound track and without encoding, so it's light enough for during a game.
    exact: it begins at start to the frame. The pictures from the keyframe before it are then in the file too, marked as
    not to be shown; only mp4 can do that, and others begin up to a few seconds early. Not exact: it begins at the first
    keyframe after start, as OBS's own replays do. EditError if what comes out isn't the length it should be."""
    hide = exact and Path(src).suffix.lower() in (".mp4", ".mov", ".m4v")
    if not hide and start > 0:
        start = max(0.0, _keyframe(src, start, after=not exact))
    skip = start if hide or not start else start + KEY
    _run(["-ss", f"{skip:.3f}", "-i", str(src), "-t", f"{end - skip:.3f}", "-map", "0:v:0", "-map", "0:a?", "-c", "copy",
          *([] if hide else ["-avoid_negative_ts", "make_zero"]), str(dst)], end - start, None)
    length = (quick_look(dst) or (probe(dst).duration,))[0]
    if abs(length - (end - start)) > 0.5:
        raise EditError(f"The cut is {length:.1f} s and not {end - start:.1f} s.")
    return dst


def shown_frames(path: Path, count: int, fps: float) -> int:
    """How many pictures a clip has, from cv2's count, which includes the hidden ones of an exact cut."""
    known = quick_look(path) if count > 0 and fps > 0 else None
    return min(count, round(known[0] * fps)) if known else count


def export_trim_instant(src: Path, dst: Path, start: float, end: Optional[float], progress: Progress = None,
                        sounds: Sounds = None, all_tracks: bool = False) -> float:
    """Cut without encoding: done at once, and the picture is exactly the original's. It starts up to a few seconds
    early (see lead_in) and ends within a few frames. Returns where in src the new clip really starts."""
    info = probe(src)
    ss, dur = _span(info, start, end)
    first = max(0.0, ss - lead_in(src, ss))
    mix, amap = ("", ["-map", "0:a?"]) if all_tracks else _sound(info, sounds)
    sound = _audio(info) if mix else ["-c:a", "copy"]  # blending tracks is the one thing that needs encoding
    skip = first + KEY if first else 0.0
    _run(["-ss", f"{skip:.3f}", "-i", str(src), "-t", f"{ss + dur - skip:.3f}",
          *(["-filter_complex", mix] if mix else []), "-map", "0:v:0", *amap, "-c:v", "copy", *sound,
          "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(dst)], ss + dur - first, progress)
    return first


def discord_height(kbps: float, fps: int) -> int:
    """The sharpest picture at this bitrate, seen full screen. Measured (VMAF, December 2026) on fights from real clips:
    more pixels than this only turn into blocks. x264, because it gives the better picture for its size; the graphics
    card would need several tries to hit the size, which takes as long."""
    return 1080 if kbps >= (7000 if fps > 30 else 4500) else 720 if kbps >= 2200 else 540 if kbps >= 1200 else 360


def export_discord(src: Path, dst: Path, start: float = 0.0, end: Optional[float] = None,
                   target_mb: float = DISCORD_MB, progress: Progress = None,
                   sounds: Sounds = None) -> Path:
    """Fits under Discord's upload limit: picks a bitrate from the length, lowers resolution when the
    bitrate gets thin, and retries smaller if the first pass overshoots."""
    info = probe(src)
    ss, dur = _span(info, start, end)
    budget_kbit = target_mb * 8 * 1000 * 0.94  # 6% headroom for the mp4 container
    mix, amap = _sound(info, sounds)
    a_kbps = 96 if amap else 0
    for attempt in range(3):
        v_kbps = max(150, int(budget_kbit / dur - a_kbps) * (0.9 ** attempt))
        fps = 60 if v_kbps >= 2500 and info.fps > 50 else 30
        height = min(discord_height(v_kbps, fps), info.height)
        _run(["-ss", f"{ss:.3f}", "-i", str(src), "-t", f"{dur:.3f}",
              "-filter_complex", f"[0:v:0]scale=-2:{height}:flags=lanczos,fps={fps}[v]" + (f";{mix}" if mix else ""),
              "-map", "[v]", *amap,
              "-c:v", "libx264", "-preset", "medium", "-b:v", f"{v_kbps}k", "-maxrate", f"{int(v_kbps * 1.3)}k",
              "-bufsize", f"{v_kbps * 2}k", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
              *_audio(info, a_kbps), str(dst)], dur, progress)
        if dst.stat().st_size <= target_mb * 1e6:
            return dst
    raise EditError(f"Couldn't fit this clip under {target_mb:g} MB. Trim it shorter and try again.")


def export_vertical(src: Path, dst: Path, start: float = 0.0, end: Optional[float] = None,
                    mode: str = "crop", progress: Progress = None,
                    sounds: Sounds = None) -> Path:
    """1080x1920 for YouTube Shorts / TikTok / Reels.
    crop: centre crop (keeps your crosshair and the kill banners, cuts the HUD edges).
    fit:  the whole frame in the middle over a blurred, zoomed copy of itself."""
    info = probe(src)
    ss, dur = _span(info, start, end)
    if mode == "fit":
        vf = ("[0:v:0]split[a][b];[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
              "boxblur=24:2,eq=brightness=-0.08[bg];[b]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[v]")
    else:
        vf = "[0:v:0]crop=ih*9/16:ih:(iw-ih*9/16)/2:0,scale=1080:1920:flags=lanczos[v]"
    mix, amap = _sound(info, sounds)
    args = ["-ss", f"{ss:.3f}", "-i", str(src), "-t", f"{dur:.3f}",
            "-filter_complex", vf + (f";{mix}" if mix else ""), "-map", "[v]", *amap, *_audio(info)]
    if mode == "fit":  # the blur is what takes long, so the card wouldn't make it faster
        _run([*args, *_x264(20), str(dst)], dur, progress)
    else:
        _encode(src, info, args, 20, 21, dst, dur, progress)
    return dst


def export_montage(srcs: list[Path], dst: Path, progress: Progress = None, height: int = 1080,
                   fade: float = 0.25) -> Path:
    """Join clips into one video, each scaled to the same size and frame rate, with a short dip to
    black between them."""
    if not srcs:
        raise EditError("Pick at least one clip for the montage.")
    infos = [probe(s) for s in srcs]
    audio = all(i.has_audio for i in infos)
    w = int(round(height * 16 / 9 / 2) * 2)
    parts, inputs = [], []
    for n, (s, i) in enumerate(zip(srcs, infos)):
        inputs += ["-i", str(s)]
        out_fade = max(0.0, i.duration - fade)
        parts.append(f"[{n}:v]scale={w}:{height}:force_original_aspect_ratio=decrease,"
                     f"pad={w}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=60,format=yuv420p,"
                     f"fade=t=in:st=0:d={fade},fade=t=out:st={out_fade:.3f}:d={fade}[v{n}]")
        if audio:
            parts.append(f"[{n}:a:0]aformat=sample_rates=48000:channel_layouts=stereo,"
                         f"afade=t=in:st=0:d={fade},afade=t=out:st={out_fade:.3f}:d={fade}[a{n}]")
    streams = "".join(f"[v{n}]" + (f"[a{n}]" if audio else "") for n in range(len(srcs)))
    parts.append(f"{streams}concat=n={len(srcs)}:v=1:a={1 if audio else 0}[v]" + ("[a]" if audio else ""))
    maps = ["-map", "[v]"] + (["-map", "[a]", "-c:a", "aac", "-b:a", "192k"] if audio else [])
    _run([*inputs, "-filter_complex", ";".join(parts), *maps, *_x264(19), str(dst)],
         sum(i.duration for i in infos), progress)
    return dst


def file_mb(p: Path) -> float:
    """In the MB that upload limits are counted in (a million bytes)."""
    return p.stat().st_size / 1e6
