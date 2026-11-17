"""Tests für die Engine-Hülle (mit nachgebildeter unframeo-Engine)."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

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
        self.assertTrue(str(ctx.exception))

    def test_discover(self) -> None:
        found = self.engine.discover(1)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].endpoint, "192.168.1.148:42554")
        self.assertEqual(found[0].paired_as, "Wohnzimmer")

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
    def test_code_unbekannt(self) -> None:
        text = "unframeo: the grid did not recognise that code: check it is current"
        self.assertIn("12 Stunden", translate(text))

    def test_netzwerk(self) -> None:
        self.assertIn("WLAN", translate("No frame answered on this network within 2s."))

    def test_unbekannt(self) -> None:
        message = translate("unframeo: irgendwas ganz anderes")
        self.assertIn("irgendwas ganz anderes", message)
        self.assertNotIn("unframeo:", message)


if __name__ == "__main__":
    unittest.main()
