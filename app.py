"""CLUTCH: Overwatch auto-clipper.

  CLUTCH.exe                 open the app (or bring the running one to the front)
  CLUTCH.exe --tray          start hidden in the tray (used by "start with Windows")
  CLUTCH.exe --calibrate ... run the calibration tool
  CLUTCH.exe --montage ...   make a montage (started by the Montage page)
  CLUTCH.exe --coach VIDEO   review a recording or clip (started by the Coach page)
  CLUTCH.exe --check FOLDER  try out this build without showing or changing anything (see tools/build.ps1)
"""
import os
import sys

# numpy reserves about 480 MB for a pool of maths threads CLUTCH never uses. It reads this once, while loading,
# so it's removed again: programs started from here (the montage maker) shouldn't inherit it.
if "OPENBLAS_NUM_THREADS" not in os.environ:
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    import numpy  # noqa: F401
    del os.environ["OPENBLAS_NUM_THREADS"]


def _input() -> int:
    """Where CLUTCH writes to a review it started. Without a console Python doesn't open that either."""
    if sys.stdin is not None:
        return sys.stdin.fileno()
    import ctypes
    import msvcrt
    k = ctypes.WinDLL("kernel32")
    k.GetStdHandle.restype = ctypes.c_void_p
    try:
        return msvcrt.open_osfhandle(k.GetStdHandle(-10) or -1, os.O_RDONLY)
    except (OSError, OverflowError):
        return os.open(os.devnull, os.O_RDONLY)


def _reopen_output() -> None:
    """CLUTCH.exe has no console, so Python gives it no stdout, even when the Montage page is listening."""
    import ctypes
    import msvcrt
    k = ctypes.WinDLL("kernel32")
    k.GetStdHandle.restype = ctypes.c_void_p
    for name, number in (("stdout", -11), ("stderr", -12)):
        if getattr(sys, name) is None:
            try:
                fd = msvcrt.open_osfhandle(k.GetStdHandle(number) or -1, os.O_APPEND)
            except (OSError, OverflowError):
                fd = os.open(os.devnull, os.O_WRONLY)
            setattr(sys, name, open(fd, "w", encoding="utf-8", errors="replace", buffering=1))


def run() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--montage":
        _reopen_output()
        del sys.argv[1]
        from clipper.maker.montage import run as montage
        return montage() or 0
    if len(sys.argv) == 3 and sys.argv[1] == "--coach":
        _reopen_output()
        from clipper.coach.work import listen, main as coach
        listen(_input())
        return coach(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "--calibrate":
        from clipper.calibrate import main as calibrate
        return calibrate(sys.argv[2:])
    if len(sys.argv) == 3 and sys.argv[1] == "--check":
        from clipper.selfcheck import main as check
        return check(sys.argv[2])
    from clipper.gui import main
    return main()


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()  # the montage maker's workers are CLUTCH.exe too
    sys.exit(run())
