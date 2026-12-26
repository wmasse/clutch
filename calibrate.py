"""Calibration tool (also reachable as `CLUTCH.exe --calibrate`). See clipper/calibrate.py for options."""
import sys

from clipper.calibrate import main

if __name__ == "__main__":
    sys.exit(main())
