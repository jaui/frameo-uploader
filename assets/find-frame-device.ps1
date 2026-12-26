# Sucht am PC angeschlossene Geräte (MTP), die einen DCIM-Ordner anbieten.
# Ausgabe: JSON-Array mit { name, devicePath, dcimPath }.
#
# MTP-Geräte zeigen zuerst ihre Speicher ("Interner Speicher", "SD-Karte");
# DCIM liegt eine Ebene darunter. Je gefundenem DCIM-Ordner ein Eintrag.
#
# Der Frameo-Rahmen erscheint unter "Dieser PC", sobald am Rahmen
# Einstellungen -> Fotos verwalten -> "Von Computer übertragen" aktiv ist.

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'SilentlyContinue'

$shell = New-Object -ComObject Shell.Application
$root = $shell.NameSpace(17)   # "Dieser PC"
if ($null -eq $root) { '[]'; exit 0 }

$devices = New-Object System.Collections.ArrayList

function Find-Dcim($items, [string]$label) {
    foreach ($entry in $items) {
        if ($entry.IsFolder -and $entry.Name -ieq 'DCIM') {
            return @{ name = $label; dcimPath = $entry.Path }
        }
    }
}

foreach ($item in $root.Items()) {
    try {
        if (-not $item.IsFolder) { continue }
        $devicePath = $item.Path
        if (-not $devicePath) { continue }

        # Laufwerke (C:\), Netzlaufwerke (\\) und Ordner überspringen.
        if ($devicePath -match '^[A-Za-z]:') { continue }
        if ($devicePath -match '^\\\\') { continue }
        if ($devicePath -notmatch '^::') { continue }

        $namespace = $shell.NameSpace($devicePath)
        if ($null -eq $namespace) { continue }

        $children = @($namespace.Items())
        $found = @(Find-Dcim $children $item.Name)
        if ($found.Count -eq 0) {
            foreach ($child in $children) {
                # Ein nicht lesbarer Speicher (leerer SD-Schacht) darf die
                # übrigen nicht verdecken.
                try {
                    if (-not $child.IsFolder) { continue }
                    $found += @(Find-Dcim @($child.GetFolder.Items()) "$($item.Name) – $($child.Name)")
                }
                catch { }
            }
        }
        if ($found.Count -eq 0) { $found = @(@{ name = $item.Name; dcimPath = $null }) }

        # Nur echte Wechselmedien mit DCIM sind interessante Kandidaten;
        # Telefone werden mit aufgeführt, falls dort ebenfalls DCIM liegt.
        foreach ($hit in $found) {
            $entry = [ordered]@{
                name       = $hit.name
                devicePath = $devicePath
                dcimPath   = $hit.dcimPath
                childCount = $children.Count
            }
            [void]$devices.Add($entry)
        }
    }
    catch { }
}

if ($devices.Count -eq 0) {
    '[]'
}
else {
    ConvertTo-Json -InputObject @($devices) -Depth 4 -Compress
}
