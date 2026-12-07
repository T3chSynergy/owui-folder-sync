#Requires -Version 5.1
#Requires -Modules ActiveDirectory
<#
.SYNOPSIS
    Legt im Active Directory das gMSA für owui-folder-sync an (AD-Seite).

.DESCRIPTION
    Auszuführen von einem Domänen-Administrator (bzw. einem Konto mit Rechten,
    Dienstkonten und Gruppen anzulegen) auf einem Rechner mit dem
    PowerShell-Modul ActiveDirectory (RSAT), z. B. einem Domänencontroller.

    Das Skript ist idempotent und kann gefahrlos erneut ausgeführt werden:

    1. Prüft, ob es einen KDS-Stammschlüssel gibt (Voraussetzung für gMSA).
       Fehlt er, wird er nur mit -CreateKdsRootKey angelegt.
    2. Legt das gMSA an oder ergänzt die Liste der Server, die sein Kennwort
       abrufen dürfen (es werden keine vorhandenen Server entfernt).
    3. Legt optional eine Sicherheitsgruppe für den Lesezugriff auf die Shares
       an und nimmt das gMSA dort auf. Diese Gruppe bekommt dann auf den
       Fileservern Leserechte (Freigabe und NTFS), siehe
       docs/installation-windows.md.

    Das Skript ändert keine Rechte auf den Fileservern.

.PARAMETER Name
    Name des gMSA (ohne "$", höchstens 15 Zeichen). Vorgabe: gmsa-owuisync

.PARAMETER ComputerName
    Ein oder mehrere Server, auf denen owui-folder-sync läuft und die das
    Kennwort des gMSA abrufen dürfen.

.PARAMETER ReadGroupName
    Name der Sicherheitsgruppe für den Lesezugriff auf die Shares. Leer lassen,
    um keine Gruppe anzulegen (dann das gMSA direkt berechtigen).
    Vorgabe: owui-folder-sync-Lesen

.PARAMETER Path
    Optional: OU (Distinguished Name), in der gMSA und Gruppe angelegt werden.
    Ohne Angabe: Container "Managed Service Accounts" bzw. "Users".

.PARAMETER CreateKdsRootKey
    Legt einen KDS-Stammschlüssel an, falls es noch keinen gibt. Das ist eine
    einmalige, domänenweite Einstellung. Der Schlüssel ist erst nach der
    AD-Replikation nutzbar (Microsoft nennt bis zu 10 Stunden).

.EXAMPLE
    .\New-OwuiGmsa.ps1 -ComputerName SRV-OWUISYNC01

.EXAMPLE
    .\New-OwuiGmsa.ps1 -ComputerName SRV-OWUISYNC01, SRV-OWUISYNC02 -Path 'OU=Dienstkonten,DC=firma,DC=local'
#>
[CmdletBinding()]
param(
    [ValidateLength(1, 15)]
    [ValidatePattern('^[A-Za-z0-9-]+$')]
    [string] $Name = 'gmsa-owuisync',

    [Parameter(Mandatory)]
    [string[]] $ComputerName,

    [string] $ReadGroupName = 'owui-folder-sync-Lesen',

    [string] $Path,

    [switch] $CreateKdsRootKey
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Write-Step([string] $Message) {
    Write-Host ''
    Write-Host "==> $Message" -ForegroundColor Cyan
}

Import-Module ActiveDirectory
$domain = Get-ADDomain

# 1. KDS-Stammschlüssel -------------------------------------------------------
Write-Step 'KDS-Stammschlüssel prüfen'
$kds = @(Get-KdsRootKey)
if ($kds.Count -eq 0) {
    if (-not $CreateKdsRootKey) {
        throw ('In der Domäne gibt es noch keinen KDS-Stammschlüssel. Er ist Voraussetzung für gMSA. ' +
            'Skript mit -CreateKdsRootKey erneut starten (domänenweite, einmalige Einstellung) ' +
            'und danach die AD-Replikation abwarten.')
    }
    Add-KdsRootKey -EffectiveImmediately | Out-Null
    Write-Warning ('KDS-Stammschlüssel angelegt. Er ist erst nach der AD-Replikation nutzbar ' +
        '(bis zu 10 Stunden). Das gMSA wird trotzdem angelegt; Test-ADServiceAccount auf dem Server ' +
        'kann bis dahin fehlschlagen.')
}
else {
    $usable = @($kds | Where-Object { $_.EffectiveTime -le (Get-Date) })
    if ($usable.Count -eq 0) {
        Write-Warning "Es gibt einen KDS-Stammschlüssel, er wird aber erst ab $($kds[0].EffectiveTime) wirksam."
    }
    else {
        Write-Host '    OK: KDS-Stammschlüssel vorhanden.' -ForegroundColor Green
    }
}

# 2. Server auflösen ----------------------------------------------------------
Write-Step 'Server auflösen'
$computers = foreach ($c in $ComputerName) {
    $obj = Get-ADComputer -Identity $c
    Write-Host "    $($obj.Name) ($($obj.DistinguishedName))"
    $obj
}

# 3. gMSA anlegen oder ergänzen ----------------------------------------------
Write-Step "gMSA '$Name' anlegen bzw. prüfen"
$gmsa = Get-ADServiceAccount -Filter "Name -eq '$Name'" -Properties PrincipalsAllowedToRetrieveManagedPassword
if (-not $gmsa) {
    $params = @{
        Name                                       = $Name
        DNSHostName                                = "$Name.$($domain.DNSRoot)"
        PrincipalsAllowedToRetrieveManagedPassword = @($computers)
        KerberosEncryptionType                     = 'AES128', 'AES256'
        Description                                = 'owui-folder-sync: Lesezugriff auf Fileserver, geplante Aufgabe'
        Enabled                                    = $true
    }
    if ($Path) { $params.Path = $Path }
    New-ADServiceAccount @params
    $gmsa = Get-ADServiceAccount -Identity $Name -Properties PrincipalsAllowedToRetrieveManagedPassword
    Write-Host "    OK: gMSA angelegt: $($gmsa.DistinguishedName)" -ForegroundColor Green
}
else {
    $existing = @($gmsa.PrincipalsAllowedToRetrieveManagedPassword)
    $missing = @($computers | Where-Object { $existing -notcontains $_.DistinguishedName })
    if ($missing.Count -gt 0) {
        # Set-ADServiceAccount ersetzt die Liste, deshalb vorhandene Einträge mitgeben.
        $all = @($existing) + @($missing | ForEach-Object { $_.DistinguishedName })
        Set-ADServiceAccount -Identity $gmsa -PrincipalsAllowedToRetrieveManagedPassword $all
        Write-Host "    OK: Server ergänzt: $(($missing | ForEach-Object { $_.Name }) -join ', ')" -ForegroundColor Green
    }
    else {
        Write-Host '    OK: gMSA vorhanden, alle Server dürfen das Kennwort abrufen.' -ForegroundColor Green
    }
}

# 4. Lesegruppe ---------------------------------------------------------------
if ($ReadGroupName) {
    Write-Step "Gruppe '$ReadGroupName' für den Lesezugriff auf die Shares"
    $group = Get-ADGroup -Filter "Name -eq '$ReadGroupName'"
    if (-not $group) {
        $params = @{
            Name          = $ReadGroupName
            GroupScope    = 'DomainLocal'
            GroupCategory = 'Security'
            Description   = 'owui-folder-sync: Leserechte (Freigabe + NTFS) auf den synchronisierten Ordnern'
        }
        if ($Path) { $params.Path = $Path }
        New-ADGroup @params
        $group = Get-ADGroup -Identity $ReadGroupName
        Write-Host "    OK: Gruppe angelegt: $($group.DistinguishedName)" -ForegroundColor Green
    }
    $members = @(Get-ADGroupMember -Identity $group | ForEach-Object { $_.DistinguishedName })
    if ($members -notcontains $gmsa.DistinguishedName) {
        Add-ADGroupMember -Identity $group -Members $gmsa
        Write-Host '    OK: gMSA in die Gruppe aufgenommen.' -ForegroundColor Green
    }
    else {
        Write-Host '    OK: gMSA ist bereits Mitglied.' -ForegroundColor Green
    }
}

# Zusammenfassung -------------------------------------------------------------
$account = "$($domain.NetBIOSName)\$($gmsa.SamAccountName)"
Write-Step 'Fertig'
Write-Host "    Konto für den Server:  $account"
if ($ReadGroupName) {
    Write-Host "    Lesegruppe:            $($domain.NetBIOSName)\$ReadGroupName"
    Write-Host '    Nächster Schritt: Der Gruppe auf jedem Quellordner Leserechte geben'
    Write-Host '    (Freigabe: Lesen, NTFS: Lesen/Ausführen), siehe docs/installation-windows.md.'
}
Write-Host "    Danach auf dem Server: Install-ADServiceAccount und Test-ADServiceAccount, dann die"
Write-Host "    Installationsschritte mit -ServiceAccount '$account' (docs/installation-windows.md)."
