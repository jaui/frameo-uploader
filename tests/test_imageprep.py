"""Tests für die Bildvorbereitung."""

import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PIL import Image  # noqa: E402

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
