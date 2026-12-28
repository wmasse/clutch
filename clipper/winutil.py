"""Small Windows helpers (ctypes only, no extra deps)."""
from __future__ import annotations

import ctypes
import os
import sys
from contextlib import contextmanager
from ctypes import wintypes

_IS_WIN = sys.platform == "win32"


def foreground_process_name() -> str:
    if not _IS_WIN:
        return ""
    from ctypes import wintypes
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return ""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(520)
        size = wintypes.DWORD(520)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return ""
    finally:
        kernel32.CloseHandle(h)


def ensure_shortcuts(exe: str, marker) -> None:
    """First run of the installed exe: add CLUTCH to the Start Menu and Desktop (once)."""
    if not _IS_WIN or marker.exists():
        return
    import subprocess
    folder = os.path.dirname(exe)
    ps = ("$s = New-Object -ComObject WScript.Shell; "
          "foreach ($d in @([Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('Desktop'))) { "
          "$l = $s.CreateShortcut((Join-Path $d 'CLUTCH.lnk')); "
          f"$l.TargetPath = '{exe}'; $l.WorkingDirectory = '{folder}'; $l.IconLocation = '{exe},0'; "
          "$l.Description = 'CLUTCH - Overwatch auto-clipper'; $l.Save() }")
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       creationflags=0x08000000, timeout=30, check=True)  # CREATE_NO_WINDOW
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("ok")
    except Exception as e:  # noqa: BLE001
        print(f"shortcut creation failed: {e}")


@contextmanager
def background():
    """What this thread does in here waits for everyone else, reading and writing files included."""
    begin, end = 0x00010000, 0x00020000  # THREAD_MODE_BACKGROUND_BEGIN and _END
    on = False
    if _IS_WIN:
        k = ctypes.WinDLL("kernel32")
        k.GetCurrentThread.restype = ctypes.c_void_p
        k.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
        on = bool(k.SetThreadPriority(k.GetCurrentThread(), begin))
    try:
        yield
    finally:
        if on:
            k.SetThreadPriority(k.GetCurrentThread(), end)


def beep(kind: str = "clip") -> None:
    if not _IS_WIN:
        return
    import winsound
    tones = {"clip": [(880, 70), (1320, 110)], "on": [(660, 80), (990, 80)], "off": [(660, 80), (440, 120)]}
    for f, d in tones.get(kind, tones["clip"]):
        winsound.Beep(f, d)


def find_obs() -> str:
    """Path to obs64.exe, from OBS's installer registry key or the default install folder."""
    if not _IS_WIN:
        return ""
    import winreg
    roots = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, r"SOFTWARE\OBS Studio") as k:
                roots.append(winreg.QueryValue(k, None))
        except OSError:
            pass
    roots += [os.path.expandvars(r"%ProgramFiles%\obs-studio"), r"C:\Program Files\obs-studio"]
    for r in roots:
        exe = os.path.join(r, "bin", "64bit", "obs64.exe")
        if r and os.path.isfile(exe):
            return exe
    return ""


class _ProcessEntry(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                ("exe", wintypes.WCHAR * 260)]


def _in_process_list(name: str) -> bool | None:
    """Ask Windows directly: 7 ms, where starting tasklist takes 100. None if it won't say."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    for f in (k.Process32FirstW, k.Process32NextW):
        f.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = k.CreateToolhelp32Snapshot(2, 0)
    if snap in (None, ctypes.c_void_p(-1).value):
        return None
    try:
        e = _ProcessEntry(size=ctypes.sizeof(_ProcessEntry))
        more = k.Process32FirstW(snap, ctypes.byref(e))
        if not more:
            return None
        while more:
            if e.exe.lower() == name.lower():
                return True
            more = k.Process32NextW(snap, ctypes.byref(e))
        return False
    finally:
        k.CloseHandle(snap)


def process_running(name: str) -> bool:
    if not _IS_WIN:
        return False
    found = _in_process_list(name)
    if found is not None:
        return found
    import subprocess
    out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}", "/NH"], capture_output=True,
                         text=True, creationflags=0x08000000).stdout  # CREATE_NO_WINDOW
    return name.lower() in out.lower()


def launch_obs_hidden(buffer: bool = True) -> str:
    """Start OBS minimised to the tray with its replay buffer on. buffer=False: the buffer isn't switched on in OBS's
    settings yet, and OBS would stop at a message about that. Returns '' if started (or already
    running), else a reason it couldn't be."""
    if process_running("obs64.exe"):
        return ""
    exe = find_obs()
    if not exe:
        return "Couldn't find OBS Studio to open it. Is it installed?"
    import subprocess
    # The packaged app points Windows' DLL search at its own folder and child processes inherit that:
    # OBS would load CLUTCH's runtime DLLs and lock them. Clear it while starting OBS.
    bundle = getattr(sys, "_MEIPASS", None)
    env = os.environ.copy()
    if bundle:
        b = os.path.normcase(bundle)
        env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep)
                                      if not os.path.normcase(p).startswith(b))
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    try:
        # OBS must be started from its own folder or it can't find its files.
        subprocess.Popen([exe, "--minimize-to-tray", *(["--startreplaybuffer"] if buffer else []), "--disable-shutdown-check"],
                         cwd=os.path.dirname(exe), env=env, close_fds=True,
                         creationflags=0x00000008)  # DETACHED_PROCESS: outlives CLUTCH
    finally:
        if bundle:
            ctypes.windll.kernel32.SetDllDirectoryW(ctypes.c_wchar_p(bundle))
    return ""


_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def set_start_with_windows(on: bool, exe: str) -> None:
    """Add/remove CLUTCH from your sign-in apps (starts hidden in the tray). Only touches CLUTCH's own entry."""
    if not _IS_WIN:
        return
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as k:
        if on:
            winreg.SetValueEx(k, "CLUTCH", 0, winreg.REG_SZ, f'"{exe}" --tray')
        else:
            try:
                winreg.DeleteValue(k, "CLUTCH")
            except FileNotFoundError:
                pass


def starts_with_windows() -> bool:
    if not _IS_WIN:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
            winreg.QueryValueEx(k, "CLUTCH")
            return True
    except OSError:
        return False
