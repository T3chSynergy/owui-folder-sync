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
    6. Entweder als Anwendung in einer vorhandenen Website (-SiteName, z. B.
       https://server.firma.local/owui-sync/): Bindungen und Zertifikat der
       Site bleiben unverändert, Kerberos läuft wie bei der Site.
       Oder als eigene Website "owui-folder-sync" (-HostName) mit HTTPS-Bindung
       (Zertifikat aus "Eigene Zertifikate" des Computers, -CertificateThumbprint),
       Kerberos über die Anmeldedaten des App-Pools (useAppPoolCredentials).
       Beides mit preloadEnabled (startet die Anwendung ohne ersten Aufruf) und
       nur Windows-Authentifizierung.
    7. Zeitsteuerung übernehmen: Uhrzeit der täglichen Aufgabe
       "\owui-folder-sync\Synchronisation" als Zeitplan "Gesamtlauf" anlegen und die
       Aufgabe ausschalten (nicht mit -KeepWindowsTask). Aufgabe "Sofort" früherer
       Versionen entfernen. Aufgabe "\owui-folder-sync\Ueberwachung" anlegen:
       stündlich "portal check-scheduler" (Ereignis 2010, wenn die Zeitsteuerung
       steht).
    8. Nur bei eigener Website: SPN prüfen und den Befehl für die Domänen-Admins
       ausgeben.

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

.PARAMETER SiteName
    Vorhandene Website im IIS, in der das Portal als Anwendung angelegt wird,
    z. B. "Default Web Site". Bindungen, Zertifikat und die übrigen Anwendungen
    der Site bleiben unverändert. Ohne -SiteName legt das Skript eine eigene
    Website an (-HostName).

.PARAMETER AppPath
    Mit -SiteName: Pfad der Anwendung in der Site. Vorgabe: /owui-sync.

.PARAMETER HostName
    Ohne -SiteName: DNS-Name der eigenen Website, z. B. "owui-sync.firma.local".
    Für diesen Namen wird die Bindung angelegt und der SPN HTTP/<HostName>
    gebraucht. Mit -SiteName optional: Name für die Adresse am Ende (Vorgabe:
    Hostname aus der Bindung der Site, sonst der FQDN des Servers).

.PARAMETER CertificateThumbprint
    Nur eigene Website: Fingerabdruck des Zertifikats für HostName
    (Cert:\LocalMachine\My). Ohne Angabe nur mit -AllowHttp (Test-Server, CI).

.PARAMETER Port
    Nur eigene Website: Port der Bindung. Vorgabe: 443 (mit -AllowHttp: 80).

.PARAMETER AllowHttp
    Nur eigene Website, nur für Test-Server und CI: HTTP-Bindung statt HTTPS.

.PARAMETER AdminGroups
    Windows-Gruppen der Portal-Admins, z. B. 'FIRMA\OWUI-Sync-Admins'.

.PARAMETER DefaultDomain
    NetBIOS-Name der Domäne für Gruppen ohne Präfix. Vorgabe: Domäne des Admins.

.PARAMETER OpenWebUiUrl
    Adresse von Open WebUI für Links auf die Wissenssammlungen.
    Vorgabe: openwebui.url aus config.yaml.

.PARAMETER AllowedFileTypes
    Optional: Dateimuster, aus denen Bearbeiter wählen dürfen (z. B. '*.pdf','*.docx').

.PARAMETER MinMinutesBetweenRuns
    Mindestabstand in Minuten zwischen zwei Sofort-Replikationen eines Bereichs
    für Bearbeiter (Vorgabe 10, 0 = keine Sperre). Für Admins gilt keine Sperre.

.PARAMETER KeepWindowsTask
    Die tägliche Aufgabe "Synchronisation" nicht ausschalten und keinen Zeitplan
    für den Gesamtlauf anlegen (z. B. wenn ein anderer Server die Läufe startet).

.EXAMPLE
    .\Install-OwuiPortal.ps1 -ServiceAccountCredential (Get-Credential 'FIRMA\svc-owui-sync') `
        -PortalPath C:\Temp\owui-portal -SiteName 'Default Web Site' -AppPath /owui-sync `
        -AdminGroups 'FIRMA\OWUI-Sync-Admins'

    Als Anwendung in einer vorhandenen Website.

.EXAMPLE
    .\Install-OwuiPortal.ps1 -ServiceAccountCredential (Get-Credential 'FIRMA\svc-owui-sync') `
        -PortalPath C:\Temp\owui-portal -HostName owui-sync.firma.local `
        -CertificateThumbprint 3A1F... -AdminGroups 'FIRMA\OWUI-Sync-Admins'

    Als eigene Website mit eigenem DNS-Namen.
#>
[CmdletBinding(DefaultParameterSetName = 'Gmsa')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Gmsa')]
    [string] $GmsaAccount,

    [Parameter(Mandatory, ParameterSetName = 'Konto')]
    [System.Management.Automation.PSCredential] $ServiceAccountCredential,

    [Parameter(Mandatory)]
    [string] $PortalPath,

    [string] $SiteName,

    [string] $AppPath = '/owui-sync',

    [string] $HostName,

    [string] $CertificateThumbprint,

    [int] $Port = 0,

    [switch] $AllowHttp,

    [string[]] $AdminGroups,

    [string] $DefaultDomain,

    [string] $OpenWebUiUrl,

    [string[]] $AllowedFileTypes,

    [ValidateRange(0, 1440)]
    [int] $MinMinutesBetweenRuns = 10,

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

if ($SiteName) {
    if ($CertificateThumbprint -or $AllowHttp -or $Port) {
        throw ('-CertificateThumbprint, -AllowHttp und -Port gelten nur für eine eigene Website. ' +
            'Mit -SiteName bleiben Bindungen und Zertifikat der Site unverändert.')
    }
    $appName = $AppPath.Trim('/')
    if ($appName -notmatch '^[A-Za-z0-9._-]+$') {
        throw "-AppPath '$AppPath' ist ungültig. Erlaubt ist ein Pfadteil wie /owui-sync."
    }
}
else {
    if (-not $HostName) {
        throw ('Entweder -SiteName (Anwendung in einer vorhandenen Website) oder -HostName ' +
            '(eigene Website) angeben.')
    }
    if (-not $CertificateThumbprint -and -not $AllowHttp) {
        throw 'Ohne -CertificateThumbprint nur mit -AllowHttp (Test-Server). Im Betrieb immer HTTPS verwenden.'
    }
    if ($Port -eq 0) { $Port = if ($CertificateThumbprint) { 443 } else { 80 } }
}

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
        Write-OwuiInfo "Installiere Windows-Features: $($missing -join ', ') (dauert oft einige Minuten) ..."
        # Fortschrittsbalken hier zeigen, sonst sieht die Installation wie ein Hänger aus.
        $ProgressPreference = 'Continue'
        $result = Install-WindowsFeature -Name $missing
        $ProgressPreference = 'SilentlyContinue'
        if (-not $result.Success) { throw "Install-WindowsFeature ist fehlgeschlagen ($($result.ExitCode))." }
        if ($result.RestartNeeded -eq 'Yes') {
            Write-Warning 'Windows meldet: Neustart nötig, damit die Features vollständig aktiv sind.'
        }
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
$settingNames = 'AdminGroups', 'DefaultDomain', 'OpenWebUiUrl', 'AllowedFileTypes', 'MinMinutesBetweenRuns'
$given = @($settingNames | Where-Object { $PSBoundParameters.ContainsKey($_) })
if ((Test-Path -LiteralPath $settingsFile) -and -not $given) {
    Write-OwuiOk "$settingsFile ist vorhanden und bleibt unverändert."
}
else {
    # Vorhandene Werte bleiben, nur die angegebenen Parameter werden ersetzt.
    $old = $null
    if (Test-Path -LiteralPath $settingsFile) {
        $old = (Get-Content -LiteralPath $settingsFile -Raw -Encoding UTF8 | ConvertFrom-Json).Portal
    }
    $oldValue = {
        param([string] $Name)
        if ($old -and $old.PSObject.Properties[$Name]) { $old.$Name }
    }
    if (-not $PSBoundParameters.ContainsKey('AdminGroups')) { $AdminGroups = & $oldValue 'AdminGroups' }
    if (-not $AdminGroups) {
        throw 'Bei der Erstinstallation -AdminGroups angeben (Windows-Gruppe der Portal-Admins).'
    }
    if (-not $DefaultDomain) { $DefaultDomain = & $oldValue 'DefaultDomain' }
    if (-not $DefaultDomain) { $DefaultDomain = $env:USERDOMAIN }
    if (-not $OpenWebUiUrl) { $OpenWebUiUrl = & $oldValue 'OpenWebUiUrl' }
    if (-not $OpenWebUiUrl) {
        $line = Select-String -LiteralPath $configFile -Pattern '^\s+url:\s*(\S+)' | Select-Object -First 1
        if ($line) { $OpenWebUiUrl = $line.Matches[0].Groups[1].Value.Trim('"', "'") }
    }
    if (-not $PSBoundParameters.ContainsKey('AllowedFileTypes')) { $AllowedFileTypes = & $oldValue 'AllowedFileTypes' }
    if (-not $PSBoundParameters.ContainsKey('MinMinutesBetweenRuns')) {
        $oldMinutes = & $oldValue 'MinMinutesBetweenRuns'
        if ($null -ne $oldMinutes) { $MinMinutesBetweenRuns = [int] $oldMinutes }
    }
    $settings = [ordered]@{
        Portal = [ordered]@{
            Database              = $database
            AdminGroups           = @($AdminGroups)
            DefaultDomain         = $DefaultDomain
            OpenWebUiUrl          = $OpenWebUiUrl
            AllowedFileTypes      = @($AllowedFileTypes | Where-Object { $_ })
            MinMinutesBetweenRuns = $MinMinutesBetweenRuns
            SyncExecutable        = $toolExe
            SyncConfig            = $configFile
        }
    }
    $json = $settings | ConvertTo-Json -Depth 4
    [IO.File]::WriteAllText($settingsFile, $json, (New-Object Text.UTF8Encoding $false))
    Write-OwuiOk "$settingsFile geschrieben (Mindestabstand Sofort-Replikation: $MinMinutesBetweenRuns Minuten, Admins ohne Sperre)."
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
Invoke-OwuiNative -FilePath $toolExe -Description 'owui-folder-sync portal init-db' `
    -ArgumentList @('--config', $configFile, 'portal', 'init-db')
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

# 6. Website bzw. Anwendung ---------------------------------------------------
$auth = 'system.webServer/security/authentication'
$psPath = 'MACHINE/WEBROOT/APPHOST'
if ($SiteName) {
    Write-OwuiStep "Anwendung '/$appName' in der Website '$SiteName'"
    if (-not (Test-Path "IIS:\Sites\$SiteName")) {
        $names = (Get-Website | ForEach-Object { $_.Name }) -join ', '
        throw "Die Website '$SiteName' gibt es nicht. Vorhanden: $names"
    }
    if (Get-WebVirtualDirectory -Site $SiteName -Name $appName) {
        throw "In '$SiteName' gibt es '/$appName' schon als virtuelles Verzeichnis. Bitte anderen -AppPath wählen."
    }
    $appItem = "IIS:\Sites\$SiteName\$appName"
    if (-not (Get-WebApplication -Site $SiteName -Name $appName)) {
        New-WebApplication -Site $SiteName -Name $appName -PhysicalPath $portalDir -ApplicationPool $pool | Out-Null
        Write-OwuiOk "Anwendung /$appName angelegt."
    }
    else {
        Set-ItemProperty $appItem -Name physicalPath -Value $portalDir
        Set-ItemProperty $appItem -Name applicationPool -Value $pool
        Write-OwuiOk "Anwendung /$appName ist vorhanden, Pfad und App-Pool gesetzt."
    }
    # Anwendung beim Start des App-Pools laden, nicht erst beim ersten Aufruf.
    Set-ItemProperty $appItem -Name preloadEnabled -Value $true
    $location = "$SiteName/$appName"

    # Adresse aus der Bindung der Site (HTTPS bevorzugt)
    $binding = @(Get-WebBinding -Name $SiteName | Where-Object { $_.protocol -in 'https', 'http' } |
            Sort-Object { $_.protocol -ne 'https' }) | Select-Object -First 1
    if (-not $binding) { throw "Die Website '$SiteName' hat keine HTTP- oder HTTPS-Bindung." }
    $protocol = $binding.protocol
    $parts = $binding.bindingInformation.Split(':')
    $Port = [int]$parts[1]
    if (-not $HostName) {
        $HostName = if ($parts[2]) { $parts[2] } else { [Net.Dns]::GetHostEntry($env:COMPUTERNAME).HostName }
    }
    $isDefaultPort = ($protocol -eq 'https' -and $Port -eq 443) -or ($protocol -eq 'http' -and $Port -eq 80)
    $baseUrl = if ($isDefaultPort) { "${protocol}://$HostName/$appName/" } else { "${protocol}://$HostName`:$Port/$appName/" }
    Write-OwuiOk "Bindungen und Zertifikat der Site bleiben unverändert ($protocol, Port $Port)."
    if ($protocol -ne 'https') {
        Write-Warning "Die Site '$SiteName' hat keine HTTPS-Bindung. Im Betrieb HTTPS verwenden."
    }
}
else {
    $site = $defaults.PortalSiteName
    $location = $site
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
    # Kerberos-Tickets mit dem Schlüssel des Dienstkontos entschlüsseln (SPN liegt auf dem Konto).
    Set-WebConfigurationProperty -PSPath $psPath -Location $site -Filter "$auth/windowsAuthentication" -Name useAppPoolCredentials -Value $true
    Set-WebConfigurationProperty -PSPath $psPath -Location $site -Filter "$auth/windowsAuthentication" -Name useKernelMode -Value $true
    $baseUrl = "${protocol}://$HostName`:$Port/"
}

Set-WebConfigurationProperty -PSPath $psPath -Location $location -Filter "$auth/anonymousAuthentication" -Name enabled -Value $false
Set-WebConfigurationProperty -PSPath $psPath -Location $location -Filter "$auth/windowsAuthentication" -Name enabled -Value $true
Write-OwuiOk 'Nur Windows-Authentifizierung (Kerberos/NTLM), anonym aus.'

Start-WebAppPool -Name $pool -ErrorAction SilentlyContinue
if ($SiteName) {
    if ((Get-Website -Name $SiteName).State -ne 'Started') {
        Write-Warning "Die Website '$SiteName' läuft nicht. Das Portal und seine Zeitsteuerung starten erst mit ihr."
    }
}
elseif ((Get-Website -Name $site).State -ne 'Started') { Start-Website -Name $site }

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
    Invoke-OwuiNative -FilePath $toolExe -ArgumentList $ensure -Description 'owui-folder-sync portal ensure-schedule'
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
if ($SiteName) {
    # Die Anwendung erbt die Kerberos-Einstellungen der Site. Mit useAppPoolCredentials=false
    # entschlüsselt der Kernel die Tickets mit dem Computerkonto, unabhängig vom App-Pool.
    $useApc = (Get-WebConfigurationProperty -PSPath $psPath -Location $location `
            -Filter "$auth/windowsAuthentication" -Name useAppPoolCredentials).Value
    if ($useApc) {
        Write-Warning ("Die Site '$SiteName' entschlüsselt Kerberos mit dem Konto ihres App-Pools " +
            "(useAppPoolCredentials). Das Portal läuft unter $($svc.Account); Kerberos klappt dann nur, wenn der " +
            "SPN HTTP/$HostName auf diesem Konto liegt. Sonst fällt die Anmeldung am Portal auf NTLM zurück " +
            "oder scheitert.")
    }
    else {
        Write-OwuiOk "Kerberos wie bei der Site (Computerkonto, HTTP/$HostName). Auf dem Dienstkonto ist kein SPN nötig."
    }
}
else {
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
}

# 9. Test ---------------------------------------------------------------------
if (-not $SkipTest) {
    Write-OwuiStep 'Aufruf prüfen'
    $url = $baseUrl
    try {
        $res = Invoke-WebRequest -Uri $url -UseDefaultCredentials -UseBasicParsing -TimeoutSec 60
        Write-OwuiOk "$url antwortet mit $($res.StatusCode)."
    }
    catch {
        Write-Warning "$url antwortet nicht wie erwartet: $($_.Exception.Message). Siehe Ereignisprotokoll (IIS AspNetCore Module V2)."
    }
}

Write-OwuiStep 'Portal installiert'
Write-OwuiInfo "Adresse:       $baseUrl"
Write-OwuiInfo "Programm:      $portalDir"
Write-OwuiInfo "Einstellungen: $settingsFile"
Write-OwuiInfo "Datenbank:     $database"
Write-OwuiInfo "Zeitpläne:     ${baseUrl}admin/zeitplaene"

# Exit-Code von robocopy/setspn nicht an den Aufrufer durchreichen
exit 0
