# Attrappe für Shell.Application: ruft ein Skript aus assets\ auf und schiebt
# ihm statt der Windows-Shell ein nachgebildetes MTP-Gerät unter. So lassen sich
# Fälle prüfen, die von Gerät und Explorer-Einstellungen abhängen, ohne ein
# Gerät anzusprechen.
#
#   -Modus normal          Kopie ist sofort vollständig
#   -Modus langsam         Datei k ist sofort sichtbar, aber erst nach
#                          (k + 1) * Sekunden vollständig
#   -Modus stockt          Datei wird sichtbar, aber nie vollständig
#   -Modus haengt          wie "stockt", die Quelle bleibt dabei geöffnet
#   -Modus vorab           wie "haengt", das Gerät nennt schon die volle Größe
#   -Modus unsichtbar      wie "haengt", im Ziel ist noch nichts zu sehen
#   -Modus nichts          im Ziel kommt nichts an
#   -Modus abgezogen       jede Kopie dauert Sekunden, CopyHere wartet darauf;
#                          bei der vierten wird das Kabel gezogen
#   -Modus wirft           CopyHere bricht mitten in jeder Datei mit Fehler ab
#   -Modus voll            wie "abgezogen", ohne Ende; auch jeder Blick in den
#                          Ordner dauert Sekunden, die Zahl steht am Ende
#   -OhneGroesse           Gerät nennt keine Dateigrößen
#   -OhneEndung            Anzeigename ohne Dateiendung (Windows-Vorgabe)
#   -OhneDateiname         Gerät kennt System.FileName nicht
#   -Baum <datei.json>     Geräte unter "Dieser PC" für find-frame-device.ps1;
#                          ein Knoten mit "defekt" lässt sich nicht öffnen

param(
    [Parameter(Mandatory = $true)][string]$Skript,
    [string]$Modus = 'normal',
    [double]$Sekunden = 1,
    [switch]$OhneEndung,
    [switch]$OhneDateiname,
    [switch]$OhneGroesse,
    [string]$Baum,
    [string]$DcimPath,
    [string]$ListFile,
    [int]$WaitSeconds = 180,
    [int]$MaxSeconds = 0,
    [int]$SettleSeconds,
    [string]$StagingDir,
    [string]$StopFile
)

$global:Attrappe = @{
    Modus = $Modus; Sekunden = $Sekunden; OhneEndung = [bool]$OhneEndung
    OhneDateiname = [bool]$OhneDateiname; OhneGroesse = [bool]$OhneGroesse
    Ziel = $DcimPath; Offen = @(); Start = $null; Quellen = @()
    Zahl = 0; Weg = $false; Abfragen = 0
}

function global:New-AttrappenObjekt([hashtable]$werte, [hashtable]$methoden) {
    $objekt = [pscustomobject]$werte
    foreach ($name in $methoden.Keys) {
        Add-Member -InputObject $objekt -MemberType ScriptMethod -Name $name -Value $methoden[$name]
    }
    return $objekt
}

function global:Get-ZielOrdner {
    New-AttrappenObjekt @{} @{
        Items = {
            # Fällige Kopien abschließen, dann den Ordnerinhalt zeigen.
            $a = $global:Attrappe
            $a.Abfragen++
            if ($a.Weg) { return }
            if ($a.Modus -eq 'voll') { Start-Sleep -Milliseconds (1000 * $a.Sekunden) }
            if ($a.Modus -eq 'langsam') {
                for ($k = 0; $k -lt $a.Offen.Count; $k++) {
                    $faellig = $a.Start.AddSeconds(($k + 1) * $a.Sekunden)
                    if ((Get-Date) -ge $faellig) {
                        Copy-Item -LiteralPath $a.Offen[$k].Quelle -Destination $a.Offen[$k].Ziel -Force
                    }
                }
            }
            foreach ($datei in Get-ChildItem -LiteralPath $a.Ziel -File) {
                $anzeige = if ($a.OhneEndung) { $datei.BaseName } else { $datei.Name }
                $groesse = if ($a.OhneGroesse) { 0 } else { $datei.Length }
                New-AttrappenObjekt @{ Name = $anzeige; Voll = $datei.Name; Size = $groesse; IsFolder = $false } @{
                    ExtendedProperty = {
                        param($eigenschaft)
                        if ($eigenschaft -eq 'System.Size' -and -not $global:Attrappe.OhneGroesse) {
                            return $this.Size
                        }
                        if ($eigenschaft -eq 'System.FileName' -and -not $global:Attrappe.OhneDateiname) {
                            return $this.Voll
                        }
                        return $null
                    }
                }
            }
        }
        ParseName = {
            param($name)
            $datei = Join-Path $global:Attrappe.Ziel $name
            if (Test-Path -LiteralPath $datei) { return Get-Item -LiteralPath $datei -Force }
            return $null
        }
        CopyHere = {
            param($quelle, $schalter)
            $a = $global:Attrappe
            $ziel = Join-Path $a.Ziel ([System.IO.Path]::GetFileName($quelle))
            if ($a.Modus -in 'abgezogen', 'voll') {
                $a.Zahl++
                Start-Sleep -Milliseconds (1000 * $a.Sekunden)
                if ($a.Modus -eq 'abgezogen' -and $a.Zahl -gt 3) { $a.Weg = $true; return }
                Copy-Item -LiteralPath $quelle -Destination $ziel
                return
            }
            if ($a.Modus -eq 'wirft') {
                [System.IO.File]::WriteAllBytes($ziel, [byte[]]@(1))
                throw 'Ein an das System angeschlossenes Gerät funktioniert nicht.'
            }
            if ($a.Modus -eq 'normal') { Copy-Item -LiteralPath $quelle -Destination $ziel -Force; return }
            if ($a.Modus -eq 'nichts') { return }
            if ($a.Modus -in 'haengt', 'vorab', 'unsichtbar') {
                $a.Quellen += [System.IO.File]::Open($quelle, 'Open', 'Read', 'Read')
                if ($a.Modus -eq 'unsichtbar') { return }
                $laenge = if ($a.Modus -eq 'vorab') { (Get-Item -LiteralPath $quelle).Length } else { 1 }
                [System.IO.File]::WriteAllBytes($ziel, (Microsoft.PowerShell.Utility\New-Object byte[] $laenge))
                return
            }
            if ($null -eq $a.Start) { $a.Start = Get-Date }
            [System.IO.File]::WriteAllBytes($ziel, [byte[]]@(1))
            $a.Offen += , @{ Quelle = $quelle; Ziel = $ziel }
        }
    }
}

# Knoten aus der JSON-Datei: { name, path, folder, children }
function global:Get-Knoten($knoten) {
    New-AttrappenObjekt @{
        Name = $knoten.name; Path = $knoten.path; IsFolder = [bool]$knoten.folder; Kinder = @($knoten.children)
        GetFolder = (New-AttrappenObjekt @{ Kinder = @($knoten.children); Defekt = [bool]$knoten.defekt } @{
            Items = {
                if ($this.Defekt) { throw 'Das Gerät ist nicht bereit.' }
                foreach ($kind in $this.Kinder) { if ($kind) { Get-Knoten $kind } }
            }
        })
    } @{}
}

$global:AttrappeShell = New-AttrappenObjekt @{} @{
    NameSpace = {
        param($pfad)
        if ($Baum) {
            $geraete = @(Get-Content -LiteralPath $Baum -Raw -Encoding UTF8 | ConvertFrom-Json | ForEach-Object { $_ })
            if ($pfad -eq 17) { return (Get-Knoten ([pscustomobject]@{ children = $geraete })).GetFolder }
            foreach ($geraet in $geraete) { if ($geraet.path -eq $pfad) { return (Get-Knoten $geraet).GetFolder } }
            return $null
        }
        if (-not $global:Attrappe.Weg -and (Test-Path -LiteralPath $pfad)) { return Get-ZielOrdner }
        return $null
    }
}

# Ersetzt das Cmdlet; alles außer Shell.Application läuft wie gewohnt.
function global:New-Object {
    param([Parameter(Position = 0)][string]$TypeName, [Parameter(Position = 1)][object[]]$ArgumentList, [string]$ComObject)
    if ($ComObject) { return $global:AttrappeShell }
    if ($ArgumentList) {
        return , (Microsoft.PowerShell.Utility\New-Object -TypeName $TypeName -ArgumentList $ArgumentList)
    }
    return , (Microsoft.PowerShell.Utility\New-Object -TypeName $TypeName)
}

if ($Baum) { & $Skript }
else {
    $weitere = @{}
    foreach ($name in 'SettleSeconds', 'StagingDir', 'StopFile') {
        if ($PSBoundParameters.ContainsKey($name)) { $weitere[$name] = $PSBoundParameters[$name] }
    }
    & $Skript -DcimPath $DcimPath -ListFile $ListFile -WaitSeconds $WaitSeconds -MaxSeconds $MaxSeconds @weitere
    if ($Modus -eq 'voll') { Write-Output "ABFRAGEN`t$($global:Attrappe.Abfragen)" }
}
