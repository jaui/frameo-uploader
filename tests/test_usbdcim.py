"""Tests für den Kabel-Modus (Kopieren in DCIM).

Das PowerShell-Skript arbeitet über das Windows-Shell-Objekt; das akzeptiert
statt eines MTP-Geräts auch einen gewöhnlichen Ordner. So lässt sich der
Kopiervorgang ohne Bilderrahmen prüfen.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from frameo_uploader import usbdcim  # noqa: E402


class ParseTests(unittest.TestCase):
    def test_zuordnung_ueber_index(self) -> None:
        files = [Path(r"C:\a\IMG_1.jpg"), Path(r"C:\b\IMG_1.jpg"), Path(r"C:\c\x.jpg")]
        output = "\n".join([
            "RENAMED\t1\tIMG_1_2.jpg",
            "QUEUED\t0\tIMG_1.jpg",
            "QUEUED\t1\tIMG_1_2.jpg",
            "COPIED\t0\tIMG_1.jpg",
            "COPIED\t1\tIMG_1_2.jpg",
            "FAILED\t2\tx.jpg",
        ])
        seen: list[str] = []
        copied = usbdcim._parse_copy_output(output, files, seen.append)
        self.assertEqual(copied, files[:2])
        self.assertEqual(len(seen), 6)

    def test_fehler_wird_gemeldet(self) -> None:
        with self.assertRaises(RuntimeError) as ctx:
            usbdcim._parse_copy_output("ERROR\tDCIM-Ordner am Gerät nicht gefunden.", [])
        self.assertIn("DCIM", str(ctx.exception))


@unittest.skipUnless(os.name == "nt" and usbdcim._powershell(), "nur unter Windows mit PowerShell")
class CopyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.dcim = self.dir / "DCIM"
        self.dcim.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _file(self, rel: str, content: str) -> Path:
        path = self.dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def test_mehrere_dateien_ohne_ueberschreiben(self) -> None:
        (self.dcim / "IMG_0001.jpg").write_text("alt", encoding="utf-8")
        files = [
            self._file("a,b/IMG_0001.jpg", "neu1"),  # Komma im Pfad
            self._file("c/IMG_0001.jpg", "neu2"),    # gleicher Name im Durchgang
            self._file("c/Ölbild.jpg", "neu3"),      # Umlaut
        ]

        copied = usbdcim.copy_files(str(self.dcim), files)

        self.assertEqual(copied, files)
        contents = {p.name: p.read_text(encoding="utf-8") for p in self.dcim.iterdir()}
        self.assertEqual(
            contents,
            {
                "IMG_0001.jpg": "alt",
                "IMG_0001_2.jpg": "neu1",
                "IMG_0001_3.jpg": "neu2",
                "Ölbild.jpg": "neu3",
            },
        )

    def test_fehlende_datei(self) -> None:
        ok = self._file("da.jpg", "x")
        copied = usbdcim.copy_files(str(self.dcim), [self.dir / "fehlt.jpg", ok])
        self.assertEqual(copied, [ok])
        self.assertEqual([p.name for p in self.dcim.iterdir()], ["da.jpg"])

    def test_ziel_fehlt(self) -> None:
        with self.assertRaises(RuntimeError):
            usbdcim.copy_files(str(self.dir / "gibtsnicht"), [self._file("x.jpg", "x")])


if __name__ == "__main__":
    unittest.main()
