"""Startet die Oberfläche, macht einen Screenshot und beendet sie wieder.

Nur für die Entwicklung gedacht: prüft, dass das Fenster ohne Fehler aufgebaut
wird.  Aufruf:  python tests/smoke_gui.py [ziel.png]
"""

import sys
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from frameo_uploader.gui import App  # noqa: E402


def main() -> int:
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("gui-smoke.png")
    app = App()
    app.update()
    app.update_idletasks()
    app.lift()
    app.attributes("-topmost", True)
    app.focus_force()

    # Ein paar Durchläufe, damit Startroutine und Queue abgearbeitet werden.
    import time

    for _ in range(40):
        app.update()
        app.after(50)
        app.update_idletasks()
        time.sleep(0.02)

    time.sleep(0.6)
    app.update()

    try:
        from PIL import ImageGrab

        for tab in range(app.notebook.index("end")):
            app.notebook.select(tab)
            app.update()
            time.sleep(0.25)
            app.update()
            shot = target.with_name(f"{target.stem}-tab{tab}{target.suffix}")
            ImageGrab.grab().save(shot)
            print(f"Screenshot: {shot}")
    except Exception as exc:  # pragma: no cover
        print(f"Screenshot nicht möglich: {exc}")

    app.destroy()
    print("GUI-Smoke-Test OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
