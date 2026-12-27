"""Sende-Protokoll: welche Bilder schon an welchen Rahmen gingen.

Der Rahmen kann zwar eine Liste seiner Fotos liefern, sie enthält aber weder
Dateinamen noch Prüfsummen – nur Kennung und Datum. Um doppelte Bilder zu
vermeiden, merkt sich das Programm deshalb selbst, was an welchen Rahmen
gesendet wurde, und zwar mit zwei Fingerabdrücken je Datei:

* **SHA-256 der Originaldatei** – erkennt exakt dieselbe Datei, auch umbenannt
  oder verschoben.
* **Bild-Hash (dHash, 64 Bit)** – beschreibt das Motiv unabhängig von Größe
  und Kompression. Damit wird z. B. eine verkleinerte Kopie eines bereits
  gesendeten Fotos erkannt. Gilt als „ähnlich“, wenn sich höchstens
  :data:`SIMILAR_BITS` Bits unterscheiden; sehr ähnliche Serienaufnahmen
  können dabei ebenfalls zusammenfallen, deshalb werden solche Treffer
  gesondert gemeldet.

Gespeichert wird in ``%APPDATA%\\frameo-uploader\\sent.json``. Damit große
Ordner beim Abgleich nicht jedes Mal komplett gelesen werden müssen, werden die
Fingerabdrücke nach Pfad, Größe und Änderungszeit zwischengespeichert.

Mehrere Fenster dürfen dieselbe Datei benutzen: vor dem Schreiben wird sie unter
einer Sperre (``sent.lock``) neu gelesen und zusammengeführt. Eine beschädigte
Datei wird nicht überschrieben, sondern als ``sent.defekt-….json`` aufgehoben.

Riss die Verbindung ab, bevor der Rahmen ein Foto bestätigt hat, ist offen, ob es
angekommen ist. Solche Fotos stehen getrennt unter ``unsure``: sie gelten nicht
als gesendet, werden aber nur nach Rückfrage noch einmal geschickt.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .paths import data_dir

try:
    from PIL import Image, ImageOps
except ImportError:  # pragma: no cover - Pillow ist Pflicht
    Image = None
    ImageOps = None

try:
    import msvcrt
except ImportError:  # nicht Windows
    msvcrt = None

_VERSION = 1
_CHUNK = 1024 * 1024

# Höchstzahl abweichender Bits (von 64), bei der zwei Bilder als dasselbe
# Motiv gelten. Skalieren und Neukomprimieren ändern meist 0–2 Bits.
SIMILAR_BITS = 2


def file_digest(path: Path) -> str:
    """SHA-256 des Dateiinhalts (hexadezimal)."""
    sha = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(_CHUNK)
            if not block:
                break
            sha.update(block)
    return sha.hexdigest()


def image_hash(path: Path) -> int | None:
    """dHash des Bildes (64 Bit) oder None für Videos/unlesbare Dateien.

    Das Bild wird gemäß EXIF gedreht, in Graustufen auf 9×8 Pixel verkleinert;
    jedes Bit sagt, ob ein Pixel heller ist als sein rechter Nachbar."""
    if Image is None:
        return None
    try:
        with Image.open(path) as im:
            im.draft("L", (64, 64))  # JPEG: nur verkleinert dekodieren (schnell)
            im = ImageOps.exif_transpose(im).convert("L").resize(
                (9, 8), Image.Resampling.LANCZOS
            )
            px = im.tobytes()
    except Exception:
        return None
    # Fast einfarbige Bilder (schwarze Bildschirmfotos, leere Flächen) hätten
    # alle denselben Hash und würden sonst fälschlich als gleich gelten.
    if max(px) - min(px) < 8:
        return None
    value = 0
    for row in range(8):
        for col in range(8):
            value = (value << 1) | (px[row * 9 + col] > px[row * 9 + col + 1])
    return value


@dataclass
class Fingerprint:
    sha: str
    phash: int | None = None


@dataclass
class Match:
    exact: bool          # True: dieselbe Datei; False: ähnliches Motiv
    name: str            # Name der damals gesendeten Datei


@contextmanager
def _file_lock(path: Path, timeout: float = 5.0):
    """Sperre zwischen mehreren Programmfenstern. Windows gibt sie auch nach
    einem Absturz wieder frei. OSError, wenn sie nicht zu bekommen ist."""
    with open(path, "ab") as handle:
        if msvcrt is None:
            yield
            return
        deadline = time.monotonic() + timeout
        while True:
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


class SentHistory:
    """Threadsicheres Sende-Protokoll pro Rahmen."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else data_dir() / "sent.json"
        self._lock = threading.Lock()
        self._save_lock = threading.Lock()  # beim Senden speichert ein eigener Thread
        self._frames: dict[str, dict[str, dict]] = {}
        self._unsure: dict[str, dict[str, dict]] = {}
        self._cache: dict[str, list] = {}
        self._dirty = False
        self.reload()

    # -- Datei ---------------------------------------------------------

    def _merge_file(self) -> None:
        """Ergänzt den Stand im Speicher um die Einträge der Datei (eigene
        Einträge gehen vor). ValueError, wenn die Datei beschädigt ist."""
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        if not isinstance(stored, dict) or stored.get("version") != _VERSION:
            raise ValueError("unbekanntes Format")
        cache = stored.get("digests")
        with self._lock:
            for name, mine in (("frames", self._frames), ("unsure", self._unsure)):
                frames = stored.get(name)
                if not isinstance(frames, dict):
                    continue
                for key, entries in frames.items():
                    if isinstance(entries, dict):
                        mine[key] = {**entries, **mine.get(key, {})}
            if isinstance(cache, dict):
                valid = {k: v for k, v in cache.items() if isinstance(v, list) and len(v) == 4}
                self._cache = {**valid, **self._cache}

    def reload(self) -> bool:
        """Übernimmt, was inzwischen in der Datei steht (z. B. aus einem zweiten
        Fenster). False, wenn sie nicht lesbar ist."""
        try:
            self._merge_file()
        except (OSError, ValueError):
            return False
        return True

    # -- Fingerabdrücke ------------------------------------------------

    def fingerprint(self, path: Path) -> Fingerprint:
        """Fingerabdruck einer Datei; unveränderte Dateien kommen aus dem Cache."""
        path = Path(path)
        st = path.stat()
        key = str(path.resolve()).lower()
        with self._lock:
            cached = self._cache.get(key)
        if cached and cached[0] == st.st_size and cached[1] == st.st_mtime_ns:
            return Fingerprint(cached[2], cached[3])
        result = Fingerprint(file_digest(path), image_hash(path))
        with self._lock:
            self._cache[key] = [st.st_size, st.st_mtime_ns, result.sha, result.phash]
            self._dirty = True
        return result

    # -- Protokoll -----------------------------------------------------

    @contextmanager
    def autosave(self, seconds: float):
        """Speichert im Hintergrund etwa alle ``seconds``, solange der Block läuft:
        stürzt das Programm ab, fehlen nur die letzten Einträge. Dauert das
        Schreiben lange (großes Protokoll), dann entsprechend seltener."""
        done = threading.Event()

        def work() -> None:
            pause = seconds
            while not done.wait(pause):
                start = time.monotonic()
                self.save()
                pause = max(seconds, 20 * (time.monotonic() - start))

        thread = threading.Thread(target=work, daemon=True, name="frameo-autosave")
        thread.start()
        try:
            yield
        finally:
            done.set()
            thread.join()

    def count(self, frame: str) -> int:
        with self._lock:
            return len(self._frames.get(frame, {}))

    def find(self, frame: str, fp: Fingerprint) -> Match | None:
        """Wurde diese Datei (oder dasselbe Motiv) schon an ``frame`` gesendet?"""
        with self._lock:
            entries = self._frames.get(frame, {})
            hit = entries.get(fp.sha)
            if hit is not None:
                return Match(True, str(hit.get("name", "")))
            if fp.phash is None:
                return None
            for entry in entries.values():
                other = entry.get("p")
                if other is not None and (other ^ fp.phash).bit_count() <= SIMILAR_BITS:
                    return Match(False, str(entry.get("name", "")))
        return None

    def mark_sent(
        self, frame: str, fp: Fingerprint, name: str, media_id: int | None = None
    ) -> None:
        entry: dict = {"name": name, "sent": datetime.now().isoformat(timespec="seconds")}
        if fp.phash is not None:
            entry["p"] = fp.phash
        if media_id is not None:
            entry["id"] = media_id
        with self._lock:
            self._frames.setdefault(frame, {})[fp.sha] = entry
            self._dirty = True

    def mark_unsure(self, frame: str, fp: Fingerprint, name: str) -> None:
        """Merkt ein Foto, bei dem die Bestätigung des Rahmens ausblieb."""
        entry = {"name": name, "sent": datetime.now().isoformat(timespec="seconds")}
        with self._lock:
            self._unsure.setdefault(frame, {})[fp.sha] = entry
            self._dirty = True

    def is_unsure(self, frame: str, fp: Fingerprint) -> bool:
        """Ist offen, ob dieses Foto schon am Rahmen ist? Eine spätere
        Bestätigung hebt das auf."""
        with self._lock:
            open_entry = self._unsure.get(frame, {}).get(fp.sha)
            sent = self._frames.get(frame, {}).get(fp.sha)
        if not isinstance(open_entry, dict):
            return False
        return not isinstance(sent, dict) or str(open_entry.get("sent")) > str(sent.get("sent"))

    def save(self) -> bool:
        """Schreibt das Protokoll (atomar über eine temporäre Datei). Was andere
        Fenster inzwischen gespeichert haben, bleibt erhalten. False, wenn es
        nicht gelang: die Einträge bleiben dann für den nächsten Versuch im
        Speicher. Löst nie eine Ausnahme aus: am Senden ändert das nichts."""
        with self._save_lock:
            return self._save()

    def _save(self) -> bool:
        with self._lock:
            if not self._dirty:
                return True
        tmp = self.path.with_suffix(".tmp")
        try:
            with _file_lock(self.path.with_suffix(".lock")):
                try:
                    self._merge_file()
                except ValueError:  # beschädigt: aufheben statt überschreiben
                    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                    os.replace(self.path, self.path.with_name(f"{self.path.stem}.defekt-{stamp}.json"))
                with self._lock:
                    data = {"version": _VERSION, "frames": self._frames, "digests": self._cache}
                    if self._unsure:
                        data["unsure"] = self._unsure
                    # Nur ASCII: ein Dateiname mit halbem Emoji ist kein gültiges UTF-8.
                    text = json.dumps(data, indent=1)
                    self._dirty = False
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, self.path)
        except Exception:
            with self._lock:
                self._dirty = True
            return False
        return True
