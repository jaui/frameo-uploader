# Sucht am PC angeschlossene Geräte (MTP), die einen DCIM-Ordner anbieten.
# Ausgabe: JSON-Array mit { name, devicePath, dcimPath }.
#
# Der Frameo-Rahmen erscheint unter "Dieser PC", sobald am Rahmen
# Einstellungen -> Fotos verwalten -> "Von Computer übertragen" aktiv ist.

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'SilentlyContinue'

$shell = New-Object -ComObject Shell.Application
$root = $shell.NameSpace(17)   # "Dieser PC"
if ($null -eq $root) { '[]'; exit 0 }

$devices = New-Object System.Collections.ArrayList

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

        $dcimPath = $null
        $children = @($namespace.Items())
        foreach ($child in $children) {
            if ($child.IsFolder -and $child.Name -ieq 'DCIM') {
                $dcimPath = $child.Path
                break
            }
        }

        # Nur echte Wechselmedien mit DCIM sind interessante Kandidaten;
        # Telefone werden mit aufgeführt, falls dort ebenfalls DCIM liegt.
        $entry = [ordered]@{
            name       = $item.Name
            devicePath = $devicePath
            dcimPath   = $dcimPath
            childCount = $children.Count
        }
        [void]$devices.Add($entry)
    }
    catch { }
}

if ($devices.Count -eq 0) {
    '[]'
}
else {
    ConvertTo-Json -InputObject @($devices) -Depth 4 -Compress
}
