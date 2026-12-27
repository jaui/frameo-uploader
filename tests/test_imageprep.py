"""Tests für die Bildvorbereitung."""

import os
import subprocess
import struct
import sys
import tempfile
import threading
import time
import unittest
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PIL import Image  # noqa: E402

from frameo_uploader import imageprep  # noqa: E402
from frameo_uploader.imageprep import (  # noqa: E402
    Cancelled,
    WorkArea,
    collect_files,
    human_size,
    prepare_one,
)


class PrepareTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_verkleinern(self) -> None:
        source = self.dir / "gross.jpg"
        Image.new("RGB", (4000, 3000), (90, 60, 30)).save(source, quality=95)
        with WorkArea() as area:
            result = area.prepare([source], max_side=1280)[0]
            self.assertTrue(result.resized)
            self.assertEqual((result.width, result.height), (1280, 960))
            self.assertEqual(result.source, source)
            self.assertNotEqual(result.path, source)
            self.assertTrue(result.path.is_file())
            self.assertLess(result.bytes_out, result.bytes_in)

    def test_kleines_jpeg_bleibt_unveraendert(self) -> None:
        source = self.dir / "klein.jpg"
        Image.new("RGB", (800, 600), (10, 20, 30)).save(source, quality=90)
        with WorkArea() as area:
            result = area.prepare([source], max_side=1280)[0]
            self.assertFalse(result.resized)
            self.assertEqual(result.path, source)
            self.assertEqual(result.note, "unverändert")

    def test_png_mit_transparenz(self) -> None:
        source = self.dir / "alpha.png"
        Image.new("RGBA", (600, 400), (255, 0, 0, 120)).save(source)
        with WorkArea() as area:
            result = area.prepare([source], max_side=1280)[0]
            self.assertEqual(result.path.suffix, ".jpg")
            with Image.open(result.path) as check:
                self.assertEqual(check.mode, "RGB")
                self.assertEqual(check.size, (600, 400))

    def test_aufnahmedatum_bleibt_erhalten(self) -> None:
        source = self.dir / "datum.jpg"
        exif = Image.Exif()
        exif[36867] = "2021-05-04 10:20:30"
        Image.new("RGB", (2400, 1600), (30, 90, 120)).save(source, exif=exif, quality=92)

        with WorkArea() as area:
            result = area.prepare([source], max_side=1000)[0]
            expected = datetime(2021, 5, 4, 10, 20, 30).timestamp()
            self.assertAlmostEqual(os.path.getmtime(result.path), expected, delta=2)

    def test_kaputte_datei(self) -> None:
        source = self.dir / "kaputt.jpg"
        source.write_bytes(b"kein bild")
        with WorkArea() as area:
            result = area.prepare([source], max_side=800)[0]
            self.assertEqual(result.path, source)
            self.assertIn("nicht optimierbar", result.note)
            self.assertTrue(result.unclean)

    def test_video_unveraendert(self) -> None:
        source = self.dir / "clip.mp4"
        source.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        with WorkArea() as area:
            result = area.prepare([source], max_side=800)[0]
            self.assertEqual(result.path, source)

    def test_sammelsequenz_ohne_kollision(self) -> None:
        a = self.dir / "a" / "bild.jpg"
        b = self.dir / "b" / "bild.jpg"
        a.parent.mkdir()
        b.parent.mkdir()
        Image.new("RGB", (2000, 2000), (1, 2, 3)).save(a)
        Image.new("RGB", (2000, 2000), (3, 2, 1)).save(b)
        with WorkArea() as area:
            first = area.prepare([a, b], max_side=500)
            second = area.prepare([a, b], max_side=500)
            names = {p.path.name for p in first} | {p.path.name for p in second}
            self.assertEqual(len(names), 4)


class FormatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _prepare(self, source: Path, **options):
        area = WorkArea()
        self.addCleanup(area.cleanup)
        return area.prepare([source], **options)[0]

    def test_aufnahme_vor_1970(self) -> None:
        source = self.dir / "familie.jpg"
        exif = Image.Exif()
        exif.get_ifd(0x8769)[36867] = "1965:05:04 10:20:30"
        Image.new("RGB", (800, 600)).save(source, exif=exif)
        for max_side in (400, 1280):  # mit und ohne Verkleinern
            result = self._prepare(source, max_side=max_side)
            taken = datetime(1970, 1, 1) + timedelta(
                seconds=os.path.getmtime(result.path) - time.timezone
            )
            self.assertEqual(taken, datetime(1965, 5, 4, 10, 20, 30))

    def test_unmoegliches_aufnahmedatum(self) -> None:
        source = self.dir / "jahr1.jpg"
        exif = Image.Exif()
        exif.get_ifd(0x8769)[36867] = "0001:01:01 00:00:00"
        Image.new("RGB", (800, 600)).save(source, exif=exif)
        os.utime(source, (1_000_000_000, 1_000_000_000))
        result = self._prepare(source, max_side=400)
        self.assertAlmostEqual(os.path.getmtime(result.path), 1_000_000_000, delta=2)

    def test_leere_und_fehlende_datei(self) -> None:
        leer = self.dir / "leer.jpg"
        leer.write_bytes(b"")
        self.assertEqual(self._prepare(leer).error, "Datei ist leer")
        self.assertEqual(self._prepare(self.dir / "fehlt.jpg").error, "Datei nicht gefunden")

    def test_farbprofil_wird_nach_srgb_umgerechnet(self) -> None:
        # Gleiche Bildwerte, aber Rot und Grün vertauscht definiert: ohne
        # Umrechnung bliebe das Bild rot. (Ein Profil mit weitem Farbraum
        # bringt Pillow nicht mit.)
        from PIL import ImageCms

        profile = bytearray(ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes())
        rot, gruen = profile.index(b"rXYZ"), profile.index(b"gXYZ")
        profile[rot:rot + 4], profile[gruen:gruen + 4] = b"gXYZ", b"rXYZ"
        source = self.dir / "p3.jpg"
        Image.new("RGB", (900, 600), (220, 30, 30)).save(source, icc_profile=bytes(profile), quality=95)

        result = self._prepare(source, max_side=300)
        with Image.open(result.path) as check:
            red, green, _blue = check.getpixel((50, 50))
            self.assertNotIn("icc_profile", check.info)
        self.assertGreater(green, 180)
        self.assertLess(red, 80)

        # Ohne Verkleinern bleibt das Profil im verlustfrei übernommenen Bild.
        with Image.open(self._prepare(source, max_side=1280).path) as check:
            self.assertEqual(check.info.get("icc_profile"), bytes(profile))

    def test_defektes_farbprofil_stoert_nicht(self) -> None:
        source = self.dir / "defekt.jpg"
        Image.new("RGB", (900, 600), (220, 30, 30)).save(source, icc_profile=b"kein Profil")
        self.assertEqual(self._prepare(source, max_side=300).note, "verkleinert")

    def test_jpeg_mit_zusatzbildern_wird_nicht_neu_kodiert(self) -> None:
        source = self.dir / "mpo.jpg"
        haupt = Image.effect_noise((800, 600), 60).convert("RGB")
        haupt.save(source, "MPO", save_all=True, append_images=[Image.new("RGB", (160, 120))])
        original = source.read_bytes()
        with Image.open(source) as check:
            self.assertEqual(check.format, "MPO")
            pixels = check.convert("RGB").tobytes()

        result = self._prepare(source, max_side=None)
        self.assertNotIn("neu gespeichert", result.note)
        cleaned = result.path.read_bytes()
        scan = cleaned[cleaned.index(b"\xff\xda"):]
        self.assertIn(scan, original)  # Bilddaten unverändert übernommen
        with Image.open(result.path) as check:
            self.assertEqual(check.format, "JPEG")  # Zusatzbild ist weg
            self.assertEqual(check.convert("RGB").tobytes(), pixels)

    def test_tiff_behaelt_aufnahmedatum(self) -> None:
        source = self.dir / "scan.tif"
        exif = Image.Exif()
        exif[0x0110] = "Kamera X"
        exif[0x013B] = "Max Mustermann"
        exif.get_ifd(0x8769)[36867] = "2011:05:04 10:20:30"
        block = Image.Exif()  # Pillow schreibt das Unterverzeichnis nur aus geladenem EXIF
        block.load(exif.tobytes())
        Image.new("RGB", (800, 600), (10, 20, 30)).save(source, exif=block)

        result = self._prepare(source, max_side=1280)
        expected = datetime(2011, 5, 4, 10, 20, 30).timestamp()
        self.assertAlmostEqual(os.path.getmtime(result.path), expected, delta=2)
        with Image.open(result.path) as check:
            tags = check.getexif()
            self.assertEqual(tags.get_ifd(0x8769).get(36867), "2011:05:04 10:20:30")
            self.assertEqual(tags.get(0x0110), "Kamera X")
            self.assertNotIn(0x013B, tags)
            self.assertNotIn(0x0111, tags)  # Aufbau der TIFF-Datei (StripOffsets)

    def test_graustufen_mit_16_bit(self) -> None:
        for name in ("scan.png", "scan.tif"):
            source = self.dir / name
            Image.new("I;16", (300, 200), 30000).save(source)
            result = self._prepare(source, max_side=100)
            with Image.open(result.path) as check:
                for value in check.getpixel((20, 20)):
                    self.assertAlmostEqual(value, 30000 / 257, delta=3)


    def test_farbpalette_wird_geglaettet(self) -> None:
        from PIL import ImageDraw

        im = Image.new("RGB", (1000, 1000), "white")
        draw = ImageDraw.Draw(im)
        for x in range(0, 1000, 7):
            draw.line((x, 0, x + 150, 1000), fill="black")
        im.quantize(16).save(self.dir / "palette.png")
        im.convert("L").quantize(16).save(self.dir / "durchsichtig.png", transparency=0)
        im.convert("1").save(self.dir / "schwarzweiss.png")
        for name in ("palette.png", "durchsichtig.png", "schwarzweiss.png"):
            with self.subTest(name), Image.open(self._prepare(self.dir / name, max_side=250).path) as check:
                histogram = check.convert("L").histogram()
                self.assertGreater(sum(histogram[16:240]), 250 * 250 * 0.2)

    def test_foto_mit_200_megapixeln(self) -> None:
        source = self.dir / "handy.jpg"
        Image.new("L", (16320, 12240), 128).save(source, quality=50)
        item = self._prepare(source, max_side=1280)
        self.assertEqual((item.unclean, item.width, item.height), (False, 1280, 960))
        with Image.open(item.path) as im:
            self.assertEqual(im.size, (1280, 960))

    def test_absichtlich_riesiges_bild_wird_nicht_entpackt(self) -> None:
        def chunk(kind: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        source = self.dir / "bombe.png"
        source.write_bytes(
            b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 20000, 16000, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"")) + chunk(b"IEND", b"")
        )
        item = self._prepare(source, max_side=1280)
        self.assertTrue(item.unclean)
        self.assertIn("DecompressionBomb", item.note)

    def test_grosses_jpeg_wird_verkleinert_dekodiert(self) -> None:
        # Halb rot, halb blau, hochkant gedreht: Maße und Ausrichtung stimmen.
        source = self.dir / "gross.jpg"
        im = Image.new("RGB", (8001, 6000), (250, 0, 0))
        im.paste((0, 0, 250), (4000, 0, 8001, 6000))
        exif = Image.Exif()
        exif[0x0112] = 6
        im.save(source, exif=exif)
        dekodiert: list = []
        transpose = imageprep.ImageOps.exif_transpose

        def merken(image):
            dekodiert.append(image.size)
            return transpose(image)

        with mock.patch.object(imageprep.ImageOps, "exif_transpose", merken):
            item = self._prepare(source, max_side=1280)
        self.assertLess(dekodiert[0][0], 8001)
        self.assertGreaterEqual(dekodiert[0][0], 2560)
        self.assertEqual((item.width, item.height), (960, 1280))
        with Image.open(item.path) as im:
            self.assertEqual(im.size, (960, 1280))
            self.assertGreater(im.getpixel((480, 100))[0], 200)
            self.assertGreater(im.getpixel((480, 1200))[2], 200)

    def test_grosse_bilder_nacheinander(self) -> None:
        files = [self.dir / f"{i}.png" for i in range(4)]
        for file in files:
            Image.new("RGB", (300, 200)).save(file)
        gleichzeitig = hoechstens = 0
        sperre = threading.Lock()
        transpose = imageprep.ImageOps.exif_transpose

        def merken(image):
            nonlocal gleichzeitig, hoechstens
            with sperre:
                gleichzeitig += 1
                hoechstens = max(hoechstens, gleichzeitig)
            time.sleep(0.1)
            with sperre:
                gleichzeitig -= 1
            return transpose(image)

        with mock.patch.object(imageprep.ImageOps, "exif_transpose", merken), \
                mock.patch.object(imageprep, "_LARGE_PIXELS", 1000, create=True), \
                WorkArea() as area:
            items = area.prepare(files, max_side=100, workers=4)
        self.assertEqual(hoechstens, 1)
        self.assertEqual([item.unclean for item in items], [False] * 4)
        self.assertFalse(imageprep._large_image.locked())

    def test_halbes_emoji_im_namen(self) -> None:
        source = self.dir / "Strand \ud83c.png"
        Image.new("RGB", (60, 40)).save(source)
        name = self._prepare(source).path.name
        name.encode("utf-8")  # lässt sich an andere Programme weitergeben
        self.assertTrue(name.startswith("Strand "))

    def test_datei_verschwindet_waehrend_der_vorbereitung(self) -> None:
        source = self.dir / "weg.jpg"
        with mock.patch.object(imageprep, "file_problem", return_value=""):
            self.assertEqual(self._prepare(source).error, "Datei nicht gefunden")


def _jpeg_with_private_exif(path: Path, size=(800, 600), orientation: int = 6) -> None:
    """JPEG mit Standort, Seriennummer, Fotograf und Aufnahmedatum (wie vom Handy)."""
    exif = Image.Exif()
    exif[0x0112] = orientation
    exif[0x013B] = "Max Mustermann"
    exif[306] = "2022:01:01 00:00:00"  # Änderungsdatum
    exif.get_ifd(0x8769)[36867] = "2021:05:04 10:20:30"  # Aufnahme
    exif.get_ifd(0x8769)[0xA431] = "SERIAL123"
    exif.get_ifd(0x8825).update({1: "N", 2: (52.0, 31.0, 0.0), 3: "E", 4: (13.0, 24.0, 0.0)})
    Image.new("RGB", size, (40, 80, 120)).save(path, exif=exif, quality=90)


def _scan_data(data: bytes) -> bytes:
    """Alles ab dem SOS-Marker (die eigentlichen Bilddaten)."""
    return data[data.index(b"\xff\xda"):]


class PrivacyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_gps_aus_unveraendertem_jpeg_entfernt(self) -> None:
        source = self.dir / "handy.jpg"
        _jpeg_with_private_exif(source)
        original = source.read_bytes()

        with WorkArea() as area:
            result = area.prepare([source], max_side=1280)[0]
            self.assertFalse(result.resized)
            self.assertNotEqual(result.path, source)
            self.assertIn("Standort", result.note)
            cleaned = result.path.read_bytes()

            # Original unangetastet, Bilddaten verlustfrei übernommen.
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(_scan_data(cleaned), _scan_data(original))

            with Image.open(result.path) as check:
                exif = check.getexif()
                self.assertNotIn(0x8825, exif)
                self.assertNotIn(0x013B, exif)
                self.assertEqual(exif.get(0x0112), 6)  # Ausrichtung bleibt
                sub = exif.get_ifd(0x8769)
                self.assertEqual(sub.get(36867), "2021:05:04 10:20:30")
                self.assertNotIn(0xA431, sub)

    def test_jpeg_ohne_private_daten_bleibt_original(self) -> None:
        source = self.dir / "kamera.jpg"
        exif = Image.Exif()
        exif.get_ifd(0x8769)[36867] = "2021:05:04 10:20:30"
        Image.new("RGB", (800, 600)).save(source, exif=exif)
        taken = datetime(2021, 5, 4, 10, 20, 30).timestamp()
        os.utime(source, (taken, taken))  # Dateidatum passt zur Aufnahme
        with WorkArea() as area:
            result = area.prepare([source], max_side=1280)[0]
            self.assertEqual(result.path, source)
            self.assertEqual(result.note, "unverändert")

    def test_unveraendertes_jpeg_bekommt_aufnahmedatum(self) -> None:
        # Typisch für heruntergeladene Fotos: Dateidatum = Download, nicht Aufnahme.
        source = self.dir / "download.jpg"
        exif = Image.Exif()
        exif.get_ifd(0x8769)[36867] = "2021:05:04 10:20:30"
        Image.new("RGB", (800, 600)).save(source, exif=exif)
        original = source.read_bytes()
        with WorkArea() as area:
            result = area.prepare([source], max_side=1280)[0]
            self.assertNotEqual(result.path, source)
            self.assertEqual(result.path.read_bytes(), original)  # bit-gleich
            expected = datetime(2021, 5, 4, 10, 20, 30).timestamp()
            self.assertAlmostEqual(os.path.getmtime(result.path), expected, delta=2)
            self.assertEqual(result.note, "Aufnahmedatum übernommen")

    def test_xmp_wird_entfernt(self) -> None:
        source = self.dir / "xmp.jpg"
        Image.new("RGB", (400, 300)).save(source)
        data = source.read_bytes()
        xmp = b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta><exif:GPSLatitude>52,31N</exif:GPSLatitude></x:xmpmeta>"
        segment = b"\xff\xe1" + (len(xmp) + 2).to_bytes(2, "big") + xmp
        source.write_bytes(data[:2] + segment + data[2:])

        with WorkArea() as area:
            result = area.prepare([source], max_side=1280)[0]
            self.assertNotEqual(result.path, source)
            cleaned = result.path.read_bytes()
            self.assertNotIn(b"GPSLatitude", cleaned)
            self.assertEqual(_scan_data(cleaned), _scan_data(data))
            with Image.open(result.path) as check:
                check.load()
                self.assertEqual(check.size, (400, 300))

    def _segment(self, marker: int, payload: bytes) -> bytes:
        return bytes((0xFF, marker)) + (len(payload) + 2).to_bytes(2, "big") + payload

    def test_iptc_kommentar_und_angehaengtes_video_entfernt(self) -> None:
        source = self.dir / "bewegtfoto.jpg"
        for progressive in (False, True):  # progressiv: mehrere Bilddaten-Blöcke
            Image.effect_noise((400, 300), 60).convert("RGB").save(source, progressive=progressive)
            data = source.read_bytes()
            iptc = self._segment(0xED, b"Photoshop 3.0\x008BIM\x04\x04\x00\x00\x00\x00\x00\x0b\x1c\x02\x5a\x00\x06Berlin")
            kommentar = self._segment(0xFE, b"Fotograf Mustermann")
            video = b"\x00\x00\x00\x18ftypmp42\xa9xyz+52.5+13.4/"
            source.write_bytes(data[:2] + iptc + kommentar + data[2:] + video)

            with WorkArea() as area:
                klein = area.prepare([source], max_side=200)[0].path.read_bytes()
                gleich = area.prepare([source], max_side=1280)[0].path.read_bytes()
            for cleaned in (klein, gleich):
                for private in (b"Berlin", b"Mustermann", b"+52.5"):
                    self.assertNotIn(private, cleaned)
            self.assertEqual(gleich, data)  # sonst verlustfrei

    def test_urheber_wird_entfernt(self) -> None:
        source = self.dir / "urheber.jpg"
        exif = Image.Exif()
        exif[0x8298] = "(c) Max Mustermann"
        exif[0x9C9D] = "Max Mustermann".encode("utf-16-le")
        exif[0x0110] = "Kamera X"
        Image.new("RGB", (800, 600)).save(source, exif=exif)
        with WorkArea() as area:
            for max_side in (400, 1280):
                with Image.open(area.prepare([source], max_side=max_side)[0].path) as check:
                    tags = check.getexif()
                    self.assertNotIn(0x8298, tags)
                    self.assertNotIn(0x9C9D, tags)
                    self.assertEqual(tags.get(0x0110), "Kamera X")

    def test_nur_standort_bleibt_verlustfrei(self) -> None:
        # Nach dem Entfernen ist der EXIF-Block leer – kein Grund neu zu kodieren.
        source = self.dir / "gps.jpg"
        exif = Image.Exif()
        exif.get_ifd(0x8825).update({1: "N", 2: (52.0, 31.0, 0.0)})
        Image.new("RGB", (800, 600)).save(source, exif=exif)
        with WorkArea() as area:
            result = area.prepare([source], max_side=1280)[0]
            self.assertIn("Standort", result.note)
            with Image.open(result.path) as check:
                self.assertNotIn(0x8825, check.getexif())

    def test_unlesbarer_exif_block_wird_entfernt(self) -> None:
        source = self.dir / "exif.jpg"
        Image.new("RGB", (400, 300)).save(source)
        data = source.read_bytes()
        source.write_bytes(data[:2] + self._segment(0xE1, b"Exif\x00\x00XX Berlin") + data[2:])
        with WorkArea() as area:
            self.assertNotIn(b"Berlin", area.prepare([source])[0].path.read_bytes())

    def test_nicht_bereinigtes_foto_wird_gekennzeichnet(self) -> None:
        # Abgeschnittenes Foto mit Standort: das Original darf nicht als
        # erledigt durchgehen.
        source = self.dir / "abgeschnitten.jpg"
        _jpeg_with_private_exif(source)
        data = source.read_bytes()
        source.write_bytes(data[:len(data) * 2 // 3])
        with WorkArea() as area:
            for max_side in (400, 1280):
                self.assertTrue(area.prepare([source], max_side=max_side)[0].unclean)

    def test_ohne_pillow_gilt_kein_foto_als_bereinigt(self) -> None:
        source = self.dir / "foto.jpg"
        _jpeg_with_private_exif(source)
        with mock.patch.object(imageprep, "Image", None), WorkArea() as area:
            self.assertTrue(area.prepare([source])[0].unclean)

    def test_verkleinert_ohne_gps_mit_datum(self) -> None:
        source = self.dir / "gross.jpg"
        _jpeg_with_private_exif(source, size=(3000, 2000), orientation=6)
        with WorkArea() as area:
            result = area.prepare([source], max_side=1000)[0]
            self.assertTrue(result.resized)
            # Ausrichtung 6 = 90° gedreht: aus 3000×2000 wird hochkant.
            self.assertEqual((result.width, result.height), (667, 1000))
            with Image.open(result.path) as check:
                exif = check.getexif()
                self.assertNotIn(0x8825, exif)
                self.assertNotIn(0x013B, exif)
                self.assertEqual(exif.get(0x0112), 1)
                self.assertEqual(check.size, (667, 1000))
                self.assertEqual(exif.get_ifd(0x8769).get(36867), "2021:05:04 10:20:30")

    def test_aufnahmedatum_aus_exif_unterverzeichnis(self) -> None:
        source = self.dir / "datum.jpg"
        _jpeg_with_private_exif(source, size=(2400, 1600))
        with WorkArea() as area:
            result = area.prepare([source], max_side=1000)[0]
            expected = datetime(2021, 5, 4, 10, 20, 30).timestamp()
            self.assertAlmostEqual(os.path.getmtime(result.path), expected, delta=2)

    # Was nicht auf den Rahmen gehört: (Verzeichnis, Feld, Wert).
    PRIVAT = (
        (0, 0x010E, "Bei Oma, Musterweg 1"),              # ImageDescription
        (0, 0x013C, "PC von Mustermann"),                 # HostComputer
        (0, 0x9C9B, "Titel Mustermann".encode("utf-16-le")),
        (0, 0x9C9C, "Kommentar Mustermann".encode("utf-16-le")),
        (0, 0x9C9E, "Stichwort Mustermann".encode("utf-16-le")),
        (0, 0x9C9F, "Betreff Mustermann".encode("utf-16-le")),
        (0, 0xFDE8, "Eigenes Feld Mustermann"),           # unbekanntes Feld
        (0x8769, 0x9286, b"ASCII\x00\x00\x00Kommentar Musterweg"),  # UserComment
        (0x8769, 0xA437, "Fotograf Mustermann"),          # Photographer (Exif 3.0)
        (0x8769, 0x927C, b"MakerNote Mustermann"),
    )
    TEXTE = (b"Muster", "Muster".encode("utf-16-le"))

    def _exif(self, *private) -> Image.Exif:
        """Harmlose Aufnahmedaten, dazu die angegebenen privaten Felder."""
        exif = Image.Exif()
        exif[0x010F], exif[0x0110], exif[0x0112] = "Marke", "Kamera X", 6
        exif.get_ifd(0x8769).update({
            0x829A: 0.01, 0x8827: 200, 36867: "2021:05:04 10:20:30", 0x9011: "+02:00", 0xA434: "Objektiv",
        })
        for ifd, tag, value in private:
            if ifd:
                exif.get_ifd(ifd)[tag] = value
            else:
                exif[tag] = value
        return exif

    def test_nur_erlaubte_angaben_bleiben(self) -> None:
        taken = datetime(2021, 5, 4, 10, 20, 30).timestamp()
        for feld in self.PRIVAT:  # einzeln: auch ein einziges Feld muss auffallen
            source = self.dir / f"feld{feld[1]:x}.jpg"
            Image.effect_noise((400, 300), 60).convert("RGB").save(source, exif=self._exif(feld))
            os.utime(source, (taken, taken))
            original = source.read_bytes()
            self.assertTrue(any(text in original for text in self.TEXTE))
            for max_side in (200, 1280):
                with self.subTest(feld=hex(feld[1]), max_side=max_side), WorkArea() as area:
                    result = area.prepare([source], max_side=max_side)[0]
                    data = result.path.read_bytes()
                    for text in self.TEXTE:
                        self.assertNotIn(text, data)
                    with Image.open(result.path) as check:
                        tags = check.getexif()
                        sub = tags.get_ifd(0x8769)
                    self.assertEqual((tags[0x010F], tags[0x0110]), ("Marke", "Kamera X"))
                    self.assertEqual(sub[36867], "2021:05:04 10:20:30")
                    self.assertEqual((sub[0x9011], sub[0x8827], sub[0xA434]), ("+02:00", 200, "Objektiv"))
                    self.assertAlmostEqual(os.path.getmtime(result.path), taken, delta=2)
                    if max_side == 1280:
                        self.assertIn("ohne Standort", result.note)
                        self.assertEqual(tags[0x0112], 6)
                        self.assertEqual(_scan_data(data), _scan_data(original))

    def test_bereinigtes_foto_gilt_als_sauber(self) -> None:
        source = self.dir / "privat.jpg"
        Image.new("RGB", (400, 300)).save(source, exif=self._exif(*self.PRIVAT))
        with WorkArea() as area:
            first = area.prepare([source])[0]
            second = area.prepare([first.path])[0]
            self.assertEqual(second.path, first.path)
            self.assertEqual(second.note, "unverändert")

    def test_vorschaubilder_entfallen(self) -> None:
        # Vorschaubilder zeigen evtl. den ursprünglichen, nicht zugeschnittenen Ausschnitt.
        source = self.dir / "vorschau.jpg"
        Image.new("RGB", (400, 300)).save(source)
        data = source.read_bytes()
        self.assertEqual(data[2:4], b"\xff\xe0")
        rest = data[4 + int.from_bytes(data[4:6], "big"):]
        jfif = data[6:18]
        vorschau = b"VORSCHAU" * 6  # 4 × 4 Pixel RGB
        # EXIF: leeres IFD0, dahinter ein zweites Verzeichnis (IFD1) mit Vorschau.
        exif = (b"Exif\x00\x00II*\x00\x08\x00\x00\x00"
                + b"\x01\x00\x12\x01\x03\x00\x01\x00\x00\x00\x01\x00\x00\x00" + b"\x1a\x00\x00\x00"
                + b"\x02\x00\x01\x02\x04\x00\x01\x00\x00\x00\x38\x00\x00\x00"
                + b"\x02\x02\x04\x00\x01\x00\x00\x00\x30\x00\x00\x00" + b"\x00\x00\x00\x00" + vorschau)
        varianten = {
            "JFIF": self._segment(0xE0, jfif + b"\x04\x04" + vorschau),
            "JFXX": self._segment(0xE0, jfif + b"\x00\x00") + self._segment(0xE0, b"JFXX\x00\x13\x04\x04" + vorschau),
            "EXIF": self._segment(0xE0, jfif + b"\x00\x00") + self._segment(0xE1, exif),
        }
        for name, head in varianten.items():
            source.write_bytes(b"\xff\xd8" + head + rest)
            with self.subTest(name), WorkArea() as area:
                cleaned = area.prepare([source])[0].path.read_bytes()
                self.assertNotIn(b"VORSCHAU", cleaned)
                self.assertEqual(_scan_data(cleaned), _scan_data(data))

    def test_fremde_segmente_entfallen(self) -> None:
        source = self.dir / "ciff.jpg"
        Image.new("RGB", (400, 300)).save(source)
        data = source.read_bytes()
        for marker, payload in (
            (0xE0, b"II\x1a\x00\x00\x00HEAPJPGMMax Mustermann"),  # Canon CIFF
            (0xEE, b"Adobe\x00\x64\x00\x00\x00\x00\x01Mustermann"),
        ):
            source.write_bytes(data[:20] + self._segment(marker, payload) + data[20:])
            with self.subTest(hex(marker)), WorkArea() as area:
                result = area.prepare([source])[0]
                self.assertNotIn(b"Mustermann", result.path.read_bytes())
                with Image.open(result.path) as check, Image.open(source) as before:
                    self.assertEqual(check.convert("RGB").tobytes(), before.convert("RGB").tobytes())

    def test_ausrichtung_aus_xmp_bleibt(self) -> None:
        source = self.dir / "xmp.jpg"
        Image.new("RGB", (400, 300)).save(source)
        data = source.read_bytes()
        xmp = b'http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta><rdf tiff:Orientation="6"/></x:xmpmeta>'
        source.write_bytes(data[:20] + self._segment(0xE1, xmp) + data[20:])
        with WorkArea() as area:
            result = area.prepare([source])[0]
            self.assertNotIn(b"xmpmeta", result.path.read_bytes())
            with Image.open(result.path) as check:
                self.assertEqual(check.getexif().get(0x0112), 6)

    def test_andere_formate_ohne_persoenliche_texte(self) -> None:
        from PIL import PngImagePlugin

        im = Image.effect_noise((400, 300), 60).convert("RGB")
        text = PngImagePlugin.PngInfo()
        text.add_text("Author", "Max Mustermann")
        text.add_itxt("XML:com.adobe.xmp", "<x>Mustermann</x>")
        exif = self._exif(*self.PRIVAT)
        im.save(self.dir / "a.png", pnginfo=text, exif=exif)
        im.save(self.dir / "b.webp", exif=exif, xmp=b"<x>Mustermann</x>")
        im.convert("P").save(self.dir / "c.gif", comment=b"Max Mustermann")
        im.save(self.dir / "d.tif", tiffinfo={270: "Bei Oma, Musterweg 1", 315: "Mustermann", 700: b"Mustermann"})
        for source in sorted(self.dir.iterdir()):
            self.assertTrue(any(text in source.read_bytes() for text in self.TEXTE), source.name)
            for max_side in (200, None):
                with self.subTest(source.name, max_side=max_side), WorkArea() as area:
                    result = area.prepare([source], max_side=max_side)[0]
                    self.assertFalse(result.unclean)
                    for text in self.TEXTE:
                        self.assertNotIn(text, result.path.read_bytes())

    def test_nicht_schreibbare_angaben(self) -> None:
        # Lässt sich der EXIF-Block nicht neu schreiben, bleibt das Bild richtig
        # gedreht und behält das Datum; das Original geht nicht hinaus.
        source = self.dir / "seltsam.jpg"
        Image.new("RGB", (400, 300)).save(source, exif=self._exif(*self.PRIVAT))
        with mock.patch.object(imageprep, "_clean_exif", side_effect=ValueError), WorkArea() as area:
            result = area.prepare([source])[0]
            self.assertFalse(result.unclean)
            self.assertNotEqual(result.path, source)
            with Image.open(result.path) as check:
                self.assertEqual(check.size, (300, 400))
            taken = datetime(2021, 5, 4, 10, 20, 30).timestamp()
            self.assertAlmostEqual(os.path.getmtime(result.path), taken, delta=2)

    def test_abbruch(self) -> None:
        source = self.dir / "a.jpg"
        Image.new("RGB", (100, 100)).save(source)
        with WorkArea() as area:
            with self.assertRaises(Cancelled):
                area.prepare([source], stop=lambda: True)


class HelperTests(unittest.TestCase):
    def test_human_size(self) -> None:
        self.assertEqual(human_size(512), "512 B")
        self.assertEqual(human_size(2048), "2.0 KB")
        self.assertEqual(human_size(5 * 1024 * 1024), "5.0 MB")

    def test_collect_files_ordner_und_dubletten(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "unter").mkdir()
            (root / "a.jpg").write_bytes(b"x")
            (root / "unter" / "b.png").write_bytes(b"x")
            (root / "ignorieren.txt").write_text("nein")

            found = collect_files([root, root / "a.jpg"])
            names = sorted(p.name for p in found)
            self.assertEqual(names, ["a.jpg", "b.png"])

    @unittest.skipUnless(os.name == "nt", "nur unter Windows")
    def test_collect_files_folgt_keinen_verknuepften_ordnern(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ordner, fremd = Path(tmp) / "ordner", Path(tmp) / "fremd"
            (ordner / "unter").mkdir(parents=True)
            fremd.mkdir()
            (ordner / "unter" / "a.jpg").write_bytes(b"x")
            (fremd / "b.jpg").write_bytes(b"x")
            links = {
                ordner / "unter" / "schleife1": ordner, ordner / "unter" / "schleife2": ordner,
                ordner / "zu fremd": fremd, Path(tmp) / "einstieg": ordner,
            }
            for link, target in links.items():
                subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(link), str(target)],
                    check=True, stdout=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
                )
                self.addCleanup(lambda path=link: path.exists() and os.rmdir(path))
            # Als Abbruch zählt, wenn die Suche nach fünf Sekunden noch läuft.
            ende = time.monotonic() + 5
            found = collect_files([ordner], stop=lambda: time.monotonic() > ende)
            self.assertEqual([p.name for p in found], ["a.jpg"])
            # Ausdrücklich gewählt wird auch eine Verknüpfung durchsucht.
            self.assertEqual(len(collect_files([Path(tmp) / "einstieg"])), 1)
            for link in links:
                os.rmdir(link)

    def test_collect_files_laesst_sich_abbrechen(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(imageprep.Cancelled):
                collect_files([Path(tmp)], stop=lambda: True)

    def test_collect_files_lehnt_fremde_dateien_ab(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "foto.jpg").write_bytes(b"x")
            (root / "vertrag.pdf").write_bytes(b"x")
            (root / "setup.exe").write_bytes(b"x")
            skipped: list[Path] = []

            found = collect_files(
                [root / "foto.jpg", root / "vertrag.pdf", root / "setup.exe", root / "fehlt.jpg"],
                skipped,
            )
            self.assertEqual([p.name for p in found], ["foto.jpg"])
            self.assertEqual(
                sorted(p.name for p in skipped), ["fehlt.jpg", "setup.exe", "vertrag.pdf"]
            )


if __name__ == "__main__":
    unittest.main()
