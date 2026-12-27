"""A QAudioOutput that can't freeze the app.

When a video stops, Qt takes its sound apart on a thread of its own, and holds one of Qt's locks while it does. A
QAudioOutput made in Python has every such change run through Python first, so that thread then waits for Python. If the
app is inside Qt at that moment (say, opening a message box) and needs the same lock, both wait forever. It took about
40 starts of the self-check to see it once. The same object made by Qt itself never asks Python anything.
"""
from __future__ import annotations

import ctypes
import logging
from pathlib import Path

import PySide6
import shiboken6
from PySide6.QtMultimedia import QAudioOutput

log = logging.getLogger("clutch")
ROOM = 128  # bytes; the object is 2 pointers today
problem = ""  # why it had to be made the ordinary way


def audio_output() -> QAudioOutput:
    """Nobody owns it and it stays until the app closes: Python wouldn't hear of it if Qt deleted it. There are few."""
    global problem
    try:
        lib = ctypes.WinDLL(str(Path(PySide6.__file__).with_name("Qt6Multimedia.dll")))  # by name only isn't found in CLUTCH.exe
        make = lib["??0QAudioOutput@@QEAA@PEAVQObject@@@Z"]  # QAudioOutput(QObject*)
        make.argtypes, make.restype = [ctypes.c_void_p, ctypes.c_void_p], ctypes.c_void_p
        calloc = ctypes.pythonapi.PyMem_RawCalloc  # never given back
        calloc.argtypes, calloc.restype = [ctypes.c_size_t, ctypes.c_size_t], ctypes.c_void_p
        at = calloc(1, ROOM)
        make(at, None)
        return shiboken6.wrapInstance(at, QAudioOutput)
    except (AttributeError, OSError) as e:  # another Qt than the one this was written for
        problem = str(e)
        log.warning("sound output the ordinary way: %s", e)
        return QAudioOutput()
