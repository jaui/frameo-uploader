"""Durchlauf-Test der Oberfläche mit der nachgebildeten Engine.

Prüft Koppeln, Senden (inkl. Fortschritt) und Fehlerbehandlung, ohne dass ein
echter Bilderrahmen nötig ist.
"""

import os
import sys
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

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
        color = tuple(zlib.crc32(name.encode()).to_bytes(4, "big")[:3])  # je Name ein anderes Bild
        Image.new("RGB", size, color).save(path, quality=90)
        return path

    def koppeln(self) -> None:
        self.app.code_var.set("12345678")
        self.app._start_pair()
        self.assertTrue(self.wait_for(lambda: not self.app.busy and bool(self.app.frames)))
        self.ruhe()

    def ruhe(self) -> None:
        """Wartet, bis keine Abfrage im Hintergrund mehr läuft."""
        self.assertTrue(self.wait_for(lambda: not any(t.is_alive() for t in self.app._workers)))
        self.pump(0.2)

    def senden(self) -> str:
        """Drückt „Fotos senden“ und gibt nur die neuen Protokollzeilen zurück."""
        vorher = len(self.app.log.get("1.0", "end"))
        self.app._start_send()
        self.assertTrue(self.wait_for(lambda: not self.app.busy, timeout=30))
        self.pump(0.2)
        return self.app.log.get("1.0", "end")[vorher - 1:]

    def dateinamen(self) -> list[str]:
        return [f.name for f in self.app.files]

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
        self.assertEqual(log.count("Sent "), 3)
        self.assertEqual(float(self.app.progress.cget("value")), 3)
        self.assertIn("erfolgreich", self.app.status.cget("text"))

    def test_erneutes_senden_schickt_nur_den_rest(self) -> None:
        self.koppeln()
        getrennt = self.photo("getrennt.jpg")
        self.app._add_paths([self.photo("a.jpg"), self.photo("b.jpg"), getrennt, self.photo("c.jpg")])
        meldungen: list[str] = []
        self.gui.messagebox.showerror = lambda _title, text, **k: meldungen.append(text)

        log = self.senden()
        self.assertEqual(log.count("Sent "), 2)
        self.assertEqual(self.dateinamen(), ["getrennt.jpg", "c.jpg"])
        self.assertIn("2 Datei(en) sind schon auf dem Rahmen", meldungen[0])

        self.app.files.remove(getrennt)
        log = self.senden()
        self.assertEqual(log.count("Sent "), 1)
        self.assertEqual(self.dateinamen(), [])

    def test_unbrauchbare_dateien_halten_den_rest_nicht_auf(self) -> None:
        self.koppeln()
        leer = self.dir / "leer.jpg"
        leer.write_bytes(b"")
        meldungen: list[str] = []
        self.gui.messagebox.showwarning = lambda _title, text, **k: meldungen.append(text)
        self.app._add_paths([self.photo("a.jpg"), leer, self.photo("abgelehnt.jpg"), self.photo("b.jpg")])

        log = self.senden()
        self.assertEqual(log.count("Sent "), 2)
        self.assertEqual(self.dateinamen(), ["leer.jpg", "abgelehnt.jpg"])
        self.assertIn("leer.jpg: Datei ist leer", meldungen[0])
        self.assertIn("abgelehnt.jpg: Der Rahmen hat das Foto abgelehnt", meldungen[0])
        # Das Protokoll ordnet die Bestätigungen trotz Lücken richtig zu.
        eintraege = self.app.history._frames["0xabc123"].values()
        self.assertEqual(sorted(e["name"] for e in eintraege), ["a.jpg", "b.jpg"])

    def test_nicht_bereinigte_fotos_nur_nach_rueckfrage(self) -> None:
        self.koppeln()
        kaputt = self.dir / "kaputt.jpg"
        kaputt.write_bytes(self.photo("ganz.jpg").read_bytes()[:900])
        fragen: list[str] = []
        antwort = False

        def fragen_stub(_title, text, **k) -> bool:
            fragen.append(text)
            return antwort

        self.gui.messagebox.askyesno = fragen_stub
        self.app._add_paths([kaputt, self.photo("a.jpg")])
        log = self.senden()
        self.assertIn("kaputt.jpg", fragen[0])
        self.assertEqual(log.count("Sent "), 1)
        self.assertEqual(self.dateinamen(), ["kaputt.jpg"])

        antwort = True
        log = self.senden()
        self.assertEqual(log.count("Sent "), 1)
        self.assertEqual(self.dateinamen(), [])

    def test_usb_kopie_nur_mit_rueckfrage_unbereinigt(self) -> None:
        kaputt = self.dir / "kaputt.jpg"
        kaputt.write_bytes(b"kein bild")
        self.app._add_paths([kaputt, self.photo("a.jpg")])
        self.gui.messagebox.askyesno = lambda *a, **k: False
        kopiert = self.usb_kopie()
        self.assertEqual([p.name for p, _groesse in kopiert], ["a.jpg"])

    def usb_kopie(self) -> list:
        """Startet die USB-Kopie mit einem gedachten Gerät. Liefert je kopierter
        Datei den Pfad und die Bildgröße."""
        from PIL import Image

        kopiert: list = []

        def copy_files(_ziel, files, on_line=None):
            for file in files:
                with Image.open(file) as im:
                    kopiert.append((file, im.size))
            return files

        device = self.gui.usbdcim.UsbDevice("Rahmen", "::x", "::x\\DCIM")
        with mock.patch.object(self.gui.usbdcim, "copy_files", copy_files):
            self.app._usb_found([device])
            self.app._usb_copy()
            self.assertTrue(self.wait_for(lambda: not self.app.busy, timeout=30))
        return kopiert

    def test_ohne_pillow_startet_das_programm_nicht(self) -> None:
        meldungen: list[str] = []
        self.gui.messagebox.showerror = lambda title, *a, **k: meldungen.append(title)
        with mock.patch.object(self.gui.imageprep, "Image", None), \
                mock.patch.object(self.gui, "App") as app:
            self.gui.main()
        app.assert_not_called()
        self.assertEqual(meldungen, ["Pillow fehlt"])

    def test_abgebrochener_abgleich_merkt_nichts(self) -> None:
        from test_history import motiv

        self.koppeln()
        ordner = self.dir / "alt"
        ordner.mkdir()
        for i in range(5):
            motiv(ordner / f"b{i}.jpg", seed=20 + i)
        self.gui.filedialog.askdirectory = lambda *a, **k: str(ordner)
        fragen: list[str] = []
        self.gui.messagebox.askyesnocancel = lambda title, *a, **k: fragen.append(title) or True

        # Nach dem dritten Bild abbrechen.
        original = self.app.history.fingerprint
        gelesen: list = []

        def fingerprint(path):
            gelesen.append(path)
            if len(gelesen) == 3:
                self.app._cancel_event.set()
            return original(path)

        with mock.patch.object(self.app.history, "fingerprint", fingerprint):
            self.app._sync_folder()
            self.assertTrue(self.wait_for(lambda: not self.app.busy, timeout=30))
        self.assertEqual(self.app.history.count("0xabc123"), 0)

        self.app._sync_folder()
        self.assertTrue(self.wait_for(lambda: not self.app.busy, timeout=30))
        self.assertEqual(len(fragen), 2)  # die Frage kommt wieder
        self.assertEqual(self.app.history.count("0xabc123"), 5)
        self.assertEqual(self.app.files, [])

    def test_interner_fehler_gibt_die_bedienung_frei(self) -> None:
        self.koppeln()
        self.app._add_paths([self.photo("a.jpg")])
        with mock.patch.object(self.gui, "WorkArea", side_effect=FileNotFoundError("TEMP fehlt")):
            self.senden()  # wartet, bis busy wieder False ist
            self.assertEqual(self.usb_kopie(), [])
        self.assertIn("TEMP fehlt", self.app.log.get("1.0", "end"))
        self.assertEqual(self.dateinamen(), ["a.jpg"])

        self.app.code_var.set("12345678")
        with mock.patch.object(self.app.engine, "pair", side_effect=ValueError("unerwartet")):
            self.app._start_pair()
            self.assertTrue(self.wait_for(lambda: not self.app.busy))
        self.assertEqual(str(self.app.send_btn.cget("state")), "normal")

    def test_fehler_im_aufruf_haelt_die_abfrage_nicht_an(self) -> None:
        def kaputt() -> None:
            raise RuntimeError("Absicht")

        with mock.patch.object(self.app, "report_callback_exception"):
            self.app._post("call", kaputt)
            self.app._post("status", "geht weiter")
            self.assertTrue(
                self.wait_for(lambda: self.app.action_status.cget("text") == "geht weiter", timeout=3)
            )

    def test_spaete_antwort_des_vorigen_rahmens_zaehlt_nicht(self) -> None:
        self.koppeln()
        engine_info = self.app.engine.info
        freigabe = threading.Event()

        def info(frame):
            if frame == "Wohnzimmer":
                freigabe.wait(10)
            return engine_info(frame)

        with mock.patch.object(self.app.engine, "info", info):
            self.app._on_frame_changed()  # Wohnzimmer antwortet langsam
            self.app.frame_var.set("Küche")
            self.app._on_frame_changed()
            self.assertTrue(self.wait_for(lambda: self.app.frame_info is not None))
            freigabe.set()
            self.ruhe()
        self.assertEqual(self.app.frame_info.name, "Küche")
        self.assertIn("1920", self.app.header_state.cget("text"))

    def test_abgleich_ohne_aehnlichkeitskette(self) -> None:
        # Zeitraffer: jedes Bild unterscheidet sich vom vorigen nur um 2 Bit.
        from frameo_uploader.history import Fingerprint

        self.koppeln()
        ordner = self.dir / "zeitraffer"
        ordner.mkdir()
        for i in range(6):
            self.photo(f"zeitraffer/{i}.jpg", size=(60, 40))
        self.gui.filedialog.askdirectory = lambda *a, **k: str(ordner)
        self.gui.messagebox.askyesnocancel = lambda *a, **k: False
        with mock.patch.object(
            self.app.history, "fingerprint",
            lambda path: Fingerprint(path.name, (1 << 2 * int(path.stem)) - 1),
        ):
            self.app._sync_folder()
            self.assertTrue(self.wait_for(lambda: not self.app.busy, timeout=30))
        self.assertEqual(self.dateinamen(), ["0.jpg", "2.jpg", "4.jpg"])

    def test_grund_bei_nicht_erreichbarem_rahmen(self) -> None:
        self.koppeln()
        fehler = self.gui.eng.EngineError("Fehler der Übertragungs-Engine:\nirgendwas Neues")
        with mock.patch.object(self.app.engine, "info", side_effect=fehler):
            self.app._test_connection()
            self.ruhe()
        self.assertIn("irgendwas Neues", self.app.connection_label.cget("text"))
        self.assertIn("irgendwas Neues", self.app.log.get("1.0", "end"))

    def test_automatische_groesse_folgt_dem_rahmen(self) -> None:
        self.koppeln()
        self.assertEqual(self.app.max_side_var.get(), "1280")
        for haken in (False, True):
            self.app.optimize_var.set(haken)
            self.app._update_option_state()
        self.assertEqual(self.app.settings["max_side"], 0)

        self.app.frame_var.set("Küche")
        self.app._on_frame_changed()
        self.ruhe()
        self.assertEqual(self.app.max_side_var.get(), "1920")
        self.assertEqual(self.app._target_side(), 1920)

    def test_neuer_rahmen_erbt_keine_bildschirmgroesse(self) -> None:
        self.koppeln()
        fehler = self.gui.eng.EngineError("nicht erreichbar")
        with mock.patch.object(self.app.engine, "info", side_effect=fehler):
            # „Wohnzimmer“ wurde entfernt, „Küche“ rückt nach.
            self.app._frames_loaded(self.app.frames[1:], False)
            self.ruhe()
        self.assertEqual(self.app.frame_var.get(), "Küche")
        self.assertEqual(self.app._target_side(), 1920)

    def test_getippte_groesse_bleibt(self) -> None:
        self.koppeln()
        self.app.max_side_var.set("2560")
        self.app._test_connection()
        self.ruhe()
        self.assertEqual(self.app.max_side_var.get(), "2560")
        self.assertEqual(self.app.settings["max_side"], 2560)
        self.app.max_side_var.set("abc")  # ungültig: bisheriger Wert bleibt
        self.assertEqual(self.app._target_side(), 2560)
        self.assertEqual(self.app.max_side_var.get(), "2560")
        self.app.max_side_var.set("0")  # zurück auf automatisch
        self.assertEqual(self.app._target_side(), 1280)

    def test_usb_kopie_verkleinert_ohne_gekoppelten_rahmen(self) -> None:
        self.assertIsNone(self.app.frame_info)
        self.app._add_paths([self.photo("gross.jpg", size=(4000, 3000))])
        qualitaet: list[int] = []
        prepare = self.gui.WorkArea.prepare

        def merken(area, files, **kwargs):
            qualitaet.append(kwargs.get("quality"))
            return prepare(area, files, **kwargs)

        self.app.settings["quality"] = 70
        with mock.patch.object(self.gui.WorkArea, "prepare", merken):
            self.assertEqual([size for _p, size in self.usb_kopie()], [(1920, 1440)])
        self.assertEqual(qualitaet, [70])
        self.app.optimize_var.set(False)
        self.assertEqual([size for _p, size in self.usb_kopie()], [(4000, 3000)])

    def test_absendername_bleibt_bei_weiterer_kopplung(self) -> None:
        self.app.name_var.set("Papa")
        self.koppeln()
        self.app.destroy()

        self.app = self.gui.App()  # Neustart
        self.app.withdraw()
        self.assertTrue(self.wait_for(lambda: bool(self.app.frames)))
        self.ruhe()
        self.assertEqual(self.app.name_var.get(), "Papa")
        self.koppeln()
        self.assertEqual(self.app.engine.client_name(), "Papa")

        self.app.name_var.set("Mama")  # ausdrücklich geändert
        self.koppeln()
        self.assertEqual(self.app.engine.client_name(), "Mama")

    def test_erste_kopplung_setzt_den_angezeigten_namen(self) -> None:
        self.koppeln()
        self.assertEqual(self.app.engine.client_name(), "Windows-PC")

    def test_einstellungen_im_bisherigen_format(self) -> None:
        # Bisher wurde nur "max_side" ohne weitere Kennzeichnung gespeichert.
        self.app.destroy()
        (self.dir / "appdata" / "frameo-uploader" / "settings.json").write_text(
            '{"frame": "Küche", "optimize": true, "max_side": 1600, "quality": 88, '
            '"fit": true, "caption": "Hallo", "last_dir": "", "net": "auto"}', encoding="utf-8",
        )
        self.app = self.gui.App()
        self.app.withdraw()
        self.pump(0.6)
        self.assertEqual(self.app._target_side(), 1600)
        self.assertEqual(self.app.caption_var.get(), "Hallo")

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
        self.assertNotIn("clip.mp4 to", log)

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
