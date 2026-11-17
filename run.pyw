"""Startet die Oberfläche ohne Konsolenfenster.

Doppelklick auf diese Datei (oder auf „Frameo Uploader.cmd“).
"""

import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from frameo_uploader.gui import main  # noqa: E402

main()
