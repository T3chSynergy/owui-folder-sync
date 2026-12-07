#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Prüft die Installation von owui-folder-sync (Abnahme-Hilfe).

.DESCRIPTION
    Prüft ohne Änderungen am System:

    - gMSA (Test-ADServiceAccount) und Recht "Anmelden als Batchauftrag",
    - Programm, Konfiguration (validate) und API-Key-Datei,
    - Ereignisquelle und geplante Aufgaben (Konto, Zeitplan, Zustand).

    Optional:

    -TestEventLog  schreibt einen Testeintrag (Ereignis-ID 1) ins Anwendungsprotokoll.
    -RunPlan       startet die Aufgabe "Probelauf" (plan, ändert nichts) unter
                   dem gMSA, wartet und zeigt die Ausgabe. Das ist der eigentliche
                   Test für UNC-Zugriff, API-Key (DPAPI) und Open WebUI.
    -RunSync       startet die Aufgabe "Synchronisation" (run, ÄNDERT Open WebUI)
                   einmal von Hand. Ist sie noch deaktiviert, wird sie dafür kurz
                   aktiviert und danach wieder deaktiviert.

.PARAMETER GmsaAccount
    Das gMSA, z. B. "FIRMA\gmsa-owuisync$".

.PARAMETER ServiceAccount
    Nur für Tests: Name des normalen Kontos, das bei der Installation mit
    -ServiceAccountCredential angegeben wurde (z. B. ".\owui-svc").

.EXAMPLE
    .\Test-OwuiFolderSync.ps1 -GmsaAccount 'FIRMA\gmsa-owuisync$' -TestEventLog -RunPlan
#>
[CmdletBinding(DefaultParameterSetName = 'Gmsa')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Gmsa')]
    [string] $GmsaAccount,

    [Parameter(Mandatory, ParameterSetName = 'Konto')]
    [string] $ServiceAccount,

    [string] $InstallDir = (Join-Path $env:ProgramFiles 'owui-folder-sync'),

    [string] $DataDir = (Join-Path $env:ProgramData 'owui-folder-sync'),

    [switch] $TestEventLog,

    [switch] $RunPlan,

    [switch] $RunSync,

    [int] $TimeoutMinutes = 120
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

Import-Module (Join-Path $PSScriptRoot 'OwuiFolderSync.Deploy.psm1') -Force
$defaults = Get-OwuiDefault
$results = New-Object System.Collections.Generic.List[object]

function Add-Result([string] $Check, [ValidateSet('OK', 'WARNUNG', 'FEHLER')][string] $Status, [string] $Detail) {
    $results.Add([pscustomobject]@{ Pruefung = $Check; Status = $Status; Detail = $Detail })
}

function Get-ExitCodeText([int] $Code) {
    switch ($Code) {
        0 { 'alles in Ordnung' }
        1 { 'Warnungen (z. B. verwaiste Sammlungen, übersprungene Dateien)' }
        2 { 'mindestens eine Sammlung fehlgeschlagen oder durch den Löschschutz gesperrt' }
        3 { 'Lauf abgebrochen (Konfiguration, Open WebUI nicht erreichbar, API-Key, Sperre)' }
        default { 'unerwartetes Ergebnis 0x{0:X} (Aufgabenplanung/Anmeldung des gMSA prüfen)' -f $Code }
    }
}

function Invoke-TaskWithOutput([string] $TaskName, [string] $OutputName, [int] $Minutes) {
    Write-OwuiStep "Aufgabe '$($defaults.TaskPath)$TaskName' starten (unter dem Dienstkonto)"
    $code = Invoke-OwuiTaskAndWait -TaskPath $defaults.TaskPath -TaskName $TaskName -TimeoutSeconds ($Minutes * 60)
    $out = Join-Path $DataDir "logs\$OutputName"
    if (Test-Path -LiteralPath $out) {
        Write-Host ''
        Get-Content -LiteralPath $out -Encoding UTF8 | ForEach-Object { Write-Host "    | $_" }
    }
    $status = 'FEHLER'
    if ($code -eq 0) { $status = 'OK' } elseif ($code -eq 1) { $status = 'WARNUNG' }
    Add-Result -Check $TaskName -Status $status -Detail ("Exit-Code {0}: {1}" -f $code, (Get-ExitCodeText -Code $code))
}

$exe = Join-Path $InstallDir 'venv\Scripts\owui-folder-sync.exe'
$configFile = Join-Path $DataDir 'config.yaml'

# Dienstkonto ------------------------------------------------------------------
if ($PSCmdlet.ParameterSetName -eq 'Konto') {
    try {
        $svc = Resolve-OwuiPasswordAccount -Name $ServiceAccount
        Add-Result -Check 'Dienstkonto' -Status 'WARNUNG' -Detail "$($svc.Account) ($($svc.Sid.Value)), Konto mit Kennwort statt gMSA (nur für Tests)"
    }
    catch {
        Add-Result -Check 'Dienstkonto' -Status 'FEHLER' -Detail $_.Exception.Message
        $results | Format-Table -AutoSize -Wrap
        exit 1
    }
}
else {
    try {
        $svc = Resolve-OwuiGmsa -Name $GmsaAccount
        Add-Result -Check 'gMSA im AD' -Status 'OK' -Detail "$($svc.Account) ($($svc.Sid.Value))"
    }
    catch {
        Add-Result -Check 'gMSA im AD' -Status 'FEHLER' -Detail $_.Exception.Message
        $results | Format-Table -AutoSize -Wrap
        exit 1
    }
    if (Get-Module -ListAvailable -Name ActiveDirectory) {
        Import-Module ActiveDirectory
        if (Test-ADServiceAccount -Identity $svc.SamAccountName.TrimEnd('$')) {
            Add-Result -Check 'Test-ADServiceAccount' -Status 'OK' -Detail 'Server darf das Kennwort abrufen'
        }
        else {
            Add-Result -Check 'Test-ADServiceAccount' -Status 'FEHLER' -Detail 'Server darf das Kennwort nicht abrufen (New-OwuiGmsa.ps1 -ComputerName)'
        }
    }
    else {
        Add-Result -Check 'Test-ADServiceAccount' -Status 'WARNUNG' -Detail 'Modul ActiveDirectory fehlt, nicht geprüft'
    }
}
if (Test-OwuiBatchLogonRight -Sid $svc.Sid) {
    Add-Result -Check 'Anmelden als Batchauftrag' -Status 'OK' -Detail 'lokal vergeben'
}
else {
    Add-Result -Check 'Anmelden als Batchauftrag' -Status 'FEHLER' -Detail 'fehlt (Initialize-OwuiDataDir.ps1 erneut ausführen bzw. GPO prüfen)'
}

# Programm und Konfiguration --------------------------------------------------
if (Test-Path -LiteralPath $exe) {
    Add-Result -Check 'Programm' -Status 'OK' -Detail ((& $exe --version) -join ' ')
}
else {
    Add-Result -Check 'Programm' -Status 'FEHLER' -Detail "$exe fehlt"
}
if (Test-Path -LiteralPath $configFile) {
    # Windows PowerShell 5.1 macht aus umgeleiteter Fehlerausgabe sonst einen Abbruch.
    $ErrorActionPreference = 'Continue'
    $validateOut = & $exe --config $configFile validate 2>&1 | ForEach-Object { "$_" }
    $ErrorActionPreference = 'Stop'
    if ($LASTEXITCODE -eq 0) {
        Add-Result -Check 'Konfiguration (validate)' -Status 'OK' -Detail (($validateOut | Select-Object -First 1) -join '')
    }
    else {
        Add-Result -Check 'Konfiguration (validate)' -Status 'FEHLER' -Detail (($validateOut | Out-String).Trim())
    }
    # api_key_file aus der Konfiguration lesen (einfacher Textvergleich genügt hier)
    $keyLine = Select-String -LiteralPath $configFile -Pattern '^\s*api_key_file:\s*(.+?)\s*(#.*)?$' | Select-Object -First 1
    if ($keyLine) {
        $keyFile = $keyLine.Matches[0].Groups[1].Value.Trim('"', "'")
        if (Test-Path -LiteralPath $keyFile) {
            Add-Result -Check 'API-Key-Datei' -Status 'OK' -Detail $keyFile
        }
        else {
            Add-Result -Check 'API-Key-Datei' -Status 'FEHLER' -Detail "$keyFile fehlt (Set-OwuiApiKey.ps1)"
        }
    }
    else {
        Add-Result -Check 'API-Key-Datei' -Status 'WARNUNG' -Detail 'api_key_file nicht in config.yaml gefunden'
    }
}
else {
    Add-Result -Check 'Konfiguration (validate)' -Status 'FEHLER' -Detail "$configFile fehlt"
}

# Rechte auf dem Datenordner (nur anzeigen) -----------------------------------
if (Test-Path -LiteralPath $DataDir) {
    $acl = Get-Acl -LiteralPath $DataDir
    $who = ($acl.Access | ForEach-Object { "$($_.IdentityReference): $($_.FileSystemRights)" }) -join '; '
    $status = 'OK'
    if (-not $acl.AreAccessRulesProtected) { $status = 'WARNUNG' }
    Add-Result -Check 'Rechte Datenordner' -Status $status -Detail $who
}

# Ereignisquelle --------------------------------------------------------------
if ([System.Diagnostics.EventLog]::SourceExists($defaults.EventSource)) {
    Add-Result -Check 'Ereignisquelle' -Status 'OK' -Detail "$($defaults.EventSource) registriert"
    if ($TestEventLog) {
        Write-EventLog -LogName Application -Source $defaults.EventSource -EventId 1 -EntryType Information `
            -Message 'Testeintrag der Installation (Test-OwuiFolderSync.ps1). Kann ignoriert werden.'
        Add-Result -Check 'Ereignisprotokoll schreiben' -Status 'OK' -Detail 'Testeintrag mit Ereignis-ID 1 im Anwendungsprotokoll'
    }
}
else {
    Add-Result -Check 'Ereignisquelle' -Status 'FEHLER' -Detail 'nicht registriert (Initialize-OwuiDataDir.ps1)'
}

# Geplante Aufgaben -----------------------------------------------------------
# Mit Portal startet dessen Zeitsteuerung die Läufe; die tägliche Aufgabe ist dann aus.
$portalConfigured = (Test-Path -LiteralPath $configFile) -and
    (Select-String -LiteralPath $configFile -Pattern '^portal:' -Quiet)
foreach ($name in $defaults.RunTaskName, $defaults.PlanTaskName) {
    $task = Get-ScheduledTask -TaskPath $defaults.TaskPath -TaskName $name -ErrorAction SilentlyContinue
    if (-not $task) {
        Add-Result -Check "Aufgabe $name" -Status 'FEHLER' -Detail 'fehlt (Register-OwuiSyncTasks.ps1)'
        continue
    }
    $user = $task.Principal.UserId
    $sameUser = $false
    try {
        $sid = (New-Object System.Security.Principal.NTAccount $user).Translate([System.Security.Principal.SecurityIdentifier])
        $sameUser = $sid -eq $svc.Sid
    }
    catch {
        $sameUser = $false
    }
    $detail = "Konto $user, Zustand $($task.State)"
    $trigger = @($task.Triggers) | Select-Object -First 1
    if ($trigger) { $detail += ", Start $(([datetime]$trigger.StartBoundary).ToString('HH:mm'))" }
    $info = Get-ScheduledTaskInfo -InputObject $task
    if ($info.LastRunTime -and $info.LastRunTime.Year -gt 2000) {
        $detail += (", zuletzt {0:yyyy-MM-dd HH:mm} mit Ergebnis {1}" -f $info.LastRunTime, $info.LastTaskResult)
    }
    $status = 'OK'
    if (-not $sameUser) { $status = 'FEHLER'; $detail += ' (falsches Konto)' }
    elseif ($name -eq $defaults.RunTaskName -and $task.State -eq 'Disabled') {
        if ($portalConfigured) { $detail += ' (die täglichen Läufe startet die Zeitsteuerung im Portal)' }
        else { $status = 'WARNUNG'; $detail += ' (vor Inbetriebnahme mit Register-OwuiSyncTasks.ps1 -EnableTask einschalten)' }
    }
    Add-Result -Check "Aufgabe $name" -Status $status -Detail $detail
}

# Optionale Läufe -------------------------------------------------------------
if ($RunPlan) {
    Invoke-TaskWithOutput -TaskName $defaults.PlanTaskName -OutputName 'letzter-plan.txt' -Minutes $TimeoutMinutes
}
if ($RunSync) {
    $task = Get-ScheduledTask -TaskPath $defaults.TaskPath -TaskName $defaults.RunTaskName
    $wasDisabled = $task.State -eq 'Disabled'
    if ($wasDisabled) {
        Enable-ScheduledTask -InputObject $task | Out-Null
    }
    try {
        Invoke-TaskWithOutput -TaskName $defaults.RunTaskName -OutputName 'letzter-run.txt' -Minutes $TimeoutMinutes
    }
    finally {
        if ($wasDisabled) {
            Disable-ScheduledTask -TaskPath $defaults.TaskPath -TaskName $defaults.RunTaskName | Out-Null
        }
    }
}

# Ergebnis --------------------------------------------------------------------
Write-OwuiStep 'Ergebnis'
$results | Format-Table -AutoSize -Wrap | Out-String -Width 200 | Write-Host
if (@($results | Where-Object { $_.Status -eq 'FEHLER' }).Count -gt 0) {
    exit 1
}
exit 0
