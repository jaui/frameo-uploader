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
import socket
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .imageprep import file_problem
from .paths import app_dir, default_config, resource_dir

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

APP_NAME = "Frameo Uploader"

# Windows erlaubt 32.767 Zeichen je Befehlszeile; längere Listen gehen in
# mehreren Aufrufen hinaus.
_MAX_COMMAND = 32_000

# Beim Senden wird abgebrochen, wenn so lange kein Foto bestätigt wurde
# (Sekunden), zuzüglich der Zeit für das größte Foto bei _MIN_RATE Bytes/s.
_IDLE_SECONDS = 300.0
_MIN_RATE = 50_000

# Mehr kann das Protokoll nicht beschreiben (32-Bit-Größe).
_MAX_BYTES = 2**31 - 1

# So viele Fotos darf der Rahmen in Folge ablehnen, bevor abgebrochen wird.
_MAX_REFUSED = 3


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
    # Nicht gesendete Dateien: (Index in der übergebenen Liste, Grund).
    failed: list[tuple[int, str]] = field(default_factory=list)
    # Dateien, bei denen die Übertragung abriss: sie können trotzdem schon am
    # Rahmen sein und dürfen deshalb nicht stillschweigend noch einmal hinaus.
    unsure: list[int] = field(default_factory=list)
    # Jedes bestätigte Foto in Sende-Reihenfolge: ids[k] ist die Kennung am
    # Rahmen, indices[k] der Index in der übergebenen Liste.
    ids: list[int] = field(default_factory=list)
    indices: list[int] = field(default_factory=list)


class EngineError(RuntimeError):
    """Fehler mit bereits übersetzter, anzeigbarer Meldung. ``killed``: die
    Engine lief schon und wurde beendet (Abbruch oder Zeitüberschreitung)."""

    def __init__(self, message: str, raw: str = "", killed: bool = False):
        super().__init__(message)
        self.raw = raw
        self.killed = killed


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
        "did not answer",
        "Der Rahmen antwortet nicht. Ist er eingeschaltet und mit dem WLAN verbunden?",
    ),
    (
        "refused the connection",
        "Der Rahmen lehnt diesen PC ab, evtl. wurde er dort entfernt. Bitte neu koppeln.",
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
        "not authorised",
        "Der Rahmen kennt diesen PC nicht mehr. Bitte im Reiter „Einrichten“ neu koppeln.",
    ),
    (
        "may not do that",
        "Dafür fehlt die Freigabe am Rahmen. Bitte „Zugriff anfordern“ nutzen und "
        "am Rahmen „Zulassen“ antippen.",
    ),
    (
        "refused the photo",
        "Der Rahmen hat das Foto abgelehnt.",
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
        restart_timeout: bool = False,
        on_line=None,
    ) -> tuple[int, list[str]]:
        """Startet die Engine. Nach ``timeout`` Sekunden wird sie beendet; mit
        ``restart_timeout`` beginnt die Frist bei jeder Ausgabezeile neu."""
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

        def start_timer() -> threading.Timer:
            timer = threading.Timer(timeout, watchdog)
            timer.daemon = True
            timer.start()
            return timer

        timer = start_timer()

        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.rstrip("\r\n")
                if not line:
                    continue
                lines.append(line)
                if restart_timeout:
                    timer.cancel()
                    timer = start_timer()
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
                "Bitte prüfen, ob der Rahmen eingeschaltet und online ist.",
                killed=True,
            )
        if self.cancelled:
            raise EngineError("Abgebrochen.", killed=True)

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

    def client_name(self, saved_only: bool = False) -> str:
        """Name, unter dem die Rahmen diesen PC anzeigen (gilt für alle). Mit
        ``saved_only`` leer, wenn noch keiner gewählt wurde: den Namen aus PC und
        Windows-Konto trägt die Engine selbst ein, sogar beim gescheiterten Koppeln."""
        code, lines = self._run(["name"], timeout=30)
        text = self._check(code, lines).strip()
        name = re.sub(r" \(the default; nothing is saved in .*\)$", "", text)
        return "" if saved_only and (name != text or _is_auto_name(name)) else name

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
        """Sendet alle Dateien der Reihe nach.

        Dateien, die sich nicht senden lassen oder die der Rahmen ablehnt,
        landen in ``progress.failed``; die übrigen gehen trotzdem hinaus. Reißt
        die Verbindung ab, endet der Durchgang mit EngineError; das betroffene
        Foto steht in ``progress.unsure`` und wird hier nie noch einmal gesendet."""
        progress = progress or SendProgress(total=len(files))
        args = ["-discover", "5s"]
        if frame:
            args += ["-frame", frame]
        if caption.strip():
            args += ["-caption", caption.strip()]
        if fit:
            args += ["-fit"]
        args.append("send")

        def drop_bad(indices: list[int]) -> list[int]:
            good = []
            for index in indices:
                problem = _send_problem(files[index])
                if problem:
                    progress.failed.append((index, problem))
                else:
                    good.append(index)
            return good

        rest = list(range(len(files)))
        refused = 0
        while rest:
            batch = self._fit_command(args, files, rest)
            # Direkt vor jedem Aufruf: seit dem Start kann eine Datei
            # verschwunden sein, und die Engine bräche daran ganz ab.
            good = drop_bad(batch)
            if len(good) < len(batch):
                rest = good + rest[len(batch):]
                continue
            before = progress.sent
            try:
                self._send_batch(args, files, batch, progress, on_line)
            except EngineError as exc:
                if progress.unsure:
                    raise
                rest = rest[progress.sent - before:]
                if progress.sent > before:
                    refused = 0
                if rest and _is_refusal(exc.raw):
                    progress.failed.append((rest.pop(0), str(exc)))
                    refused += 1
                    if refused >= _MAX_REFUSED:
                        raise
                    continue
                # Ist inzwischen eine Datei verschwunden, ohne sie weitermachen.
                good = drop_bad(rest)
                if len(good) == len(rest):
                    raise
                rest = good
            else:
                rest = rest[len(batch):]
                refused = 0

        if progress.failed and not progress.sent:
            raise EngineError(progress.failed[0][1])
        return progress

    def _fit_command(self, args: list[str], files: list[Path], indices: list[int]) -> list[int]:
        """So viele Dateien vom Anfang der Liste, wie in eine Befehlszeile passen."""
        length = _command_length(self.command(args))
        for count, index in enumerate(indices):
            length += 1 + _command_length([str(files[index])])
            if length > _MAX_COMMAND and count:
                return indices[:count]
        return indices

    def _send_batch(
        self, args: list[str], files: list[Path], batch: list[int], progress: SendProgress, on_line
    ) -> None:
        """Ein Aufruf der Engine (eine Verbindung) für die Dateien ``batch``."""
        largest = max(_size(files[index]) for index in batch)
        idle = _IDLE_SECONDS + largest / _MIN_RATE
        # -timeout gilt in der Engine für den ganzen Durchgang und ist deshalb
        # großzügig; ob es noch vorangeht, überwacht _run.
        args = ["-timeout", f"{idle * (len(batch) + 1):.0f}s", *args]
        args += [str(files[index]) for index in batch]

        before = progress.sent
        errors: list[str] = []
        broken_off = False  # die Engine war mitten in einem Foto
        explained = False  # nach dem letzten bestätigten Foto kam eine Meldung

        def handle(line: str) -> None:
            nonlocal broken_off, explained
            match = _SENT_RE.match(line.strip())
            if match:
                explained = False
                progress.indices.append(batch[progress.sent - before])
                progress.ids.append(int(match.group(1)))
                progress.sent += 1
                progress.current = ""
            else:
                # Ohne den Dateinamen, der sonst die Übersetzung stören könnte.
                reason = _SENDING_RE.sub("unframeo: ", line)
                if reason != line and not _SETTLED_RE.match(reason):
                    broken_off = True
                errors.append(reason)
                if line.startswith("unframeo:"):
                    explained = True
                    progress.current = line
            if on_line:
                on_line(line)

        def open_photos() -> list[int]:
            return batch[progress.sent - before:]

        try:
            code, _lines = self._run(args, timeout=idle, restart_timeout=True, on_line=handle)
        except EngineError as exc:
            if exc.killed:
                progress.unsure += open_photos()[:1]
            raise
        # Ohne Grund beendet: abgestürzt oder von außen beendet (Virenscanner,
        # Task-Manager), womöglich mitten im nächsten Foto.
        if broken_off or (code != 0 and not explained):
            progress.unsure += open_photos()[:1]
        if code != 0:
            raw = "\n".join(errors)
            raise EngineError(translate(raw), raw=raw)
        if progress.sent - before < len(batch):
            progress.unsure += open_photos()
            raise EngineError("Die Übertragungs-Engine hat nicht alle Fotos bestätigt.")


_SENT_RE = re.compile(r"^Sent .+ as (\d+)\.$")
_SENDING_RE = re.compile(r"^unframeo: sending .*: frameo: ")
# Gründe, bei denen feststeht, dass das Foto nicht am Rahmen ist: abgelehnt oder
# gar nicht erst gelesen. Nach allen anderen ist es offen.
_SETTLED_RE = re.compile(
    r"^unframeo: (the frame refused |open |read (?!tcp|udp)|.* is empty$|.*larger than the protocol)"
)


def _is_auto_name(name: str) -> bool:
    """Hat die Engine diesen Absendernamen selbst gebildet (``PC\\Konto@PC``)?
    Nach einem Umbenennen des PCs steht darin noch der alte Rechnername."""
    match = re.fullmatch(r"([^\\@]+)\\(.+)@([^\\@]+)", name)
    if not match:
        return False
    host = match.group(3).casefold()
    return host in (match.group(1).casefold(), socket.gethostname().casefold())


def _command_length(command: list[str]) -> int:
    """Länge der Befehlszeile, wie Windows sie zählt: ein Emoji gilt doppelt."""
    text = subprocess.list2cmdline(command)
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _size(path: Path) -> int:
    try:
        return Path(path).stat().st_size
    except OSError:
        return 0


def _send_problem(path: Path) -> str:
    """Warum die Engine diese Datei nicht senden kann (leer = alles gut)."""
    problem = file_problem(path)
    if not problem and _size(path) > _MAX_BYTES:
        problem = "Datei ist zu groß (über 2 GB)"
    return problem


def _is_refusal(raw: str) -> bool:
    """Hat der Rahmen nur dieses eine Foto abgelehnt? Eine fehlende
    Berechtigung betrifft dagegen alle."""
    return "refused the photo" in raw and not (
        "not authorised" in raw or "may not do that" in raw
    )
