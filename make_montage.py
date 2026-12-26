"""Starts the montage maker from source; CLUTCH.exe --montage does the same. See clipper/maker/montage.py."""
import sys

if __name__ == "__main__":
    from clipper.maker.montage import run
    sys.exit(run())
