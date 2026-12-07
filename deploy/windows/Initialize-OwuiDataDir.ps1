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
    2. legt config.yaml an, falls es sie noch nicht gibt (eine vorhandene bleibt
       unverändert): aus config.portal.example.yaml (Bereiche kommen aus dem
       Portal, keine Einträge unter "sources"), mit -WithoutPortal aus
       config.example.yaml (Einträge unter "sources"). Pfade zeigen auf DataDir.
       Das Dienstkonto darf sie nur lesen.
    3. registriert die Ereignisquelle "owui-folder-sync" im Anwendungsprotokoll.
    4. gibt dem Dienstkonto lokal das Recht "Anmelden als Batchauftrag" (für die
       geplanten Aufgaben). Wird das Recht per GPO verwaltet, dort eintragen.

    Ein Kennwort wird hier nicht gebraucht.

.PARAMETER InstallDir
    Programmordner aus Schritt 2. Vorgabe: "C:\Program Files\owui-folder-sync".

.PARAMETER DataDir
    Daten- und Konfigurationsordner, z. B. "C:\ProgramData\owui-folder-sync".

.PARAMETER ServiceAccount
    Dienstkonto, unter dem der Sync läuft: "FIRMA\svc-owui-sync" (normales
    Konto) oder "FIRMA\gmsa-owuisync$" (gMSA, endet auf "$").

.PARAMETER WithoutPortal
    Betrieb ohne Self-Service-Portal: config.yaml mit Beispiel-Einträgen unter
    "sources" anlegen; die Läufe startet dann Register-OwuiSyncTasks.ps1.

.EXAMPLE
    .\Initialize-OwuiDataDir.ps1 -InstallDir 'C:\Program Files\owui-folder-sync' `
        -DataDir 'C:\ProgramData\owui-folder-sync' -ServiceAccount 'FIRMA\svc-owui-sync'
#>
[CmdletBinding()]
param(
    [string] $InstallDir = (Join-Path $env:ProgramFiles 'owui-folder-sync'),

    [Parameter(Mandatory)]
    [string] $DataDir,

    [Parameter(Mandatory)]
    [string] $ServiceAccount,

    [switch] $WithoutPortal
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

Import-Module (Join-Path $PSScriptRoot 'OwuiFolderSync.Deploy.psm1') -Force
$defaults = Get-OwuiDefault

$toolExe = Join-Path $InstallDir 'venv\Scripts\owui-folder-sync.exe'
$templateName = if ($WithoutPortal) { 'config.example.yaml' } else { 'config.portal.example.yaml' }
$example = Join-Path $InstallDir "app\$templateName"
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
    # Pfade der Vorlage (Standard-Datenordner) auf den gewählten Datenordner setzen
    $text = [IO.File]::ReadAllText($example).Replace('C:\ProgramData\owui-folder-sync', $DataDir.TrimEnd('\'))
    [IO.File]::WriteAllText($configFile, $text, (New-Object Text.UTF8Encoding $false))
    Write-OwuiOk "aus $templateName angelegt."
    if ($WithoutPortal) {
        Write-Warning "$configFile anpassen: Adresse von Open WebUI und die Einträge unter 'sources'."
    }
    else {
        Write-Warning "$configFile anpassen: Adresse von Open WebUI (openwebui.url). Die Bereiche kommen später aus dem Portal."
    }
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
if ($WithoutPortal) {
    Write-OwuiInfo "Dann: .\Register-OwuiSyncTasks.ps1 -InstallDir '$InstallDir' -DataDir '$DataDir' -ServiceAccount '$($svc.Account)'"
}
else {
    Write-OwuiInfo 'Dann: .\Install-OwuiPortal.ps1 (das Portal startet die Läufe selbst).'
}
