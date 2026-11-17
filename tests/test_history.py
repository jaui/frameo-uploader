"""Tests für das Sende-Protokoll (Datei- und Bild-Hash)."""

import random
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PIL import Image, ImageDraw  # noqa: E402

from frameo_uploader.history import Fingerprint, SentHistory, image_hash  # noqa: E402


def motiv(path: Path, seed: int, size=(1200, 800), quality=92) -> Path:
    """Erzeugt ein Bild mit zufälligen Flächen – je ``seed`` ein anderes Motiv."""
    rng = random.Random(seed)
    im = Image.new("RGB", size, (rng.randrange(256), rng.randrange(256), rng.randrange(256)))
    draw = ImageDraw.Draw(im)
    w, h = size
    for _ in range(25):
        x0, y0 = rng.randrange(w), rng.randrange(h)
        x1, y1 = x0 + rng.randrange(w // 3), y0 + rng.randrange(h // 3)
        color = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        draw.rectangle([x0, y0, x1, y1], fill=color)
    im.save(path, quality=quality)
    return path


class SentHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.file = self.dir / "sent.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_bildhash_unabhaengig_von_groesse(self) -> None:
        gross = motiv(self.dir / "gross.jpg", seed=1)
        with Image.open(gross) as im:
            im.resize((600, 400)).save(self.dir / "klein.jpg", quality=70)
        a = image_hash(gross)
        b = image_hash(self.dir / "klein.jpg")
        self.assertIsNotNone(a)
        self.assertLessEqual((a ^ b).bit_count(), 2)

    def test_verschiedene_motive_unterscheiden_sich(self) -> None:
        a = image_hash(motiv(self.dir / "a.jpg", seed=1))
        b = image_hash(motiv(self.dir / "b.jpg", seed=2))
        self.assertGreater((a ^ b).bit_count(), 10)

    def test_einfarbige_bilder_ohne_bildhash(self) -> None:
        path = self.dir / "schwarz.jpg"
        Image.new("RGB", (800, 600), (0, 0, 0)).save(path)
        self.assertIsNone(image_hash(path))

    def test_video_ohne_bildhash(self) -> None:
        path = self.dir / "clip.mp4"
        path.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        self.assertIsNone(image_hash(path))

    def test_gleich_aehnlich_neu(self) -> None:
        history = SentHistory(self.file)
        original = motiv(self.dir / "original.jpg", seed=3)
        history.mark_sent("rahmen", history.fingerprint(original), "original.jpg", 42)

        kopie = self.dir / "umbenannt.jpg"
        kopie.write_bytes(original.read_bytes())
        treffer = history.find("rahmen", history.fingerprint(kopie))
        self.assertTrue(treffer.exact)

        with Image.open(original) as im:
            im.resize((640, 427)).save(self.dir / "verkleinert.jpg", quality=75)
        treffer = history.find("rahmen", history.fingerprint(self.dir / "verkleinert.jpg"))
        self.assertIsNotNone(treffer)
        self.assertFalse(treffer.exact)
        self.assertEqual(treffer.name, "original.jpg")

        anderes = motiv(self.dir / "anderes.jpg", seed=4)
        self.assertIsNone(history.find("rahmen", history.fingerprint(anderes)))
        # Pro Rahmen getrennt.
        self.assertIsNone(history.find("anderer", history.fingerprint(kopie)))

    def test_wird_gespeichert_und_geladen(self) -> None:
        history = SentHistory(self.file)
        bild = motiv(self.dir / "bild.jpg", seed=5)
        fp = history.fingerprint(bild)
        history.mark_sent("rahmen", fp, "bild.jpg", 7)
        history.save()

        wieder = SentHistory(self.file)
        self.assertEqual(wieder.count("rahmen"), 1)
        self.assertTrue(wieder.find("rahmen", Fingerprint(fp.sha)).exact)

    def test_cache_erkennt_geaenderte_datei(self) -> None:
        history = SentHistory(self.file)
        bild = motiv(self.dir / "bild.jpg", seed=6)
        vorher = history.fingerprint(bild)
        motiv(bild, seed=7)
        nachher = history.fingerprint(bild)
        self.assertNotEqual(vorher.sha, nachher.sha)


if __name__ == "__main__":
    unittest.main()
