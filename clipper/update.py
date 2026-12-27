"""Tells you when there's a newer CLUTCH, and puts it in place when you ask.

Asks GitHub which release is the newest. Nothing about you or your clips is sent. The download has to match the checksum
GitHub gives for it. tools/update.ps1 then waits for CLUTCH to close, swaps the program files and opens it again; if that
fails, the version you had is put back. The data folder isn't touched.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import settings

API = "https://api.github.com/repos/wmasse/clutch/releases/latest"
FILES = "https://github.com/wmasse/clutch/releases/download/"  # an update comes from here or not at all
NAME = "CLUTCH-windows.zip"
PARTS = {"CLUTCH.exe", "_internal"}
RESULT = "update.txt"  # in the data folder: how the last one went


class UpdateError(Exception):
    """Its text is for the person reading it."""


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    size: int
    sha256: str


def number(version: str) -> tuple:
    """"v0.10.1" -> (0, 10, 1); () if it isn't a version."""
    m = re.fullmatch(r"v?(\d+(?:\.\d+)*)", str(version).strip())
    return tuple(int(x) for x in m[1].split(".")) if m else ()


def read(d: dict) -> Release | None:
    """The release in GitHub's answer, or None if it isn't one CLUTCH can install."""
    try:
        if d["draft"] or d["prerelease"] or not number(d["tag_name"]):
            return None
        a = next(a for a in d["assets"] if a["name"] == NAME)
        kind, _, sha = str(a["digest"]).partition(":")
        url = str(a["browser_download_url"])
        if kind != "sha256" or not re.fullmatch(r"[0-9a-f]{64}", sha) or not url.startswith(FILES):
            return None
        return Release(".".join(map(str, number(d["tag_name"]))), url, int(a["size"]), sha)
    except (KeyError, TypeError, ValueError, StopIteration):
        return None


def _open(url: str):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "CLUTCH"}), timeout=30)


def check(current: str) -> Release | None:
    """A release newer than `current`, or None if you have the newest. UpdateError if that can't be found out."""
    try:
        with _open(API) as r:
            found = read(json.loads(r.read(1 << 20)))
    except (OSError, ValueError) as e:
        raise UpdateError("Couldn't reach GitHub. Check your internet connection and try again.") from e
    if not found or not number(current):
        raise UpdateError("Couldn't tell which version is the newest. Try again later.")
    return found if number(found.version) > number(current) else None


def newer(current: str) -> Release | None:
    """The same for the daily look: a problem can wait until the next one."""
    try:
        return check(current)
    except UpdateError:
        return None


def fetch(rel: Release, app: Path, progress: Callable[[float], None] = lambda _f: None) -> Path:
    """Download and unpack it next to the app. Returns the new CLUTCH folder; the installed one isn't touched."""
    work = app / "_update"
    try:
        shutil.rmtree(work, ignore_errors=True)  # from one that was cut off
        work.mkdir()
        if shutil.disk_usage(work).free < rel.size * 7:  # the zip, what's in it, and once more while it's put in place
            raise UpdateError(f"There isn't enough room on this drive. The update needs about {rel.size * 7 / 1e9:.1f} GB "
                              "free while it installs.")
        z, sha, done = work / NAME, hashlib.sha256(), 0
        with _open(rel.url) as r, open(z, "wb") as f:
            while block := r.read(1 << 18):
                f.write(block)
                sha.update(block)
                done += len(block)
                progress(min(1.0, done / max(1, rel.size)) * 0.9)
        if done != rel.size or sha.hexdigest() != rel.sha256:
            raise UpdateError("The download didn't arrive in one piece. Try again.")
        with zipfile.ZipFile(z) as zf:
            files = zf.infolist()
            for i, x in enumerate(files):
                zf.extract(x, work)
                progress(0.9 + 0.1 * (i + 1) / len(files))
        z.unlink()
        new = work / "CLUTCH"
        if not new.is_dir() or {p.name for p in new.iterdir()} != PARTS:
            raise UpdateError("The download isn't a CLUTCH that can be installed.")
        return new
    except BaseException as e:
        shutil.rmtree(work, ignore_errors=True)
        if isinstance(e, zipfile.BadZipFile):
            raise UpdateError("The download is damaged. Try again.") from e
        if isinstance(e, OSError):
            raise UpdateError(f"The update couldn't be downloaded: {e.strerror or e}. Check your connection and that "
                              "CLUTCH isn't in a protected folder, like Program Files.") from e
        raise


def _script(name: str) -> Path:
    return (settings.RES_DIR / "assets" if settings.FROZEN else settings.APP_DIR / "tools") / name


def install_after_exit(new: Path, app: Path, pid: int | None = None, helpers: Path | None = None) -> None:
    """Start the helper that swaps the files once CLUTCH (this process) has closed. helpers: the folder it runs from
    and deletes afterwards, so it has to be one of ours."""
    helpers = helpers or new.parent
    for name in ("update.ps1", "swap.ps1"):  # copies: the originals are in the folder that gets swapped
        shutil.copy2(_script(name), helpers / name)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI", "_MEI"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"  # the new CLUTCH.exe is a fresh start, not a child of this one
    shell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.Popen([str(shell), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(helpers / "update.ps1"),
                      "-WaitFor", str(pid or os.getpid()), "-New", str(new), "-App", str(app),
                      "-Result", str(app / "data" / RESULT)],
                     env=env, cwd=str(app.anchor), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---- a newer CLUTCH, unpacked by hand, that finds the one you already use -------------------------------------
_FIND = """[Console]::OutputEncoding = [Text.Encoding]::UTF8
Get-Process CLUTCH -ErrorAction SilentlyContinue | ForEach-Object { $_.Path }
$s = New-Object -ComObject WScript.Shell
foreach ($d in 'Programs', 'Desktop') {
    $l = Join-Path ([Environment]::GetFolderPath($d)) 'CLUTCH.lnk'
    if (Test-Path -LiteralPath $l) { $s.CreateShortcut($l).TargetPath }
}"""


def _found() -> list[str]:
    """Where CLUTCH runs from now, and where its shortcuts go."""
    try:
        return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _FIND], capture_output=True,
                              encoding="utf-8", errors="replace", timeout=30, stdin=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return []


def one_you_use(here: Path, current: str) -> Path | None:
    """The folder of the CLUTCH you already have, if `here` is a fresh, newer copy of it. Versions before 0.3.0 can't
    update themselves, so opening the new one offers to do it."""
    try:
        # Just opening it makes a data folder (its window needs small pictures); settings only come from using it.
        if {p.name for p in here.iterdir()} - {"data"} != PARTS or (here / "data" / "settings.json").exists():
            return None  # it has been used, or it lies between other files
        for exe in filter(None, map(str.strip, _found())):
            app = Path(exe).parent
            if (Path(exe).name.lower() != "clutch.exe" or not Path(exe).is_file() or app.resolve() == here.resolve()
                    or not (app / "_internal").is_dir() or not (app / "data" / "settings.json").is_file()):
                continue
            seen = app / "data" / "seen_version.txt"
            had = number(seen.read_text(encoding="utf-8-sig")) if seen.is_file() else ()
            return app if had < number(current) else None
    except (OSError, ValueError):
        pass
    return None


def in_use(app: Path) -> bool:
    """Is that CLUTCH open? Windows lets a program that runs be read, but not written."""
    try:
        with open(app / "CLUTCH.exe", "r+b"):
            return False
    except OSError:
        return True


def take_place_of(app: Path, here: Path) -> None:
    """Once this CLUTCH closes, its program files replace the ones in `app`, which then opens."""
    install_after_exit(here, app, helpers=Path(tempfile.mkdtemp(prefix="clutch-update-")))


def last_result() -> str:
    """"" if the last update worked or there was none, else why not. Says it once."""
    p = settings.DATA_DIR / RESULT
    try:
        said = p.read_text(encoding="utf-8-sig").strip()
        p.unlink()
    except (OSError, ValueError):
        return ""
    return "" if said == "OK" else said
