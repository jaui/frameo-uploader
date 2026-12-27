"""Tests für die Engine-Hülle (mit nachgebildeter unframeo-Engine)."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from frameo_uploader import engine  # noqa: E402
from frameo_uploader.engine import Engine, EngineError, SendProgress, translate  # noqa: E402

FAKE = Path(__file__).resolve().parent / "bin" / "fake-engine.exe"


@unittest.skipUnless(FAKE.is_file(), "fake-engine.exe nicht gebaut")
class EngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.config = self.dir / "config.json"
        self.engine = Engine(exe=FAKE, config=self.config)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _photo(self, name: str, content: bytes = b"\xff\xd8\xff\xd9") -> Path:
        path = self.dir / name
        path.write_bytes(content)
        return path

    def test_frames_leer(self) -> None:
        self.assertEqual(self.engine.frames(), [])

    def test_pair_und_frames(self) -> None:
        self.engine.pair("12345678", "Mein PC")
        self.assertTrue(self.config.exists())

        frames = self.engine.frames()
        self.assertEqual([f.name for f in frames], ["Wohnzimmer", "Küche"])
        self.assertTrue(frames[0].default)
        self.assertFalse(frames[1].default)
        self.assertEqual(frames[0].peer, "0xabc123")
        self.assertEqual(frames[0].paired, "2026-11-12")

    def test_pair_falscher_code(self) -> None:
        with self.assertRaises(EngineError) as ctx:
            self.engine.pair("00000000")
        self.assertIn("nicht angenommen", str(ctx.exception))

    def test_info(self) -> None:
        self.engine.pair("12345678")
        info = self.engine.info("Wohnzimmer")
        self.assertEqual(info.name, "Wohnzimmer")
        self.assertEqual(info.placement, "Regal")
        self.assertEqual((info.width, info.height), (1280, 800))
        self.assertEqual(info.screen, "1280 × 800 px")
        self.assertTrue(info.may_view)
        self.assertFalse(info.may_manage)
        self.assertEqual(info.reached, "local")

    def test_send_fortschritt(self) -> None:
        self.engine.pair("12345678")
        files = [self._photo(f"foto{i}.jpg") for i in range(3)]
        seen: list[str] = []
        progress = SendProgress(total=len(files))
        result = self.engine.send(files, caption="Hallo", progress=progress, on_line=seen.append)

        self.assertEqual(result.sent, 3)
        self.assertEqual(len([line for line in seen if line.startswith("Sent ")]), 3)
        self.assertTrue(all("Wohnzimmer" in line for line in seen if line.startswith("Sent ")))

    def test_send_fehlende_datei(self) -> None:
        self.engine.pair("12345678")
        with self.assertRaises(EngineError) as ctx:
            self.engine.send([self.dir / "gibtsnicht.jpg"])
        self.assertIn("nicht gefunden", str(ctx.exception))

    def test_send_lange_liste_in_mehreren_aufrufen(self) -> None:
        # Alle Pfade zusammen sprengen die Windows-Grenze von 32.767 Zeichen.
        self.engine.pair("12345678")
        files = [self._photo(f"{'x' * 100}_{i}.jpg") for i in range(400)]
        self.assertGreater(sum(len(str(f)) for f in files), 32767)
        with mock.patch.dict(os.environ, {"FAKE_ENGINE_DELAY_MS": "0"}):
            result = self.engine.send(files)
        self.assertEqual(result.sent, 400)
        self.assertEqual(result.indices, list(range(400)))
        self.assertEqual(len(result.ids), 400)

    def test_send_laesst_unbrauchbare_dateien_aus(self) -> None:
        self.engine.pair("12345678")
        files = [
            self._photo("a.jpg"), self._photo("leer.jpg", b""), self._photo("b.jpg"),
            self._photo("abgelehnt.jpg"), self._photo("c.jpg"), self.dir / "fehlt.jpg",
        ]
        result = self.engine.send(files)
        self.assertEqual(result.indices, [0, 2, 4])
        self.assertEqual(sorted(index for index, _ in result.failed), [1, 3, 5])
        gruende = dict(result.failed)
        self.assertIn("leer", gruende[1])
        self.assertIn("abgelehnt", gruende[3])

    def test_send_bricht_bei_verbindungsabbruch_ab(self) -> None:
        self.engine.pair("12345678")
        files = [self._photo("a.jpg"), self._photo("getrennt.jpg"), self._photo("b.jpg")]
        progress = SendProgress(total=3)
        with self.assertRaises(EngineError):
            self.engine.send(files, progress=progress)
        self.assertEqual(progress.indices, [0])
        self.assertEqual(progress.failed, [])
        self.assertEqual(progress.unsure, [1])  # kann trotzdem angekommen sein

    def test_abgerissenes_foto_wird_nicht_von_selbst_wiederholt(self) -> None:
        # Auch nicht, wenn gleichzeitig eine andere Datei verschwindet.
        self.engine.pair("12345678")
        files = [self._photo("a.jpg"), self._photo("getrennt.jpg"), self._photo("b.jpg")]
        aufrufe: list[list[str]] = []
        original = Engine._run

        def run(engine_, args, **kwargs):
            aufrufe.append(args)
            try:
                return original(engine_, args, **kwargs)
            finally:
                files[2].unlink(missing_ok=True)

        progress = SendProgress(total=3)
        with mock.patch.object(Engine, "_run", run), self.assertRaises(EngineError):
            self.engine.send(files, progress=progress)
        self.assertEqual(len(aufrufe), 1)
        self.assertEqual((progress.indices, progress.unsure), ([0], [1]))

    def test_verschwundene_datei_haelt_die_uebrigen_nicht_auf(self) -> None:
        self.engine.pair("12345678")
        files = [self._photo(f"f{i}.jpg") for i in range(6)]
        original = Engine._run

        def run(engine_, args, **kwargs):
            files[4].unlink(missing_ok=True)  # während des ersten Aufrufs
            return original(engine_, args, **kwargs)

        with mock.patch.object(Engine, "_run", run), \
                mock.patch.object(Engine, "_fit_command", lambda _s, _a, _f, rest: rest[:3]):
            result = self.engine.send(files)
        self.assertEqual(result.indices, [0, 1, 2, 3, 5])
        self.assertEqual(result.failed, [(4, "Datei nicht gefunden")])

    def test_absturz_der_engine_laesst_das_naechste_foto_offen(self) -> None:
        self.engine.pair("12345678")
        files = [self._photo("a.jpg"), self._photo("absturz.jpg"), self._photo("b.jpg")]
        progress = SendProgress(total=3)
        with self.assertRaises(EngineError):
            self.engine.send(files, progress=progress)
        self.assertEqual((progress.indices, progress.unsure, progress.failed), ([0], [1], []))

    def test_send_viele_emojis_im_namen(self) -> None:
        # Windows zählt ein Emoji in der Befehlszeile doppelt.
        self.engine.pair("12345678")
        files = [self._photo(f"{i:03d}_{'🎄' * 60}.jpg") for i in range(200)]
        with mock.patch.dict(os.environ, {"FAKE_ENGINE_DELAY_MS": "0"}):
            self.assertEqual(self.engine.send(files).sent, 200)

    def test_was_als_offen_gilt(self) -> None:
        prefix = "unframeo: sending C:\\x\\a.jpg: frameo: "
        faelle = {
            "send MediaDataSegment: sdg: connection closed": True,
            "waiting for the photo to be accepted: context deadline exceeded": True,
            "etwas ganz Neues": True,
            "the frame refused the photo: this client is not authorised": False,
            "open C:\\x\\a.jpg: The system cannot find the file specified.": False,
            "C:\\x\\a.jpg is empty": False,
        }
        self.engine.pair("12345678")
        file = self._photo("a.jpg")
        for text, offen in faelle.items():
            def run(_args, on_line=None, text=text, **_kwargs):
                on_line(prefix + text)
                return 1, [prefix + text]

            progress = SendProgress(total=1)
            with self.subTest(text), mock.patch.object(self.engine, "_run", run):
                with self.assertRaises(EngineError):
                    self.engine.send([file], progress=progress)
                self.assertEqual(progress.unsure, [0] if offen else [])
        # Ohne Verbindung ging noch nichts hinaus.
        progress = SendProgress(total=1)
        meldung = 'unframeo: frame "X" did not answer: it may be switched off or off the network'

        def ohne_verbindung(_args, on_line=None, **_kwargs):
            on_line(meldung)
            return 1, [meldung]

        with mock.patch.object(self.engine, "_run", ohne_verbindung), self.assertRaises(EngineError):
            self.engine.send([file], progress=progress)
        self.assertEqual(progress.unsure, [])

    def test_send_gibt_nach_mehreren_ablehnungen_auf(self) -> None:
        # Z. B. voller Speicher: nicht für jedes Foto neu verbinden.
        self.engine.pair("12345678")
        files = [self._photo(f"abgelehnt{i}.jpg") for i in range(10)]
        progress = SendProgress(total=10)
        with self.assertRaises(EngineError):
            self.engine.send(files, progress=progress)
        self.assertEqual(len(progress.failed), 3)

    def test_send_laeuft_weiter_solange_fotos_ankommen(self) -> None:
        self.engine.pair("12345678")
        files = [self._photo(f"f{i}.jpg") for i in range(20)]  # 20 × 150 ms = 3 s
        with mock.patch.object(engine, "_IDLE_SECONDS", 1.5), \
                mock.patch.dict(os.environ, {"FAKE_ENGINE_DELAY_MS": "150"}):
            self.assertEqual(self.engine.send(files).sent, 20)

    def test_send_beendet_haengende_uebertragung(self) -> None:
        self.engine.pair("12345678")
        files = [self._photo("a.jpg"), self._photo("haengt.jpg")]
        progress = SendProgress(total=2)
        with mock.patch.object(engine, "_IDLE_SECONDS", 1.0):
            with self.assertRaises(EngineError) as ctx:
                self.engine.send(files, progress=progress)
        self.assertIn("Wartezeit", str(ctx.exception))
        self.assertEqual(progress.indices, [0])
        self.assertEqual(progress.unsure, [1])

    def test_discover(self) -> None:
        found = self.engine.discover(1)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].endpoint, "192.168.1.148:42554")
        self.assertEqual(found[0].paired_as, "Wohnzimmer")

    def test_absendername(self) -> None:
        self.engine.pair("12345678", "Papa")
        self.assertEqual(self.engine.client_name(), "Papa")
        self.engine.pair("12345678")  # weiterer Rahmen, Name unverändert
        self.assertEqual(self.engine.client_name(), "Papa")
        vorgabe = "nutzer@pc (the default; nothing is saved in C:\\x\\config.json)"
        with mock.patch.object(self.engine, "_run", return_value=(0, [vorgabe])):
            self.assertEqual(self.engine.client_name(), "nutzer@pc")
            self.assertEqual(self.engine.client_name(saved_only=True), "")
        self.assertEqual(self.engine.client_name(saved_only=True), "Papa")

    def test_automatischer_absendername_gilt_nicht_als_gewaehlt(self) -> None:
        with mock.patch.object(engine.socket, "gethostname", return_value="Neu-PC"):
            for name, gewaehlt in (
                ("NEU-PC\\Erika Muster@Neu-PC", False),
                ("FIRMA\\erika@Neu-PC", False),
                ("ALT-PC\\erika@Alt-PC", False),  # PC inzwischen umbenannt
                ("Papa", True), ("erika@Neu-PC", True), ("Oma\\Opa@Haus", True),
            ):
                with self.subTest(name), mock.patch.object(self.engine, "_run", return_value=(0, [name])):
                    self.assertEqual(self.engine.client_name(saved_only=True), name if gewaehlt else "")
                    self.assertEqual(self.engine.client_name(), name)

    def test_forget(self) -> None:
        self.engine.pair("12345678")
        self.engine.forget("Wohnzimmer")
        self.assertEqual(self.engine.frames(), [])

    def test_abbruch_vor_start_und_reset(self) -> None:
        self.engine.cancel()
        with self.assertRaises(EngineError) as ctx:
            self.engine.frames()
        self.assertIn("Abgebrochen", str(ctx.exception))
        self.engine.reset_cancel()
        self.assertEqual(self.engine.frames(), [])

    def test_abbruch_beendet_alle_laufenden_aufrufe(self) -> None:
        import threading
        import time

        self.engine.pair("12345678")
        # Die Fake-Engine braucht 80 ms pro Datei: 40 Dateien ≈ 3 s.
        files = [self._photo(f"f{i}.jpg") for i in range(40)]
        errors: list[str] = []

        def send() -> None:
            try:
                self.engine.send(files)
            except EngineError as exc:
                errors.append(str(exc))

        threads = [threading.Thread(target=send) for _ in range(2)]
        start = time.monotonic()
        for t in threads:
            t.start()
        time.sleep(0.5)
        self.engine.cancel()
        for t in threads:
            t.join(timeout=10)
        self.assertLess(time.monotonic() - start, 2.5)
        self.assertEqual(errors, ["Abgebrochen.", "Abgebrochen."])

    def test_ohne_config(self) -> None:
        with self.assertRaises(EngineError) as ctx:
            self.engine.info()
        self.assertIn("gekoppelt", str(ctx.exception))


class TranslateTests(unittest.TestCase):
    def test_ablehnung_ist_kein_berechtigungsfehler(self) -> None:
        prefix = "unframeo: frameo: the frame refused the photo: "
        self.assertTrue(engine._is_refusal(prefix + "the frame declined"))
        self.assertFalse(engine._is_refusal(prefix + "this client is not authorised"))
        self.assertIn("koppeln", translate(prefix + "this client is not authorised"))

    def test_code_unbekannt(self) -> None:
        text = "unframeo: the grid did not recognise that code: check it is current"
        self.assertIn("12 Stunden", translate(text))

    def test_rahmen_ausgeschaltet(self) -> None:
        text = 'unframeo: frame "Wohnzimmer" did not answer: it may be switched off or off the network'
        self.assertIn("eingeschaltet", translate(text))
        text = 'unframeo: frame "Wohnzimmer" refused the connection: the pairing may have been removed on the frame'
        self.assertIn("neu koppeln", translate(text))

    def test_netzwerk(self) -> None:
        self.assertIn("WLAN", translate("No frame answered on this network within 2s."))

    def test_unbekannt(self) -> None:
        message = translate("unframeo: irgendwas ganz anderes")
        self.assertIn("irgendwas ganz anderes", message)
        self.assertNotIn("unframeo:", message)


if __name__ == "__main__":
    unittest.main()
