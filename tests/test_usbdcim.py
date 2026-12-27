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
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from frameo_uploader import usbdcim  # noqa: E402


def ausgewertet(output: str, files: list[Path]) -> list[Path]:
    progress = usbdcim.CopyProgress()
    for line in output.splitlines():
        progress.feed(line)
    return [files[index] for index in progress.copied]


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
        self.assertEqual(ausgewertet(output, files), files[:2])

    def test_fehler_wird_gemeldet(self) -> None:
        with self.assertRaises(RuntimeError) as ctx:
            ausgewertet("ERROR\tDCIM-Ordner am Gerät nicht gefunden.", [])
        self.assertIn("DCIM", str(ctx.exception))

    def test_unbestaetigte_datei_zaehlt_nicht_als_kopiert(self) -> None:
        output = "UNSURE\t0\tclip.mp4\nCOPIED\t1\tfoto.jpg"
        files = [Path("clip.mp4"), Path("foto.jpg")]
        self.assertEqual(ausgewertet(output, files), files[1:])

    def test_gesehene_datei_ist_bis_zur_bestaetigung_unsicher(self) -> None:
        progress = usbdcim.CopyProgress()
        for line in ("SEEN\t0\ta.jpg", "SEEN\t1\tb.jpg", "COPIED\t0\ta.jpg", "WAIT\t1\t5", "QUEUED\t2\tc.jpg"):
            progress.feed(line)
        self.assertEqual((progress.copied, progress.unsure), ([0], [1]))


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

    def test_geraet_ohne_groessenangabe(self) -> None:
        # Ob die Datei vollständig ist, lässt sich nicht sagen: nie „kopiert“
        # melden, aber auch nicht die ganze Frist abwarten.
        files = [self._file("a.jpg", "x" * 50), self._file("b.jpg", "x" * 60)]
        start = time.monotonic()
        lines = self._mit_attrappe(files, "-OhneGroesse", "-WaitSeconds", "40", "-SettleSeconds", "2")
        self.assertLess(time.monotonic() - start, 25)
        self.assertEqual(
            [line for line in lines if line[0] in ("COPIED", "UNSURE", "FAILED")],
            [["UNSURE", "0", "a.jpg"], ["UNSURE", "1", "b.jpg"]],
        )

    def test_gibt_frueh_auf_wenn_nichts_mehr_laeuft(self) -> None:
        # Übergeben ist übergeben: auch ohne sichtbares Ziel nie „nicht kopiert“.
        for modus in ("stockt", "nichts"):
            with self.subTest(modus):
                file = self._file(f"{modus}.mp4", "x" * 5000)
                start = time.monotonic()
                lines = self._mit_attrappe(
                    [file], "-Modus", modus, "-WaitSeconds", "40", "-SettleSeconds", "2"
                )
                self.assertLess(time.monotonic() - start, 25)
                self.assertEqual(lines[-1], ["UNSURE", "0", file.name])

    def test_solange_die_quelle_gelesen_wird_gilt_nichts_als_fertig(self) -> None:
        # Auch dann nicht, wenn das Gerät schon die volle Größe nennt.
        for modus in ("haengt", "vorab"):
            with self.subTest(modus):
                file = self._file(f"{modus}.mp4", "x" * 5000)
                start = time.monotonic()
                lines = self._mit_attrappe(
                    [file], "-Modus", modus, "-WaitSeconds", "7", "-SettleSeconds", "1"
                )
                self.assertGreater(time.monotonic() - start, 7)
                self.assertEqual(lines[-1], ["UNSURE", "0", file.name])
                self.assertIn(["WAIT", "1", "5"], lines)
                self.assertNotIn("COPIED", [line[0] for line in lines])

    def test_von_anderem_programm_geoeffnete_quelle(self) -> None:
        file = self._file("offen.jpg", "x" * 500)
        with open(file, "rb"):  # hindert die Prüfung, ob die Shell fertig ist
            lines = self._mit_attrappe([file], "-WaitSeconds", "10")
        self.assertIn(["COPIED", "0", "offen.jpg"], lines)
        self.assertNotIn("RENAMED", [line[0] for line in lines])

    @staticmethod
    def _stand(lines: list[list[str]]) -> dict[str, str]:
        """Letzte Meldung je Datei."""
        return {line[1]: line[0] for line in lines if line[0] not in ("WAIT", "ABFRAGEN")}

    def test_kabel_gezogen_verliert_keine_fertige_datei(self) -> None:
        # 0 bis 2 kommen an, bei 3 ist das Gerät weg, 4 und 5 gehen nie hinaus.
        files = [self._file(f"{i}.jpg", "x" * (100 + i)) for i in range(6)]
        lines = self._mit_attrappe(files, "-Modus", "abgezogen", "-Sekunden", "0.6", "-SettleSeconds", "1")
        self.assertEqual(
            self._stand(lines),
            {"0": "COPIED", "1": "UNSURE", "2": "UNSURE", "3": "UNSURE", "4": "FAILED", "5": "FAILED"},
        )
        self.assertNotIn(["QUEUED", "4", "4.jpg"], lines)

    def test_fehler_mitten_in_der_uebergabe_ist_unsicher(self) -> None:
        files = [self._file("a.jpg", "x" * 100), self._file("b.jpg", "x" * 100)]
        lines = self._mit_attrappe(files, "-Modus", "wirft", "-SettleSeconds", "1")
        self.assertEqual(self._stand(lines), {"0": "UNSURE", "1": "UNSURE"})

    def test_voller_ordner_wird_selten_abgefragt(self) -> None:
        # Jeder Blick in den Ordner dauert so lange wie eine Kopie.
        files = [self._file(f"{i:02d}.jpg", "x" * 100) for i in range(24)]
        lines = self._mit_attrappe(files, "-Modus", "voll", "-Sekunden", "0.5")
        self.assertEqual(set(self._stand(lines).values()), {"COPIED"})
        # Bestand am Anfang, 2 während der Übergaben, 3 am Ende.
        self.assertLessEqual(int(lines[-1][1]), 7)

    def test_abbruch_bestaetigt_fertige_dateien(self) -> None:
        # Echte Windows-Shell, lokaler Ordner.
        files = [self._file(f"{i}.mp4", str(i) * 20_000_000) for i in range(6)]
        progress = usbdcim.CopyProgress()
        gesehen: list[str] = []
        try:
            usbdcim.copy_files(
                str(self.dcim), files, on_line=gesehen.append, progress=progress,
                stop=lambda: sum(line.startswith("QUEUED") for line in gesehen) >= 3,
            )
        except usbdcim.Cancelled:
            pass
        fertig = [i for i, f in enumerate(files)
                  if (self.dcim / f.name).exists() and (self.dcim / f.name).stat().st_size == f.stat().st_size]
        self.assertGreaterEqual(len(fertig), 2)
        self.assertEqual((progress.copied, progress.unsure), (fertig, []))

    def test_versteckte_datei_wird_nicht_ueberschrieben(self) -> None:
        alt = self.dcim / "a.jpg"
        alt.write_text("alt", encoding="utf-8")
        subprocess.run(["attrib", "+h", str(alt)], check=True, creationflags=usbdcim.CREATE_NO_WINDOW)
        neu = self._file("a.jpg", "neu")
        self.assertEqual(usbdcim.copy_files(str(self.dcim), [neu]), [neu])
        self.assertEqual(alt.read_text(encoding="utf-8"), "alt")
        self.assertEqual((self.dcim / "a_2.jpg").read_text(encoding="utf-8"), "neu")

    def _kopie_mit_attrappe(self, modus: str, files: list[Path], **kwargs) -> usbdcim.CopyProgress:
        """copy_files mit nachgebildeter Shell; das Ergebnis steht auch nach
        einer Ausnahme in ``self.progress``."""
        self.progress = usbdcim.CopyProgress()
        original = usbdcim._script_command

        def command(script, args):
            cmd = original(script, args)
            cmd[cmd.index("-File") + 1] = str(Path(__file__).with_name("shell_attrappe.ps1"))
            return cmd + ["-Skript", str(usbdcim.asset_path(script)), "-Modus", modus]

        with mock.patch.object(usbdcim, "_script_command", command):
            usbdcim.copy_files(str(self.dcim), files, progress=self.progress, **kwargs)
        return self.progress

    def test_abbruch_beendet_die_kopie_und_laesst_die_quelle_in_ruhe(self) -> None:
        files = [self._file("a.mp4", "a" * 5000), self._file("b.mp4", "b" * 5000)]
        (self.dcim / "b.mp4").write_text("alt", encoding="utf-8")  # b wird umbenannt bereitgestellt
        gesehen: list[str] = []
        temp = self.dir / "temp"
        temp.mkdir()
        start = time.monotonic()
        with mock.patch.object(tempfile, "tempdir", str(temp)):
            with self.assertRaises(usbdcim.Cancelled):
                self._kopie_mit_attrappe(
                    "haengt", files, on_line=gesehen.append,
                    stop=lambda: any(line.startswith("SEEN\t1") for line in gesehen),
                )
        self.assertLess(time.monotonic() - start, 20)  # Frist wären 180 s
        self.assertEqual((self.progress.copied, self.progress.unsure), ([], [0, 1]))
        self.assertEqual([f.read_text(encoding="utf-8")[:1] for f in files], ["a", "b"])
        self.assertEqual((self.dcim / "b.mp4").read_text(encoding="utf-8"), "alt")
        self.assertEqual(list(temp.iterdir()), [])

    def test_haengendes_skript_wird_nach_abbruch_beendet(self) -> None:
        file = self._file("a.mp4", "a" * 5000)
        script = self.dir / "haengt.ps1"
        script.write_text("Write-Output \"SEEN`t0`ta.mp4\"; Start-Sleep 60", encoding="utf-8")
        progress = usbdcim.CopyProgress()
        start = time.monotonic()
        with mock.patch.object(usbdcim, "asset_path", return_value=script), \
                mock.patch.object(usbdcim, "_STOP_SECONDS", 1.0):
            with self.assertRaises(usbdcim.Cancelled):
                usbdcim.copy_files("x", [file], stop=lambda: bool(progress.unsure), progress=progress)
        self.assertLess(time.monotonic() - start, 15)
        self.assertEqual(progress.unsure, [0])

    def test_beendetes_skript_laesst_offene_dateien_unsicher(self) -> None:
        # Die Shell hat a und b bekommen, gemeldet wurde nur ein Fehler bei b.
        files = [self._file(name, "x") for name in ("a.jpg", "b.jpg", "c.jpg")]
        script = self.dir / "haengt.ps1"
        script.write_text(
            "Write-Output \"QUEUED`t0`ta.jpg\"; Write-Output \"QUEUED`t1`tb.jpg\"; "
            "Write-Output \"FAILED`t1`tb.jpg\"; Start-Sleep 60", encoding="utf-8",
        )
        progress, zeilen = usbdcim.CopyProgress(), []
        with mock.patch.object(usbdcim, "asset_path", return_value=script), \
                mock.patch.object(usbdcim, "_STOP_SECONDS", 1.0):
            with self.assertRaises(usbdcim.Cancelled):
                usbdcim.copy_files(
                    "x", files, on_line=zeilen.append, stop=lambda: len(zeilen) == 3, progress=progress
                )
        self.assertEqual((progress.copied, progress.unsure), ([], [0]))

    def test_gelesene_quelle_ohne_sichtbares_ziel_ist_unsicher(self) -> None:
        file = self._file("a.mp4", "a" * 5000)
        lines = self._mit_attrappe([file], "-Modus", "unsichtbar", "-WaitSeconds", "2")
        self.assertEqual(lines[-1], ["UNSURE", "0", "a.mp4"])

    def test_zeitueberschreitung_beim_kopieren(self) -> None:
        file = self._file("a.mp4", "a" * 5000)
        script = self.dir / "haengt.ps1"
        script.write_text("Write-Output \"COPIED`t0`ta.mp4\"; Start-Sleep 60", encoding="utf-8")
        progress = usbdcim.CopyProgress()
        with mock.patch.object(usbdcim, "asset_path", return_value=script), \
                mock.patch.object(usbdcim, "_wait_times", return_value=(1, -115)):
            with self.assertRaises(RuntimeError) as ctx:
                usbdcim.copy_files("x", [file], progress=progress)
        self.assertIn("Zeitüberschreitung", str(ctx.exception))
        self.assertEqual(progress.copied, [0])

    def test_abgestuerztes_skript_gilt_nicht_als_erfolg(self) -> None:
        script = self.dir / "kaputt.ps1"
        script.write_text("throw 'Absicht'", encoding="utf-8")
        with mock.patch.object(usbdcim, "asset_path", return_value=script):
            with self.assertRaises(RuntimeError):
                usbdcim.copy_files("x", [self._file("a.jpg", "x")])

    def test_ungewoehnliche_namen_halten_den_rest_nicht_auf(self) -> None:
        halb = self._file("halb \ud83c.jpg", "x")
        ganz = self._file("Emoji 🎄 [1] 'x' $a.jpg", "y")
        self.assertEqual(usbdcim.copy_files(str(self.dcim), [halb, ganz]), [ganz])
        self.assertEqual([p.name for p in self.dcim.iterdir()], [ganz.name])

    def test_gesperrte_datei_haelt_den_rest_nicht_auf(self) -> None:
        import msvcrt

        gesperrt, ok = self._file("gesperrt.jpg", "x" * 10), self._file("ok.jpg", "y")
        with open(gesperrt, "r+b") as handle:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 10)
            try:
                self.assertEqual(usbdcim.copy_files(str(self.dcim), [gesperrt, ok]), [ok])
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 10)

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

    def test_unlesbarer_speicher_verdeckt_die_uebrigen_nicht(self) -> None:
        intern = self._ordner("Interner Speicher", "::r\\s1", self._ordner("DCIM", "::r\\s1\\d"))
        karte = dict(self._ordner("SD-Karte", "::r\\s2"), defekt=True)
        for speicher in ((intern, karte), (karte, intern)):
            found = self._suche(self._ordner("Rahmen", "::r", *speicher))
            self.assertEqual(
                [(d.name, d.dcim_path) for d in found], [("Rahmen – Interner Speicher", "::r\\s1\\d")]
            )
        found = self._suche(self._ordner("Rahmen", "::r", karte))
        self.assertEqual([(d.name, d.has_dcim) for d in found], [("Rahmen", False)])

    def test_geraet_ohne_dcim(self) -> None:
        found = self._suche(self._ordner("Rahmen", "::r", self._ordner("Speicher", "::r\\s")))
        self.assertEqual([(d.name, d.has_dcim) for d in found], [("Rahmen", False)])


if __name__ == "__main__":
    unittest.main()
