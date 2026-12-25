"""Kabel-Modus: Fotos in den DCIM-Ordner des Rahmens kopieren.

Viele Frameo-Rahmen bieten unter
``Einstellungen → Fotos verwalten → Von Computer übertragen`` einen
USB-Speichermodus an.  Der Rahmen erscheint dann in „Dieser PC“ als Gerät
(MTP) und importiert alles, was in seinem ``DCIM``-Ordner landet.

MTP-Geräte haben keinen Laufwerksbuchstaben, deshalb läuft der Zugriff über
das Windows-Shell-Objekt (PowerShell-Skripte im Ordner ``assets``).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .paths import asset_path

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# Vorsichtig angenommene Geschwindigkeit am Kabel (Bytes je Sekunde). Danach
# richtet sich nur, wie lange höchstens auf eine Datei gewartet wird.
_MIN_RATE = 1_000_000


def _powershell() -> str | None:
    exe = shutil.which("powershell.exe") or shutil.which("powershell")
    if exe:
        return exe
    fallback = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(fallback) if fallback.is_file() else None


@dataclass
class UsbDevice:
    name: str
    device_path: str
    dcim_path: str = ""

    @property
    def has_dcim(self) -> bool:
        return bool(self.dcim_path)


def _decode(data: bytes) -> str:
    for encoding in ("utf-8", "cp1252", "cp850"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _run_script(script: str, args: list[str], timeout: float = 60.0) -> tuple[int, str]:
    powershell = _powershell()
    if not powershell:
        raise RuntimeError(
            "Windows PowerShell wurde nicht gefunden. "
            "Der Kabel-Modus steht nur unter Windows zur Verfügung."
        )

    path = asset_path(script)
    if not path.is_file():
        raise RuntimeError(f"Internes Skript fehlt: {path}")

    cmd = [
        powershell,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(path),
        *args,
    ]
    try:
        completed = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            "Zeitüberschreitung: Das Gerät hat nicht rechtzeitig geantwortet. "
            "Bitte Kabel und Rahmen prüfen und im Explorer nachsehen, was angekommen ist."
        ) from exc
    return completed.returncode, _decode(completed.stdout).strip()


def find_devices() -> list[UsbDevice]:
    code, output = _run_script("find-frame-device.ps1", [], timeout=60)
    if not output:
        return []
    try:
        payload = json.loads(output)
    except json.JSONDecodeError:
        # PowerShell schreibt bei Fehlern Text vor das JSON.
        start = output.find("[")
        if start < 0:
            return []
        try:
            payload = json.loads(output[start:])
        except json.JSONDecodeError:
            return []

    if isinstance(payload, dict):
        payload = [payload]

    devices: list[UsbDevice] = []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        devices.append(
            UsbDevice(
                name=str(entry.get("name") or "Unbekanntes Gerät"),
                device_path=str(entry.get("devicePath") or ""),
                dcim_path=str(entry.get("dcimPath") or ""),
            )
        )
    return devices


def _wait_times(sizes: list[int]) -> tuple[int, int]:
    """Wartezeiten in Sekunden: höchstens ohne Fortschritt / für den ganzen Lauf.

    Beide richten sich nach der Datenmenge: vom Kopieren eines großen Videos ist
    zwischendurch nicht unbedingt etwas zu sehen."""
    idle = 180 + max(sizes) // _MIN_RATE
    return idle, idle + 15 * len(sizes) + sum(sizes) // _MIN_RATE


def copy_files(dcim_path: str, files: list[Path], on_line=None) -> list[Path]:
    """Kopiert Dateien in den DCIM-Ordner und gibt die bestätigten zurück.

    Vorhandene Dateien auf dem Gerät werden nie überschrieben; bei gleichem
    Namen kopiert das Skript unter einem neuen Namen (``name_2.jpg``).
    """
    if not files:
        return []
    files = [Path(f) for f in files]
    # Die Liste geht als UTF-8-Datei an PowerShell: als Argument käme sie bei
    # "powershell -File" nur als ein String an, und Kommas im Pfad würden sie
    # zerlegen.
    fd, list_name = tempfile.mkstemp(prefix="frameo-dcim-", suffix=".txt")
    list_file = Path(list_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(str(f) for f in files))
        idle, total = _wait_times([f.stat().st_size if f.is_file() else 0 for f in files])
        args = [
            "-DcimPath", dcim_path, "-ListFile", str(list_file),
            "-WaitSeconds", str(idle), "-MaxSeconds", str(total),
        ]
        code, output = _run_script("copy-to-dcim.ps1", args, timeout=total + 120)
    finally:
        try:
            list_file.unlink()
        except OSError:
            pass
    return _parse_copy_output(output, files, on_line)


def _parse_copy_output(output: str, files: list[Path], on_line=None) -> list[Path]:
    copied: list[Path] = []
    for line in output.splitlines():
        if on_line:
            on_line(line)
        parts = line.split("\t")
        if parts[0] == "ERROR":
            raise RuntimeError(parts[1] if len(parts) > 1 else "Kopieren fehlgeschlagen.")
        if parts[0] != "COPIED" or len(parts) < 3:
            continue
        try:
            index = int(parts[1])
        except ValueError:
            continue
        if 0 <= index < len(files):
            copied.append(files[index])
    return copied


def open_in_explorer(path: str) -> None:
    try:
        os.startfile(path)  # type: ignore[attr-defined]
    except OSError:
        subprocess.Popen(["explorer", path], creationflags=CREATE_NO_WINDOW)
