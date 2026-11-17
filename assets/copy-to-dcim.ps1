# Kopiert Dateien in einen Ordner eines MTP-Geräts (z. B. DCIM des Rahmens).
# MTP kennt keine Laufwerksbuchstaben, deshalb läuft der Kopiervorgang über
# das Shell-Objekt. Der Aufruf ist asynchron; das Skript wartet, bis alle
# Dateien im Zielordner sichtbar sind.
#
# Aufruf:
#   copy-to-dcim.ps1 -DcimPath "::{...}\DCIM" -ListFile C:\...\liste.txt [-WaitSeconds 180]
#
# ListFile: UTF-8, ein vollständiger Pfad pro Zeile. (Eine Liste als
# Kommandozeilenargument kommt bei "powershell -File" nur als ein einziger
# String an und scheitert außerdem an Kommas im Pfad.)
#
# Bereits vorhandene Dateien im Zielordner werden NIE überschrieben: bei
# gleichem Namen wird die neue Datei als "name_2.jpg", "name_3.jpg" … kopiert.
#
# Ausgabe (tab-getrennt, Index = Zeile in ListFile ab 0):
#   QUEUED  <i> <zielname>     RENAMED <i> <zielname>
#   COPIED  <i> <zielname>     FAILED  <i> <zielname>
#   MISSING <i> <pfad>         ERROR   <meldung>

param(
    [Parameter(Mandatory = $true)][string]$DcimPath,
    [Parameter(Mandatory = $true)][string]$ListFile,
    [int]$WaitSeconds = 180
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'Stop'

$shell = New-Object -ComObject Shell.Application
$dest = $shell.NameSpace($DcimPath)
if ($null -eq $dest) {
    Write-Output "ERROR`tDCIM-Ordner am Gerät nicht gefunden."
    exit 2
}

$files = @(Get-Content -LiteralPath $ListFile -Encoding UTF8)

function Get-PresentNames {
    $set = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($item in @($dest.Items())) { [void]$set.Add($item.Name) }
    return , $set
}

# Namen, die schon belegt sind (auf dem Gerät oder in diesem Durchgang).
$taken = Get-PresentNames
$staging = Join-Path ([System.IO.Path]::GetTempPath()) ("frameo-dcim-" + [guid]::NewGuid().ToString("N"))
$expected = New-Object System.Collections.ArrayList

try {
    for ($i = 0; $i -lt $files.Count; $i++) {
        $file = $files[$i]
        if ([string]::IsNullOrWhiteSpace($file)) { continue }
        if (-not (Test-Path -LiteralPath $file -PathType Leaf)) {
            Write-Output "MISSING`t$i`t$file"
            continue
        }

        $leaf = [System.IO.Path]::GetFileName($file)
        $base = [System.IO.Path]::GetFileNameWithoutExtension($file)
        $ext = [System.IO.Path]::GetExtension($file)
        $target = $leaf
        $n = 2
        while ($taken.Contains($target)) {
            $target = "{0}_{1}{2}" -f $base, $n, $ext
            $n++
        }
        [void]$taken.Add($target)

        $src = $file
        if ($target -ne $leaf) {
            # CopyHere übernimmt den Quellnamen; für einen neuen Namen wird
            # eine umbenannte Kopie bereitgestellt.
            if (-not (Test-Path -LiteralPath $staging)) {
                New-Item -ItemType Directory -Path $staging | Out-Null
            }
            $src = Join-Path $staging $target
            Copy-Item -LiteralPath $file -Destination $src
            Write-Output "RENAMED`t$i`t$target"
        }

        # 0x14 = 4 (kein Fortschrittsdialog) + 16 (Rückfragen bestätigen).
        # Überschreiben ist ausgeschlossen, weil $target noch nicht existiert.
        $dest.CopyHere($src, 0x14)
        [void]$expected.Add([pscustomobject]@{ Index = $i; Name = $target })
        Write-Output "QUEUED`t$i`t$target"
    }

    # Auf die (asynchrone) Übernahme durch das Gerät warten.
    $deadline = (Get-Date).AddSeconds($WaitSeconds)
    while ((Get-Date) -lt $deadline) {
        $present = Get-PresentNames
        $missing = @($expected | Where-Object { -not $present.Contains($_.Name) })
        if ($missing.Count -eq 0) { break }
        Start-Sleep -Milliseconds 400
    }

    $present = Get-PresentNames
    foreach ($entry in $expected) {
        if ($present.Contains($entry.Name)) { Write-Output "COPIED`t$($entry.Index)`t$($entry.Name)" }
        else { Write-Output "FAILED`t$($entry.Index)`t$($entry.Name)" }
    }
}
finally {
    if (Test-Path -LiteralPath $staging) {
        Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
    }
}
