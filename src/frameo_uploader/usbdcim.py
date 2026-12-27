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
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .imageprep import Cancelled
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


# So lange darf das Skript nach „Abbrechen“ noch den Stand melden. Das Schließen
# des Fensters (App.destroy) wartet etwas länger.
_STOP_SECONDS = 5.0

_TIMEOUT_TEXT = (
    "Zeitüberschreitung: Das Gerät hat nicht rechtzeitig geantwortet. "
    "Bitte Kabel und Rahmen prüfen und im Explorer nachsehen, was angekommen ist."
)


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


def _script_command(script: str, args: list[str]) -> list[str]:
    powershell = _powershell()
    if not powershell:
        raise RuntimeError(
            "Windows PowerShell wurde nicht gefunden. "
            "Der Kabel-Modus steht nur unter Windows zur Verfügung."
        )

    path = asset_path(script)
    if not path.is_file():
        raise RuntimeError(f"Internes Skript fehlt: {path}")

    return [
        powershell,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(path),
        *args,
    ]


def _run_script(script: str, args: list[str], timeout: float = 60.0) -> tuple[int, str]:
    try:
        completed = subprocess.run(
            _script_command(script, args),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(_TIMEOUT_TEXT) from exc
    return completed.returncode, _decode(completed.stdout).strip()


def _stream_script(
    script: str, args: list[str], timeout: float, on_line, stop=None, stop_file: Path | None = None
) -> int:
    """Startet ein Skript und reicht jede Ausgabezeile sofort weiter. Meldet
    ``stop`` einen Abbruch (dann: :class:`Cancelled`), wird ``stop_file`` angelegt;
    das Skript meldet darauf noch den Stand und endet. Hängt es, wird es beendet."""
    proc = subprocess.Popen(
        _script_command(script, args),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        creationflags=CREATE_NO_WINDOW,
    )
    lines: queue.Queue = queue.Queue()

    def read() -> None:
        try:
            with proc.stdout as stream:
                for raw in stream:
                    lines.put(raw)
        finally:
            lines.put(None)

    threading.Thread(target=read, daemon=True, name="frameo-usb").start()
    deadline = time.monotonic() + timeout
    failure: Exception | None = None
    try:
        while True:
            if failure is None and stop is not None and stop():
                failure = Cancelled()
                deadline = time.monotonic() + _STOP_SECONDS
                if stop_file is not None:
                    stop_file.touch()
            if time.monotonic() >= deadline:
                if proc.poll() is None:
                    # Damit endet auch die Shell-Kopie. Was schon ausgegeben
                    # wurde, wird noch gelesen: es zählt als bestätigt.
                    proc.kill()
                    failure = failure or RuntimeError(_TIMEOUT_TEXT)
                    deadline = time.monotonic() + 5
                else:
                    break
            try:
                raw = lines.get(timeout=0.2)
            except queue.Empty:
                continue
            if raw is None:
                break
            line = _decode(raw).strip("\r\n")
            if line:
                on_line(line)
        try:
            code = proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            code = 0  # Ausgabe vollständig, nur das Beenden hängt
    finally:
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
    if failure is not None:
        raise failure
    return code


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


@dataclass
class CopyProgress:
    """Stand einer Kopie, auch wenn sie vorzeitig endet. Alles als Index in der
    übergebenen Liste."""

    copied: list[int] = field(default_factory=list)  # vollständig bestätigt
    # Im Ziel gesehen, aber nicht als vollständig bestätigt.
    unsure: list[int] = field(default_factory=list)
    # An die Shell übergeben, seitdem keine Nachricht.
    queued: list[int] = field(default_factory=list)

    def feed(self, line: str) -> None:
        """Wertet eine Ausgabezeile von copy-to-dcim.ps1 aus."""
        parts = line.split("\t")
        if parts[0] == "ERROR":
            raise RuntimeError(parts[1] if len(parts) > 1 else "Kopieren fehlgeschlagen.")
        if parts[0] not in ("QUEUED", "SEEN", "UNSURE", "COPIED", "FAILED") or len(parts) < 3:
            return
        try:
            index = int(parts[1])
        except ValueError:
            return
        if parts[0] == "QUEUED":
            self.queued.append(index)
            return
        if index in self.queued:
            self.queued.remove(index)
        if parts[0] == "FAILED":
            return
        if parts[0] == "COPIED":
            if index in self.unsure:
                self.unsure.remove(index)
            if index not in self.copied:
                self.copied.append(index)
        elif index not in self.unsure and index not in self.copied:
            self.unsure.append(index)

    def close(self) -> None:
        """Das Skript ist zu Ende. Wozu es nichts mehr gemeldet hat (beendet,
        abgestürzt), das kann angekommen sein oder nicht."""
        self.unsure += self.queued
        self.queued = []


def copy_files(
    dcim_path: str, files: list[Path], on_line=None, *, stop=None, progress: CopyProgress | None = None
) -> list[Path]:
    """Kopiert Dateien in den DCIM-Ordner und gibt die bestätigten zurück.

    Vorhandene Dateien auf dem Gerät werden nie überschrieben; bei gleichem
    Namen kopiert das Skript unter einem neuen Namen (``name_2.jpg``).

    ``stop`` ist eine Funktion, die True liefert, sobald abgebrochen werden soll
    (dann: :class:`Cancelled`). ``progress`` wird laufend ergänzt und stimmt auch
    nach einer Ausnahme.
    """
    if not files:
        return []
    files = [Path(f) for f in files]
    progress = progress if progress is not None else CopyProgress()
    last = ""

    def handle(line: str) -> None:
        nonlocal last
        last = line
        progress.feed(line)
        if on_line:
            on_line(line)

    # Eigener Ordner für die Liste und umbenannte Kopien: er wird hier gelöscht,
    # denn nach einem Abbruch räumt das Skript nicht mehr selbst auf.
    work = Path(tempfile.mkdtemp(prefix="frameo-dcim-"))
    try:
        # Die Liste geht als UTF-8-Datei an PowerShell: als Argument käme sie bei
        # "powershell -File" nur als ein String an, und Kommas im Pfad würden sie
        # zerlegen. Ein Pfad mit halbem Emoji ist kein gültiges UTF-8 und wird
        # drüben nicht gefunden; die übrigen Dateien soll das nicht aufhalten.
        list_file = work / "liste.txt"
        list_file.write_bytes("\n".join(str(f) for f in files).encode("utf-8", "surrogatepass"))
        idle, total = _wait_times([_size(f) for f in files])
        args = [
            "-DcimPath", dcim_path, "-ListFile", str(list_file),
            "-StagingDir", str(work / "umbenannt"), "-StopFile", str(work / "stopp"),
            "-WaitSeconds", str(idle), "-MaxSeconds", str(total),
        ]
        try:
            code = _stream_script(
                "copy-to-dcim.ps1", args, total + 120, handle, stop, work / "stopp"
            )
        except Cancelled:
            if len(progress.copied) < len(files):
                raise
            code = 0  # war gerade noch fertig geworden
        if code != 0:
            raise RuntimeError(f"Das Kopierskript wurde unerwartet beendet:\n{last}")
    finally:
        progress.close()
        shutil.rmtree(work, ignore_errors=True)
    return [files[index] for index in progress.copied if 0 <= index < len(files)]


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def open_in_explorer(path: str) -> None:
    try:
        os.startfile(path)  # type: ignore[attr-defined]
    except OSError:
        subprocess.Popen(["explorer", path], creationflags=CREATE_NO_WINDOW)
