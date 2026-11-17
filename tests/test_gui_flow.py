"""Durchlauf-Test der Oberfläche mit der nachgebildeten Engine.

Prüft Koppeln, Senden (inkl. Fortschritt) und Fehlerbehandlung, ohne dass ein
echter Bilderrahmen nötig ist.
"""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

FAKE = Path(__file__).resolve().parent / "bin" / "fake-engine.exe"


@unittest.skipUnless(FAKE.is_file(), "fake-engine.exe nicht gebaut")
class GuiFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        os.environ["FRAMEO_UPLOADER_ENGINE"] = str(FAKE)
        os.environ["FRAMEO_UPLOADER_CONFIG"] = str(self.dir / "config.json")
        os.environ["APPDATA"] = str(self.dir / "appdata")

        from frameo_uploader import gui

        gui.messagebox.showinfo = lambda *a, **k: None
        gui.messagebox.showwarning = lambda *a, **k: None
        gui.messagebox.showerror = lambda *a, **k: None
        gui.messagebox.askyesno = lambda *a, **k: True
        self.gui = gui
        self.app = gui.App()
        self.app.withdraw()
        self.pump(0.6)

    def tearDown(self) -> None:
        import gc

        try:
            self.app.destroy()
        except Exception:
            pass
        self.app = None  # type: ignore[assignment]
        gc.collect()
        self.tmp.cleanup()

    # -- Hilfen --------------------------------------------------------

    def pump(self, seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end:
            self.app.update()
            time.sleep(0.01)

    def wait_for(self, predicate, timeout: float = 15.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            self.app.update()
            if predicate():
                return True
            time.sleep(0.02)
        return False

    def photo(self, name: str, size=(900, 600)) -> Path:
        from PIL import Image

        path = self.dir / name
        Image.new("RGB", size, (80, 120, 160)).save(path, quality=90)
        return path

    # -- Tests ---------------------------------------------------------

    def test_start_ohne_kopplung(self) -> None:
        self.assertEqual(self.app.frame_var.get(), "")
        self.assertEqual(str(self.app.banner.winfo_manager()), "pack")

    def test_koppeln(self) -> None:
        self.app.code_var.set("12345678")
        self.app.name_var.set("Test-PC")
        self.app._start_pair()

        self.assertTrue(self.wait_for(lambda: not self.app.busy))
        self.assertTrue(self.wait_for(lambda: bool(self.app.frames)))
        self.assertEqual(self.app.frame_combo.get(), "Wohnzimmer")
        self.assertEqual(str(self.app.banner.winfo_manager()), "")

    def test_koppeln_falscher_code(self) -> None:
        self.app.code_var.set("00000000")
        self.app._start_pair()
        self.assertTrue(self.wait_for(lambda: not self.app.busy))
        log = self.app.log.get("1.0", "end")
        self.assertIn("nicht angenommen", log)

    def test_senden(self) -> None:
        self.app.code_var.set("12345678")
        self.app._start_pair()
        self.assertTrue(self.wait_for(lambda: not self.app.busy and bool(self.app.frames)))

        files = [self.photo(f"foto{i}.jpg") for i in range(3)]
        self.app._add_paths(files)
        self.assertEqual(len(self.app.files), 3)

        self.app._start_send()
        self.assertTrue(self.wait_for(lambda: not self.app.busy, timeout=30))

        log = self.app.log.get("1.0", "end")
        self.assertEqual(log.count("Sent foto"), 3)
        self.assertEqual(float(self.app.progress.cget("value")), 3)
        self.assertIn("erfolgreich", self.app.status.cget("text"))

    def test_ordner_abgleichen(self) -> None:
        from PIL import Image
        from test_history import motiv

        self.app.code_var.set("12345678")
        self.app._start_pair()
        self.assertTrue(self.wait_for(lambda: not self.app.busy and bool(self.app.frames)))
        self.assertTrue(self.wait_for(lambda: not any(t.is_alive() for t in self.app._workers)))

        ordner = self.dir / "urlaub"
        ordner.mkdir()
        alt = [motiv(ordner / f"alt{i}.jpg", seed=i) for i in range(3)]
        self.app._add_paths(alt)
        self.app._start_send()
        self.assertTrue(self.wait_for(lambda: not self.app.busy, timeout=30))
        self.assertIn("erfolgreich", self.app.status.cget("text"))
        self.app._clear_files()

        # Neu im Ordner: ein neues Motiv, eine Kopie und eine verkleinerte Fassung.
        motiv(ordner / "neu.jpg", seed=99)
        (ordner / "kopie.jpg").write_bytes(alt[0].read_bytes())
        with Image.open(alt[1]) as im:
            im.resize((600, 400)).save(ordner / "klein.jpg", quality=70)

        self.gui.filedialog.askdirectory = lambda *a, **k: str(ordner)
        self.app._sync_folder()
        self.assertTrue(self.wait_for(lambda: not self.app.busy, timeout=30))
        self.assertEqual([f.name for f in self.app.files], ["neu.jpg"])
        log = self.app.log.get("1.0", "end")
        self.assertIn("ähnlich", log)
        self.assertIn("1 neu", log)

    def test_abgleich_ohne_protokoll_alles_merken(self) -> None:
        from test_history import motiv

        self.app.code_var.set("12345678")
        self.app._start_pair()
        self.assertTrue(self.wait_for(lambda: not self.app.busy and bool(self.app.frames)))
        self.assertTrue(self.wait_for(lambda: not any(t.is_alive() for t in self.app._workers)))

        ordner = self.dir / "alt"
        ordner.mkdir()
        for i in range(4):
            motiv(ordner / f"b{i}.jpg", seed=10 + i)
        self.gui.filedialog.askdirectory = lambda *a, **k: str(ordner)
        # „Ja“: Bilder sind schon auf dem Rahmen.
        self.gui.messagebox.askyesnocancel = lambda *a, **k: True
        self.app._sync_folder()
        self.assertTrue(self.wait_for(lambda: not self.app.busy, timeout=30))
        self.assertEqual(self.app.files, [])

        # Zweiter Abgleich findet nur das neue Bild.
        motiv(ordner / "neu.jpg", seed=50)
        self.app._sync_folder()
        self.assertTrue(self.wait_for(lambda: not self.app.busy, timeout=30))
        self.assertEqual([f.name for f in self.app.files], ["neu.jpg"])

    def test_videos_werden_nicht_gesendet(self) -> None:
        self.app.code_var.set("12345678")
        self.app._start_pair()
        self.assertTrue(self.wait_for(lambda: not self.app.busy and bool(self.app.frames)))

        clip = self.dir / "clip.mp4"
        clip.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        self.app._add_paths([self.photo("foto.jpg"), clip])
        self.assertEqual(len(self.app.files), 2)
        self.app._start_send()
        self.assertTrue(self.wait_for(lambda: not self.app.busy, timeout=30))

        log = self.app.log.get("1.0", "end")
        self.assertIn("1 Video(s) übersprungen", log)
        self.assertEqual(log.count("Sent "), 1)
        self.assertNotIn("Sent clip.mp4", log)

    def test_senden_ohne_rahmen(self) -> None:
        self.app._add_paths([self.photo("eins.jpg")])
        self.app._start_send()
        self.pump(0.2)
        # Kein Rahmen: es wird nichts gesendet und nicht blockiert.
        self.assertFalse(self.app.busy)
        self.assertEqual(self.app.notebook.index("current"), 1)

    def test_fremde_dateien_werden_abgelehnt(self) -> None:
        doc = self.dir / "vertrag.pdf"
        doc.write_bytes(b"%PDF-1.7")
        exe = self.dir / "setup.exe"
        exe.write_bytes(b"MZ")
        self.app._add_paths([doc, exe, self.photo("ok.jpg")])
        self.assertEqual([f.name for f in self.app.files], ["ok.jpg"])
        self.assertIn("vertrag.pdf", self.app.log.get("1.0", "end"))

    def test_waehrend_senden_gesperrt_und_abbruch(self) -> None:
        self.app.code_var.set("12345678")
        self.app._start_pair()
        self.assertTrue(self.wait_for(lambda: not self.app.busy and bool(self.app.frames)))
        self.assertTrue(self.wait_for(lambda: not any(t.is_alive() for t in self.app._workers)))

        # 40 Dateien × 80 ms in der Fake-Engine: genug Zeit zum Abbrechen.
        self.app._add_paths([self.photo(f"s{i}.jpg", size=(200, 150)) for i in range(40)])
        self.app._start_send()
        self.assertTrue(self.app.busy)

        # Alles Konkurrierende ist gesperrt und startet keinen Engine-Aufruf.
        for widget in (self.app.test_btn, self.app.forget_btn, self.app.refresh_btn,
                       self.app.pair_btn, self.app.usb_copy_btn):
            self.assertEqual(str(widget.cget("state")), "disabled")
        self.assertEqual(str(self.app.frame_combo.cget("state")), "disabled")
        self.assertEqual(str(self.app.cancel_btn.cget("state")), "normal")
        workers_before = len([t for t in self.app._workers if t.is_alive()])
        self.app._test_connection()
        self.app._refresh_frames()
        self.app._forget_frame()
        self.app._usb_copy()
        self.assertEqual(len([t for t in self.app._workers if t.is_alive()]), workers_before)

        self.pump(0.4)
        self.app._cancel()
        self.assertTrue(self.wait_for(lambda: not self.app.busy, timeout=10))
        self.assertIn("Abgebrochen", self.app.log.get("1.0", "end"))
        self.assertEqual(str(self.app.test_btn.cget("state")), "normal")

        # Ein früherer Abbruch blockiert spätere Vorgänge nicht.
        self.app._clear_files()
        self.app._add_paths([self.photo("danach.jpg")])
        self.app._start_send()
        self.assertTrue(self.wait_for(lambda: not self.app.busy, timeout=30))
        self.assertIn("erfolgreich", self.app.status.cget("text"))

    def test_optimierung_verkleinert(self) -> None:
        self.app.code_var.set("12345678")
        self.app._start_pair()
        self.assertTrue(self.wait_for(lambda: not self.app.busy and bool(self.app.frames)))

        big = self.photo("riesig.jpg", size=(3000, 2000))
        self.app._add_paths([big])
        self.app.max_side_var.set("1280")
        self.app._start_send()
        self.assertTrue(self.wait_for(lambda: not self.app.busy, timeout=30))

        log = self.app.log.get("1.0", "end")
        self.assertIn("verkleinert", log)
        self.assertIn("1280", log)


if __name__ == "__main__":
    unittest.main()
