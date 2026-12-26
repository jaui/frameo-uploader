# Baut die Übertragungs-Engine "unframeo" aus dem geprüften Quelltext in
# third_party\unframeo und legt sie nach bin\unframeo.exe.
#
#   powershell -ExecutionPolicy Bypass -File tools\build-engine.ps1
#
# Voraussetzung: Go (Version laut third_party\unframeo\go.mod oder neuer,
# https://go.dev/dl/). Es wird nichts von GitHub geholt. third_party\unframeo
# ist ein Git-Submodul (Fork github.com/jaui/unframeo, Remote "upstream" =
# borje/unframeo), gepinnt auf den geprüften Commit; neue Stände werden
# bewusst eingespielt, vorher geprüft und der Pin im Hauptrepo committet.

param(
    [string]$Source = "",
    [string]$Destination = "",
    # Feste Go-Version (Sicherheitsupdates der Standardbibliothek). Go lädt sie
    # bei Bedarf als Modul golang.org/toolchain und prüft sie gegen
    # sum.golang.org. "local" nimmt das installierte Go.
    [string]$Toolchain = "go1.26.11"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $Source) { $Source = Join-Path $root "third_party\unframeo" }
if (-not $Destination) { $Destination = Join-Path $root "bin" }

if (-not (Get-Command go -ErrorAction SilentlyContinue)) {
    throw "Go wurde nicht gefunden. Bitte von https://go.dev/dl/ installieren."
}
if (-not (Test-Path (Join-Path $Source "go.mod"))) {
    throw "Quelltext fehlt: $Source`n" +
          "git submodule update --init third_party/unframeo"
}

# Nur zur Anzeige. Mit "Stop" bräche PowerShell 5.1 ab, sobald git auf stderr
# schreibt, z. B. bei Quelltext aus einem Archiv ohne .git.
function Get-GitOutput {
    $ErrorActionPreference = "Continue"
    git -C $Source @args 2>$null
}

if (Get-Command git -ErrorAction SilentlyContinue) {
    $commit = Get-GitOutput rev-parse HEAD
    if ($commit) { Write-Host "Stand:  $($commit.Trim())" }
    $dirty = Get-GitOutput status --porcelain
    if ($dirty) { Write-Warning "third_party\unframeo hat lokale Änderungen:`n$dirty" }
}

# Feste Toolchain, kein cgo, go.mod/go.sum unverändert.
$env:GOTOOLCHAIN = $Toolchain
$env:CGO_ENABLED = "0"
$env:GOFLAGS = "-mod=readonly"

New-Item -ItemType Directory -Force -Path $Destination | Out-Null
$exe = Join-Path $Destination "unframeo.exe"

Push-Location $Source
try {
    Write-Host "Go:     $(go version)"
    go mod verify
    if ($LASTEXITCODE -ne 0) { throw "go mod verify fehlgeschlagen." }

    Write-Host "Baue unframeo.exe ..."
    go build -trimpath -ldflags "-s -w" -o $exe ./cmd/unframeo
    if ($LASTEXITCODE -ne 0) { throw "go build fehlgeschlagen." }
}
finally {
    Pop-Location
}

$size = [math]::Round((Get-Item $exe).Length / 1MB, 1)
$sha = [System.Security.Cryptography.SHA256]::Create()
$stream = [System.IO.File]::OpenRead($exe)
try { $hash = -join ($sha.ComputeHash($stream) | ForEach-Object { $_.ToString("x2") }) }
finally { $stream.Dispose(); $sha.Dispose() }
Write-Host "Fertig: $exe ($size MB)"
Write-Host "SHA256: $hash"
Write-Host "Bitte Stand, Go-Version und SHA256 in bin\ENGINE.txt eintragen."
