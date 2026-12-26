"""CLUTCH: Overwatch auto-clipper.

  CLUTCH.exe                 open the app (or bring the running one to the front)
  CLUTCH.exe --tray          start hidden in the tray (used by "start with Windows")
  CLUTCH.exe --calibrate ... run the calibration tool
"""
import sys


def run() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--calibrate":
        from clipper.calibrate import main as calibrate
        return calibrate(sys.argv[2:])
    from clipper.gui import main
    return main()


if __name__ == "__main__":
    sys.exit(run())
