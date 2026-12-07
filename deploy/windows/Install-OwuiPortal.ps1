#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Installiert oder aktualisiert das Self-Service-Portal von owui-folder-sync im IIS.

.DESCRIPTION
    Auszuführen als lokaler Administrator auf dem Server, auf dem
    owui-folder-sync bereits installiert ist (Schritte 1 bis 4, siehe docs). Das
    Portal läuft unter demselben Dienstkonto wie der Sync: Es liest die Ordner,
    schreibt portal.db und ist zugleich der Sync-Dienst. Seine Zeitsteuerung
    legt Aufträge aus den Zeitplänen an und startet owui-folder-sync als eigenen
    Prozess. Dafür muss der App-Pool dauerhaft laufen.

    Das Skript ist idempotent. Erneut ausgeführt mit einem neueren Stand
    aktualisiert es die Programmdateien; appsettings.Production.json bleibt,
    solange keine der Einstellungs-Parameter angegeben werden.

    Schritte:

    1. IIS mit Windows-Authentifizierung, Anwendungsinitialisierung und
       Verwaltungsskripten installieren (Windows-Features), ASP.NET Core Module V2
       (Hosting Bundle) prüfen.
    2. Programmdateien nach <InstallDir>\portal kopieren (App-Pool dafür kurz anhalten).
    3. appsettings.Production.json schreiben (Datenbank, Admin-Gruppen, Domäne,
       Open WebUI, Pfad zu owui-folder-sync).
    4. config.yaml um den Abschnitt "portal" ergänzen (falls er fehlt) und
       portal.db mit "owui-folder-sync portal init-db" anlegen bzw. anheben.
    5. App-Pool "owui-folder-sync-portal": ohne .NET-CLR, Identität = Dienstkonto,
       Benutzerprofil laden (für DPAPI beim Sync), Dauerbetrieb: startMode
       AlwaysRunning, kein Leerlauf-Timeout, kein zeitgesteuertes Recycling.
    6. Website "owui-folder-sync" mit HTTPS-Bindung (Zertifikat aus dem
       Speicher "Eigene Zertifikate" des Computers), preloadEnabled (startet die
       Anwendung ohne ersten Aufruf), nur Windows-Authentifizierung, Kerberos über
       die Anmeldedaten des App-Pools (useAppPoolCredentials).
    7. Zeitsteuerung übernehmen: Uhrzeit der täglichen Aufgabe
       "\owui-folder-sync\Synchronisation" als Zeitplan "Gesamtlauf" anlegen und die
       Aufgabe ausschalten (nicht mit -KeepWindowsTask). Aufgabe "Sofort" früherer
       Versionen entfernen. Aufgabe "\owui-folder-sync\Ueberwachung" anlegen:
       stündlich "portal check-scheduler" (Ereignis 2010, wenn die Zeitsteuerung
       steht).
    8. SPN prüfen und den Befehl für die Domänen-Admins ausgeben.

    Das Portal selbst wird nicht hier gebaut. Den Stand erzeugt
    "dotnet publish portal/src/OwuiFolderSync.Portal -c Release -o <Ordner>"
    oder das Artefakt "owui-portal" aus GitHub Actions.

.PARAMETER GmsaAccount
    Das gMSA, z. B. "FIRMA\gmsa-owuisync$".

.PARAMETER ServiceAccountCredential
    Normales Konto mit Kennwort, z. B. (Get-Credential 'FIRMA\svc-owui-sync').
    Muss dasselbe Konto sein wie bei Initialize-OwuiDataDir.ps1.

.PARAMETER PortalPath
    Ordner mit dem veröffentlichten Portal (enthält OwuiFolderSync.Portal.dll).

.PARAMETER HostName
    DNS-Name des Portals, z. B. "owui-sync.firma.local". Für diesen Namen wird
    die HTTPS-Bindung angelegt und der SPN HTTP/<HostName> gebraucht.

.PARAMETER CertificateThumbprint
    Fingerabdruck des Zertifikats für HostName (Cert:\LocalMachine\My).
    Ohne Angabe nur mit -AllowHttp (Test-Server, CI).

.PARAMETER Port
    Port der Bindung. Vorgabe: 443 (mit -AllowHttp: 80).

.PARAMETER AllowHttp
    Nur für Test-Server und CI: HTTP-Bindung statt HTTPS.

.PARAMETER AdminGroups
    Windows-Gruppen der Portal-Admins, z. B. 'FIRMA\OWUI-Sync-Admins'.

.PARAMETER DefaultDomain
    NetBIOS-Name der Domäne für Gruppen ohne Präfix. Vorgabe: Domäne des Admins.

.PARAMETER OpenWebUiUrl
    Adresse von Open WebUI für Links auf die Wissenssammlungen.
    Vorgabe: openwebui.url aus config.yaml.

.PARAMETER AllowedFileTypes
    Optional: Dateimuster, aus denen Bearbeiter wählen dürfen (z. B. '*.pdf','*.docx').

.PARAMETER KeepWindowsTask
    Die tägliche Aufgabe "Synchronisation" nicht ausschalten und keinen Zeitplan
    für den Gesamtlauf anlegen (z. B. wenn ein anderer Server die Läufe startet).

.EXAMPLE
    .\Install-OwuiPortal.ps1 -ServiceAccountCredential (Get-Credential 'FIRMA\svc-owui-sync') `
        -PortalPath C:\Temp\owui-portal -HostName owui-sync.firma.local `
        -CertificateThumbprint 3A1F... -AdminGroups 'FIRMA\OWUI-Sync-Admins'
#>
[CmdletBinding(DefaultParameterSetName = 'Gmsa')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Gmsa')]
    [string] $GmsaAccount,

    [Parameter(Mandatory, ParameterSetName = 'Konto')]
    [System.Management.Automation.PSCredential] $ServiceAccountCredential,

    [Parameter(Mandatory)]
    [string] $PortalPath,

    [Parameter(Mandatory)]
    [string] $HostName,

    [string] $CertificateThumbprint,

    [int] $Port = 0,

    [switch] $AllowHttp,

    [string[]] $AdminGroups,

    [string] $DefaultDomain,

    [string] $OpenWebUiUrl,

    [string[]] $AllowedFileTypes,

    [switch] $KeepWindowsTask,

    [string] $InstallDir = (Join-Path $env:ProgramFiles 'owui-folder-sync'),

    [string] $DataDir = (Join-Path $env:ProgramData 'owui-folder-sync'),

    [switch] $SkipTest
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

Import-Module (Join-Path $PSScriptRoot 'OwuiFolderSync.Deploy.psm1') -Force
$defaults = Get-OwuiDefault

if (-not $CertificateThumbprint -and -not $AllowHttp) {
    throw 'Ohne -CertificateThumbprint nur mit -AllowHttp (Test-Server). Im Betrieb immer HTTPS verwenden.'
}
if ($Port -eq 0) { $Port = if ($CertificateThumbprint) { 443 } else { 80 } }

$PortalPath = (Resolve-Path -LiteralPath $PortalPath).Path
if (-not (Test-Path -LiteralPath (Join-Path $PortalPath 'OwuiFolderSync.Portal.dll'))) {
    throw "In '$PortalPath' fehlt OwuiFolderSync.Portal.dll. Bitte den veröffentlichten Stand angeben (dotnet publish)."
}
$portalDir = Join-Path $InstallDir 'portal'
$toolExe = Join-Path $InstallDir 'venv\Scripts\owui-folder-sync.exe'
$configFile = Join-Path $DataDir 'config.yaml'
$database = Join-Path $DataDir 'portal.db'
$settingsFile = Join-Path $portalDir 'appsettings.Production.json'
if (-not (Test-Path -LiteralPath $toolExe)) {
    throw "owui-folder-sync ist nicht installiert ($toolExe fehlt). Zuerst Install-OwuiUv.ps1 und Install-OwuiProgram.ps1 ausführen."
}

# 0. Konto ---------------------------------------------------------------------
Write-OwuiStep 'Dienstkonto'
if ($PSCmdlet.ParameterSetName -eq 'Konto') {
    $svc = Resolve-OwuiPasswordAccount -Name $ServiceAccountCredential.UserName
    $svc.Credential = $ServiceAccountCredential
}
else {
    $svc = Resolve-OwuiGmsa -Name $GmsaAccount
}
Write-OwuiInfo "Konto: $($svc.Account) ($($svc.Sid.Value))"

# 1. IIS ----------------------------------------------------------------------
Write-OwuiStep 'IIS und ASP.NET Core Module'
if (Get-Command Install-WindowsFeature -ErrorAction SilentlyContinue) {
    # Web-AppInit: Anwendungsinitialisierung (preloadEnabled), damit die Zeitsteuerung
    # nach jedem Start des App-Pools sofort läuft, nicht erst beim ersten Aufruf.
    $features = 'Web-Server', 'Web-Windows-Auth', 'Web-AppInit', 'Web-Scripting-Tools', 'Web-Mgmt-Console'
    $missing = @($features | Where-Object { -not (Get-WindowsFeature -Name $_).Installed })
    if ($missing) {
        Write-OwuiInfo "Installiere Windows-Features: $($missing -join ', ') ..."
        Install-WindowsFeature -Name $missing | Out-Null
    }
    Write-OwuiOk 'IIS mit Windows-Authentifizierung und Anwendungsinitialisierung ist installiert.'
}
else {
    Write-Warning ('Install-WindowsFeature fehlt (kein Windows Server?). IIS, Windows-Authentifizierung, ' +
        'Anwendungsinitialisierung und die IIS-Verwaltungsskripte müssen installiert sein.')
}
$ancm = Join-Path $env:ProgramFiles 'IIS\Asp.Net Core Module\V2\aspnetcorev2.dll'
if (-not (Test-Path -LiteralPath $ancm)) {
    throw ('Das ASP.NET Core Module V2 fehlt. Bitte das ".NET 10 Hosting Bundle" installieren ' +
        '(https://dotnet.microsoft.com/download/dotnet/10.0, "Hosting Bundle") und das Skript erneut starten.')
}
Write-OwuiOk 'ASP.NET Core Module V2 ist installiert.'
Import-Module WebAdministration

# 2. Programmdateien ----------------------------------------------------------
Write-OwuiStep "Programmdateien nach $portalDir"
$pool = $defaults.PortalAppPool
$site = $defaults.PortalSiteName
$poolExists = Test-Path "IIS:\AppPools\$pool"
# Ein laufender Sync ist ein eigener Prozess und läuft beim Anhalten des App-Pools weiter.
if ($poolExists -and (Get-WebAppPoolState -Name $pool).Value -eq 'Started') {
    Stop-WebAppPool -Name $pool
    for ($i = 0; $i -lt 30 -and (Get-WebAppPoolState -Name $pool).Value -ne 'Stopped'; $i++) { Start-Sleep -Seconds 1 }
}
if (-not (Test-Path -LiteralPath $portalDir)) { New-Item -ItemType Directory -Path $portalDir | Out-Null }
# /MIR ohne die Einstellungen des Servers und ohne Logs
& robocopy.exe $PortalPath $portalDir /MIR /NFL /NDL /NJH /NJS /NP /XF appsettings.Production.json /XD logs | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy ist fehlgeschlagen (Exit-Code $LASTEXITCODE)." }
Write-OwuiOk 'kopiert.'

# 3. Einstellungen ------------------------------------------------------------
Write-OwuiStep 'Einstellungen (appsettings.Production.json)'
$given = $AdminGroups -or $DefaultDomain -or $OpenWebUiUrl -or $AllowedFileTypes
if ((Test-Path -LiteralPath $settingsFile) -and -not $given) {
    Write-OwuiOk "$settingsFile ist vorhanden und bleibt unverändert."
}
else {
    if (-not $AdminGroups) {
        throw 'Bei der Erstinstallation -AdminGroups angeben (Windows-Gruppe der Portal-Admins).'
    }
    if (-not $DefaultDomain) { $DefaultDomain = $env:USERDOMAIN }
    if (-not $OpenWebUiUrl) {
        $line = Select-String -LiteralPath $configFile -Pattern '^\s+url:\s*(\S+)' | Select-Object -First 1
        if ($line) { $OpenWebUiUrl = $line.Matches[0].Groups[1].Value.Trim('"', "'") }
    }
    $settings = [ordered]@{
        Portal = [ordered]@{
            Database         = $database
            AdminGroups      = @($AdminGroups)
            DefaultDomain    = $DefaultDomain
            OpenWebUiUrl     = $OpenWebUiUrl
            AllowedFileTypes = @($AllowedFileTypes | Where-Object { $_ })
            SyncExecutable   = $toolExe
            SyncConfig       = $configFile
        }
    }
    $json = $settings | ConvertTo-Json -Depth 4
    [IO.File]::WriteAllText($settingsFile, $json, (New-Object Text.UTF8Encoding $false))
    Write-OwuiOk "$settingsFile geschrieben."
}

# 4. Datenbank ----------------------------------------------------------------
Write-OwuiStep 'Portal-Datenbank'
$hasPortal = Select-String -LiteralPath $configFile -Pattern '^portal:' -Quiet
if (-not $hasPortal) {
    $block = "`r`n# Bereiche aus dem Self-Service-Portal (eingetragen von Install-OwuiPortal.ps1)`r`nportal:`r`n  database: $database`r`n"
    [IO.File]::AppendAllText($configFile, $block, (New-Object Text.UTF8Encoding $false))
    Write-OwuiOk "Abschnitt 'portal' in $configFile ergänzt."
}
else {
    Write-OwuiOk "$configFile enthält den Abschnitt 'portal'."
}
$env:PYTHONUTF8 = '1'
& $toolExe --config $configFile portal init-db
if ($LASTEXITCODE -ne 0) { throw "owui-folder-sync portal init-db ist fehlgeschlagen (Exit-Code $LASTEXITCODE)." }
# Die Datei erbt die Rechte des Datenordners (Dienstkonto: Ändern). SQLite legt
# daneben -wal und -shm an; dafür braucht das Konto Schreibrechte im Ordner.

# 5. App-Pool -----------------------------------------------------------------
Write-OwuiStep "App-Pool '$pool'"
if (-not $poolExists) {
    New-WebAppPool -Name $pool | Out-Null
}
$poolPath = "IIS:\AppPools\$pool"
Set-ItemProperty $poolPath -Name managedRuntimeVersion -Value ''
# Dauerbetrieb: Der App-Pool ist der Sync-Dienst (Zeitsteuerung) und darf nicht
# im Leerlauf beendet oder alle 29 Stunden recycelt werden.
Set-ItemProperty $poolPath -Name startMode -Value 'AlwaysRunning'
Set-ItemProperty $poolPath -Name autoStart -Value $true
Set-ItemProperty $poolPath -Name processModel.idleTimeout -Value ([TimeSpan]::Zero)
Set-ItemProperty $poolPath -Name recycling.periodicRestart.time -Value ([TimeSpan]::Zero)
Set-ItemProperty $poolPath -Name processModel.loadUserProfile -Value $true
Set-ItemProperty $poolPath -Name processModel.identityType -Value 3  # SpecificUser
Set-ItemProperty $poolPath -Name processModel.userName -Value $svc.Account
if ($svc.IsGmsa) {
    Set-ItemProperty $poolPath -Name processModel.password -Value ''
}
else {
    Set-ItemProperty $poolPath -Name processModel.password -Value $svc.Credential.GetNetworkCredential().Password
}
Write-OwuiOk "läuft als $($svc.Account), ohne .NET-CLR, Benutzerprofil wird geladen, dauerhaft aktiv."

# 6. Website ------------------------------------------------------------------
Write-OwuiStep "Website '$site'"
$protocol = if ($CertificateThumbprint) { 'https' } else { 'http' }
if (-not (Test-Path "IIS:\Sites\$site")) {
    New-Website -Name $site -PhysicalPath $portalDir -ApplicationPool $pool -HostHeader $HostName -Port $Port `
        -Ssl:($protocol -eq 'https') | Out-Null
    # New-Website legt bei -Ssl die Bindung mit SNI-Flag 0 an; SNI (1) erlaubt mehrere Zertifikate je IP.
}
else {
    Set-ItemProperty "IIS:\Sites\$site" -Name physicalPath -Value $portalDir
    Set-ItemProperty "IIS:\Sites\$site" -Name applicationPool -Value $pool
}
$binding = Get-WebBinding -Name $site -Protocol $protocol -HostHeader $HostName -Port $Port
if (-not $binding) {
    New-WebBinding -Name $site -Protocol $protocol -HostHeader $HostName -Port $Port -SslFlags ([int]($protocol -eq 'https')) | Out-Null
    $binding = Get-WebBinding -Name $site -Protocol $protocol -HostHeader $HostName -Port $Port
}
if ($protocol -eq 'https') {
    $cert = Get-Item -LiteralPath "Cert:\LocalMachine\My\$CertificateThumbprint" -ErrorAction SilentlyContinue
    if (-not $cert) { throw "Zertifikat $CertificateThumbprint nicht in Cert:\LocalMachine\My gefunden." }
    $binding.AddSslCertificate($CertificateThumbprint, 'My')
    Write-OwuiOk "https://$HostName`:$Port mit Zertifikat $($cert.Subject)"
}
else {
    Write-Warning "Nur HTTP (http://$HostName`:$Port). Im Betrieb HTTPS mit -CertificateThumbprint verwenden."
}

# Anwendung beim Start des App-Pools laden (Anwendungsinitialisierung), nicht erst beim ersten Aufruf.
Set-ItemProperty "IIS:\Sites\$site" -Name applicationDefaults.preloadEnabled -Value $true

$auth = 'system.webServer/security/authentication'
$psPath = 'MACHINE/WEBROOT/APPHOST'
Set-WebConfigurationProperty -PSPath $psPath -Location $site -Filter "$auth/anonymousAuthentication" -Name enabled -Value $false
Set-WebConfigurationProperty -PSPath $psPath -Location $site -Filter "$auth/windowsAuthentication" -Name enabled -Value $true
# Kerberos-Tickets mit dem Schlüssel des Dienstkontos entschlüsseln (SPN liegt auf dem Konto).
Set-WebConfigurationProperty -PSPath $psPath -Location $site -Filter "$auth/windowsAuthentication" -Name useAppPoolCredentials -Value $true
Set-WebConfigurationProperty -PSPath $psPath -Location $site -Filter "$auth/windowsAuthentication" -Name useKernelMode -Value $true
Write-OwuiOk 'Nur Windows-Authentifizierung (Kerberos/NTLM), anonym aus.'

Start-WebAppPool -Name $pool -ErrorAction SilentlyContinue
if ((Get-Website -Name $site).State -ne 'Started') { Start-Website -Name $site }

# 7. Zeitsteuerung ------------------------------------------------------------
Write-OwuiStep 'Zeitsteuerung im Portal'
$runTask = Get-ScheduledTask -TaskPath $defaults.TaskPath -TaskName $defaults.RunTaskName -ErrorAction SilentlyContinue
if ($KeepWindowsTask) {
    Write-OwuiOk 'Tägliche Aufgabe bleibt wie sie ist (-KeepWindowsTask).'
}
elseif ($runTask) {
    $daily = $runTask.Triggers | Where-Object { $_.StartBoundary } | Select-Object -First 1
    $at = if ($daily) { ([datetime]$daily.StartBoundary).ToString('HH:mm') } else { '02:00' }
    $ensure = @('--config', $configFile, 'portal', 'ensure-schedule', '--time', $at)
    # War die Aufgabe aus (vor der Abnahme), bleibt auch der Zeitplan aus.
    if ($runTask.State -eq 'Disabled') { $ensure += '--disabled' }
    & $toolExe @ensure
    if ($LASTEXITCODE -ne 0) { throw "owui-folder-sync portal ensure-schedule ist fehlgeschlagen (Exit-Code $LASTEXITCODE)." }
    if ($runTask.State -ne 'Disabled') {
        Disable-ScheduledTask -InputObject $runTask | Out-Null
        Write-OwuiOk "$($defaults.TaskPath)$($defaults.RunTaskName): ausgeschaltet, den täglichen Lauf startet jetzt das Portal."
    }
}
if (Get-ScheduledTask -TaskPath $defaults.TaskPath -TaskName $defaults.QueueTaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskPath $defaults.TaskPath -TaskName $defaults.QueueTaskName -Confirm:$false
    Write-OwuiOk "$($defaults.TaskPath)$($defaults.QueueTaskName): entfernt (Aufträge startet jetzt das Portal)."
}
# Wächter: meldet Ereignis 2010, wenn die Zeitsteuerung steht (App-Pool aus, Kennwort falsch).
$wrapper = Join-Path $InstallDir 'app\deploy\windows\Invoke-OwuiFolderSync.ps1'
$watchArgs = ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -Command check -InstallDir "{1}" -DataDir "{2}"' -f
    $wrapper, $InstallDir, $DataDir)
$watchAction = New-ScheduledTaskAction -Execute (Get-OwuiPowerShellExe) -Argument $watchArgs -WorkingDirectory $DataDir
$watchTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Hours 1)
$watchSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-OwuiTask -TaskPath $defaults.TaskPath -TaskName $defaults.WatchTaskName -Account $svc `
    -Action $watchAction -Trigger $watchTrigger -Settings $watchSettings `
    -Description 'owui-folder-sync: prüft stündlich die Zeitsteuerung im Portal (portal check-scheduler, Ereignis 2010)'
Write-OwuiOk "$($defaults.TaskPath)$($defaults.WatchTaskName): stündlich"

# 8. SPN ----------------------------------------------------------------------
Write-OwuiStep 'Kerberos (SPN)'
$spn = "HTTP/$HostName"
# über cmd.exe: stderr von setspn soll unter ErrorActionPreference=Stop nicht abbrechen
$query = & cmd.exe /c "setspn.exe -Q $spn 2>&1" | Out-String
$sam = $svc.Account.Split('\')[-1]
if ($query -match 'Existing SPN found' -and $query -match [regex]::Escape("CN=$($sam.TrimEnd('$'))")) {
    Write-OwuiOk "$spn ist registriert."
}
else {
    Write-Warning ("Für Kerberos muss ein Domänen-Admin den SPN auf das Dienstkonto setzen (sonst fällt die " +
        "Anmeldung auf NTLM zurück):`n    setspn -S $spn $($svc.Account)`n" +
        "Liegt $spn schon auf einem anderen Konto (z. B. dem Computerkonto), dort zuerst mit 'setspn -D' entfernen.")
}

# 9. Test ---------------------------------------------------------------------
if (-not $SkipTest) {
    Write-OwuiStep 'Aufruf prüfen'
    $url = "${protocol}://$HostName`:$Port/"
    try {
        $res = Invoke-WebRequest -Uri $url -UseDefaultCredentials -UseBasicParsing -TimeoutSec 60
        Write-OwuiOk "$url antwortet mit $($res.StatusCode)."
    }
    catch {
        Write-Warning "$url antwortet nicht wie erwartet: $($_.Exception.Message). Siehe Ereignisprotokoll (IIS AspNetCore Module V2)."
    }
}

Write-OwuiStep 'Portal installiert'
Write-OwuiInfo "Adresse:       ${protocol}://$HostName`:$Port/"
Write-OwuiInfo "Programm:      $portalDir"
Write-OwuiInfo "Einstellungen: $settingsFile"
Write-OwuiInfo "Datenbank:     $database"
Write-OwuiInfo "Zeitpläne:     ${protocol}://$HostName`:$Port/admin/zeitplaene"

# Exit-Code von robocopy/setspn nicht an den Aufrufer durchreichen
exit 0
