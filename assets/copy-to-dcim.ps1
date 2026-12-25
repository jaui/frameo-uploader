# Kopiert Dateien in einen Ordner eines MTP-Geräts (z. B. DCIM des Rahmens).
# MTP kennt keine Laufwerksbuchstaben, deshalb läuft der Kopiervorgang über
# das Shell-Objekt. Der Aufruf ist asynchron; das Skript wartet, bis alle
# Dateien im Zielordner vollständig sind (Name und Größe stimmen, die Quelle
# wird nicht mehr gelesen) – endet es früher, bricht die Shell-Kopie ab.
#
# Aufruf:
#   copy-to-dcim.ps1 -DcimPath "::{...}\DCIM" -ListFile C:\...\liste.txt
#                    [-WaitSeconds 180] [-MaxSeconds 0]
#
# WaitSeconds: so lange wird ohne jeden Fortschritt gewartet.
# MaxSeconds:  Obergrenze für den ganzen Lauf (0 = keine).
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
#   UNSURE  <i> <zielname>     (im Ziel sichtbar, aber nicht als vollständig bestätigt)
#   MISSING <i> <pfad>         ERROR   <meldung>

param(
    [Parameter(Mandatory = $true)][string]$DcimPath,
    [Parameter(Mandatory = $true)][string]$ListFile,
    [int]$WaitSeconds = 180,
    [int]$MaxSeconds = 0
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'Stop'
$clock = [System.Diagnostics.Stopwatch]::StartNew()

$shell = New-Object -ComObject Shell.Application
$dest = $shell.NameSpace($DcimPath)
if ($null -eq $dest) {
    Write-Output "ERROR`tDCIM-Ordner am Gerät nicht gefunden."
    exit 2
}

$files = @(Get-Content -LiteralPath $ListFile -Encoding UTF8)

function Read-ShellProperty($item, [string]$name) {
    try { return $item.ExtendedProperty($name) } catch { return $null }
}

function Test-SourceFree([string]$path) {
    # Solange die Shell kopiert, hält sie die Quelldatei geöffnet.
    try {
        [System.IO.File]::Open($path, 'Open', 'Read', 'None').Dispose()
        return $true
    }
    catch { return $false }
}

# Trägt bei allen offenen Einträgen ein, wie viele Bytes im Ziel liegen
# (-1 = noch nicht sichtbar, 0 = Größe unbekannt).
function Update-Arrival {
    $wanted = @{}
    foreach ($entry in $expected) {
        if ($entry.Done) { continue }
        $entry.Arrived = [long]-1
        foreach ($key in @($entry.Name, $entry.Base) | Select-Object -Unique) {
            if (-not $wanted.ContainsKey($key)) { $wanted[$key] = New-Object System.Collections.ArrayList }
            [void]$wanted[$key].Add($entry)
        }
    }
    foreach ($item in @($dest.Items())) {
        # Name ist der Anzeigename; je nach Explorer-Einstellung ohne Endung.
        if (-not $wanted.ContainsKey($item.Name)) { continue }
        $full = Read-ShellProperty $item 'System.FileName'
        $size = Read-ShellProperty $item 'System.Size'
        if ($null -eq $size) { $size = $item.Size }
        foreach ($entry in $wanted[$item.Name]) {
            if ($full -and $full -ne $entry.Name) { continue }
            if ($entry.Arrived -lt 0 -or [long]$size -eq $entry.Bytes) { $entry.Arrived = [long]$size }
        }
    }
}

# Namen, die schon belegt sind (auf dem Gerät oder in diesem Durchgang).
# Nennt das Gerät den vollständigen Dateinamen nicht, kann im Anzeigenamen die
# Endung fehlen: dann gilt schon der gleiche Name ohne Endung als belegt.
$taken = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
$takenBases = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
foreach ($item in @($dest.Items())) {
    $full = Read-ShellProperty $item 'System.FileName'
    if ($full) { [void]$taken.Add($full) }
    else {
        [void]$taken.Add($item.Name)
        [void]$takenBases.Add($item.Name)
    }
}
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
        while ($taken.Contains($target) -or
               $takenBases.Contains([System.IO.Path]::GetFileNameWithoutExtension($target))) {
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
        $wasFree = Test-SourceFree $src
        $dest.CopyHere($src, 0x14)
        [void]$expected.Add([pscustomobject]@{
            Index = $i; Name = $target; Base = [System.IO.Path]::GetFileNameWithoutExtension($target)
            Source = $src; WasFree = $wasFree; Bytes = (Get-Item -LiteralPath $src -Force).Length
            Arrived = [long]-1; Done = $false
        })
        Write-Output "QUEUED`t$i`t$target"
    }

    # Auf die (asynchrone) Übernahme durch das Gerät warten. Die Frist beginnt
    # neu, sobald eine Datei fertig wird oder wächst.
    $state = ''
    $lastProgress = $clock.Elapsed.TotalSeconds
    while ($true) {
        Update-Arrival
        foreach ($entry in $expected) {
            if ($entry.Done -or $entry.Arrived -ne $entry.Bytes) { continue }
            if ($entry.WasFree -and -not (Test-SourceFree $entry.Source)) { continue }
            $entry.Done = $true
            Write-Output "COPIED`t$($entry.Index)`t$($entry.Name)"
        }
        $open = @($expected | Where-Object { -not $_.Done })
        if ($open.Count -eq 0) { break }

        $now = $clock.Elapsed.TotalSeconds
        $newState = ($open | ForEach-Object { "$($_.Index):$($_.Arrived)" }) -join ' '
        if ($newState -ne $state) { $state = $newState; $lastProgress = $now }
        if ($now - $lastProgress -ge $WaitSeconds) { break }
        if ($MaxSeconds -gt 0 -and $now -ge $MaxSeconds) { break }
        Start-Sleep -Milliseconds 400
    }

    foreach ($entry in $open) {
        if ($entry.Arrived -ge 0) { Write-Output "UNSURE`t$($entry.Index)`t$($entry.Name)" }
        else { Write-Output "FAILED`t$($entry.Index)`t$($entry.Name)" }
    }
}
finally {
    if (Test-Path -LiteralPath $staging) {
        Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
    }
}
