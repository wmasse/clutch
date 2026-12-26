"""CLUTCH: Overwatch auto-clipper.

  CLUTCH.exe                 open the app (or bring the running one to the front)
  CLUTCH.exe --tray          start hidden in the tray (used by "start with Windows")
  CLUTCH.exe --calibrate ... run the calibration tool
"""
import os
import sys

# numpy reserves about 480 MB for a pool of maths threads CLUTCH never uses. It reads this once, while loading,
# so it's removed again: programs started from here (the montage maker) shouldn't inherit it.
if "OPENBLAS_NUM_THREADS" not in os.environ:
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    import numpy  # noqa: F401
    del os.environ["OPENBLAS_NUM_THREADS"]


def run() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--calibrate":
        from clipper.calibrate import main as calibrate
        return calibrate(sys.argv[2:])
    from clipper.gui import main
    return main()


if __name__ == "__main__":
    sys.exit(run())
