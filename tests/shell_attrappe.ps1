# Attrappe für Shell.Application: ruft ein Skript aus assets\ auf und schiebt
# ihm statt der Windows-Shell ein nachgebildetes MTP-Gerät unter. So lassen sich
# Fälle prüfen, die von Gerät und Explorer-Einstellungen abhängen, ohne ein
# Gerät anzusprechen.
#
#   -Modus normal          Kopie ist sofort vollständig
#   -Modus langsam         Datei k ist sofort sichtbar, aber erst nach
#                          (k + 1) * Sekunden vollständig
#   -Modus stockt          Datei wird sichtbar, aber nie vollständig
#   -OhneEndung            Anzeigename ohne Dateiendung (Windows-Vorgabe)
#   -OhneDateiname         Gerät kennt System.FileName nicht
#   -Baum <datei.json>     Geräte unter "Dieser PC" für find-frame-device.ps1

param(
    [Parameter(Mandatory = $true)][string]$Skript,
    [string]$Modus = 'normal',
    [double]$Sekunden = 1,
    [switch]$OhneEndung,
    [switch]$OhneDateiname,
    [string]$Baum,
    [string]$DcimPath,
    [string]$ListFile,
    [int]$WaitSeconds = 180,
    [int]$MaxSeconds = 0
)

$global:Attrappe = @{
    Modus = $Modus; Sekunden = $Sekunden; OhneEndung = [bool]$OhneEndung
    OhneDateiname = [bool]$OhneDateiname; Ziel = $DcimPath; Offen = @(); Start = $null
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
                New-AttrappenObjekt @{ Name = $anzeige; Voll = $datei.Name; Size = $datei.Length; IsFolder = $false } @{
                    ExtendedProperty = {
                        param($eigenschaft)
                        if ($eigenschaft -eq 'System.Size') { return $this.Size }
                        if ($eigenschaft -eq 'System.FileName' -and -not $global:Attrappe.OhneDateiname) {
                            return $this.Voll
                        }
                        return $null
                    }
                }
            }
        }
        CopyHere = {
            param($quelle, $schalter)
            $a = $global:Attrappe
            $ziel = Join-Path $a.Ziel ([System.IO.Path]::GetFileName($quelle))
            if ($a.Modus -eq 'normal') { Copy-Item -LiteralPath $quelle -Destination $ziel -Force; return }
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
        GetFolder = (New-AttrappenObjekt @{ Kinder = @($knoten.children) } @{
            Items = { foreach ($kind in $this.Kinder) { if ($kind) { Get-Knoten $kind } } }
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
        if (Test-Path -LiteralPath $pfad) { return Get-ZielOrdner }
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
else { & $Skript -DcimPath $DcimPath -ListFile $ListFile -WaitSeconds $WaitSeconds -MaxSeconds $MaxSeconds }
