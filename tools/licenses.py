"""Collects the licenses of everything a build contains.   python tools/licenses.py BUILD\\_internal"""
import re
import shutil
import sys
from importlib import metadata
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
BUILD_ONLY = {"pip", "pytest", "pluggy", "iniconfig", "pygments", "colorama", "packaging", "pyinstaller", "setuptools",
              "pyinstaller-hooks-contrib", "altgraph", "pefile", "pywin32-ctypes",
              "pyside6-webengine", "pyside6-pdf"}
IN_NOTICES = {"pyside6", "pyside6-addons", "pyside6-essentials", "shiboken6"}


def main(build: str) -> int:
    out = Path(build) / "licenses"
    shutil.rmtree(out, ignore_errors=True)
    shutil.copytree(HERE / "licenses", out)
    shutil.copy(Path(sys.base_prefix) / "LICENSE.txt", out / "Python.txt")
    lines = []
    for d in sorted(metadata.distributions(), key=lambda d: d.metadata["Name"].lower()):
        name = d.metadata["Name"]
        if name.lower().replace("_", "-") in BUILD_ONLY | IN_NOTICES:
            continue
        texts = [f for f in d.files or [] if re.search(r"licen[cs]e|copying|notice", f.name, re.I)
                 and ".dist-info" in str(f) and f.suffix.lower() not in (".py", ".pyc")]
        for i, f in enumerate(texts):
            (out / name).mkdir(exist_ok=True)
            shutil.copy(d.locate_file(f), out / name / (f.name if i == 0 else f"{i + 1} {f.name}"))
        kind = d.metadata.get("License-Expression") or (d.metadata.get("License") or "").splitlines()[:1] or ""
        kind = kind if isinstance(kind, str) else kind[0]
        lines.append(f"    {name} {d.version}  {kind[:60]}  {d.metadata.get('Home-page') or ''}".rstrip()
                     + ("" if texts else "  (no license text in the package)"))
    with open(out / "NOTICES.txt", "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"licenses: {len(lines)} libraries")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
