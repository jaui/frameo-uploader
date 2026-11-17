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
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .paths import data_dir

try:
    from PIL import Image, ImageOps
except ImportError:  # pragma: no cover - Pillow ist Pflicht
    Image = None
    ImageOps = None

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


class SentHistory:
    """Threadsicheres Sende-Protokoll pro Rahmen."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else data_dir() / "sent.json"
        self._lock = threading.Lock()
        self._frames: dict[str, dict[str, dict]] = {}
        self._cache: dict[str, list] = {}
        self._dirty = False
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            stored = None
        if isinstance(stored, dict) and stored.get("version") == _VERSION:
            frames = stored.get("frames")
            cache = stored.get("digests")
            if isinstance(frames, dict):
                self._frames = {k: v for k, v in frames.items() if isinstance(v, dict)}
            if isinstance(cache, dict):
                self._cache = {
                    k: v for k, v in cache.items() if isinstance(v, list) and len(v) == 4
                }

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

    def save(self) -> None:
        """Schreibt das Protokoll (atomar über eine temporäre Datei)."""
        with self._lock:
            if not self._dirty:
                return
            data = {"version": _VERSION, "frames": self._frames, "digests": self._cache}
            text = json.dumps(data, indent=1, ensure_ascii=False)
            self._dirty = False
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            with self._lock:
                self._dirty = True
