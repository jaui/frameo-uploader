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
import stat
import tempfile
import threading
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
_IFD_INTEROP = 0xA005
_TAG_ORIENTATION = 0x0112
_TAG_DATETIME = 306
_TAG_DATETIME_ORIGINAL = 36867
_TAG_DATETIME_DIGITIZED = 36868

# Nur diese Angaben gehen mit auf den Rahmen: Kamera, Aufnahmedatum mit
# Zeitzone, Belichtung, Ausrichtung und was die Darstellung bestimmt. Alles
# andere entfällt, auch unbekannte Felder: Standort, Namen, Beschreibungen,
# Kommentare, Stichwörter, Seriennummern, Herstellerdaten, Vorschaubilder.
_DATE_TAGS = (
    _TAG_DATETIME_ORIGINAL, _TAG_DATETIME_DIGITIZED,
    0x9010, 0x9011, 0x9012,  # Zeitzonen (OffsetTime…)
    0x9290, 0x9291, 0x9292,  # Sekundenbruchteile
    0x882A,                  # TimeZoneOffset
)
_KEEP_TIFF_TAGS = (0x010F, 0x0110, _TAG_DATETIME, *_DATE_TAGS)  # Hersteller, Modell
_KEEP_IFD0_TAGS = (
    *_KEEP_TIFF_TAGS,
    _TAG_ORIENTATION,
    0x011A, 0x011B, 0x0128,  # Auflösung (dpi)
    0x0211, 0x0213, 0x0214,  # Farbmodell YCbCr
)
_KEEP_EXIF_TAGS = (
    *_DATE_TAGS,
    0x829A, 0x829D, 0x8822, 0x8827,  # Belichtungszeit, Blende, Programm, ISO
    0x8830, 0x8831, 0x8832, 0x8833, 0x8834, 0x8835,  # Empfindlichkeit
    0x9201, 0x9202, 0x9203, 0x9204, 0x9205, 0x9206, 0x9207, 0x9208, 0x9209, 0x920A,
    0xA20E, 0xA20F, 0xA210, 0xA215, 0xA217,  # Sensor
    0xA300, 0xA301, 0xA401, 0xA402, 0xA403, 0xA404, 0xA405, 0xA406,
    0xA407, 0xA408, 0xA409, 0xA40A, 0xA40C,  # Aufnahmeart
    0xA432, 0xA433, 0xA434,  # Objektiv (ohne Seriennummer)
    0x9000, 0x9101, 0x9102, 0xA000, 0xA001, 0xA002, 0xA003, 0xA500,  # Darstellung
)
_KEEP_INTEROP_TAGS = (1, 2)  # Farbraum-Kennung (R98 = sRGB, R03 = Adobe RGB)

_NOTE_CLEANED = "Metadaten bereinigt, ohne Standort/persönliche Daten"

# Pillow verweigert Bilder ab dem Doppelten dieses Werts (Schutz vor winzigen
# Dateien, die den Speicher füllen). 200-Megapixel-Fotos von Handys müssen durch.
_MAX_PIXELS = 300_000_000
if Image is not None:
    Image.MAX_IMAGE_PIXELS = _MAX_PIXELS // 2

# Beim Verarbeiten braucht ein Bild rund 8 Byte je Pixel. Ab dieser Größe kommt
# deshalb immer nur eines auf einmal an die Reihe.
_LARGE_PIXELS = 40_000_000
_large_image = threading.Lock()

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


def _clean_exif(exif, ifd0_tags=_KEEP_IFD0_TAGS) -> "Image.Exif | None":
    """Neue EXIF-Daten, die nur die erlaubten Angaben enthalten (oder None).
    Löst eine Ausnahme aus, wenn sie sich nicht schreiben lassen."""
    if exif is None:
        return None
    clean = Image.Exif()
    clean.endian = exif.endian
    for tag in ifd0_tags:
        if tag in exif:
            clean[tag] = exif[tag]
    try:
        sub = exif.get_ifd(_IFD_EXIF)
        interop = exif.get_ifd(_IFD_INTEROP) if _IFD_INTEROP in sub else {}
    except Exception:  # beschädigtes Unterverzeichnis
        sub, interop = {}, {}
    keep = {tag: sub[tag] for tag in _KEEP_EXIF_TAGS if tag in sub}
    interop = {tag: interop[tag] for tag in _KEEP_INTEROP_TAGS if tag in interop}
    if interop:
        keep[_IFD_INTEROP] = interop
    if keep:
        clean.get_ifd(_IFD_EXIF).update(keep)
    return _load_exif(clean.tobytes())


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


def _keep_segment(marker: int, payload: bytes) -> bytes | None:
    """Nutzdaten eines JPEG-Segments, soweit sie zum Anzeigen nötig sind (None =
    entfällt). Übrig bleiben Bildaufbau, Dateikennung, Farbprofil und Adobes
    Angabe zur Farbumrechnung. Alles andere (XMP, IPTC, Kommentare,
    Vorschaubilder, Herstellerdaten …) kann Standort oder Namen enthalten."""
    if 0xC0 <= marker <= 0xCF or 0xDB <= marker <= 0xDF:
        return payload
    if marker == 0xE0 and payload.startswith(b"JFIF\x00") and len(payload) >= 14:
        # Dahinter kann ein Vorschaubild stehen (Breite und Höhe auf 0 setzen).
        return payload if len(payload) == 14 else payload[:12] + b"\x00\x00"
    if marker == 0xE2 and payload.startswith(b"ICC_PROFILE\x00"):
        return payload
    if marker == 0xEE and payload.startswith(b"Adobe"):
        return payload[:12]
    return None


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
        payload = data[pos + 4:end]
        if marker == 0xD8:  # zweiter Bildanfang mitten im Bild
            raise ValueError("ungültige JPEG-Struktur")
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
        kept = _keep_segment(marker, payload)
        if kept is None:
            removed = True
            continue
        removed = removed or kept != payload
        segment = bytes((0xFF, marker)) + (len(kept) + 2).to_bytes(2, "big") + kept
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
    stop=None,
) -> Prepared:
    source = Path(source)
    problem = file_problem(source)
    if problem:
        return Prepared(source=source, path=source, error=problem)
    try:
        info_in = source.stat()
    except OSError:  # inzwischen verschwunden (USB-Stick, Netzlaufwerk)
        return Prepared(source=source, path=source, error="Datei nicht gefunden")
    size_in = info_in.st_size
    suffix = source.suffix.lower()

    # Videos und unbekannte Dateien reichen wir unverändert weiter.
    if suffix not in IMAGE_EXTENSIONS:
        return Prepared(source=source, path=source, bytes_in=size_in, bytes_out=size_in)

    out = workdir / (out_name or f"{index:03d}_{source.stem[:60]}.jpg")
    alone = False  # hält _large_image
    try:
        with Image.open(source) as opened:
            full_size = opened.size
            long_side = max(full_size)
            needs_resize = bool(max_side) and long_side > int(max_side)
            if needs_resize and opened.format in ("JPEG", "MPO"):
                # Große Fotos gleich verkleinert dekodieren, aber mindestens
                # doppelt so groß wie nötig: das spart viel Speicher.
                opened.draft(None, tuple(
                    max(1, side * 2 * int(max_side) // long_side) for side in full_size
                ))
            if opened.width * opened.height > _LARGE_PIXELS:
                _large_image.acquire()
                alone = True
                if stop is not None and stop():
                    raise Cancelled()
            opened.load()
            raw_exif = opened.info.get("exif")
            # MPO: JPEG mit weiteren Bildern dahinter (Vorschau, HDR-Zusatzbild).
            already_jpeg = suffix in (".jpg", ".jpeg") and opened.format in ("JPEG", "MPO")
            if opened.format == "TIFF":
                # EXIF steht direkt in den TIFF-Tags; deren Rest beschreibt den
                # Aufbau der TIFF-Datei und gehört nicht in die JPEG-Kopie.
                exif, wanted = opened.getexif(), _KEEP_TIFF_TAGS
            else:
                exif, wanted = _load_exif(raw_exif), _KEEP_IFD0_TAGS
                orientation = opened.getexif().get(_TAG_ORIENTATION)
                if already_jpeg and orientation in range(2, 9) and _TAG_ORIENTATION not in (exif or {}):
                    # Steht nur in XMP, und das entfällt.
                    exif = Image.Exif() if exif is None else exif
                    exif[_TAG_ORIENTATION] = orientation
            capture = _exif_datetime(exif)
            exif_ok = True
            try:
                exif = _clean_exif(exif, wanted)
            except Exception:  # Angaben nicht darstellbar: neu kodieren, ohne EXIF
                exif, exif_ok = None, False
            im = ImageOps.exif_transpose(opened)
            # Maße des ganzen Bildes, auch wenn es verkleinert dekodiert wurde.
            width, height = full_size if im.size == opened.size else full_size[::-1]
            exif_data = _exif_bytes(exif)

            cleaned = None
            if not needs_resize and already_jpeg and exif_ok and (exif_data or not exif):
                # Bild nicht neu kodieren (beste Qualität). Nur die Metadaten
                # werden verlustfrei durch die bereinigten ersetzt.
                original = source.read_bytes()
                try:
                    cleaned, extra_removed = _rewrite_jpeg_metadata(original, exif_data)
                except ValueError:
                    pass  # ungewöhnlicher Aufbau: unten neu kodieren

            if cleaned is not None:
                if extra_removed or (exif_data or b"") != (raw_exif or b""):
                    out.write_bytes(cleaned)
                    note = _NOTE_CLEANED
                elif capture is not None and abs(info_in.st_mtime - _timestamp(capture)) > 2:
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
                    if im.mode in ("1", "P", "PA"):
                        # In diesen Formaten verkleinert Pillow ohne Glättung.
                        alpha = im.mode == "PA" or "transparency" in im.info
                        im = im.convert("L" if im.mode == "1" else "RGBA" if alpha else "RGB")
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
    except Cancelled:
        raise
    except Exception as exc:  # defekte oder exotische Datei
        return Prepared(
            source=source,
            path=source,
            bytes_in=size_in,
            bytes_out=size_in,
            note=f"nicht optimierbar ({exc.__class__.__name__})",
            unclean=True,
        )
    finally:
        if alone:
            _large_image.release()

    size_out = out.stat().st_size
    # Aufnahmezeitpunkt zusätzlich als Dateidatum setzen: die Engine übernimmt
    # den Zeitstempel, wenn das Bild kein EXIF-Datum enthält.
    stamps = [info_in.st_mtime]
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
        # Ein halbes Emoji im Namen ließe sich nicht als UTF-8 weitergeben.
        stem = stem.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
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
                index=index, out_name=name, stop=stop,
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


def _is_link(path: str) -> bool:
    """Verweist der Ordner woandershin (symbolischer Link, Junction)? Das kann
    auch ein übergeordneter Ordner sein: die Suche liefe endlos im Kreis."""
    try:
        info = os.lstat(path)
    except OSError:
        return True
    return stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)
    )


def _walk(folder: Path, stop=None):
    """Alle unterstützten Dateien im Ordner und seinen Unterordnern."""
    for root, dirs, names in os.walk(folder):
        if stop is not None and stop():
            raise Cancelled()
        dirs[:] = [name for name in dirs if not _is_link(os.path.join(root, name))]
        for name in names:
            path = Path(root, name)
            if is_supported(path) and path.is_file():
                yield path


def collect_files(paths, skipped: list[Path] | None = None, stop=None) -> list[Path]:
    """Dateien aus Auswahl/Ordner sammeln, Duplikate entfernen.

    Nur unterstützte Bild-/Videoformate werden übernommen – auch bei einzeln
    gewählten oder hineingezogenen Dateien. Ausdrücklich gewählte, aber nicht
    unterstützte Dateien landen in ``skipped`` (falls angegeben). Verknüpfte
    Unterordner werden nicht durchsucht. ``stop`` wie bei :meth:`WorkArea.prepare`.
    """
    seen: set[str] = set()
    result: list[Path] = []
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            candidates = sorted(_walk(path, stop))
        elif path.is_file() and is_supported(path):
            candidates = [path]
        else:
            if skipped is not None:
                skipped.append(path)
            continue
        for candidate in candidates:
            if stop is not None and stop():
                raise Cancelled()
            key = str(candidate.resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
            result.append(candidate)
    return result
