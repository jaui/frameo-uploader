"""Tests für die Bildvorbereitung."""

import os
import sys
import tempfile
import time
import unittest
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
