# Kopiert Dateien in einen Ordner eines MTP-Geräts (z. B. DCIM des Rahmens).
# MTP kennt keine Laufwerksbuchstaben, deshalb läuft der Kopiervorgang über
# das Shell-Objekt. Der Aufruf ist asynchron; das Skript wartet, bis alle
# Dateien im Zielordner vollständig sind (Name und Größe stimmen, die Quelle
# wird nicht mehr gelesen) – endet es früher, bricht die Shell-Kopie ab.
# Nachgesehen wird auch schon zwischen den Übergaben: wird das Kabel gezogen oder
# abgebrochen, steht so fest, was bereits angekommen ist.
#
# Nicht jedes Gerät nennt Dateigrößen. Ohne Größe lässt sich nicht sagen, ob
# eine Datei vollständig ist; sie wird dann als UNSURE gemeldet, sobald die
# Quelle eine Weile nicht mehr gelesen wird.
#
# Aufruf:
#   copy-to-dcim.ps1 -DcimPath "::{...}\DCIM" -ListFile C:\...\liste.txt
#                    [-WaitSeconds 180] [-MaxSeconds 0] [-SettleSeconds 30]
#                    [-StagingDir C:\...\ordner] [-StopFile C:\...\stopp]
#
# WaitSeconds:   so lange wird ohne jeden Fortschritt gewartet.
# MaxSeconds:    Obergrenze für den ganzen Lauf (0 = keine).
# SettleSeconds: so lange darf sich im Ziel nichts mehr ändern, obwohl die
#                Quelle frei ist, bis die Datei als UNSURE aufgegeben wird. Nach
#                der doppelten Zeit endet der Lauf, wenn gar nichts mehr läuft.
# StagingDir:    Ordner für umbenannte Kopien; wird am Ende gelöscht.
# StopFile:      sobald es diese Datei gibt, bricht das Skript ab und meldet
#                noch, wie weit jede Datei gekommen ist.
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
#   COPIED  <i> <zielname>
#   FAILED  <i> <zielname>     (gar nicht erst an die Shell übergeben)
#   SEEN    <i> <zielname>     (im Ziel aufgetaucht, noch nicht fertig)
#   UNSURE  <i> <zielname>     (evtl. im Ziel, aber nicht als vollständig bestätigt)
#   MISSING <i> <pfad>         ERROR   <meldung>
#   WAIT    <offen> <sekunden ohne Fortschritt>   (alle paar Sekunden)

param(
    [Parameter(Mandatory = $true)][string]$DcimPath,
    [Parameter(Mandatory = $true)][string]$ListFile,
    [int]$WaitSeconds = 180,
    [int]$MaxSeconds = 0,
    [int]$SettleSeconds = 30,
    [string]$StagingDir = '',
    [string]$StopFile = ''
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

function Test-Stop { return $StopFile -and (Test-Path -LiteralPath $StopFile) }

function Test-Device {
    try { return $null -ne $shell.NameSpace($DcimPath) } catch { return $false }
}

function Test-HiddenItem([string]$name) {
    # Items() zeigt versteckte Dateien nicht, CopyHere würde sie überschreiben.
    if (-not $canParse) { return $false }
    try { return $null -ne $dest.ParseName($name) } catch { return $false }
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
        if (-not $size) { try { $size = $item.Size } catch { $size = 0 } }
        if (-not $size -or $size -lt 0) { $size = 0 }
        foreach ($entry in $wanted[$item.Name]) {
            if ($full -and $full -ne $entry.Name) { continue }
            if ($entry.Arrived -lt 0 -or [long]$size -eq $entry.Bytes) { $entry.Arrived = [long]$size }
        }
    }
}

# Sieht im Ziel nach und meldet, was sich ergeben hat. Als aufgegeben (UNSURE)
# gilt eine Datei nur mit $giveUp: solange noch Dateien übergeben werden, kann
# sie einfach noch nicht an der Reihe gewesen sein.
function Update-State([bool]$giveUp) {
    $start = $clock.Elapsed.TotalSeconds
    # Ein abgezogenes Gerät liefert einen leeren Ordner oder einen Fehler.
    try { Update-Arrival } catch { foreach ($entry in $expected) { $entry.Arrived = [long]-1 } }
    $now = $clock.Elapsed.TotalSeconds
    $script:lastPoll = $now
    $script:pollSeconds = $now - $start
    foreach ($entry in $expected) {
        if ($entry.Done) { continue }
        if (-not $entry.Seen) {
            if ($entry.Arrived -lt 0) { continue }
            $entry.Seen = $true
            Write-Output "SEEN`t$($entry.Index)`t$($entry.Name)"
        }
        # Die Quelle erst prüfen, wenn das Ziel sichtbar ist: dann hat die
        # Shell sie schon geöffnet, und die Prüfung kommt ihr nicht dazwischen.
        $entry.Free = Test-SourceFree $entry.Source
        $entryState = "$($entry.Arrived) $($entry.Free)"
        if ($entryState -ne $entry.State) {
            $entry.State = $entryState; $entry.Since = $now; $entry.Polls = 0
        }
        $entry.Polls++
        if (-not $entry.Free) { continue }
        if ($entry.Arrived -gt 0 -and $entry.Arrived -eq $entry.Bytes) {
            # Manche Geräte zeigen die volle Größe von Anfang an.
            if ($entry.Polls -lt 3) { continue }
            $result = 'COPIED'
        }
        elseif ($giveUp -and $now - $entry.Since -ge $SettleSeconds) { $result = 'UNSURE' }
        else { continue }
        $entry.Done = $true
        Write-Output "$result`t$($entry.Index)`t$($entry.Name)"
    }
}

# Namen, die schon belegt sind (auf dem Gerät oder in diesem Durchgang).
# Nennt das Gerät den vollständigen Dateinamen nicht, kann im Anzeigenamen die
# Endung fehlen: dann gilt schon der gleiche Name ohne Endung als belegt.
$taken = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
$takenBases = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
$pollSeconds = $clock.Elapsed.TotalSeconds
foreach ($item in @($dest.Items())) {
    $full = Read-ShellProperty $item 'System.FileName'
    if ($full) { [void]$taken.Add($full) }
    else {
        [void]$taken.Add($item.Name)
        [void]$takenBases.Add($item.Name)
    }
}
# Nur nutzbar, wenn das Gerät nicht zu jedem beliebigen Namen etwas findet.
$canParse = $true
$canParse = -not (Test-HiddenItem ([guid]::NewGuid().ToString('N') + '.jpg'))
$lastPoll = $clock.Elapsed.TotalSeconds
$pollSeconds = $lastPoll - $pollSeconds  # so lange dauert ein Blick ins Ziel
$staging = $StagingDir
if (-not $staging) {
    $staging = Join-Path ([System.IO.Path]::GetTempPath()) ("frameo-dcim-" + [guid]::NewGuid().ToString("N"))
}
$expected = New-Object System.Collections.ArrayList

try {
    for ($i = 0; $i -lt $files.Count; $i++) {
        if (Test-Stop) { break }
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
               $takenBases.Contains([System.IO.Path]::GetFileNameWithoutExtension($target)) -or
               (Test-HiddenItem $target)) {
            $target = "{0}_{1}{2}" -f $base, $n, $ext
            $n++
        }
        [void]$taken.Add($target)

        $queued = $false
        try {
            # Kabel gezogen: was noch nicht übergeben ist, kommt sicher nicht an.
            if (-not (Test-Device)) { throw 'Gerät nicht mehr da' }
            $src = $file
            if ($target -ne $leaf -or -not (Test-SourceFree $file)) {
                # CopyHere übernimmt den Quellnamen; für einen neuen Namen wird
                # eine umbenannte Kopie bereitgestellt. Ebenso, wenn ein anderes
                # Programm die Quelle geöffnet hält: sonst wäre nicht zu
                # erkennen, wann die Shell mit ihr fertig ist.
                if (-not (Test-Path -LiteralPath $staging)) {
                    New-Item -ItemType Directory -Path $staging | Out-Null
                }
                $src = Join-Path $staging $target
                Copy-Item -LiteralPath $file -Destination $src
                Set-ItemProperty -LiteralPath $src -Name IsReadOnly -Value $false
                if ($target -ne $leaf) { Write-Output "RENAMED`t$i`t$target" }
            }
            $bytes = (Get-Item -LiteralPath $src -Force).Length

            # 0x14 = 4 (kein Fortschrittsdialog) + 16 (Rückfragen bestätigen).
            # Überschreiben ist ausgeschlossen, weil $target noch nicht existiert.
            # Vorher melden: hängt schon CopyHere, ist die Datei nicht verloren.
            Write-Output "QUEUED`t$i`t$target"
            $queued = $true
            $dest.CopyHere($src, 0x14)
        }
        catch {
            # Eine einzelne Datei (verschwunden, gesperrt) hält den Rest nicht auf.
            # Scheitert erst CopyHere, kann schon etwas im Ziel liegen.
            if ($queued) { Write-Output "UNSURE`t$i`t$target" }
            else { Write-Output "FAILED`t$i`t$target" }
            continue
        }
        [void]$expected.Add([pscustomobject]@{
            Index = $i; Name = $target; Base = [System.IO.Path]::GetFileNameWithoutExtension($target)
            Source = $src; Bytes = $bytes; Arrived = [long]-1; Free = $false
            Seen = $false; State = ''; Since = 0.0; Polls = 0; Done = $false
        })
        # Bei vollen Ordnern dauert ein Blick ins Ziel lange: höchstens etwa ein
        # Zehntel der Zeit darauf verwenden.
        if ($clock.Elapsed.TotalSeconds - $lastPoll -ge [Math]::Max(0.4, 10 * $pollSeconds)) {
            Update-State $false
        }
    }

    # Auf die (asynchrone) Übernahme durch das Gerät warten. Die Frist beginnt
    # neu, sobald eine Datei fertig wird oder wächst.
    $state = ''
    $lastProgress = $clock.Elapsed.TotalSeconds
    $lastWait = $lastProgress
    foreach ($entry in $expected) { $entry.Since = $lastProgress }
    if ($lastProgress - $lastPoll -lt 0.4) { Start-Sleep -Milliseconds 400 }
    while ($true) {
        Update-State $true
        $now = $clock.Elapsed.TotalSeconds
        $open = @($expected | Where-Object { -not $_.Done })
        if ($open.Count -eq 0) { break }
        if (Test-Stop) {
            # Abbruch: nur noch bestätigen, was dem Anschein nach fertig ist. Das
            # aufrufende Programm wartet insgesamt fünf Sekunden (_STOP_SECONDS).
            $ready = @($open | Where-Object { $_.Free -and $_.Arrived -gt 0 -and $_.Arrived -eq $_.Bytes })
            $waited = ((Get-Date) - (Get-Item -LiteralPath $StopFile).LastWriteTime).TotalSeconds
            if ($ready.Count -eq 0 -or $waited + $pollSeconds -ge 3) { break }
            Start-Sleep -Milliseconds 400
            continue
        }

        $newState = ($open | ForEach-Object { "$($_.Index):$($_.Arrived)" }) -join ' '
        if ($newState -ne $state) { $state = $newState; $lastProgress = $now }
        $idle = $now - $lastProgress
        if ($idle -ge $WaitSeconds) { break }
        if ($MaxSeconds -gt 0 -and $now -ge $MaxSeconds) { break }
        # Liest die Shell keine einzige Quelle mehr, kommt auch nichts mehr an
        # (Kabel gezogen, Speicher voll).
        if ($idle -ge 2 * $SettleSeconds -and
            @($open | Where-Object { -not (Test-SourceFree $_.Source) }).Count -eq 0) { break }
        if ($now - $lastWait -ge 5) {
            $lastWait = $now
            Write-Output "WAIT`t$($open.Count)`t$([int]$idle)"
        }
        Start-Sleep -Milliseconds 400
    }

    # Übergeben, aber nicht bestätigt: auch wenn nichts zu sehen war (Kabel
    # gezogen), kann die Datei angekommen sein.
    foreach ($entry in $open) { Write-Output "UNSURE`t$($entry.Index)`t$($entry.Name)" }
}
finally {
    if (Test-Path -LiteralPath $staging) {
        Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
    }
}
