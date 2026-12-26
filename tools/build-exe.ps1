# Baut aus dem Python-Quelltext eine eigenständige Windows-Anwendung
# (dist\FrameoUploader.exe). Python muss dafür nicht installiert bleiben.
#
#   powershell -ExecutionPolicy Bypass -File tools\build-exe.ps1

$ErrorActionPreference = "Stop"

# Fragt nur nach, ob Python die Module findet. Ein fehlgeschlagener Import
# schriebe auf stderr, und das bräche unter PowerShell 5.1 das Skript ab.
function Test-PythonModule([string[]]$Name) {
    python -c "import sys, importlib.util as u; sys.exit(0 if all(map(u.find_spec, sys.argv[1:])) else 1)" @Name
    return $LASTEXITCODE -eq 0
}

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

Write-Host "Prüfe Abhängigkeiten ..."
if (-not (Test-PythonModule PIL, PyInstaller)) {
    Write-Host "Installiere pillow und pyinstaller ..."
    python -m pip install --upgrade pillow pyinstaller
}

if (-not (Test-Path "bin\unframeo.exe")) {
    throw "bin\unframeo.exe fehlt. Zuerst tools\build-engine.ps1 ausführen."
}

$dnd = "false"
if (Test-PythonModule tkinterdnd2) { $dnd = "true" }

$args = @(
    "-m", "PyInstaller",
    "--noconfirm",
    "--clean",
    "--windowed",
    "--onefile",
    "--name", "FrameoUploader",
    "--icon", "assets\icon.ico",
    "--add-data", "assets;assets",
    "--add-data", "bin;bin",
    # GPL: wer die EXE weitergibt, muss die Lizenztexte mitliefern.
    "--add-data", "licenses;licenses",
    "--add-data", "LICENSE;.",
    "--paths", "src",
    "--hidden-import", "PIL._tkinter_finder"
)

if ($dnd -eq "true") {
    $args += @("--collect-all", "tkinterdnd2")
}

$args += "run.pyw"

Write-Host "PyInstaller läuft (das dauert ein bis zwei Minuten) ..."
python @args
if ($LASTEXITCODE -ne 0) { throw "PyInstaller fehlgeschlagen." }

$exe = "dist\FrameoUploader.exe"
$size = [math]::Round((Get-Item $exe).Length / 1MB, 1)
Write-Host "Fertig: $exe ($size MB)"
