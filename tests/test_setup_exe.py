"""CLUTCH-setup.exe: installs, updates without touching your data, and changes nothing when it can't."""
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="a Windows program")


def files(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture(scope="module")
def setup(tmp_path_factory):
    d = tmp_path_factory.mktemp("setup")
    with zipfile.ZipFile(d / "c.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("CLUTCH/CLUTCH.exe", b"new program")
        z.writestr("CLUTCH/_internal/lib.dll", b"new part")
        z.writestr("CLUTCH/_internal/assets/swap.ps1", (ROOT / "tools/swap.ps1").read_bytes())
    exe = d / "CLUTCH-setup.exe"
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "tools/setup/make.ps1"),
                        "-Zip", str(d / "c.zip"), "-Out", str(exe), "-Version", "9.8.7"], capture_output=True, text=True)
    assert exe.exists(), r.stdout + r.stderr
    assert [p.name for p in d.iterdir() if p.suffix == ".cs"] == []
    return lambda app: subprocess.run([str(exe), "--quiet", str(app)], timeout=90).returncode


def test_a_first_install(setup, tmp_path):
    app = tmp_path / "Some one's Programs" / "CLUTCH"
    assert setup(app) == 0
    assert set(files(app)) == {"CLUTCH.exe", "_internal/lib.dll", "_internal/assets/swap.ps1"}
    assert [p.name for p in app.parent.iterdir()] == ["CLUTCH"]  # nothing left lying around


def old(app: Path) -> Path:
    for name, b in {"CLUTCH.exe": b"old program", "_internal/lib.dll": b"old part", "_internal/gone.dll": b"old",
                    "data/settings.json": b"{}", "data/names/a.png": b"yours"}.items():
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        (app / name).write_bytes(b)
    return app


def test_an_update_keeps_your_data(setup, tmp_path):
    app = old(tmp_path / "CLUTCH")
    assert setup(app) == 0
    now = files(app)
    assert now["CLUTCH.exe"] == b"new program" and now["_internal/lib.dll"] == b"new part"
    assert now["data/settings.json"] == b"{}" and now["data/names/a.png"] == b"yours"
    assert "_internal/gone.dll" not in now
    assert [p.name for p in tmp_path.iterdir()] == ["CLUTCH"]


def test_nothing_changes_while_clutch_is_open(setup, tmp_path):
    app = old(tmp_path / "CLUTCH")
    before = files(app)
    with open(app / "CLUTCH.exe", "rb"):  # Python's open lets others write, so hold it the way Windows holds a program
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype = ctypes.c_void_p
        h = k.CreateFileW(str(app / "CLUTCH.exe"), 0x80000000, 1, None, 3, 0, None)
        try:
            assert setup(app) == 1
        finally:
            k.CloseHandle(ctypes.c_void_p(h))
    assert files(app) == before and [p.name for p in tmp_path.iterdir()] == ["CLUTCH"]
