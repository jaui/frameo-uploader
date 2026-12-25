"""Bilder für den Rahmen vorbereiten (Größe, Format, Datum).

Der Rahmen zeigt Fotos in seiner eigenen Auflösung an und speichert jedes Bild
in voller Größe.  Ein 12-Megapixel-Foto belegt also ein Vielfaches dessen, was
nötig wäre, und die Übertragung dauert entsprechend länger.  Deshalb werden
Bilder standardmäßig auf die Bildschirmauflösung verkleinert – das Original
bleibt selbstverständlich unangetastet.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

try:
    from PIL import Image, ImageOps
except ImportError:  # pragma: no cover - Pillow ist Pflicht
    Image = None
    ImageOps = None

try:
    from PIL import ImageCms
except ImportError:  # pragma: no cover - Pillow ohne Farbprofile
    ImageCms = None


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif", ".heic", ".heif"}
VIDEO_EXTENSIONS = {".mp4", ".3gp", ".mov", ".m4v"}
SUPPORTED_EXTENSIONS = IMAGE_EXTENSIONS | VIDEO_EXTENSIONS

# EXIF-Verzeichnisse und Datumsfelder.
_IFD_EXIF = 0x8769
_IFD_GPS = 0x8825
_TAG_MAKE = 0x010F
_TAG_MODEL = 0x0110
_TAG_ORIENTATION = 0x0112
_TAG_DATETIME = 306
_TAG_DATETIME_ORIGINAL = 36867
_TAG_DATETIME_DIGITIZED = 36868

# Persönliche Angaben, die nicht auf den Rahmen gehören. Der Standort (GPS)
# wird immer entfernt; außerdem Fotograf, Besitzer, Seriennummern und die
# Herstellerdaten (MakerNote), in denen manche Kameras ebenfalls Standort oder
# Seriennummer ablegen.
_PRIVATE_IFD0_TAGS = (
    0x013B,  # Artist
    0x8298,  # Copyright
    0x9C9D,  # XPAuthor (Windows-Explorer)
    0x02BC,  # XMP
    0x83BB,  # IPTC
    0x8649,  # Photoshop-Block (enthält IPTC)
    0xC62F,  # CameraSerialNumber
)
_PRIVATE_EXIF_TAGS = (
    0x927C,  # MakerNote
    0xA420,  # ImageUniqueID
    0xA430,  # CameraOwnerName
    0xA431,  # BodySerialNumber
    0xA435,  # LensSerialNumber
)

# Ein JPEG-APP1-Segment fasst höchstens 65533 Nutzbytes.
_MAX_APP1 = 65533


class Cancelled(Exception):
    """Die Vorbereitung wurde vom Benutzer abgebrochen."""


def is_supported(path) -> bool:
    return Path(path).suffix.lower() in SUPPORTED_EXTENSIONS


def is_video(path) -> bool:
    """Videos gehen nur per USB-Kabel: die Engine sendet übers Netz alles als
    Foto (``Media.Type = PICTURE``), ein Video käme defekt am Rahmen an."""
    return Path(path).suffix.lower() in VIDEO_EXTENSIONS


@dataclass
class Prepared:
    source: Path
    path: Path
    width: int = 0
    height: int = 0
    bytes_in: int = 0
    bytes_out: int = 0
    resized: bool = False
    note: str = ""
    # Grund, warum die Datei gar nicht gesendet werden kann (leer, nicht lesbar).
    error: str = ""
    # Bild ließ sich nicht verarbeiten: ``path`` ist das unveränderte Original
    # und kann Standort/persönliche Daten enthalten. Nur mit Zustimmung senden.
    unclean: bool = False

    @property
    def saved_bytes(self) -> int:
        return max(0, self.bytes_in - self.bytes_out)

    @property
    def size_text(self) -> str:
        if not self.width:
            return human_size(self.bytes_out)
        return f"{self.width}×{self.height} · {human_size(self.bytes_out)}"


def human_size(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if abs(num) < 1024 or unit == "GB":
            if unit == "B":
                return f"{num:.0f} B"
            return f"{num:.1f} {unit}" if num < 10 else f"{num:.0f} {unit}"
        num /= 1024
    return f"{num:.1f} GB"


def file_problem(path) -> str:
    """Warum sich eine Datei nicht übertragen lässt – leer, wenn alles passt."""
    try:
        with open(path, "rb") as handle:
            return "" if handle.read(1) else "Datei ist leer"
    except FileNotFoundError:
        return "Datei nicht gefunden"
    except OSError as exc:
        return f"Datei nicht lesbar ({exc.strerror or exc.__class__.__name__})"


def _load_exif(raw) -> "Image.Exif | None":
    """Eigene, veränderbare Kopie der EXIF-Daten (oder None)."""
    if not raw or Image is None:
        return None
    try:
        exif = Image.Exif()
        exif.load(raw)
    except Exception:
        return None
    return exif if len(exif) else None


def _parse_exif_date(value) -> datetime | None:
    if not value:
        return None
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(str(value).strip().rstrip("\x00"), fmt)
        except ValueError:
            continue
    return None


def _exif_datetime(exif) -> datetime | None:
    """Aufnahmezeitpunkt: zuerst aus dem Exif-Unterverzeichnis (dort legen
    Kameras DateTimeOriginal ab), dann aus IFD0. ``DateTime`` (306) ist nur das
    Änderungsdatum und kommt deshalb zuletzt."""
    if exif is None:
        return None
    try:
        sub = exif.get_ifd(_IFD_EXIF)
    except Exception:
        sub = {}
    candidates = (
        sub.get(_TAG_DATETIME_ORIGINAL),
        exif.get(_TAG_DATETIME_ORIGINAL),
        sub.get(_TAG_DATETIME_DIGITIZED),
        exif.get(_TAG_DATETIME_DIGITIZED),
        exif.get(_TAG_DATETIME),
    )
    for value in candidates:
        parsed = _parse_exif_date(value)
        if parsed:
            return parsed
    return None


def _timestamp(moment: datetime) -> float:
    """Wie ``moment.timestamp()``, aber auch für Aufnahmen vor 1970: dort wirft
    die Funktion unter Windows einen OSError."""
    try:
        return moment.timestamp()
    except (OSError, OverflowError, ValueError):
        return (moment - datetime(1970, 1, 1)).total_seconds() + time.timezone


def _tiff_exif(tags) -> "Image.Exif | None":
    """EXIF-Daten für die JPEG-Kopie eines TIFF. Dort stehen sie direkt in den
    TIFF-Tags; übernommen werden nur Kamera, Datum und das Exif-Verzeichnis,
    denn der Rest beschreibt den Aufbau der TIFF-Datei."""
    try:
        exif = Image.Exif()
        for tag in (_TAG_MAKE, _TAG_MODEL, _TAG_DATETIME):
            if tag in tags:
                exif[tag] = tags[tag]
        exif.get_ifd(_IFD_EXIF).update(tags.get_ifd(_IFD_EXIF))
        return _load_exif(exif.tobytes())
    except Exception:
        return None


def _strip_private(exif) -> bool:
    """Entfernt Standort und persönliche Angaben. True, wenn etwas entfernt wurde."""
    if exif is None:
        return False
    removed = False
    for tag in (_IFD_GPS, *_PRIVATE_IFD0_TAGS):
        if tag in exif:
            del exif[tag]
            removed = True
    if _IFD_EXIF in exif:
        try:
            sub = exif.get_ifd(_IFD_EXIF)
        except Exception:
            sub = None
        if sub is None:
            del exif[_IFD_EXIF]
            removed = True
        else:
            for tag in _PRIVATE_EXIF_TAGS:
                if tag in sub:
                    del sub[tag]
                    removed = True
    return removed


def _exif_bytes(exif) -> bytes | None:
    """EXIF als APP1-Nutzdaten (mit ``Exif\\0\\0``), oder None wenn unbrauchbar."""
    if exif is None or not len(exif):
        return None
    try:
        data = exif.tobytes()
    except Exception:
        return None
    if not data.startswith(b"Exif\x00\x00") or len(data) > _MAX_APP1:
        return None
    return data


# Diese APP-Segmente braucht der Rahmen zum Anzeigen: Dateikennung, Farbprofil
# und Adobes Angabe zur Farbumrechnung. Alles andere (XMP, IPTC, Vorschaubilder,
# Herstellerdaten …) kann Standort oder Namen enthalten und entfällt.
_KEEP_SEGMENTS = {0xE0: b"", 0xE2: b"ICC_PROFILE\x00", 0xEE: b"Adobe"}

# Nächster Marker hinter den Bilddaten (FF 00 und RST gehören zu den Daten).
_NEXT_MARKER = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]")


def _rewrite_jpeg_metadata(data: bytes, exif: bytes | None) -> tuple[bytes, bool]:
    """Ersetzt EXIF in einem JPEG und entfernt alle übrigen Zusatzdaten, ohne das
    Bild neu zu kodieren.

    Übrig bleiben nur die Segmente, die zum Anzeigen nötig sind. Alles hinter
    dem Ende des Hauptbilds entfällt ebenfalls (Video eines Bewegtfotos,
    Vorschaubilder, HDR-Zusatzbild). Gibt die neuen Bytes zurück und ob außer
    dem EXIF-Block etwas entfernt wurde.
    """
    if data[:2] != b"\xff\xd8":
        raise ValueError("kein JPEG")
    head = bytearray()
    body = bytearray()
    removed = False
    exif_seen = False
    pos = 2
    after_app0 = False
    while pos + 1 < len(data):
        if data[pos] != 0xFF:
            raise ValueError("ungültige JPEG-Struktur")
        marker = data[pos + 1]
        if marker == 0xFF:  # Füllbyte
            pos += 1
            continue
        if marker == 0xD9:  # Ende des Hauptbilds
            body += data[pos:pos + 2]
            removed = removed or len(data) > pos + 2
            break
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:
            body += data[pos:pos + 2]
            pos += 2
            continue
        if pos + 4 > len(data):
            raise ValueError("abgeschnittenes JPEG")
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        end = pos + 2 + length
        if length < 2 or end > len(data):
            raise ValueError("abgeschnittenes JPEG")
        segment = data[pos:end]
        payload = data[pos + 4:end]
        if marker == 0xDA:  # Bilddaten bis zum nächsten Marker übernehmen
            following = _NEXT_MARKER.search(data, end)
            if following is None:
                raise ValueError("JPEG ohne Ende")
            body += data[pos:following.start()]
            pos = following.start()
            continue
        pos = end
        if marker == 0xE1 and payload.startswith(b"Exif\x00\x00") and not exif_seen:
            exif_seen = True
            continue
        if marker == 0xFE or 0xE0 <= marker <= 0xEF:
            keep = _KEEP_SEGMENTS.get(marker)
            if keep is None or not payload.startswith(keep):
                removed = True
                continue
        if marker == 0xE0 and not body and not after_app0:
            head += segment  # JFIF-APP0 bleibt vorn
            after_app0 = True
            continue
        body += segment
    else:
        raise ValueError("JPEG ohne Ende")

    out = bytearray(b"\xff\xd8")
    out += head
    if exif:
        out += b"\xff\xe1" + (len(exif) + 2).to_bytes(2, "big") + exif
    out += body
    return bytes(out), removed


def _to_8bit(im):
    """Graustufen mit mehr als 8 Bit auf 0–255 skalieren. ``convert("RGB")``
    schneidet sie nur ab: ein 16-Bit-Scan würde komplett weiß."""
    if not im.mode.startswith(("I", "F")):
        return im
    if im.mode.startswith("I;16"):
        white = 65535
        im = im.convert("I")
    else:
        high = im.getextrema()[1]
        steps = (1, 255, 65535) if im.mode == "F" else (255, 65535)
        white = next((step for step in steps if high <= step), high)
    factor = 255 / white
    return im.convert("F").point(lambda value: value * factor + 0.5).convert("L")


def _flatten(im):
    """Alpha/Kanäle so umwandeln, dass JPEG es speichern kann."""
    if im.mode in ("RGB", "L"):
        return im.convert("RGB")
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[-1])
        return background
    return im.convert("RGB")


def _to_srgb(im, icc: bytes | None):
    """Farben nach sRGB umrechnen (Handys: Display P3, Kameras: Adobe RGB). Der
    Rahmen nimmt sRGB an, die Farben wären sonst blass oder falsch."""
    if icc and ImageCms is not None:
        try:
            profile = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            space = profile.profile.xcolor_space.strip()
            if space == "RGB":
                im = _flatten(im)
            if im.mode == {"RGB": "RGB", "GRAY": "L", "CMYK": "CMYK"}.get(space):
                return ImageCms.profileToProfile(
                    im, profile, ImageCms.createProfile("sRGB"), outputMode="RGB"
                )
        except Exception:  # defektes Profil: Farben unverändert lassen
            pass
    return _flatten(im)


def prepare_one(
    source: Path,
    workdir: Path,
    *,
    max_side: int | None = None,
    quality: int = 88,
    index: int = 0,
    out_name: str | None = None,
) -> Prepared:
    source = Path(source)
    problem = file_problem(source)
    if problem:
        return Prepared(source=source, path=source, error=problem)
    size_in = source.stat().st_size
    suffix = source.suffix.lower()

    # Videos und unbekannte Dateien reichen wir unverändert weiter.
    if suffix not in IMAGE_EXTENSIONS:
        return Prepared(source=source, path=source, bytes_in=size_in, bytes_out=size_in)

    out = workdir / (out_name or f"{index:03d}_{source.stem[:60]}.jpg")
    try:
        with Image.open(source) as opened:
            opened.load()
            raw_exif = opened.info.get("exif")
            if opened.format == "TIFF":
                tags = opened.getexif()
                capture = _exif_datetime(tags)
                exif = _tiff_exif(tags)
            else:
                exif = _load_exif(raw_exif)
                capture = _exif_datetime(exif)
            # Ein unlesbarer EXIF-Block wird sicherheitshalber ebenfalls entfernt.
            removed = _strip_private(exif) or bool(raw_exif and exif is None)
            im = ImageOps.exif_transpose(opened)
            width, height = im.size
            long_side = max(width, height)
            needs_resize = bool(max_side) and long_side > int(max_side)
            # MPO: JPEG mit weiteren Bildern dahinter (Vorschau, HDR-Zusatzbild).
            already_jpeg = suffix in (".jpg", ".jpeg") and opened.format in ("JPEG", "MPO")
            exif_data = _exif_bytes(exif)

            cleaned = None
            if not needs_resize and already_jpeg and (exif_data or not exif):
                # Bild nicht neu kodieren (beste Qualität). Nur Metadaten mit
                # Standort/persönlichen Angaben werden verlustfrei ersetzt.
                original = source.read_bytes()
                try:
                    cleaned, extra_removed = _rewrite_jpeg_metadata(original, exif_data)
                except ValueError:
                    pass  # ungewöhnlicher Aufbau: unten neu kodieren

            if cleaned is not None:
                if removed or extra_removed:
                    out.write_bytes(cleaned)
                    note = "Standort/persönliche Daten entfernt"
                elif capture is not None and abs(source.stat().st_mtime - _timestamp(capture)) > 2:
                    # Die Engine nimmt das Aufnahmedatum aus dem Dateidatum,
                    # nicht aus EXIF. Weicht es ab (z. B. heruntergeladene
                    # Fotos), geht eine bit-gleiche Kopie mit Aufnahmedatum raus.
                    out.write_bytes(original)
                    note = "Aufnahmedatum übernommen"
                else:
                    return Prepared(
                        source=source,
                        path=source,
                        width=width,
                        height=height,
                        bytes_in=size_in,
                        bytes_out=size_in,
                        resized=False,
                        note="unverändert",
                    )
            else:
                im = _to_8bit(im)
                if needs_resize:
                    scale = int(max_side) / long_side
                    newsize = (max(1, round(width * scale)), max(1, round(height * scale)))
                    im = im.resize(newsize, Image.Resampling.LANCZOS)
                    width, height = newsize

                # Bereinigte EXIF-Daten mitgeben (Aufnahmedatum, Kamera);
                # das Bild ist bereits gedreht, also Ausrichtung "normal".
                if exif is not None and _TAG_ORIENTATION in exif:
                    exif[_TAG_ORIENTATION] = 1
                    exif_data = _exif_bytes(exif)
                extra = {}
                if exif_data:
                    extra["exif"] = exif_data
                im = _to_srgb(im, opened.info.get("icc_profile"))
                im.info = {}  # sonst schreibt Pillow den JPEG-Kommentar wieder hinein
                im.save(out, "JPEG", quality=quality, optimize=True, progressive=True, **extra)
                note = "verkleinert" if needs_resize else "neu gespeichert"
    except Exception as exc:  # defekte oder exotische Datei
        return Prepared(
            source=source,
            path=source,
            bytes_in=size_in,
            bytes_out=size_in,
            note=f"nicht optimierbar ({exc.__class__.__name__})",
            unclean=True,
        )

    size_out = out.stat().st_size
    # Aufnahmezeitpunkt zusätzlich als Dateidatum setzen: die Engine übernimmt
    # den Zeitstempel, wenn das Bild kein EXIF-Datum enthält.
    stamps = [source.stat().st_mtime]
    if capture:
        stamps.insert(0, _timestamp(capture))
    for stamp in stamps:
        try:
            os.utime(out, (stamp, stamp))
            break
        except (OSError, OverflowError):  # Datum außerhalb des Dateisystems
            continue

    return Prepared(
        source=source,
        path=out,
        width=width,
        height=height,
        bytes_in=size_in,
        bytes_out=size_out,
        resized=needs_resize,
        note=note,
    )


class WorkArea:
    """Temporäres Verzeichnis für optimierte Kopien."""

    def __init__(self):
        self.path = Path(tempfile.mkdtemp(prefix="frameo-uploader-"))
        self._sequence = 0
        self._used: set[str] = set()

    def _unique_name(self, stem: str) -> str:
        stem = stem[:60] or "bild"
        candidate = f"{stem}.jpg"
        counter = 2
        while candidate.lower() in self._used:
            candidate = f"{stem}_{counter}.jpg"
            counter += 1
        self._used.add(candidate.lower())
        return candidate

    def prepare(
        self,
        files: list[Path],
        *,
        max_side: int | None = None,
        quality: int = 88,
        stop=None,
        on_item=None,
        workers: int | None = None,
    ) -> list[Prepared]:
        """Bereitet alle Dateien vor. ``stop`` ist eine Funktion, die True
        liefert, sobald abgebrochen werden soll (dann: :class:`Cancelled`).

        Die Bilder werden parallel verarbeitet (Pillow gibt beim Dekodieren,
        Skalieren und Speichern die GIL frei). ``on_item(fertig, item)`` wird
        nach jedem fertigen Bild aufgerufen – aus dem aufrufenden Thread, in
        Reihenfolge der Eingabe. Das Ergebnis behält die Reihenfolge bei."""
        if stop is not None and stop():
            raise Cancelled()
        # Ausgabenamen vorab festlegen: _unique_name ist nicht threadsicher.
        jobs = []
        for file in files:
            self._sequence += 1
            jobs.append((file, self._sequence, self._unique_name(Path(file).stem)))

        if workers is None:
            workers = max(1, min(6, (os.cpu_count() or 2) - 1))
        workers = max(1, min(workers, len(jobs) or 1))

        def run(job) -> Prepared:
            if stop is not None and stop():
                raise Cancelled()
            file, index, name = job
            return prepare_one(
                file, self.path, max_side=max_side, quality=quality,
                index=index, out_name=name,
            )

        items: list[Prepared] = []
        futures = []
        pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="prep")
        try:
            futures.extend(pool.submit(run, job) for job in jobs)
            for future in futures:
                item = future.result()
                items.append(item)
                if on_item is not None:
                    on_item(len(items), item)
                if stop is not None and stop():
                    raise Cancelled()
        except BaseException:
            for future in futures:
                future.cancel()
            raise
        finally:
            pool.shutdown(wait=True)
        return items

    def cleanup(self) -> None:
        shutil.rmtree(self.path, ignore_errors=True)

    def __enter__(self) -> "WorkArea":
        return self

    def __exit__(self, *exc_info) -> None:
        self.cleanup()


def collect_files(paths, skipped: list[Path] | None = None) -> list[Path]:
    """Dateien aus Auswahl/Ordner sammeln, Duplikate entfernen.

    Nur unterstützte Bild-/Videoformate werden übernommen – auch bei einzeln
    gewählten oder hineingezogenen Dateien. Ausdrücklich gewählte, aber nicht
    unterstützte Dateien landen in ``skipped`` (falls angegeben).
    """
    seen: set[str] = set()
    result: list[Path] = []
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            candidates = sorted(p for p in path.rglob("*") if p.is_file() and is_supported(p))
        elif path.is_file() and is_supported(path):
            candidates = [path]
        else:
            if skipped is not None:
                skipped.append(path)
            continue
        for candidate in candidates:
            key = str(candidate.resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
            result.append(candidate)
    return result
