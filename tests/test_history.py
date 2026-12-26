"""Tests für das Sende-Protokoll (Datei- und Bild-Hash)."""

import json
import random
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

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

    def test_zwei_fenster_verlieren_nichts(self) -> None:
        eins = SentHistory(self.file)
        zwei = SentHistory(self.file)
        for i in range(100):
            eins.mark_sent("rahmen", Fingerprint(f"a{i}"), f"a{i}.jpg")
        eins.save()
        zwei.mark_sent("rahmen", Fingerprint("b"), "b.jpg")
        zwei.save()

        self.assertEqual(SentHistory(self.file).count("rahmen"), 101)
        self.assertEqual(zwei.count("rahmen"), 101)
        self.assertEqual(eins.count("rahmen"), 100)
        self.assertTrue(eins.reload())
        self.assertEqual(eins.count("rahmen"), 101)

    def test_gleichzeitiges_speichern(self) -> None:
        def schreiben(nummer: int) -> None:
            history = SentHistory(self.file)
            for i in range(5):
                history.mark_sent("rahmen", Fingerprint(f"{nummer}-{i}"), "x.jpg")
                history.save()

        threads = [threading.Thread(target=schreiben, args=(n,)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(SentHistory(self.file).count("rahmen"), 20)

    def test_beschaedigte_datei_wird_aufgehoben(self) -> None:
        kaputt = '{"version": 1, "frames": {"rahmen": {"abc'
        self.file.write_text(kaputt, encoding="utf-8")
        history = SentHistory(self.file)
        self.assertFalse(history.reload())
        history.mark_sent("rahmen", Fingerprint("neu"), "neu.jpg")
        history.save()

        self.assertEqual(SentHistory(self.file).count("rahmen"), 1)
        sicherung = list(self.dir.glob("sent.defekt-*.json"))
        self.assertEqual([p.read_text(encoding="utf-8") for p in sicherung], [kaputt])

    def test_nicht_lesbare_datei_wird_nicht_ueberschrieben(self) -> None:
        # Vorübergehend gesperrt (z. B. durch eine Datensicherung).
        alt = SentHistory(self.file)
        alt.mark_sent("rahmen", Fingerprint("alt"), "alt.jpg")
        alt.save()
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("gesperrt")):
            history = SentHistory(self.file)
            history.mark_sent("rahmen", Fingerprint("neu"), "neu.jpg")
            history.save()
        self.assertEqual(SentHistory(self.file).count("rahmen"), 1)
        history.save()  # wieder lesbar: beides ist da
        self.assertEqual(SentHistory(self.file).count("rahmen"), 2)

    def test_datei_im_bisherigen_format(self) -> None:
        self.file.write_text(json.dumps({
            "version": 1,
            "frames": {"0xabc": {"sha1": {"name": "a.jpg", "sent": "2026-11-12T10:00:00", "p": 5, "id": 7}}},
            "digests": {"c:\\a.jpg": [10, 20, "sha1", 5]},
        }), encoding="utf-8")
        history = SentHistory(self.file)
        self.assertEqual(history.find("0xabc", Fingerprint("sha1")).name, "a.jpg")
        self.assertFalse(history.find("0xabc", Fingerprint("andere", 5)).exact)

    def test_halbes_emoji_im_namen(self) -> None:
        history = SentHistory(self.file)
        history.mark_sent("rahmen", Fingerprint("a"), "Strand \ud83c.jpg")
        self.assertTrue(history.save())
        wieder = SentHistory(self.file)
        self.assertEqual(wieder.find("rahmen", Fingerprint("a")).name, "Strand \ud83c.jpg")

    def test_speicherfehler_wird_gemeldet_und_nachgeholt(self) -> None:
        history = SentHistory(self.file)
        history.mark_sent("rahmen", Fingerprint("a"), "a.jpg")
        for fehler in (OSError("voll"), RuntimeError("unerwartet")):
            with mock.patch("frameo_uploader.history.os.replace", side_effect=fehler):
                self.assertFalse(history.save())
        self.assertTrue(history.save())
        self.assertEqual(SentHistory(self.file).count("rahmen"), 1)

    def test_offene_fotos(self) -> None:
        history = SentHistory(self.file)
        fp = Fingerprint("a", 5)
        self.assertFalse(history.is_unsure("rahmen", fp))
        history.mark_unsure("rahmen", fp, "a.jpg")
        history.save()
        wieder = SentHistory(self.file)
        self.assertTrue(wieder.is_unsure("rahmen", fp))
        self.assertFalse(wieder.is_unsure("anderer", fp))
        self.assertIsNone(wieder.find("rahmen", fp))  # gilt nicht als gesendet
        wieder.mark_sent("rahmen", fp, "a.jpg", 7)
        wieder.save()
        # Die Bestätigung gilt auch für ein Fenster, das nur „offen“ kannte.
        history.reload()
        self.assertFalse(history.is_unsure("rahmen", fp))

    def test_cache_erkennt_geaenderte_datei(self) -> None:
        history = SentHistory(self.file)
        bild = motiv(self.dir / "bild.jpg", seed=6)
        vorher = history.fingerprint(bild)
        motiv(bild, seed=7)
        nachher = history.fingerprint(bild)
        self.assertNotEqual(vorher.sha, nachher.sha)


if __name__ == "__main__":
    unittest.main()
