"""Durchlauf-Test der Oberfläche mit der nachgebildeten Engine.

Prüft Koppeln, Senden (inkl. Fortschritt) und Fehlerbehandlung, ohne dass ein
echter Bilderrahmen nötig ist.
"""

import json
import os
import subprocess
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
        self.unsicher_antwort(gui._LEAVE_OUT)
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

    def unsicher_antwort(self, antwort: int) -> list[str]:
        """Beantwortet ab jetzt die Frage nach evtl. schon übertragenen Dateien.
        Liefert die (noch folgenden) Fragetexte."""
        fragen: list[str] = []

        def dialog(_master, *, text, buttons, default, cancel, **_kwargs):
            self.assertEqual((len(buttons), default, cancel), (3, 2, 2))
            fragen.append(text)
            return mock.Mock(go=lambda: antwort)

        patcher = mock.patch.object(self.gui, "SimpleDialog", dialog)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fragen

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

    def usb_kopie(self, copy_files=None) -> list:
        """Startet die USB-Kopie mit einem gedachten Gerät. Liefert je kopierter
        Datei den Pfad und die Bildgröße."""
        from PIL import Image

        kopiert: list = []

        def alles(_ziel, files, **_kwargs):
            for file in files:
                with Image.open(file) as im:
                    kopiert.append((file, im.size))
            return files

        copy_files = copy_files or alles

        device = self.gui.usbdcim.UsbDevice("Rahmen", "::x", "::x\\DCIM")
        with mock.patch.object(self.gui.usbdcim, "copy_files", copy_files):
            self.app._usb_found([device])
            self.app._usb_copy()
            self.assertTrue(self.wait_for(lambda: not self.app.busy, timeout=30))
        return kopiert

    def dialoge(self) -> list[tuple[str, str]]:
        """Sammelt ab jetzt alle Meldungen als (Titel, Text)."""
        gezeigt: list[tuple[str, str]] = []
        for art in ("showinfo", "showwarning", "showerror"):
            setattr(self.gui.messagebox, art, lambda title, text="", **k: gezeigt.append((title, text)))
        return gezeigt

    def test_usb_ausgelassene_fotos_werden_mit_grund_genannt(self) -> None:
        kaputt = self.dir / "kaputt.jpg"
        kaputt.write_bytes(b"kein bild")
        self.app._add_paths([kaputt, self.photo("a.jpg")])
        self.gui.messagebox.askyesno = lambda *a, **k: False
        gezeigt = self.dialoge()
        self.usb_kopie()
        self.assertIn("kaputt.jpg: Standort/persönliche Daten nicht entfernbar", gezeigt[0][1])
        for rat in ("manuell", "von Hand", "versucht es noch einmal"):
            self.assertNotIn(rat, gezeigt[0][1])

    def test_usb_zweiter_versuch_kopiert_nur_den_rest(self) -> None:
        self.app._add_paths([self.photo(f"{name}.jpg") for name in "abc"])
        gezeigt = self.dialoge()

        def nur_teilweise(_ziel, files, *, progress, **_kwargs):
            progress.feed("SEEN\t0\ta.jpg")
            progress.feed("COPIED\t0\ta.jpg")
            progress.feed("SEEN\t1\tb.jpg")
            raise RuntimeError("Gerät getrennt")

        self.usb_kopie(nur_teilweise)
        self.assertEqual(self.dateinamen(), ["b.jpg", "c.jpg"])
        titel, text = gezeigt[-1]
        self.assertEqual(titel, "Kopieren fehlgeschlagen")
        self.assertIn("Gerät getrennt", text)
        self.assertIn("evtl. unvollständig:\n• b.jpg", text)
        self.assertIn("1 Datei(en) wurden nicht kopiert", text)

        # b ist vielleicht schon dort: nicht ungefragt als b_2 anlegen.
        fragen = self.unsicher_antwort(self.gui._LEAVE_OUT)
        self.assertEqual([p.name for p, _size in self.usb_kopie()], ["c.jpg"])
        self.assertIn("b.jpg", fragen[0])
        self.assertEqual(self.dateinamen(), ["b.jpg"])
        self.unsicher_antwort(self.gui._AGAIN)
        self.assertEqual([p.name for p, _size in self.usb_kopie()], ["b.jpg"])
        self.assertEqual(self.dateinamen(), [])
        self.assertEqual(gezeigt[-1][0], "Kopiert")

    def test_usb_datei_als_angekommen_abhaken(self) -> None:
        self.app._add_paths([self.photo("a.jpg"), self.photo("b.jpg")])
        self.app._usb_unsure.add(("::x\\DCIM", self.dir / "a.jpg"))
        self.unsicher_antwort(self.gui._ARRIVED)
        self.assertEqual([p.name for p, _size in self.usb_kopie()], ["b.jpg"])
        self.assertEqual(self.dateinamen(), [])
        self.assertEqual(self.app._usb_unsure, set())

    def test_usb_kopie_laesst_sich_abbrechen(self) -> None:
        self.app._add_paths([self.photo("a.jpg"), self.photo("b.jpg")])
        gezeigt = self.dialoge()
        zustand: list[str] = []

        def langsam(_ziel, files, *, stop, progress, on_line, **_kwargs):
            progress.feed("COPIED\t0\ta.jpg")
            on_line("WAIT\t1\t40")
            self.app._post("call", lambda: zustand.extend([
                str(self.app.usb_cancel_btn.cget("state")), self.app.usb_hint.cget("text"),
            ]))
            self.app._post("call", self.app._cancel)
            while not stop():
                time.sleep(0.01)
            raise self.gui.Cancelled()

        self.usb_kopie(langsam)
        self.assertEqual(zustand[0], "normal")
        self.assertIn("1 von 2", zustand[1])
        self.assertIn("seit 40 s kein Fortschritt", zustand[1])
        self.assertEqual(gezeigt[-1][0], "Abgebrochen")
        self.assertEqual(self.dateinamen(), ["b.jpg"])
        self.assertEqual(str(self.app.usb_cancel_btn.cget("state")), "disabled")

    def test_abgerissenes_foto_haelt_die_uebrigen_nicht_auf(self) -> None:
        self.koppeln()
        self.app._add_paths([self.photo(n) for n in ("a.jpg", "getrennt.jpg", "b.jpg", "c.jpg")])
        gezeigt = self.dialoge()
        fragen = self.unsicher_antwort(self.gui._AGAIN)
        self.assertEqual(self.senden().count("Sent "), 1)
        self.assertEqual(fragen, [])
        self.assertIn("Offen ist, ob angekommen:\n• getrennt.jpg", gezeigt[-1][1])

        log = self.senden()  # erst die übrigen, dann noch einmal das offene
        self.assertIn("getrennt.jpg", fragen[0])
        self.assertEqual(log.count("Sent "), 2)
        self.assertEqual(self.dateinamen(), ["getrennt.jpg"])

        fragen = self.unsicher_antwort(self.gui._LEAVE_OUT)
        self.assertEqual(self.senden().count("Sent "), 0)
        self.assertEqual(self.dateinamen(), ["getrennt.jpg"])

        # Auch nach einem Neustart und über „Ordner abgleichen“ nicht ungefragt.
        self.app.destroy()
        self.app = self.gui.App()
        self.app.withdraw()
        self.assertTrue(self.wait_for(lambda: bool(self.app.frames)))
        self.ruhe()
        self.app._add_paths([self.dir / "getrennt.jpg", self.photo("d.jpg")])
        fragen.clear()
        self.assertEqual(self.senden().count("Sent "), 1)
        self.assertEqual(len(fragen), 1)

    def test_offenes_foto_als_angekommen_abhaken(self) -> None:
        self.koppeln()
        ordner = self.dir / "urlaub"
        ordner.mkdir()
        self.photo("urlaub/getrennt.jpg")
        self.app._add_paths([ordner / "getrennt.jpg"])
        self.assertEqual(self.senden().count("Sent "), 0)
        self.assertEqual(self.dateinamen(), ["getrennt.jpg"])

        gezeigt = self.dialoge()
        fragen = self.unsicher_antwort(self.gui._ARRIVED)
        self.assertEqual(self.senden().count("Sent "), 0)
        self.assertEqual(len(fragen), 1)
        self.assertEqual(self.dateinamen(), [])
        self.assertEqual([titel for titel, _ in gezeigt], ["Nichts mehr zu senden"])
        self.assertIn("1 Datei(en) waren schon da", gezeigt[0][1])

        # Der nächste Abgleich bietet es nicht wieder an, auch nach einem Neustart.
        self.assertEqual(self.gui.SentHistory().count("0xabc123"), 1)
        self.gui.filedialog.askdirectory = lambda *a, **k: str(ordner)
        self.app._sync_folder()
        self.assertTrue(self.wait_for(lambda: not self.app.busy))
        self.assertEqual(self.dateinamen(), [])

    def test_protokoll_wird_waehrend_des_sendens_gespeichert(self) -> None:
        # Das letzte Foto hängt: sent.json muss die übrigen schon kennen.
        self.koppeln()
        self.app._add_paths([self.photo(n) for n in ("a.jpg", "b.jpg", "haengt.jpg")])
        datei = self.dir / "appdata" / "frameo-uploader" / "sent.json"

        def gespeichert() -> list[str]:
            try:
                eintraege = json.loads(datei.read_text(encoding="utf-8"))["frames"]["0xabc123"]
            except (OSError, ValueError, KeyError):
                return []
            return sorted(e["name"] for e in eintraege.values())

        with mock.patch.object(self.gui, "_AUTOSAVE_SECONDS", 0.2, create=True):
            self.app._start_send()
            self.assertTrue(self.wait_for(lambda: gespeichert() == ["a.jpg", "b.jpg"], timeout=8))
            self.assertTrue(self.app.busy)
            self.app._cancel()
            self.assertTrue(self.wait_for(lambda: not self.app.busy))

    def test_speicherfehler_bricht_das_senden_nicht_ab(self) -> None:
        self.koppeln()
        self.app._add_paths([self.photo(f"{i}.jpg") for i in range(6)])
        with mock.patch.object(self.gui, "_AUTOSAVE_SECONDS", 0.05), \
                mock.patch("frameo_uploader.history.os.replace", side_effect=OSError("voll")) as replace:
            self.assertEqual(self.senden().count("Sent "), 6)
        self.assertGreater(replace.call_count, 2)
        self.assertEqual(self.dateinamen(), [])
        self.assertTrue(self.app.history.save())
        self.assertEqual(self.gui.SentHistory().count("0xabc123"), 6)

    def test_abgestuerzte_engine_laesst_nur_ein_foto_offen(self) -> None:
        self.koppeln()
        self.app._add_paths([self.photo(n) for n in ("a.jpg", "absturz.jpg", "b.jpg")])
        self.assertEqual(self.senden().count("Sent "), 1)
        fragen = self.unsicher_antwort(self.gui._LEAVE_OUT)
        self.assertEqual(self.senden().count("Sent "), 1)
        self.assertIn("absturz.jpg", fragen[0])
        self.assertNotIn("b.jpg", fragen[0])

    def test_schliessen_waehrend_eines_vorgangs_nur_nach_rueckfrage(self) -> None:
        self.koppeln()
        self.app._add_paths([self.photo("a.jpg"), self.photo("haengt.jpg")])
        self.app._start_send()
        fragen: list[str] = []
        self.gui.messagebox.askyesno = lambda _t, text, **k: bool(fragen.append(text))
        self.app._on_close()
        self.assertEqual(len(fragen), 1)
        self.assertTrue(self.wait_for(lambda: "Sent " in self.app.log.get("1.0", "end")))
        self.gui.messagebox.askyesno = lambda *a, **k: True
        with mock.patch.object(self.app, "destroy") as destroy:
            self.app._on_close()
        destroy.assert_called_once_with()
        self.app._cancel()
        self.assertTrue(self.wait_for(lambda: not self.app.busy))
        self.gui.messagebox.askyesno = lambda *a, **k: self.fail("ohne Vorgang keine Frage")
        with mock.patch.object(self.app, "destroy") as destroy:
            self.app._on_close()
        destroy.assert_called_once_with()

    def test_schliessen_beendet_auch_ein_blockiertes_usb_skript(self) -> None:
        self.app._add_paths([self.photo("a.jpg")])
        script = self.dir / "blockiert.ps1"
        script.write_text("Write-Output \"QUEUED`t0`ta.jpg\"; Start-Sleep 40", encoding="utf-8")
        temp = self.dir / "temp"
        temp.mkdir()
        gestartet: list[subprocess.Popen] = []
        popen = subprocess.Popen

        def starten(*args, **kwargs):
            gestartet.append(popen(*args, **kwargs))
            return gestartet[-1]

        usb = self.gui.usbdcim
        with mock.patch.object(tempfile, "tempdir", str(temp)), \
                mock.patch.object(usb, "asset_path", return_value=script), \
                mock.patch.object(usb.subprocess, "Popen", starten):
            self.app._usb_found([usb.UsbDevice("Rahmen", "::x", "::x\\DCIM")])
            self.app._usb_copy()
            self.assertTrue(self.wait_for(lambda: "QUEUED" in self.app.usb_log.get("1.0", "end")))
            start = time.monotonic()
            self.app.destroy()
        self.assertLess(time.monotonic() - start, usb._STOP_SECONDS + 4)
        self.assertEqual([proc.poll() is None for proc in gestartet], [False])
        self.assertEqual(list(temp.iterdir()), [])

    def test_ordnersuche_friert_das_fenster_nicht_ein(self) -> None:
        ordner = self.dir / "gross"
        (ordner / "unter").mkdir(parents=True)
        self.photo("gross/a.jpg")
        self.photo("gross/unter/b.jpg")
        collect = self.gui.collect_files
        weiter = threading.Event()

        def langsam(*args, **kwargs):
            weiter.wait(5)
            return collect(*args, **kwargs)

        with mock.patch.object(self.gui, "collect_files", langsam):
            start = time.monotonic()
            self.app._add_paths([str(ordner)])
            self.assertLess(time.monotonic() - start, 2)
            self.assertEqual(self.app.files, [])
            weiter.set()
            self.assertTrue(self.wait_for(lambda: len(self.app.files) == 2))
        self.assertEqual(self.dateinamen(), ["a.jpg", "b.jpg"])

    def test_abbruch_mitten_im_foto_fragt_vor_dem_naechsten_senden(self) -> None:
        self.koppeln()
        self.app._add_paths([self.photo("a.jpg"), self.photo("haengt.jpg")])
        self.app._start_send()
        self.assertTrue(self.wait_for(lambda: "Sent " in self.app.log.get("1.0", "end")))
        self.app._cancel()
        self.assertTrue(self.wait_for(lambda: not self.app.busy))
        self.assertEqual(self.dateinamen(), ["haengt.jpg"])
        fragen = self.unsicher_antwort(self.gui._LEAVE_OUT)
        self.assertEqual(self.senden().count("Sent "), 0)
        self.assertIn("haengt.jpg", fragen[0])

    def test_halbes_emoji_im_dateinamen(self) -> None:
        self.koppeln()
        namen = ["a.jpg", "Strand \ud83c.jpg", "b.jpg"]
        self.app._add_paths([self.photo_als(name) for name in namen])
        gezeigt = self.dialoge()
        self.assertEqual(self.senden().count("Sent "), 3)
        self.assertEqual([title for title, _ in gezeigt], ["Gesendet"])
        self.assertEqual(self.dateinamen(), [])
        history = self.gui.SentHistory()
        self.assertEqual(sorted(e["name"] for e in history._frames["0xabc123"].values()), sorted(namen))
        self.app.settings["last_dir"] = "C:\\Strand \ud83c"
        self.app.settings.save()
        self.assertEqual(self.gui.Settings()["last_dir"], "C:\\Strand \ud83c")

    def photo_als(self, name: str) -> Path:
        """Wie photo(), auch für Namen, die sich nicht als UTF-8 schreiben lassen."""
        path = self.dir / name
        self.photo(f"tmp{name!a}.jpg".replace("\\", "").replace("'", "")).replace(path)
        return path

    def test_nicht_speicherbares_protokoll_aendert_nichts_am_versand(self) -> None:
        self.koppeln()
        self.app._add_paths([self.photo("a.jpg"), self.photo("b.jpg")])
        gezeigt = self.dialoge()
        with mock.patch("frameo_uploader.history.os.replace", side_effect=RuntimeError("gesperrt")):
            self.assertEqual(self.senden().count("Sent "), 2)
        titel, text = gezeigt[-1]
        self.assertEqual(titel, "Gesendet")
        self.assertIn("2 Datei(en) wurden an den Rahmen übertragen", text)
        self.assertIn("sent.json", text)
        self.assertEqual(self.dateinamen(), [])
        self.app.history.save()  # beim nächsten Mal klappt es
        self.assertEqual(self.gui.SentHistory().count("0xabc123"), 2)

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

    def test_abgleich_vergleicht_nicht_mit_uebersprungenen(self) -> None:
        # a ähnelt einem gesendeten Bild, b nur a: b muss mit.
        from frameo_uploader.history import Fingerprint

        self.koppeln()
        ordner = self.dir / "serie"
        ordner.mkdir()
        for name in ("a", "b", "b2"):
            self.photo(f"serie/{name}.jpg", size=(60, 40))
        self.app.history.mark_sent("0xabc123", Fingerprint("gesendet", 0b0000), "gesendet.jpg")
        self.gui.filedialog.askdirectory = lambda *a, **k: str(ordner)
        hashes = {"a": 0b0011, "b": 0b1111, "b2": 0b1111}
        with mock.patch.object(
            self.app.history, "fingerprint", lambda path: Fingerprint(path.name, hashes[path.stem])
        ):
            self.app._sync_folder()
            self.assertTrue(self.wait_for(lambda: not self.app.busy, timeout=30))
        self.assertEqual(self.dateinamen(), ["b.jpg"])

    def test_rahmenwechsel_waehrend_des_sendens_gesperrt(self) -> None:
        self.koppeln()
        self.app._add_paths([self.photo(f"s{i}.jpg", size=(200, 150)) for i in range(8)])
        self.app._start_send()
        self.app.paired_list.selection_set(1)
        self.app._on_paired_select()
        self.assertEqual(self.app.frame_var.get(), "Wohnzimmer")
        self.assertIsNotNone(self.app.frame_info)
        self.assertTrue(self.wait_for(lambda: not self.app.busy, timeout=30))
        self.app._on_paired_select()
        self.assertEqual(self.app.frame_var.get(), "Küche")
        self.ruhe()

    def test_groesse_nur_in_sinnvollen_grenzen(self) -> None:
        self.koppeln()
        for eingabe, erwartet in (("19", 480), ("12801920", 5120), ("480", 480), ("0", 0), ("", 0), ("-5", 0)):
            with self.subTest(eingabe):
                self.app.max_side_var.set(eingabe)
                self.app._on_max_side()
                self.assertEqual(self.app.settings["max_side"], erwartet)
                self.assertEqual(self.app.max_side_var.get(), str(erwartet or 1280))

    def test_antwort_des_rahmens_stoert_die_eingabe_nicht(self) -> None:
        self.koppeln()
        call = self.app.tk.call
        spin = str(self.app.max_side_spin)
        with mock.patch.object(self.app, "tk", wraps=self.app.tk) as tk:
            tk.call = lambda *args: spin if args == ("focus",) else call(*args)
            for getippt in ("", "19"):  # gerade geleert, dann mitten in „1920“
                self.app.max_side_var.set(getippt)
                self.app._info_loaded("Wohnzimmer", self.app.frame_info)
                self.assertEqual(self.app.max_side_var.get(), getippt)
                self.assertEqual(self.app.settings["max_side"], 0)
        self.app.max_side_var.set("1920")
        self.app._on_max_side()  # Feld verlassen
        self.assertEqual(self.app.settings["max_side"], 1920)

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
        self.app._add_paths([self.dir / "gross.jpg"])  # Kopiertes verlässt die Liste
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

    def test_absendername_bleibt_wenn_die_rahmenliste_fehlt(self) -> None:
        self.app.name_var.set("Papa")
        self.koppeln()
        self.app.destroy()
        fehler = self.gui.eng.EngineError("Zeitüberschreitung")
        with mock.patch.object(self.gui.eng.Engine, "frames", side_effect=fehler):
            self.app = self.gui.App()
            self.app.withdraw()
            self.pump(0.6)
            self.ruhe()
            self.assertEqual(self.app.frames, [])
            self.app.code_var.set("12345678")
            self.app._start_pair()
            self.assertTrue(self.wait_for(lambda: not self.app.busy))
            self.ruhe()
        self.assertEqual(self.app.engine.client_name(), "Papa")

    def test_erste_kopplung_setzt_den_angezeigten_namen(self) -> None:
        self.koppeln()
        self.assertEqual(self.app.engine.client_name(), "Windows-PC")

    def test_kontoname_wird_nach_gescheitertem_koppeln_nicht_absender(self) -> None:
        self.app.code_var.set("00000000")
        self.app._start_pair()
        self.assertTrue(self.wait_for(lambda: not self.app.busy))
        self.assertIn("\\", self.app.engine.client_name())  # von der Engine eingetragen
        self.koppeln()
        self.assertEqual(self.app.engine.client_name(), "Windows-PC")

    def test_gewaehlter_name_ueberlebt_das_entfernen_aller_rahmen(self) -> None:
        self.app.name_var.set("Papa")
        self.koppeln()
        self.app.engine.forget("Wohnzimmer")
        self.app.destroy()
        self.app = self.gui.App()
        self.app.withdraw()
        self.pump(0.6)
        self.ruhe()
        self.assertEqual(self.app.frames, [])
        self.koppeln()
        self.assertEqual(self.app.engine.client_name(), "Papa")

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

    def neustart_mit(self, einstellungen: str) -> None:
        """Startet das Programm mit dieser settings.json neu."""
        self.app.destroy()
        (self.dir / "appdata" / "frameo-uploader" / "settings.json").write_text(
            einstellungen, encoding="utf-8"
        )
        self.app = self.gui.App()
        self.app.withdraw()
        self.pump(0.4)

    def test_altwert_1280_wird_einmalig_zurueckgesetzt(self) -> None:
        self.neustart_mit('{"max_side": 1280, "caption": "Hallo"}')
        self.assertEqual(self.app.settings["max_side"], 0)
        self.assertEqual(self.app.caption_var.get(), "Hallo")
        self.assertIn("1280 wurde einmalig auf automatisch", self.app.log.get("1.0", "end"))

        # Danach bewusst eingetragen: gilt weiter, auch nach mehreren Neustarts.
        self.app.settings["max_side"] = 1280
        for _ in range(2):
            self.app.destroy()
            self.app = self.gui.App()
            self.app.withdraw()
            self.assertEqual(self.app.settings["max_side"], 1280)
            self.assertNotIn("einmalig", self.app.log.get("1.0", "end"))

    def test_andere_altwerte_bleiben(self) -> None:
        for alt, neu in (("1281", 1281), ("0", 0), ("1920.0", 1920), ("19", 480), ("99999", 5120)):
            with self.subTest(alt):
                self.neustart_mit('{"max_side": %s}' % alt)
                self.assertEqual(self.app.settings["max_side"], neu)

    def test_ungueltige_einstellungen_verhindern_den_start_nicht(self) -> None:
        self.neustart_mit(
            '{"max_side": "auto", "quality": 500, "optimize": "ja", "frame": 7, "fit": null, '
            '"caption": ["x"], "last_dir": {}, "format": "neu"}'
        )
        self.assertEqual(self.app.settings.values, self.gui.Settings.DEFAULTS)
        for inhalt in ("[1, 2]", '{"max_side": true}', '{"max_side": NaN}', '{"max_side": 1e999}', "{kaputt"):
            with self.subTest(inhalt):
                self.neustart_mit(inhalt)
                self.assertEqual(self.app.settings["max_side"], 0)

    def test_lizenztexte_werden_angezeigt(self) -> None:
        for _title, path in self.gui.license_files():
            self.assertTrue(path.is_file(), path)
        self.app._show_licenses()
        window = [w for w in self.app.winfo_children() if w.winfo_class() == "Toplevel"][-1]
        book = window.winfo_children()[0]
        self.assertEqual(len(book.tabs()), 4)
        inhalt = "".join(
            book.nametowidget(tab).winfo_children()[-1].get("1.0", "end") for tab in book.tabs()
        )
        self.assertIn("GNU GENERAL PUBLIC LICENSE", inhalt)
        self.assertIn("opensdg", inhalt)
        window.destroy()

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
