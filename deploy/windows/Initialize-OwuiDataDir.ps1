#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Schritt 3 der Installation: Datenordner, Rechte des Dienstkontos, config.yaml, Ereignisquelle.

.DESCRIPTION
    Voraussetzung: Schritt 2 (Install-OwuiProgram.ps1).

    Das Skript
    1. legt den Datenordner und darin "logs" an und setzt die Rechte:
       nur SYSTEM, Administratoren und das Dienstkonto (Ändern). Dort liegen
       Konfiguration, Zustand, Logs, Sperrdatei und der verschlüsselte API-Key.
    2. legt config.yaml aus config.example.yaml an, falls es sie noch nicht gibt
       (eine vorhandene bleibt unverändert). Das Dienstkonto darf sie nur lesen.
    3. registriert die Ereignisquelle "owui-folder-sync" im Anwendungsprotokoll.
    4. gibt dem Dienstkonto lokal das Recht "Anmelden als Batchauftrag" (für die
       geplanten Aufgaben). Wird das Recht per GPO verwaltet, dort eintragen.

    Ein Kennwort wird hier nicht gebraucht.

.PARAMETER InstallDir
    Programmordner aus Schritt 2, z. B. "C:\Program Files\owui-folder-sync".

.PARAMETER DataDir
    Daten- und Konfigurationsordner, z. B. "C:\ProgramData\owui-folder-sync".

.PARAMETER ServiceAccount
    Dienstkonto, unter dem der Sync läuft: "FIRMA\svc-owui-sync" (normales
    Konto) oder "FIRMA\gmsa-owuisync$" (gMSA, endet auf "$").

.EXAMPLE
    .\Initialize-OwuiDataDir.ps1 -InstallDir 'C:\Program Files\owui-folder-sync' `
        -DataDir 'C:\ProgramData\owui-folder-sync' -ServiceAccount 'FIRMA\svc-owui-sync'
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [string] $InstallDir,

    [Parameter(Mandatory)]
    [string] $DataDir,

    [Parameter(Mandatory)]
    [string] $ServiceAccount
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

Import-Module (Join-Path $PSScriptRoot 'OwuiFolderSync.Deploy.psm1') -Force
$defaults = Get-OwuiDefault

$toolExe = Join-Path $InstallDir 'venv\Scripts\owui-folder-sync.exe'
$example = Join-Path $InstallDir 'app\config.example.yaml'
if (-not (Test-Path -LiteralPath $toolExe)) {
    throw "owui-folder-sync fehlt ($toolExe). Zuerst Schritt 2 ausführen: .\Install-OwuiProgram.ps1 -InstallDir '$InstallDir'"
}
$configFile = Join-Path $DataDir 'config.yaml'

Write-OwuiStep 'Dienstkonto'
$svc = Resolve-OwuiAccount -Name $ServiceAccount
Write-OwuiOk "$($svc.Account) ($($svc.Sid.Value)), $(if ($svc.IsGmsa) { 'gMSA' } else { 'Konto mit Kennwort' })"

Write-OwuiStep "Datenordner $DataDir"
foreach ($dir in $DataDir, (Join-Path $DataDir 'logs')) {
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir | Out-Null
        Write-OwuiInfo "angelegt: $dir"
    }
}
Set-OwuiAcl -Path $DataDir -AccountSid $svc.Sid -AccountRights Modify
Write-OwuiOk "Rechte: SYSTEM und Administratoren Vollzugriff, $($svc.Account) Ändern, sonst niemand."

Write-OwuiStep "Konfiguration $configFile"
if (-not (Test-Path -LiteralPath $configFile)) {
    Copy-Item -LiteralPath $example -Destination $configFile
    Write-Warning "$configFile wurde aus config.example.yaml angelegt und muss noch angepasst werden."
}
else {
    Write-OwuiOk 'vorhanden, bleibt unverändert.'
}
Set-OwuiAcl -Path $configFile -AccountSid $svc.Sid -AccountRights ReadAndExecute
Write-OwuiOk "$($svc.Account) darf sie nur lesen."

Write-OwuiStep "Ereignisquelle '$($defaults.EventSource)'"
if ([System.Diagnostics.EventLog]::SourceExists($defaults.EventSource)) {
    Write-OwuiOk 'bereits registriert.'
}
else {
    New-EventLog -LogName Application -Source $defaults.EventSource
    Write-OwuiOk 'im Anwendungsprotokoll registriert.'
}

Write-OwuiStep 'Recht "Anmelden als Batchauftrag"'
if (Grant-OwuiBatchLogonRight -Sid $svc.Sid) {
    Write-OwuiOk 'vergeben (lokale Sicherheitsrichtlinie).'
}
else {
    Write-OwuiOk 'war bereits vergeben.'
}
Write-OwuiInfo 'Wird dieses Recht per GPO verwaltet, das Dienstkonto dort eintragen.'

Write-Host ''
Write-OwuiInfo "Jetzt $configFile anpassen und prüfen:"
Write-OwuiInfo "  & '$toolExe' --config '$configFile' validate"
Write-OwuiInfo 'Danach den API-Key speichern: .\Set-OwuiApiKey.ps1'
Write-OwuiInfo 'Mit Portal: dann .\Install-OwuiPortal.ps1 (startet die Läufe selbst).'
Write-OwuiInfo "Ohne Portal: dann .\Register-OwuiSyncTasks.ps1 -InstallDir '$InstallDir' -DataDir '$DataDir' -ServiceAccount '$($svc.Account)'"
