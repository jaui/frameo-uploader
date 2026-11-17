# Baut aus dem Python-Quelltext eine eigenständige Windows-Anwendung
# (dist\FrameoUploader.exe). Python muss dafür nicht installiert bleiben.
#
#   powershell -ExecutionPolicy Bypass -File tools\build-exe.ps1

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

Write-Host "Prüfe Abhängigkeiten ..."
python -c "import PIL, PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installiere pillow und pyinstaller ..."
    python -m pip install --upgrade pillow pyinstaller
}

if (-not (Test-Path "bin\unframeo.exe")) {
    throw "bin\unframeo.exe fehlt. Zuerst tools\build-engine.ps1 ausführen."
}

$dnd = "false"
python -c "import tkinterdnd2" 2>$null
if ($LASTEXITCODE -eq 0) { $dnd = "true" }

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
