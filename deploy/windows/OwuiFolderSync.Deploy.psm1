#Requires -Version 5.1
<#
.SYNOPSIS
    Gemeinsame Hilfsfunktionen für die Installationsskripte von owui-folder-sync.

.DESCRIPTION
    Wird von allen Installationsskripten in deploy\windows geladen. Enthält keine eigenständigen Schritte.

    Alle Konten werden über SIDs angesprochen, damit die Skripte auch auf
    deutschsprachigen Servern funktionieren ("Administratoren" statt
    "Administrators").
#>

Set-StrictMode -Version Latest

# Standardorte laut docs/architecture.md
$script:DefaultInstallDir = Join-Path $env:ProgramFiles 'owui-folder-sync'
$script:DefaultDataDir = Join-Path $env:ProgramData 'owui-folder-sync'
$script:EventSource = 'owui-folder-sync'
$script:TaskPath = '\owui-folder-sync\'
$script:RunTaskName = 'Synchronisation'
$script:PlanTaskName = 'Probelauf'
$script:QueueTaskName = 'Sofort'  # früher vom Portal gestartet; wird bei der Installation entfernt
$script:WatchTaskName = 'Ueberwachung'
$script:PortalSiteName = 'owui-folder-sync'
$script:PortalAppPool = 'owui-folder-sync-portal'

$script:SidSystem = New-Object System.Security.Principal.SecurityIdentifier 'S-1-5-18'
$script:SidAdministrators = New-Object System.Security.Principal.SecurityIdentifier 'S-1-5-32-544'

function Get-OwuiDefault {
    <#
    .SYNOPSIS
        Liefert die Standardwerte (Pfade, Namen) als Objekt.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param()
    [pscustomobject]@{
        InstallDir   = $script:DefaultInstallDir
        DataDir      = $script:DefaultDataDir
        EventSource  = $script:EventSource
        TaskPath     = $script:TaskPath
        RunTaskName  = $script:RunTaskName
        PlanTaskName = $script:PlanTaskName
        QueueTaskName = $script:QueueTaskName
        WatchTaskName = $script:WatchTaskName
        PortalSiteName = $script:PortalSiteName
        PortalAppPool = $script:PortalAppPool
    }
}

function Write-OwuiStep {
    <#
    .SYNOPSIS
        Überschrift eines Installationsschritts auf der Konsole.
    #>
    [CmdletBinding()]
    param([Parameter(Mandatory)][string] $Message)
    Write-Host ''
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Write-OwuiInfo {
    <#
    .SYNOPSIS
        Eingerückte Zeile auf der Konsole.
    #>
    [CmdletBinding()]
    param([Parameter(Mandatory)][string] $Message)
    Write-Host "    $Message"
}

function Write-OwuiOk {
    <#
    .SYNOPSIS
        Erfolgsmeldung (grün) auf der Konsole.
    #>
    [CmdletBinding()]
    param([Parameter(Mandatory)][string] $Message)
    Write-Host "    OK: $Message" -ForegroundColor Green
}

function Assert-OwuiAdministrator {
    <#
    .SYNOPSIS
        Bricht ab, wenn die Sitzung nicht als Administrator (erhöht) läuft.
    #>
    [CmdletBinding()]
    param()
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object System.Security.Principal.WindowsPrincipal $identity
    if (-not $principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Dieses Skript muss in einer PowerShell "Als Administrator ausführen" gestartet werden.'
    }
}

function Resolve-OwuiGmsa {
    <#
    .SYNOPSIS
        Normalisiert den Namen des gMSA und prüft, dass es im AD existiert.
    .DESCRIPTION
        Akzeptiert "gmsa-owuisync", "gmsa-owuisync$" oder "DOMAIN\gmsa-owuisync$".
        Ohne Domäne wird die Domäne des angemeldeten Administrators verwendet.
        Liefert Account ("DOMAIN\name$"), SamAccountName ("name$") und Sid.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param([Parameter(Mandatory)][string] $Name)

    $domain = $env:USERDOMAIN
    $sam = $Name
    if ($Name.Contains('\')) {
        $domain, $sam = $Name.Split('\', 2)
    }
    if (-not $sam.EndsWith('$')) {
        $sam = "$sam`$"
    }
    $account = "$domain\$sam"
    try {
        $sid = (New-Object System.Security.Principal.NTAccount $account).Translate(
            [System.Security.Principal.SecurityIdentifier])
    }
    catch {
        throw "Das Konto '$account' wurde nicht gefunden. Ist das gMSA angelegt (New-OwuiGmsa.ps1) und der Server Mitglied der Domäne?"
    }
    [pscustomobject]@{
        Account        = $account
        SamAccountName = $sam
        Sid            = $sid
        IsGmsa         = $true
        Credential     = $null
    }
}

function Resolve-OwuiPasswordAccount {
    <#
    .SYNOPSIS
        Löst ein normales Konto mit Kennwort auf (Alternative zum gMSA, für Test-Server und CI).
    .DESCRIPTION
        Akzeptiert "name", ".\name", "COMPUTER\name" oder "DOMAIN\name". Ohne
        Domäne bzw. mit ".\" ist ein lokales Konto dieses Servers gemeint. Das
        Kennwort wird nur gebraucht, um die geplanten Aufgaben zu registrieren
        (die Aufgabenplanung speichert es selbst); der Aufrufer setzt dafür
        Credential im Ergebnis.
        Liefert dieselben Felder wie Resolve-OwuiGmsa.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param([Parameter(Mandatory)][string] $Name)

    $domain = $env:COMPUTERNAME
    $sam = $name
    if ($name.Contains('\')) {
        $domain, $sam = $name.Split('\', 2)
        if ($domain -eq '.') { $domain = $env:COMPUTERNAME }
    }
    if ($sam.EndsWith('$')) {
        throw "'$name' sieht aus wie ein gMSA. Für ein gMSA bitte -GmsaAccount verwenden bzw. den Namen mit `$ angeben."
    }
    $account = "$domain\$sam"
    try {
        $sid = (New-Object System.Security.Principal.NTAccount $account).Translate(
            [System.Security.Principal.SecurityIdentifier])
    }
    catch {
        throw "Das Konto '$account' wurde nicht gefunden."
    }
    [pscustomobject]@{
        Account        = $account
        SamAccountName = $sam
        Sid            = $sid
        IsGmsa         = $false
        Credential     = $null
    }
}

function Resolve-OwuiAccount {
    <#
    .SYNOPSIS
        Löst das Dienstkonto auf: gMSA (Name endet auf "$") oder normales Konto.
    .DESCRIPTION
        "FIRMA\gmsa-owuisync$" wird als gMSA behandelt, alles andere als Konto mit
        Kennwort ("FIRMA\svc-owui-sync", ".\owui-svc" für ein lokales Konto).
        Das Kennwort wird hier nicht gebraucht; nur Register-OwuiSyncTasks.ps1 und
        Install-OwuiPortal.ps1 fragen es ab.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param([Parameter(Mandatory)][string] $Name)

    if ($Name.TrimEnd().EndsWith('$')) {
        Resolve-OwuiGmsa -Name $Name
    }
    else {
        Resolve-OwuiPasswordAccount -Name $Name
    }
}

function Set-OwuiAcl {
    <#
    .SYNOPSIS
        Setzt eine feste, nicht geerbte ACL: SYSTEM und Administratoren Vollzugriff,
        das Dienstkonto (gMSA) mit den angegebenen Rechten.
    .DESCRIPTION
        Idempotent: Die ACL wird jedes Mal vollständig neu gesetzt. Andere
        Einträge (z. B. geerbte Rechte für "Benutzer") werden entfernt.
    #>
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string] $Path,
        [Parameter(Mandatory)][System.Security.Principal.SecurityIdentifier] $AccountSid,
        [Parameter(Mandatory)][System.Security.AccessControl.FileSystemRights] $AccountRights
    )
    $item = Get-Item -LiteralPath $Path -Force
    $isDir = $item.PSIsContainer
    if ($isDir) {
        $acl = New-Object System.Security.AccessControl.DirectorySecurity
        $inherit = [System.Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
    }
    else {
        $acl = New-Object System.Security.AccessControl.FileSecurity
        $inherit = [System.Security.AccessControl.InheritanceFlags]::None
    }
    $propagation = [System.Security.AccessControl.PropagationFlags]::None
    $allow = [System.Security.AccessControl.AccessControlType]::Allow
    $full = [System.Security.AccessControl.FileSystemRights]::FullControl

    $acl.SetAccessRuleProtection($true, $false)  # Vererbung aus, geerbte Einträge nicht übernehmen
    $acl.SetOwner($script:SidAdministrators)
    foreach ($rule in @(
            (New-Object System.Security.AccessControl.FileSystemAccessRule $script:SidSystem, $full, $inherit, $propagation, $allow),
            (New-Object System.Security.AccessControl.FileSystemAccessRule $script:SidAdministrators, $full, $inherit, $propagation, $allow),
            (New-Object System.Security.AccessControl.FileSystemAccessRule $AccountSid, $AccountRights, $inherit, $propagation, $allow)
        )) {
        $acl.AddAccessRule($rule)
    }
    Set-Acl -LiteralPath $Path -AclObject $acl
}

function ConvertTo-OwuiSidValue {
    <#
    .SYNOPSIS
        Eintrag aus secedit (z. B. "*S-1-5-32-544" oder "FIRMA\konto$") als SID-Text.
    .DESCRIPTION
        secedit /export schreibt Konten, die sich auflösen lassen, mit Namen statt
        mit SID. Für den Vergleich wird deshalb jeder Eintrag in eine SID übersetzt.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param([Parameter(Mandatory)][string] $Entry)
    if ($Entry.StartsWith('*')) { return $Entry.Substring(1) }
    try {
        return (New-Object System.Security.Principal.NTAccount $Entry).Translate(
            [System.Security.Principal.SecurityIdentifier]).Value
    }
    catch {
        return $Entry
    }
}

function Grant-OwuiBatchLogonRight {
    <#
    .SYNOPSIS
        Gibt dem Konto lokal das Recht "Anmelden als Batchauftrag" (SeBatchLogonRight).
    .DESCRIPTION
        Nutzt secedit (lokale Sicherheitsrichtlinie). Ist das Recht schon
        vorhanden, wird nichts geändert. Wird das Recht per Gruppenrichtlinie
        verwaltet, überschreibt die GPO die lokale Einstellung beim nächsten
        gpupdate; dann muss das gMSA in der GPO ergänzt werden.
    #>
    [CmdletBinding()]
    [OutputType([bool])]
    param([Parameter(Mandatory)][System.Security.Principal.SecurityIdentifier] $Sid)

    $entry = "*$($Sid.Value)"
    $tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("owui-secedit-" + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $tmp | Out-Null
    try {
        $export = Join-Path $tmp 'export.inf'
        & secedit.exe /export /cfg $export /areas USER_RIGHTS /quiet | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "secedit /export ist fehlgeschlagen (Exit-Code $LASTEXITCODE)." }

        $current = @()
        foreach ($line in (Get-Content -LiteralPath $export -Encoding Unicode)) {
            if ($line -match '^\s*SeBatchLogonRight\s*=\s*(.*)$') {
                $current = @($Matches[1].Split(',') | ForEach-Object { $_.Trim() } | Where-Object { $_ })
            }
        }
        if (@($current | ForEach-Object { ConvertTo-OwuiSidValue -Entry $_ }) -contains $Sid.Value) {
            return $false
        }
        $new = @($current + $entry) -join ','
        $inf = Join-Path $tmp 'import.inf'
        $db = Join-Path $tmp 'import.sdb'
        @(
            '[Unicode]'
            'Unicode=yes'
            '[Version]'
            'signature="$CHICAGO$"'
            'Revision=1'
            '[Privilege Rights]'
            "SeBatchLogonRight = $new"
        ) | Set-Content -LiteralPath $inf -Encoding Unicode
        & secedit.exe /configure /db $db /cfg $inf /areas USER_RIGHTS /quiet | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "secedit /configure ist fehlgeschlagen (Exit-Code $LASTEXITCODE)." }
        return $true
    }
    finally {
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Test-OwuiBatchLogonRight {
    <#
    .SYNOPSIS
        Prüft, ob die SID in der lokalen Richtlinie "Anmelden als Batchauftrag" steht.
    #>
    [CmdletBinding()]
    [OutputType([bool])]
    param([Parameter(Mandatory)][System.Security.Principal.SecurityIdentifier] $Sid)

    $tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("owui-secedit-" + [guid]::NewGuid().ToString('N') + '.inf')
    try {
        & secedit.exe /export /cfg $tmp /areas USER_RIGHTS /quiet | Out-Null
        foreach ($line in (Get-Content -LiteralPath $tmp -Encoding Unicode)) {
            if ($line -match '^\s*SeBatchLogonRight\s*=\s*(.*)$') {
                $entries = $Matches[1].Split(',') | ForEach-Object { $_.Trim() }
                return (@($entries | ForEach-Object { ConvertTo-OwuiSidValue -Entry $_ }) -contains $Sid.Value)
            }
        }
        return $false
    }
    finally {
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
    }
}

function Register-OwuiTask {
    <#
    .SYNOPSIS
        Registriert (oder ersetzt) eine geplante Aufgabe unter dem Dienstkonto.
    .DESCRIPTION
        gMSA: Prinzipal mit LogonType Password ohne Kennwort; Windows holt das
        Kennwort selbst aus dem AD.
        Konto mit Kennwort (Test-Server, CI): Die Aufgabenplanung bekommt
        Benutzer und Kennwort und speichert sie selbst.
    #>
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string] $TaskPath,
        [Parameter(Mandatory)][string] $TaskName,
        [Parameter(Mandatory)][pscustomobject] $Account,
        [Parameter(Mandatory)][ciminstance[]] $Action,
        [ciminstance[]] $Trigger,
        [Parameter(Mandatory)][ciminstance] $Settings,
        [string] $Description = ''
    )
    $taskArgs = @{
        TaskPath    = $TaskPath
        TaskName    = $TaskName
        Action      = $Action
        Settings    = $Settings
        Force       = $true
    }
    if ($Trigger) { $taskArgs.Trigger = $Trigger }
    if ($Description) { $taskArgs.Description = $Description }  # leer lehnt Register-ScheduledTask ab
    if ($Account.IsGmsa) {
        $taskArgs.Principal = New-ScheduledTaskPrincipal -UserId $Account.Account -LogonType Password -RunLevel Limited
    }
    else {
        $taskArgs.User = $Account.Account
        $taskArgs.Password = $Account.Credential.GetNetworkCredential().Password
        $taskArgs.RunLevel = 'Limited'
    }
    Register-ScheduledTask @taskArgs | Out-Null
}

function Invoke-OwuiTaskAndWait {
    <#
    .SYNOPSIS
        Startet eine vorhandene geplante Aufgabe und wartet auf ihr Ende.
    .OUTPUTS
        Der Exit-Code der Aufgabe (LastTaskResult).
    #>
    [CmdletBinding()]
    [OutputType([int])]
    param(
        [Parameter(Mandatory)][string] $TaskPath,
        [Parameter(Mandatory)][string] $TaskName,
        [int] $TimeoutSeconds = 600
    )
    $before = (Get-ScheduledTaskInfo -TaskPath $TaskPath -TaskName $TaskName).LastRunTime
    Start-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ($true) {
        Start-Sleep -Seconds 2
        $task = Get-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName
        $info = Get-ScheduledTaskInfo -TaskPath $TaskPath -TaskName $TaskName
        $started = $info.LastRunTime -ne $before
        if ($started -and $task.State -ne 'Running') {
            # 267009 = läuft noch, 267011 = noch nie gelaufen
            if ($info.LastTaskResult -notin 267009, 267011) {
                return [int]$info.LastTaskResult
            }
        }
        if ((Get-Date) -gt $deadline) {
            throw "Die Aufgabe '$TaskPath$TaskName' ist nach $TimeoutSeconds Sekunden nicht fertig (Status: $($task.State))."
        }
    }
}

function Invoke-OwuiNative {
    <#
    .SYNOPSIS
        Startet ein externes Programm und bricht nur bei Exit-Code ungleich 0 ab.
    .DESCRIPTION
        Programme wie uv schreiben Fortschritt nach stderr. Je nach Host (ISE,
        VS Code, Remoting) macht PowerShell 5.1 daraus unter
        ErrorActionPreference=Stop einen Abbruch (NativeCommandError), obwohl
        alles klappt. Hier wird stderr als normale Ausgabe angezeigt und
        ausschließlich der Exit-Code geprüft.
    #>
    param(
        [Parameter(Mandatory)][string]$FilePath,
        [string[]]$ArgumentList = @(),
        [Parameter(Mandatory)][string]$Description
    )
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    # uv und owui-folder-sync (PYTHONUTF8=1) schreiben UTF-8; ohne das liest PowerShell
    # die Ausgabe in der OEM-Codepage und macht aus "ü" ein "Ã¼".
    $savedEncoding = [Console]::OutputEncoding
    try { [Console]::OutputEncoding = New-Object Text.UTF8Encoding $false } catch { $savedEncoding = $null }
    try {
        & $FilePath @ArgumentList 2>&1 | ForEach-Object { Write-Host "    $_" }
        $code = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $saved
        if ($savedEncoding) { [Console]::OutputEncoding = $savedEncoding }
    }
    if ($code -ne 0) { throw "$Description ist fehlgeschlagen (Exit-Code $code)." }
}

function Get-OwuiPowerShellExe {
    <#
    .SYNOPSIS
        Pfad zu Windows PowerShell 5.1 (für Aufgaben-Aktionen).
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param()
    Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
}

Export-ModuleMember -Function Get-OwuiDefault, Write-OwuiStep, Write-OwuiInfo, Write-OwuiOk,
    Assert-OwuiAdministrator, Resolve-OwuiGmsa, Resolve-OwuiPasswordAccount, Resolve-OwuiAccount, Set-OwuiAcl,
    Grant-OwuiBatchLogonRight, Test-OwuiBatchLogonRight, Register-OwuiTask, Invoke-OwuiTaskAndWait,
    Invoke-OwuiNative, Get-OwuiPowerShellExe
