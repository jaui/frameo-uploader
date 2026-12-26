"""Test für tools/build-exe.ps1 (ohne echten Build).

Das Skript läuft als Kopie in einem Wegwerf-Ordner. ``python`` ist dort eine
Attrappe: Modulabfragen beantwortet ein Python ohne Zusatzpakete, alle übrigen
Aufrufe (pip, PyInstaller) werden nur mitgeschrieben.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from frameo_uploader import usbdcim  # noqa: E402

STUB = """@echo off
if not "%1"=="-c" goto aufruf
"{python}" -I -S %*
exit /b %errorlevel%
:aufruf
echo %*>>"{log}"
if "%2"=="PyInstaller" (
  mkdir dist
  echo x>dist\\FrameoUploader.exe
)
exit /b 0
"""


@unittest.skipUnless(os.name == "nt" and usbdcim._powershell(), "nur unter Windows mit PowerShell")
class BuildExeTests(unittest.TestCase):
    def test_fehlende_pakete_brechen_den_build_nicht_ab(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("tools", "bin", "stub"):
                (root / name).mkdir()
            (root / "bin" / "unframeo.exe").write_bytes(b"x")
            script = root / "tools" / "build-exe.ps1"
            shutil.copy(ROOT / "tools" / "build-exe.ps1", script)
            log = root / "aufrufe.txt"
            (root / "stub" / "python.cmd").write_text(
                STUB.format(python=sys.executable, log=log), encoding="oem"
            )
            env = dict(os.environ, PATH=f"{root / 'stub'};{os.environ['PATH']}")

            completed = subprocess.run(
                [usbdcim._powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", str(script)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                env=env, timeout=60, creationflags=usbdcim.CREATE_NO_WINDOW,
            )
            output = usbdcim._decode(completed.stdout)
            self.assertEqual(completed.returncode, 0, output)
            calls = log.read_text(encoding="oem").splitlines()
            self.assertEqual(len(calls), 2, calls)
            self.assertIn("pip install", calls[0])
            self.assertIn("-m PyInstaller", calls[1])
            self.assertNotIn("tkinterdnd2", calls[1])
            # Wer die EXE weitergibt, liefert die Lizenztexte mit.
            for data in ("licenses;licenses", "LICENSE;."):
                self.assertIn(f"--add-data {data}", calls[1])


GIT_STUB = """@echo off
echo fatal: not a git repository 1>&2
exit /b 128
"""

GO_STUB = """@echo off
echo go %*>>"{log}"
if "%1"=="build" echo x>"%6"
exit /b 0
"""


@unittest.skipUnless(os.name == "nt" and usbdcim._powershell(), "nur unter Windows mit PowerShell")
class BuildEngineTests(unittest.TestCase):
    def test_quelltext_ohne_git_bricht_den_build_nicht_ab(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("tools", "stub", "src"):
                (root / name).mkdir()
            (root / "src" / "go.mod").write_text("module x\n", encoding="utf-8")
            script = root / "tools" / "build-engine.ps1"
            shutil.copy(ROOT / "tools" / "build-engine.ps1", script)
            log = root / "aufrufe.txt"
            (root / "stub" / "git.cmd").write_text(GIT_STUB, encoding="oem")
            (root / "stub" / "go.cmd").write_text(GO_STUB.format(log=log), encoding="oem")
            env = dict(os.environ, PATH=f"{root / 'stub'};{os.environ['PATH']}")

            completed = subprocess.run(
                [usbdcim._powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", str(script), "-Source", str(root / "src"), "-Destination", str(root / "out")],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                env=env, timeout=60, creationflags=usbdcim.CREATE_NO_WINDOW,
            )
            output = usbdcim._decode(completed.stdout)
            self.assertEqual(completed.returncode, 0, output)
            self.assertIn("Fertig:", output)
            self.assertIn("go build", log.read_text(encoding="oem"))


if __name__ == "__main__":
    unittest.main()
