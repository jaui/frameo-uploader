"""Visueller Durchlauf: Koppeln, Bilder wählen, senden, Screenshots.

Nur für die Entwicklung:  python tests/smoke_send.py
Verwendet die nachgebildete Engine, kein echter Rahmen nötig.
"""

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

FAKE = ROOT / "tests" / "bin" / "fake-engine.exe"
TMP = Path(tempfile.mkdtemp(prefix="frameo-smoke-"))

os.environ["FRAMEO_UPLOADER_ENGINE"] = str(FAKE)
os.environ["FRAMEO_UPLOADER_CONFIG"] = str(TMP / "config.json")
os.environ["APPDATA"] = str(TMP / "appdata")

try:  # gleiche DPI-Einstellung wie in gui.main()
    import ctypes

    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

from PIL import Image, ImageDraw, ImageGrab  # noqa: E402

from frameo_uploader import gui  # noqa: E402

gui.messagebox.showinfo = lambda *a, **k: None
gui.messagebox.showwarning = lambda *a, **k: None
gui.messagebox.showerror = lambda *a, **k: None


def pump(app, seconds: float) -> None:
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        time.sleep(0.01)


def wait_for(app, predicate, timeout=20.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        app.update()
        if predicate():
            return True
        time.sleep(0.02)
    return False


def make_photos() -> list[Path]:
    files = []
    colors = [(214, 122, 61), (61, 122, 214), (94, 168, 96)]
    for index, color in enumerate(colors, 1):
        path = TMP / f"urlaub_{index}.jpg"
        image = Image.new("RGB", (3000, 2000), color)
        draw = ImageDraw.Draw(image)
        draw.ellipse((200, 200, 900, 900), fill=(255, 235, 150))
        image.save(path, quality=95)
        files.append(path)
    return files


def shot(app, name: str, crop: bool = False) -> None:
    app.lift()
    app.attributes("-topmost", True)
    app.update()
    time.sleep(0.4)
    app.update()
    if crop:
        target = ROOT / "assets" / name
        x, y = app.winfo_rootx(), app.winfo_rooty()
        box = (x, y, x + app.winfo_width(), y + app.winfo_height())
        ImageGrab.grab(bbox=box).save(target)
    else:
        target = TMP / name
        ImageGrab.grab().save(target)
    print(f"Screenshot: {target}")


def main() -> int:
    app = gui.App()
    app.withdraw()
    pump(app, 0.8)

    app.code_var.set("12345678")
    app.name_var.set("Wohnzimmer-PC")
    app._start_pair()
    assert wait_for(app, lambda: not app.busy and bool(app.frames)), "Koppeln fehlgeschlagen"

    app.deiconify()
    app.geometry("1120x900+40+40")
    app._add_paths(make_photos())
    app._show_tab(0)
    pump(app, 0.6)
    shot(app, "send-1-bereit.png")

    app.caption_var.set("Sommerurlaub 2026")
    app._start_send()
    assert wait_for(app, lambda: not app.busy, timeout=60), "Senden fehlgeschlagen"
    pump(app, 0.6)
    shot(app, "send-2-fertig.png")
    shot(app, "screenshot.png", crop=True)

    print(app.log.get("1.0", "end").strip())
    app.destroy()
    return 0


if __name__ == "__main__":
    sys.exit(main())
