"""Wo Programm, Ressourcen und Einstellungen liegen."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def app_dir() -> Path:
    """Verzeichnis, in dem das Programm liegt (auch als PyInstaller-EXE)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    # src/frameo_uploader/paths.py -> Projektverzeichnis
    return Path(__file__).resolve().parents[2]


def resource_dir() -> Path:
    """Verzeichnis der mitgelieferten Dateien (bei PyInstaller entpackt)."""
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) if base else app_dir()


def asset_path(name: str) -> Path:
    for base in (resource_dir() / "assets", app_dir() / "assets"):
        candidate = base / name
        if candidate.exists():
            return candidate
    return resource_dir() / "assets" / name


def license_files() -> list[tuple[str, Path]]:
    """Mitgelieferte Lizenztexte: (Überschrift, Datei). tools/build-exe.ps1 packt
    sie unter denselben Pfaden in die EXE."""
    base = resource_dir()
    return [
        ("Frameo Uploader", base / "LICENSE"),
        ("unframeo", base / "licenses" / "unframeo-GPL-3.0.txt"),
        ("unframeo – Hinweise", base / "licenses" / "unframeo-NOTICE.txt"),
        ("Stand der Engine", base / "bin" / "ENGINE.txt"),
    ]


def data_dir() -> Path:
    """Ordner für eigene Einstellungen (nicht die Kopplungsdatei)."""
    roaming = os.environ.get("APPDATA")
    base = Path(roaming) if roaming else Path.home() / ".config"
    folder = base / "frameo-uploader"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def default_config() -> Path:
    """Kopplungsdatei – derselbe Ort, den auch ``unframeo`` nutzt."""
    override = os.environ.get("FRAMEO_UPLOADER_CONFIG")
    if override:
        return Path(override)

    roaming = os.environ.get("APPDATA")
    base = Path(roaming) if roaming else Path.home() / ".config"
    return base / "unframeo" / "config.json"
