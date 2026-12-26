"""Render the CLUTCH icon to assets/clutch.ico (multi-size) and assets/clutch.png."""
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402
from PySide6.QtCore import QBuffer, QIODevice  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402

from clipper.theme import paint_icon  # noqa: E402

app = QGuiApplication(sys.argv)
out = ROOT / "assets"
out.mkdir(exist_ok=True)
frames = []
for size in (16, 24, 32, 48, 64, 128, 256):
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    paint_icon(size).toImage().save(buf, "PNG")
    frames.append(Image.open(io.BytesIO(bytes(buf.data()))).convert("RGBA"))
frames[-1].save(out / "clutch.png")
frames[-1].save(out / "clutch.ico", sizes=[f.size for f in frames], append_images=frames[:-1])
print("wrote", out / "clutch.ico")
