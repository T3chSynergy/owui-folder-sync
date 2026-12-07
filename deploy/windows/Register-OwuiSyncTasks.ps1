#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Schritt 4 der Installation: geplante Aufgaben unter dem Dienstkonto.

.DESCRIPTION
    Voraussetzung: Schritte 1 bis 3.

    Legt im Ordner "\owui-folder-sync\" der Aufgabenplanung an:

      Synchronisation   täglich um -DailyAt, owui-folder-sync run
      Probelauf         ohne Zeitplan, owui-folder-sync plan (ändert nichts)

    Beide rufen Invoke-OwuiFolderSync.ps1 auf, das die Ausgabe nach
    <DataDir>\logs\letzter-<Befehl>.txt schreibt.

    "Synchronisation" wird beim ersten Anlegen AUSGESCHALTET angelegt und erst
    mit -EnableTask (nach der Abnahme) eingeschaltet. Bei einem erneuten Aufruf
    bleibt ihr Zustand erhalten. Mit dem Portal übernimmt dessen Zeitsteuerung
    den täglichen Lauf (Install-OwuiPortal.ps1 schaltet die Aufgabe dann aus).
    Die Aufgabe "Sofort" früherer Versionen wird entfernt.

    Normales Konto: Die Aufgabenplanung braucht das Kennwort und speichert es
    selbst. Es wird abgefragt, wenn -Credential fehlt. Ein gMSA braucht keins.

.PARAMETER InstallDir
    Programmordner. Vorgabe: "C:\Program Files\owui-folder-sync".

.PARAMETER DataDir
    Datenordner, z. B. "C:\ProgramData\owui-folder-sync".

.PARAMETER ServiceAccount
    Dienstkonto: "FIRMA\svc-owui-sync" oder "FIRMA\gmsa-owuisync$".

.PARAMETER Credential
    Nur für ein normales Konto: Benutzer und Kennwort. Ohne Angabe wird gefragt.

.PARAMETER DailyAt
    Uhrzeit des täglichen Laufs (HH:mm). Vorgabe: 02:00

.PARAMETER EnableTask
    Tägliche Aufgabe einschalten (erst nach erfolgreicher Abnahme).

.EXAMPLE
    .\Register-OwuiSyncTasks.ps1 -InstallDir 'C:\Program Files\owui-folder-sync' `
        -DataDir 'C:\ProgramData\owui-folder-sync' -ServiceAccount 'FIRMA\svc-owui-sync'
#>
[CmdletBinding()]
param(
    [string] $InstallDir = (Join-Path $env:ProgramFiles 'owui-folder-sync'),

    [Parameter(Mandatory)]
    [string] $DataDir,

    [Parameter(Mandatory)]
    [string] $ServiceAccount,

    [System.Management.Automation.PSCredential] $Credential,

    [ValidatePattern('^([01]\d|2[0-3]):[0-5]\d$')]
    [string] $DailyAt = '02:00',

    [switch] $EnableTask
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

Import-Module (Join-Path $PSScriptRoot 'OwuiFolderSync.Deploy.psm1') -Force
$defaults = Get-OwuiDefault

$wrapper = Join-Path $InstallDir 'app\deploy\windows\Invoke-OwuiFolderSync.ps1'
if (-not (Test-Path -LiteralPath $wrapper)) {
    throw "$wrapper fehlt. Zuerst Schritt 2 ausführen: .\Install-OwuiProgram.ps1 -InstallDir '$InstallDir'"
}
if (-not (Test-Path -LiteralPath (Join-Path $DataDir 'config.yaml'))) {
    throw "$DataDir\config.yaml fehlt. Zuerst Schritt 3 ausführen: .\Initialize-OwuiDataDir.ps1"
}

Write-OwuiStep 'Dienstkonto'
$svc = Resolve-OwuiAccount -Name $ServiceAccount
if (-not $svc.IsGmsa) {
    if (-not $Credential) {
        $Credential = Get-Credential -UserName $svc.Account -Message "Kennwort von $($svc.Account) für die Aufgabenplanung"
    }
    $svc.Credential = $Credential
    Write-Warning ('Konto mit Kennwort: Nach einem Kennwortwechsel dieses Skript (und Install-OwuiPortal.ps1) ' +
        'erneut ausführen. Später auf ein gMSA umstellen, siehe docs/portal.md.')
}
Write-OwuiOk $svc.Account

$psExe = Get-OwuiPowerShellExe
function New-WrapperAction([string] $Command) {
    $arguments = ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -Command {1} -InstallDir "{2}" -DataDir "{3}"' -f
        $wrapper, $Command, $InstallDir, $DataDir)
    New-ScheduledTaskAction -Execute $psExe -Argument $arguments -WorkingDirectory $DataDir
}

Write-OwuiStep "Aufgaben in $($defaults.TaskPath)"
$runTask = Get-ScheduledTask -TaskPath $defaults.TaskPath -TaskName $defaults.RunTaskName -ErrorAction SilentlyContinue
if ($runTask -and $runTask.State -eq 'Running') {
    throw 'Die Synchronisation läuft gerade. Bitte das Ende abwarten und das Skript dann erneut starten.'
}
$wasEnabled = $false
if ($runTask) { $wasEnabled = $runTask.State -ne 'Disabled' }
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 12) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$trigger = New-ScheduledTaskTrigger -Daily -At $DailyAt
Register-OwuiTask -TaskPath $defaults.TaskPath -TaskName $defaults.RunTaskName -Account $svc `
    -Action (New-WrapperAction 'run') -Trigger $trigger -Settings $settings `
    -Description 'owui-folder-sync: tägliche Synchronisation Fileserver -> Open WebUI (owui-folder-sync run)'
if ($EnableTask -or $wasEnabled) {
    Enable-ScheduledTask -TaskPath $defaults.TaskPath -TaskName $defaults.RunTaskName | Out-Null
    Write-OwuiOk "$($defaults.RunTaskName): täglich $DailyAt, EINGESCHALTET"
}
else {
    Disable-ScheduledTask -TaskPath $defaults.TaskPath -TaskName $defaults.RunTaskName | Out-Null
    Write-OwuiOk "$($defaults.RunTaskName): täglich $DailyAt, noch AUSGESCHALTET (nach der Abnahme mit -EnableTask einschalten)"
}

$planSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 4) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-OwuiTask -TaskPath $defaults.TaskPath -TaskName $defaults.PlanTaskName -Account $svc `
    -Action (New-WrapperAction 'plan') -Settings $planSettings `
    -Description 'owui-folder-sync: Probelauf (owui-folder-sync plan), ändert nichts. Ausgabe in logs\letzter-plan.txt'
Write-OwuiOk "$($defaults.PlanTaskName): nur von Hand"

if (Get-ScheduledTask -TaskPath $defaults.TaskPath -TaskName $defaults.QueueTaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskPath $defaults.TaskPath -TaskName $defaults.QueueTaskName -Confirm:$false
    Write-OwuiOk "$($defaults.QueueTaskName): entfernt (Aufträge startet jetzt das Portal)"
}

Write-Host ''
Write-OwuiInfo 'Nächste Schritte:'
if ($svc.IsGmsa) {
    Write-OwuiInfo "  API-Key speichern: .\Set-OwuiApiKey.ps1 -GmsaAccount '$($svc.Account)'"
    Write-OwuiInfo "  Abnahme:           .\Test-OwuiFolderSync.ps1 -GmsaAccount '$($svc.Account)' -RunPlan"
}
else {
    Write-OwuiInfo "  API-Key speichern: .\Set-OwuiApiKey.ps1 -ServiceAccountCredential (Get-Credential '$($svc.Account)')"
    Write-OwuiInfo "  Abnahme:           .\Test-OwuiFolderSync.ps1 -ServiceAccount '$($svc.Account)' -RunPlan"
}
