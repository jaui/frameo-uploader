"""Tests für den Kabel-Modus (Kopieren in DCIM).

Das PowerShell-Skript arbeitet über das Windows-Shell-Objekt; das akzeptiert
statt eines MTP-Geräts auch einen gewöhnlichen Ordner. So lässt sich der
Kopiervorgang ohne Bilderrahmen prüfen. Was vom Gerät oder von den
Explorer-Einstellungen abhängt, läuft gegen ``shell_attrappe.ps1``.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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

    def test_unbestaetigte_datei_zaehlt_nicht_als_kopiert(self) -> None:
        output = "UNSURE\t0\tclip.mp4\nCOPIED\t1\tfoto.jpg"
        files = [Path("clip.mp4"), Path("foto.jpg")]
        self.assertEqual(usbdcim._parse_copy_output(output, files), files[1:])


class WartezeitTests(unittest.TestCase):
    def test_wartezeit_richtet_sich_nach_der_datenmenge(self) -> None:
        # 5 × 600 MB brauchen bei 8 MB/s über 6 Minuten.
        idle, total = usbdcim._wait_times([600 * 1024 * 1024] * 5)
        self.assertGreater(total, 5 * 600 / 8)
        self.assertGreater(idle, 600 / 8 + 60)
        self.assertGreaterEqual(total, idle)
        self.assertEqual(usbdcim._wait_times([1])[0], 180)

    def test_zeitueberschreitung_auf_deutsch(self) -> None:
        def haengt(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

        with mock.patch.object(usbdcim.subprocess, "run", haengt):
            with self.assertRaises(RuntimeError) as ctx:
                usbdcim._run_script("copy-to-dcim.ps1", [])
        self.assertIn("Zeitüberschreitung", str(ctx.exception))


def attrappe(skript: str, *args: str) -> str:
    """Führt ein Skript aus assets/ mit nachgebildeter Shell aus (PowerShell 5.1)."""
    completed = subprocess.run(
        [
            usbdcim._powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(Path(__file__).with_name("shell_attrappe.ps1")),
            "-Skript", str(usbdcim.asset_path(skript)), *args,
        ],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        timeout=60, creationflags=usbdcim.CREATE_NO_WINDOW,
    )
    return usbdcim._decode(completed.stdout).strip()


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

    def _mit_attrappe(self, files: list[Path], *args: str) -> list[list[str]]:
        """Lässt copy-to-dcim.ps1 gegen die Shell-Attrappe laufen und gibt die
        Ausgabezeilen (an Tabulatoren zerlegt) zurück."""
        liste = self.dir / "liste.txt"
        liste.write_text("\n".join(str(f) for f in files), encoding="utf-8")
        output = attrappe(
            "copy-to-dcim.ps1", "-DcimPath", str(self.dcim), "-ListFile", str(liste), *args
        )
        return [line.split("\t") for line in output.splitlines()]

    def test_ausgeblendete_dateiendungen(self) -> None:
        # Windows-Vorgabe: der Anzeigename im Zielordner hat keine Endung.
        for schalter in (["-OhneEndung"], ["-OhneEndung", "-OhneDateiname"]):
            with self.subTest(schalter):
                for alt in self.dcim.iterdir():
                    alt.unlink()
                (self.dcim / "IMG_0001.jpg").write_text("alt", encoding="utf-8")
                files = [self._file("neu/IMG_0001.jpg", "neu"), self._file("neu/IMG_0002.jpg", "zwei")]

                lines = self._mit_attrappe(files, *schalter, "-WaitSeconds", "3")

                self.assertEqual(
                    [line for line in lines if line[0] == "COPIED"],
                    [["COPIED", "0", "IMG_0001_2.jpg"], ["COPIED", "1", "IMG_0002.jpg"]],
                )
                self.assertEqual((self.dcim / "IMG_0001.jpg").read_text(encoding="utf-8"), "alt")

    def test_wartet_bis_datei_vollstaendig_ist(self) -> None:
        # Der Eintrag ist sofort sichtbar, die Daten kommen erst später an.
        file = self._file("clip.mp4", "x" * 5000)
        lines = self._mit_attrappe([file], "-Modus", "langsam", "-Sekunden", "1.5")
        self.assertIn(["COPIED", "0", "clip.mp4"], lines)
        self.assertEqual((self.dcim / "clip.mp4").stat().st_size, 5000)

    def test_unvollstaendige_datei_gilt_nicht_als_kopiert(self) -> None:
        file = self._file("clip.mp4", "x" * 5000)
        lines = self._mit_attrappe([file], "-Modus", "stockt", "-WaitSeconds", "2")
        self.assertIn(["UNSURE", "0", "clip.mp4"], lines)
        self.assertNotIn("COPIED", [line[0] for line in lines])

    def test_wartet_weiter_solange_dateien_ankommen(self) -> None:
        # Zusammen dauert es länger als WaitSeconds, aber es geht stetig voran.
        files = [self._file(f"clip{i}.mp4", "x" * (5000 + i)) for i in range(4)]
        lines = self._mit_attrappe(files, "-Modus", "langsam", "-Sekunden", "1.5", "-WaitSeconds", "4")
        self.assertEqual([line[1] for line in lines if line[0] == "COPIED"], ["0", "1", "2", "3"])


@unittest.skipUnless(os.name == "nt" and usbdcim._powershell(), "nur unter Windows mit PowerShell")
class FindTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _suche(self, *geraete: dict) -> list[usbdcim.UsbDevice]:
        baum = self.dir / "baum.json"
        baum.write_text(json.dumps(list(geraete)), encoding="utf-8")
        output = attrappe("find-frame-device.ps1", "-Baum", str(baum))
        with mock.patch.object(usbdcim, "_run_script", lambda *a, **k: (0, output)):
            return usbdcim.find_devices()

    @staticmethod
    def _ordner(name: str, path: str, *children: dict) -> dict:
        return {"name": name, "path": path, "folder": True, "children": list(children)}

    def test_dcim_unter_dem_geraetespeicher(self) -> None:
        intern = self._ordner("Interner Speicher", "::r\\s1", self._ordner("Musik", "::r\\s1\\m"),
                              self._ordner("DCIM", "::r\\s1\\d"))
        karte = self._ordner("SD-Karte", "::r\\s2", self._ordner("dcim", "::r\\s2\\d"))
        found = self._suche(
            self._ordner("Lokaler Datenträger", "C:\\"),
            self._ordner("Rahmen", "::r", intern, karte),
        )
        self.assertEqual(
            [(d.name, d.dcim_path) for d in found],
            [("Rahmen – Interner Speicher", "::r\\s1\\d"), ("Rahmen – SD-Karte", "::r\\s2\\d")],
        )

    def test_dcim_direkt_am_geraet(self) -> None:
        found = self._suche(self._ordner("Kamera", "::k", self._ordner("DCIM", "::k\\d")))
        self.assertEqual([(d.name, d.dcim_path) for d in found], [("Kamera", "::k\\d")])

    def test_geraet_ohne_dcim(self) -> None:
        found = self._suche(self._ordner("Rahmen", "::r", self._ordner("Speicher", "::r\\s")))
        self.assertEqual([(d.name, d.has_dcim) for d in found], [("Rahmen", False)])


if __name__ == "__main__":
    unittest.main()
