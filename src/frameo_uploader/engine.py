"""Dünne Hülle um das Kommandozeilenprogramm ``unframeo``.

Frameo-Rahmen nehmen Fotos ausschließlich über das eigene, verschlüsselte
Protokoll (Trifork SecureDeviceGrid) an – eine offizielle Desktop-App gibt es
nicht.  ``unframeo`` implementiert dieses Protokoll und wird hier als
mitgelieferte Engine benutzt.

Alle Ausgaben des Programms sind englisch; für die Oberfläche werden die
häufigsten Fehler in verständliche deutsche Sätze übersetzt.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .paths import app_dir, default_config, resource_dir

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

APP_NAME = "Frameo Uploader"


def find_engine() -> Path | None:
    """Sucht die mitgelieferte ``unframeo``-Engine."""
    override = os.environ.get("FRAMEO_UPLOADER_ENGINE")
    if override and Path(override).is_file():
        return Path(override)

    names = ["unframeo.exe", "unframeo"] if os.name == "nt" else ["unframeo", "unframeo.exe"]
    for base in (resource_dir(), app_dir()):
        for name in names:
            for sub in ("bin", ""):
                candidate = base / sub / name if sub else base / name
                if candidate.is_file():
                    return candidate

    found = shutil.which("unframeo")
    return Path(found) if found else None


# --------------------------------------------------------------------------
# Datenklassen
# --------------------------------------------------------------------------


@dataclass
class Frame:
    name: str
    peer: str = ""
    paired: str = ""
    default: bool = False


@dataclass
class FrameInfo:
    label: str = ""
    name: str = ""
    placement: str = ""
    width: int = 0
    height: int = 0
    reached: str = ""
    may_view: bool = False
    may_manage: bool = False

    @property
    def screen(self) -> str:
        if self.width and self.height:
            return f"{self.width} × {self.height} px"
        return "unbekannt"


@dataclass
class Discovery:
    endpoint: str
    advertised: str = ""
    paired_as: str = ""


@dataclass
class SendProgress:
    total: int
    sent: int = 0
    current: str = ""
    failed: list[str] = field(default_factory=list)
    # Kennung jedes bestätigten Fotos, in Sende-Reihenfolge: ids[k] gehört
    # zur k-ten übergebenen Datei (die Engine sendet strikt nacheinander).
    ids: list[int] = field(default_factory=list)


class EngineError(RuntimeError):
    """Fehler mit bereits übersetzter, anzeigbarer Meldung."""

    def __init__(self, message: str, raw: str = ""):
        super().__init__(message)
        self.raw = raw


# --------------------------------------------------------------------------
# Fehlerübersetzung
# --------------------------------------------------------------------------

# Reihenfolge ist wichtig: der erste Treffer gewinnt.
_HINTS: list[tuple[str, str]] = [
    (
        "no configuration",
        "Es ist noch kein Rahmen gekoppelt.\n"
        "Bitte im Reiter „Einrichten“ den Code eingeben, den der Rahmen anzeigt.",
    ),
    (
        "configuration",
        "Die Kopplungsdatei fehlt oder ist nicht lesbar.\n"
        "Bitte den Rahmen im Reiter „Einrichten“ neu koppeln.",
    ),
    (
        "did not recognise that code",
        "Diesen Code kennt Frameo nicht. Codes sind nur 12 Stunden gültig – "
        "bitte am Rahmen einen neuen Code erzeugen.",
    ),
    (
        "was not accepted",
        "Der Code wurde nicht angenommen. Bitte die Ziffern prüfen und erneut versuchen.",
    ),
    (
        "no frame answered on this network",
        "Im lokalen Netzwerk wurde kein Rahmen gefunden. Der Rahmen muss im "
        "selben WLAN hängen und eingeschaltet sein.",
    ),
    (
        "context deadline exceeded",
        "Zeitüberschreitung: Der Rahmen hat nicht rechtzeitig geantwortet. "
        "Bitte prüfen, ob er eingeschaltet und online ist.",
    ),
    (
        "i/o timeout",
        "Zeitüberschreitung bei der Verbindung. Bitte Internet-/WLAN-Verbindung prüfen.",
    ),
    (
        "connection refused",
        "Die Verbindung wurde abgelehnt. Bitte den Rahmen neu starten und erneut versuchen.",
    ),
    (
        "no such host",
        "Der Server ist nicht erreichbar. Bitte die Internetverbindung prüfen.",
    ),
    (
        "not permitted",
        "Der Rahmen erlaubt diese Aktion nicht. Für Fotos ansehen/verwalten muss "
        "am Rahmen einmalig „Zulassen“ bestätigt werden.",
    ),
    (
        "permission",
        "Dafür fehlt die Freigabe am Rahmen. Bitte „Zugriff anfordern“ nutzen und "
        "am Rahmen „Zulassen“ antippen.",
    ),
    (
        "empty",
        "Die Datei ist leer und kann nicht gesendet werden.",
    ),
    (
        "larger than the protocol can describe",
        "Die Datei ist zu groß (über 2 GB) für die Übertragung.",
    ),
    (
        "unknown command",
        "Die mitgelieferte Engine ist zu alt für diese Funktion.",
    ),
]


def translate(text: str) -> str:
    """Übersetzt eine Engine-Fehlermeldung in einen deutschen Hinweis."""
    low = text.lower()
    for needle, german in _HINTS:
        if needle in low:
            return german

    # Sonst: letzte nicht-leere Zeile ohne Präfix anzeigen.
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return "Unbekannter Fehler der Übertragungs-Engine."
    last = lines[-1]
    last = re.sub(r"^unframeo:\s*", "", last)
    return f"Fehler der Übertragungs-Engine:\n{last}"


# --------------------------------------------------------------------------
# Engine
# --------------------------------------------------------------------------


class Engine:
    def __init__(self, exe: Path | None = None, config: Path | None = None):
        self.exe = exe or find_engine()
        self.config = Path(config) if config else default_config()
        # Alle laufenden Engine-Prozesse (die Oberfläche kann z. B. einen
        # Verbindungstest und eine Übertragung gleichzeitig laufen haben).
        self._procs: set[subprocess.Popen] = set()
        self._lock = threading.Lock()
        self._cancelled = False

    # -- Basis ---------------------------------------------------------

    @property
    def available(self) -> bool:
        return self.exe is not None and Path(self.exe).is_file()

    def command(self, args: list[str]) -> list[str]:
        if not self.available:
            raise EngineError(
                "Die Übertragungs-Engine (unframeo.exe) wurde nicht gefunden.\n"
                "Bitte das Programm neu installieren oder tools\\build-engine.ps1 ausführen."
            )
        cfg = str(self.config)
        return [str(self.exe), "-config", cfg, *args]

    @property
    def cancelled(self) -> bool:
        with self._lock:
            return self._cancelled

    def reset_cancel(self) -> None:
        """Vor einem neuen Vorgang aufrufen; ein früherer Abbruch gilt dann nicht mehr."""
        with self._lock:
            self._cancelled = False

    def cancel(self) -> None:
        """Bricht alle laufenden Engine-Aufrufe ab und verhindert neue, bis
        :meth:`reset_cancel` aufgerufen wird."""
        with self._lock:
            self._cancelled = True
            procs = list(self._procs)
        for proc in procs:
            if proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass

    def _run(
        self,
        args: list[str],
        *,
        timeout: float = 180.0,
        on_line=None,
    ) -> tuple[int, list[str]]:
        cmd = self.command(args)
        lines: list[str] = []

        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")

        # Prüfen und Starten unter derselben Sperre: ein gleichzeitiges
        # cancel() kann so keinen Prozess verpassen.
        with self._lock:
            if self._cancelled:
                raise EngineError("Abgebrochen.")
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=CREATE_NO_WINDOW,
                    env=env,
                )
            except OSError as exc:
                raise EngineError(f"Die Engine konnte nicht gestartet werden:\n{exc}") from exc
            self._procs.add(proc)

        killed = {"value": False}

        def watchdog() -> None:
            if proc.poll() is None:
                killed["value"] = True
                try:
                    proc.kill()
                except OSError:
                    pass

        timer = threading.Timer(timeout, watchdog)
        timer.daemon = True
        timer.start()

        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.rstrip("\r\n")
                if not line:
                    continue
                lines.append(line)
                if on_line:
                    on_line(line)
            proc.wait()
        finally:
            timer.cancel()
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            with self._lock:
                self._procs.discard(proc)

        if killed["value"]:
            raise EngineError(
                "Die Übertragung wurde nach langer Wartezeit abgebrochen.\n"
                "Bitte prüfen, ob der Rahmen eingeschaltet und online ist."
            )
        if self.cancelled:
            raise EngineError("Abgebrochen.")

        return proc.returncode or 0, lines

    def _check(self, code: int, lines: list[str], *, ok_codes=(0,)) -> str:
        text = "\n".join(lines)
        if code not in ok_codes:
            raise EngineError(translate(text), raw=text)
        return text

    # -- Befehle -------------------------------------------------------

    def frames(self) -> list[Frame]:
        code, lines = self._run(["frames"], timeout=30)
        text = self._check(code, lines)
        if "No frames are paired yet." in text:
            return []

        result: list[Frame] = []
        for line in lines:
            stripped = line.strip()
            if not stripped or "paired" not in stripped:
                continue
            parts = stripped.split()
            # Format: [*] name... peer  paired  JJJJ-MM-TT
            if len(parts) < 4 or parts[-2] != "paired":
                continue
            peer = parts[-3]
            name_tokens = parts[1:-3] if stripped.startswith("*") else parts[:-3]
            name = " ".join(name_tokens).strip()
            if not name:
                continue
            result.append(
                Frame(
                    name=name,
                    peer=peer,
                    paired=parts[-1],
                    default=stripped.startswith("*"),
                )
            )
        return result

    def pair(self, code_str: str, name: str = "") -> str:
        code, lines = self._run(["pair", code_str.strip()], timeout=180)
        self._check(code, lines)
        output = "\n".join(lines)
        # Der Anzeigename lässt sich erst nach dem ersten Pairing setzen,
        # weil er in derselben Konfigurationsdatei steht.
        if name.strip():
            try:
                output += "\n" + self.set_name(name)
            except EngineError:
                pass
        return output

    def set_name(self, name: str) -> str:
        code, lines = self._run(["name", name.strip()], timeout=30)
        self._check(code, lines)
        return "\n".join(lines)

    def info(self, frame: str | None = None) -> FrameInfo:
        args = ["-discover", "5s"]
        if frame:
            args += ["-frame", frame]
        args.append("info")
        code, lines = self._run(args, timeout=120)
        text = self._check(code, lines)

        info = FrameInfo()
        if lines:
            info.label = lines[0].strip()

        for line in lines[1:]:
            stripped = line.strip()
            if not stripped:
                continue
            parts = re.split(r"\s{2,}", stripped, maxsplit=1)
            if len(parts) != 2:
                continue
            key, value = parts[0].strip(), parts[1].strip()
            if key == "Reached":
                info.reached = value.replace("over ", "")
            elif key == "Name":
                info.name = value
            elif key == "Placement":
                info.placement = value
            elif key == "Screen":
                dims = re.search(r"(\d+)\s+by\s+(\d+)", value)
                if dims:
                    info.width, info.height = int(dims.group(1)), int(dims.group(2))
            elif key == "May view":
                info.may_view = value.lower() == "true"
            elif key == "May manage":
                info.may_manage = value.lower() == "true"
        return info

    def discover(self, seconds: float = 3.0) -> list[Discovery]:
        arg = f"{max(1.0, seconds):.0f}s"
        code, lines = self._run(["-discover", arg, "discover"], timeout=max(20, seconds + 15))
        text = self._check(code, lines)

        found: list[Discovery] = []
        current: Discovery | None = None
        for line in lines:
            if line.startswith("  "):
                key, _, value = line.strip().partition("  ")
                key = key.strip()
                value = value.strip()
                if current is None:
                    continue
                if key == "Advertised":
                    current.advertised = value
                elif key == "Paired as":
                    current.paired_as = value
                continue
            stripped = line.strip()
            if re.match(r"^[\w.\-\[\]:]+:\d+$", stripped):
                current = Discovery(endpoint=stripped)
                found.append(current)
        return found

    def request_permission(self, kind: str = "view", frame: str | None = None) -> str:
        args = ["-timeout", "120s"]
        if frame:
            args += ["-frame", frame]
        args += ["permission", kind]
        code, lines = self._run(args, timeout=180)
        self._check(code, lines)
        return "\n".join(lines)

    def forget(self, frame: str) -> None:
        code, lines = self._run(["forget", frame], timeout=30)
        self._check(code, lines)

    def send(
        self,
        files: list[Path],
        *,
        frame: str | None = None,
        caption: str = "",
        fit: bool = False,
        progress: SendProgress | None = None,
        on_line=None,
    ) -> SendProgress:
        """Sendet alle Dateien in einem Durchgang (eine Verbindung)."""
        progress = progress or SendProgress(total=len(files))
        args = ["-timeout", "30m", "-discover", "5s"]
        if frame:
            args += ["-frame", frame]
        if caption.strip():
            args += ["-caption", caption.strip()]
        if fit:
            args += ["-fit"]
        args.append("send")
        args += [str(p) for p in files]

        sent_re = re.compile(r"^Sent .+ as (\d+)\.$")

        def handle(line: str) -> None:
            match = sent_re.match(line.strip())
            if match:
                progress.sent += 1
                progress.ids.append(int(match.group(1)))
                progress.current = ""
            elif line.startswith("unframeo:"):
                progress.current = line
            if on_line:
                on_line(line)

        code, lines = self._run(args, timeout=31 * 60, on_line=handle)
        if code != 0:
            raise EngineError(translate("\n".join(lines)), raw="\n".join(lines))
        return progress
