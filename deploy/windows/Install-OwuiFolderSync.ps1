#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Installiert oder aktualisiert owui-folder-sync auf dem Windows Server.

.DESCRIPTION
    Auszuführen als lokaler Administrator auf dem Server, auf dem
    owui-folder-sync laufen soll, aus einem entpackten Stand des Repositorys
    (z. B. ZIP von GitHub oder git clone). Voraussetzung: Das gMSA ist angelegt
    (New-OwuiGmsa.ps1) und dieser Server darf sein Kennwort abrufen.

    Das Skript ist idempotent. Erneut ausgeführt mit einem neueren Stand
    aktualisiert es die Installation; config.yaml und der API-Key bleiben
    unverändert.

    Schritte:

    1. gMSA auf dem Server installieren und prüfen (Install-/Test-ADServiceAccount).
    2. Dem gMSA lokal das Recht "Anmelden als Batchauftrag" geben.
    3. Ordner anlegen und Rechte setzen:
         C:\Program Files\owui-folder-sync   Programm (uv, Python, venv, Quellstand)
         C:\ProgramData\owui-folder-sync     Konfiguration, Zustand, Logs, API-Key
       ProgramData: nur SYSTEM, Administratoren und das gMSA (Ändern);
       config.yaml: das gMSA nur Lesen.
    4. uv in der gepinnten Version installieren (Download von GitHub mit
       SHA-256-Prüfung oder -UvZip für Server ohne Internet).
    5. Python 3.14 (von uv verwaltet) und die Abhängigkeiten exakt laut uv.lock
       in eine eigene virtuelle Umgebung installieren.
    6. config.yaml aus config.example.yaml anlegen, falls es sie noch nicht gibt.
    7. Ereignisquelle "owui-folder-sync" im Anwendungsprotokoll registrieren.
    8. Geplante Aufgaben unter dem gMSA anlegen:
         \owui-folder-sync\Synchronisation  täglich, owui-folder-sync run
         \owui-folder-sync\Probelauf        ohne Zeitplan, owui-folder-sync plan
         \owui-folder-sync\Sofort           ohne Zeitplan, owui-folder-sync run --queued
                                           (Sofort-Replikationen aus dem Portal; das
                                           Dienstkonto darf sie selbst starten)
       Die tägliche Aufgabe wird beim ersten Anlegen DEAKTIVIERT angelegt und
       erst mit -EnableTask (nach der Abnahme) eingeschaltet. Bei einem Update
       bleibt ihr Zustand (aktiv/inaktiv) erhalten.

    Den API-Key speichert danach Set-OwuiApiKey.ps1.

    Statt des gMSA lässt sich mit -ServiceAccountCredential ein normales Konto
    mit Kennwort verwenden: für Test-Server, die Probe-Installation in GitHub
    Actions und für den Start, bis auf ein gMSA umgestellt wird (docs/portal.md,
    „Umstieg auf gMSA“). Das Kennwort liegt dann in der Aufgabenplanung und
    wechselt nicht automatisch. Schritt 1 entfällt in diesem Fall.

.PARAMETER GmsaAccount
    Das gMSA, z. B. "FIRMA\gmsa-owuisync$" (Domäne und "$" sind optional).

.PARAMETER ServiceAccountCredential
    Nur für Tests: normales Konto mit Kennwort statt des gMSA, z. B.
    (Get-Credential '.\owui-svc'). Ohne Domäne ist ein lokales Konto gemeint.

.PARAMETER SourcePath
    Ordner mit dem Quellstand (enthält pyproject.toml und uv.lock).
    Vorgabe: zwei Ebenen über diesem Skript, also die Wurzel des Repositorys.

.PARAMETER InstallDir
    Programmordner. Vorgabe: C:\Program Files\owui-folder-sync

.PARAMETER DataDir
    Daten- und Konfigurationsordner. Vorgabe: C:\ProgramData\owui-folder-sync

.PARAMETER UvVersion
    Gepinnte uv-Version. Vorgabe siehe unten.

.PARAMETER UvZip
    Optional: Pfad zu einer vorab geladenen uv-x86_64-pc-windows-msvc.zip
    (für Server ohne Zugriff auf github.com).

.PARAMETER DailyAt
    Uhrzeit des täglichen Laufs (HH:mm). Vorgabe: 02:00

.PARAMETER EnableTask
    Tägliche Aufgabe einschalten (erst nach erfolgreicher Abnahme).

.EXAMPLE
    .\Install-OwuiFolderSync.ps1 -GmsaAccount 'FIRMA\gmsa-owuisync$'

.EXAMPLE
    # nach der Abnahme
    .\Install-OwuiFolderSync.ps1 -GmsaAccount 'FIRMA\gmsa-owuisync$' -EnableTask
#>
[CmdletBinding(DefaultParameterSetName = 'Gmsa')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Gmsa')]
    [string] $GmsaAccount,

    [Parameter(Mandatory, ParameterSetName = 'Konto')]
    [System.Management.Automation.PSCredential] $ServiceAccountCredential,

    [string] $SourcePath = (Join-Path $PSScriptRoot '..\..'),

    [string] $InstallDir = (Join-Path $env:ProgramFiles 'owui-folder-sync'),

    [string] $DataDir = (Join-Path $env:ProgramData 'owui-folder-sync'),

    [ValidatePattern('^\d+\.\d+\.\d+$')]
    [string] $UvVersion = '0.11.32',

    [string] $UvZip,

    [ValidatePattern('^([01]\d|2[0-3]):[0-5]\d$')]
    [string] $DailyAt = '02:00',

    [switch] $EnableTask
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # Invoke-WebRequest ist mit Fortschrittsbalken sehr langsam

Import-Module (Join-Path $PSScriptRoot 'OwuiFolderSync.Deploy.psm1') -Force
$defaults = Get-OwuiDefault

$SourcePath = (Resolve-Path -LiteralPath $SourcePath).Path
foreach ($required in 'pyproject.toml', 'uv.lock', 'src', 'deploy\windows\Invoke-OwuiFolderSync.ps1') {
    if (-not (Test-Path -LiteralPath (Join-Path $SourcePath $required))) {
        throw "Im Quellordner '$SourcePath' fehlt '$required'. Bitte -SourcePath auf die Wurzel des Repositorys setzen."
    }
}

$binDir = Join-Path $InstallDir 'bin'
$pythonDir = Join-Path $InstallDir 'python'
$venvDir = Join-Path $InstallDir 'venv'
$appDir = Join-Path $InstallDir 'app'
$cacheDir = Join-Path $InstallDir 'uv-cache'
$uvExe = Join-Path $binDir 'uv.exe'
$toolExe = Join-Path $venvDir 'Scripts\owui-folder-sync.exe'
$configFile = Join-Path $DataDir 'config.yaml'

# 0. Läuft gerade eine Synchronisation? ----------------------------------------
$runTask = Get-ScheduledTask -TaskPath $defaults.TaskPath -TaskName $defaults.RunTaskName -ErrorAction SilentlyContinue
if ($runTask -and $runTask.State -eq 'Running') {
    throw 'Die Synchronisation läuft gerade. Bitte das Ende abwarten und das Skript dann erneut starten.'
}

# 1. gMSA ---------------------------------------------------------------------
if ($PSCmdlet.ParameterSetName -eq 'Konto') {
    Write-OwuiStep 'Dienstkonto prüfen'
    $svc = Resolve-OwuiPasswordAccount -Name $ServiceAccountCredential.UserName
    $svc.Credential = $ServiceAccountCredential
    Write-OwuiInfo "Konto: $($svc.Account) ($($svc.Sid.Value))"
    Write-Warning ('Konto mit Kennwort statt gMSA: Kennwortwechsel muss von Hand in den Aufgaben (und im ' +
        'App-Pool des Portals) nachgetragen werden. Später auf ein gMSA umstellen, siehe docs/portal.md.')
}
else {
    Write-OwuiStep 'gMSA prüfen'
    $svc = Resolve-OwuiGmsa -Name $GmsaAccount
    Write-OwuiInfo "Konto: $($svc.Account) ($($svc.Sid.Value))"

    if (-not (Get-Module -ListAvailable -Name ActiveDirectory)) {
        if (Get-Command Install-WindowsFeature -ErrorAction SilentlyContinue) {
            Write-OwuiInfo 'PowerShell-Modul ActiveDirectory fehlt, installiere Feature RSAT-AD-PowerShell ...'
            Install-WindowsFeature RSAT-AD-PowerShell | Out-Null
        }
    }
    if (Get-Module -ListAvailable -Name ActiveDirectory) {
        Import-Module ActiveDirectory
        $samWithoutDollar = $svc.SamAccountName.TrimEnd('$')
        if (-not (Test-ADServiceAccount -Identity $samWithoutDollar)) {
            Install-ADServiceAccount -Identity $samWithoutDollar
        }
        if (-not (Test-ADServiceAccount -Identity $samWithoutDollar)) {
            throw ("Test-ADServiceAccount ist fehlgeschlagen. Darf dieser Server ($env:COMPUTERNAME) das Kennwort " +
                'des gMSA abrufen (New-OwuiGmsa.ps1 -ComputerName)? Ist der KDS-Stammschlüssel schon wirksam?')
        }
        Write-OwuiOk 'Test-ADServiceAccount erfolgreich.'
    }
    else {
        Write-Warning ('Modul ActiveDirectory nicht verfügbar, gMSA kann nicht mit Test-ADServiceAccount geprüft werden. ' +
            'Die geplante Aufgabe funktioniert trotzdem, wenn der Server das Kennwort abrufen darf.')
    }
}

# 2. Anmelden als Batchauftrag -----------------------------------------------
Write-OwuiStep 'Recht "Anmelden als Batchauftrag"'
if (Grant-OwuiBatchLogonRight -Sid $svc.Sid) {
    Write-OwuiOk 'Recht vergeben (lokale Sicherheitsrichtlinie).'
}
else {
    Write-OwuiOk 'Recht war bereits vergeben.'
}
Write-OwuiInfo 'Hinweis: Wird dieses Recht per GPO verwaltet, das gMSA dort eintragen (siehe Anleitung).'

# 3. Ordner und Rechte --------------------------------------------------------
Write-OwuiStep 'Ordner anlegen und Rechte setzen'
foreach ($dir in $InstallDir, $binDir, $DataDir, (Join-Path $DataDir 'logs')) {
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir | Out-Null
    }
}
# Programmordner: erbt von "C:\Program Files" (Benutzer dürfen lesen/ausführen).
# Datenordner: nur SYSTEM, Administratoren und das gMSA. Das gMSA braucht "Ändern"
# für Zustand, Logs, Sperrdatei, oikb-Datenbank und den API-Key.
Set-OwuiAcl -Path $DataDir -AccountSid $svc.Sid -AccountRights Modify
Write-OwuiOk "$DataDir (gMSA: Ändern, sonst nur SYSTEM und Administratoren)"

# 4. uv -----------------------------------------------------------------------
Write-OwuiStep "uv $UvVersion installieren"
$haveUv = $false
if (Test-Path -LiteralPath $uvExe) {
    $current = (& $uvExe --version) -replace '^uv\s+(\S+).*$', '$1'
    $haveUv = ($current -eq $UvVersion)
}
if ($haveUv) {
    Write-OwuiOk "uv $UvVersion ist bereits installiert."
}
else {
    $tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('owui-uv-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $tmp | Out-Null
    try {
        $zip = Join-Path $tmp 'uv.zip'
        if ($UvZip) {
            Copy-Item -LiteralPath $UvZip -Destination $zip
            Write-OwuiInfo "Verwende $UvZip (ohne Prüfsummenvergleich, bitte Herkunft selbst prüfen)."
        }
        else {
            [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
            $url = "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip"
            Write-OwuiInfo "Lade $url"
            Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
            # Als Datei laden: Windows PowerShell 5.1 liefert .Content bei application/octet-stream
            # als Byte-Array, nicht als Text.
            $shaFile = Join-Path $tmp 'uv.zip.sha256'
            Invoke-WebRequest -Uri "$url.sha256" -OutFile $shaFile -UseBasicParsing
            $expected = ((Get-Content -LiteralPath $shaFile -Raw).Trim() -split '\s+')[0].ToLowerInvariant()
            if ($expected -notmatch '^[0-9a-f]{64}$') {
                throw "Prüfsummendatei von uv ist unbrauchbar: '$expected'"
            }
            $actual = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($expected -ne $actual) {
                throw "SHA-256 von uv stimmt nicht (erwartet $expected, erhalten $actual)."
            }
            Write-OwuiOk 'Prüfsumme stimmt.'
        }
        $unpacked = Join-Path $tmp 'unpacked'
        Expand-Archive -LiteralPath $zip -DestinationPath $unpacked
        $found = Get-ChildItem -LiteralPath $unpacked -Recurse -Filter 'uv.exe' | Select-Object -First 1
        if (-not $found) { throw 'uv.exe wurde im Archiv nicht gefunden.' }
        Get-ChildItem -LiteralPath $found.DirectoryName -Filter '*.exe' |
            Copy-Item -Destination $binDir -Force
    }
    finally {
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
    Write-OwuiOk (& $uvExe --version)
}

# 5. Quellstand, Python und Abhängigkeiten -----------------------------------
Write-OwuiStep 'Quellstand kopieren'
# robocopy /MIR spiegelt den Quellstand; Exit-Codes unter 8 bedeuten Erfolg.
& robocopy.exe $SourcePath $appDir /MIR /NFL /NDL /NJH /NJS /NP `
    /XD .git .venv venv __pycache__ .pytest_cache .mypy_cache .ruff_cache logs state `
    /XF config.yaml '*.dpapi' | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy ist fehlgeschlagen (Exit-Code $LASTEXITCODE)." }
Get-ChildItem -LiteralPath $appDir -Recurse -File -Include '*.ps1', '*.psm1' | Unblock-File
Write-OwuiOk $appDir

Write-OwuiStep 'Python und Abhängigkeiten installieren (laut uv.lock)'
# uv nur mit eigenen Ordnern unter $InstallDir betreiben, unabhängig vom Profil des Admins.
$uvEnv = @{
    UV_PYTHON_INSTALL_DIR  = $pythonDir
    UV_PYTHON_PREFERENCE   = 'only-managed'
    UV_PROJECT_ENVIRONMENT = $venvDir
    UV_CACHE_DIR           = $cacheDir
    UV_LINK_MODE           = 'copy'
    UV_NO_CONFIG           = '1'
}
$savedEnv = @{}
foreach ($k in $uvEnv.Keys) {
    $savedEnv[$k] = [Environment]::GetEnvironmentVariable($k, 'Process')
    [Environment]::SetEnvironmentVariable($k, $uvEnv[$k], 'Process')
}
try {
    $pyVersion = (Get-Content -LiteralPath (Join-Path $appDir '.python-version') -TotalCount 1).Trim()
    & $uvExe python install $pyVersion --no-bin --no-registry
    if ($LASTEXITCODE -ne 0) { throw "uv python install ist fehlgeschlagen (Exit-Code $LASTEXITCODE)." }
    & $uvExe sync --project $appDir --locked --no-dev --no-editable --python $pyVersion
    if ($LASTEXITCODE -ne 0) { throw "uv sync ist fehlgeschlagen (Exit-Code $LASTEXITCODE)." }
}
finally {
    foreach ($k in $savedEnv.Keys) {
        [Environment]::SetEnvironmentVariable($k, $savedEnv[$k], 'Process')
    }
}
if (-not (Test-Path -LiteralPath $toolExe)) { throw "$toolExe fehlt nach der Installation." }
Write-OwuiOk (& $toolExe --version)

# 6. Konfiguration ------------------------------------------------------------
Write-OwuiStep 'Konfiguration'
if (-not (Test-Path -LiteralPath $configFile)) {
    Copy-Item -LiteralPath (Join-Path $appDir 'config.example.yaml') -Destination $configFile
    Write-Warning "$configFile wurde aus config.example.yaml angelegt und muss noch angepasst werden."
}
else {
    Write-OwuiOk "$configFile ist vorhanden und bleibt unverändert."
}
# Das gMSA darf die Konfiguration nur lesen.
Set-OwuiAcl -Path $configFile -AccountSid $svc.Sid -AccountRights ReadAndExecute
$env:OWUI_FOLDER_SYNC_CONFIG = $configFile
& $toolExe validate | Out-Null
if ($LASTEXITCODE -eq 0) {
    Write-OwuiOk 'owui-folder-sync validate: Konfiguration gültig.'
}
else {
    Write-Warning "owui-folder-sync validate meldet Fehler. Bitte prüfen mit: & '$toolExe' --config '$configFile' validate"
}
Remove-Item Env:\OWUI_FOLDER_SYNC_CONFIG

# 7. Ereignisquelle -----------------------------------------------------------
Write-OwuiStep "Ereignisquelle '$($defaults.EventSource)'"
if ([System.Diagnostics.EventLog]::SourceExists($defaults.EventSource)) {
    Write-OwuiOk 'bereits registriert.'
}
else {
    New-EventLog -LogName Application -Source $defaults.EventSource
    Write-OwuiOk 'im Anwendungsprotokoll registriert.'
}

# 8. Geplante Aufgaben --------------------------------------------------------
Write-OwuiStep 'Geplante Aufgaben'
$wrapper = Join-Path $appDir 'deploy\windows\Invoke-OwuiFolderSync.ps1'
$psExe = Get-OwuiPowerShellExe

function New-WrapperAction([string] $Command) {
    $arguments = ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -Command {1} -InstallDir "{2}" -DataDir "{3}"' -f
        $wrapper, $Command, $InstallDir, $DataDir)
    New-ScheduledTaskAction -Execute $psExe -Argument $arguments -WorkingDirectory $DataDir
}

# Tägliche Synchronisation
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
    Write-OwuiOk "$($defaults.TaskPath)$($defaults.RunTaskName): täglich $DailyAt, AKTIV"
}
else {
    Disable-ScheduledTask -TaskPath $defaults.TaskPath -TaskName $defaults.RunTaskName | Out-Null
    Write-OwuiOk "$($defaults.TaskPath)$($defaults.RunTaskName): täglich $DailyAt, noch DEAKTIVIERT (nach der Abnahme mit -EnableTask einschalten)"
}

# Probelauf (nur manuell)
$planSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 4) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-OwuiTask -TaskPath $defaults.TaskPath -TaskName $defaults.PlanTaskName -Account $svc `
    -Action (New-WrapperAction 'plan') -Settings $planSettings `
    -Description 'owui-folder-sync: Probelauf (owui-folder-sync plan), ändert nichts. Ausgabe in logs\letzter-plan.txt'
Write-OwuiOk "$($defaults.TaskPath)$($defaults.PlanTaskName): manuell starten"

# Sofort-Replikation aus dem Portal: arbeitet die Warteschlange in portal.db ab.
# "Queue": Wird die Aufgabe gestartet, während sie läuft, startet sie danach noch
# einmal und erfasst so auch Aufträge, die während des Laufs dazugekommen sind.
$queueSettings = New-ScheduledTaskSettingsSet -MultipleInstances Queue `
    -ExecutionTimeLimit (New-TimeSpan -Hours 12) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-OwuiTask -TaskPath $defaults.TaskPath -TaskName $defaults.QueueTaskName -Account $svc `
    -Action (New-WrapperAction 'queued') -Settings $queueSettings `
    -Description 'owui-folder-sync: Sofort-Replikationen aus dem Portal (owui-folder-sync run --queued)'
if (Grant-OwuiTaskStart -TaskPath $defaults.TaskPath -TaskName $defaults.QueueTaskName -Sid $svc.Sid) {
    Write-OwuiOk "$($defaults.TaskPath)$($defaults.QueueTaskName): vom Portal gestartet; Dienstkonto darf sie starten"
}
else {
    Write-OwuiOk "$($defaults.TaskPath)$($defaults.QueueTaskName): vom Portal gestartet"
}

# Zusammenfassung -------------------------------------------------------------
Write-OwuiStep 'Installation abgeschlossen'
Write-OwuiInfo "Programm:      $InstallDir"
Write-OwuiInfo "Konfiguration: $configFile"
Write-OwuiInfo 'Nächste Schritte (siehe docs/installation-windows.md):'
Write-OwuiInfo "  1. config.yaml anpassen und prüfen:  & '$toolExe' --config '$configFile' validate"
if ($svc.IsGmsa) {
    Write-OwuiInfo "  2. API-Key speichern:                .\Set-OwuiApiKey.ps1 -GmsaAccount '$($svc.Account)'"
}
else {
    Write-OwuiInfo "  2. API-Key speichern:                .\Set-OwuiApiKey.ps1 -ServiceAccountCredential (Get-Credential '$($svc.Account)')"
}
Write-OwuiInfo '  3. Abnahme:                          .\Test-OwuiFolderSync.ps1 -RunPlan'
