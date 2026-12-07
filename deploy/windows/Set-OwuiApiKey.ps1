#Requires -Version 5.1
<#
.SYNOPSIS
    Speichert den API-Key des Open-WebUI-Dienstkontos DPAPI-verschlüsselt für das gMSA.

.DESCRIPTION
    Warum ein eigenes Skript? owui-folder-sync liest den API-Key aus einer mit
    DPAPI verschlüsselten Datei (api_key_file in config.yaml). DPAPI im
    Benutzerkontext ("CurrentUser") kann nur das Konto entschlüsseln, das
    verschlüsselt hat. Ein gMSA kann sich aber nicht interaktiv anmelden, also
    kann ein Admin "owui-folder-sync store-api-key" nicht einfach als gMSA
    aufrufen.

    Ablauf mit -Scope CurrentUser (Vorgabe, empfohlen):

    1. Der Admin gibt den API-Key verdeckt ein.
    2. Das Skript verschlüsselt ihn vorläufig mit DPAPI "LocalMachine" in eine
       Übergabedatei unter <DataDir>, die nur SYSTEM, Administratoren und das
       gMSA lesen dürfen.
    3. Eine einmalige geplante Aufgabe unter dem gMSA ruft dieses Skript mit
       -ImportTransferFile auf. Es entschlüsselt die Übergabedatei,
       verschlüsselt den Key mit DPAPI "CurrentUser" des gMSA, schreibt
       api_key_file und prüft, dass er sich wieder entschlüsseln lässt.
    4. Übergabedatei und Aufgabe werden in jedem Fall gelöscht.

    Der Key steht dabei nie im Klartext auf der Platte oder in der Aufgabe.

    Ablauf mit -Scope LocalMachine (Ausweichweg): Der Key wird direkt mit DPAPI
    "LocalMachine" verschlüsselt. Dann kann ihn jeder Prozess auf diesem Server
    entschlüsseln, der die Datei lesen darf; geschützt ist er also nur durch die
    NTFS-Rechte (SYSTEM, Administratoren, gMSA). Sinnvoll, falls DPAPI im
    Benutzerkontext des gMSA Probleme macht. owui-folder-sync liest beide
    Varianten ohne Änderung.

.PARAMETER GmsaAccount
    Das gMSA, z. B. "FIRMA\gmsa-owuisync$".

.PARAMETER ServiceAccountCredential
    Normales Konto mit Kennwort statt des gMSA (Test-Server, siehe
    docs/test-ohne-gmsa.md). Die einmalige Aufgabe läuft dann unter diesem
    Konto, der Key ist mit dessen DPAPI-Schlüssel verschlüsselt.

.PARAMETER ApiKey
    Optional: der API-Key als SecureString, für eine Installation ohne Rückfrage
    (z. B. aus einem Tresor). Ohne Angabe fragt das Skript verdeckt danach.

.PARAMETER Scope
    CurrentUser (Vorgabe) oder LocalMachine, siehe oben.

.PARAMETER KeyFile
    Zieldatei; muss zu openwebui.api_key_file in config.yaml passen.
    Vorgabe: C:\ProgramData\owui-folder-sync\api-key.dpapi

.PARAMETER ImportTransferFile
    Nur intern: wird von der einmaligen Aufgabe unter dem gMSA verwendet.

.EXAMPLE
    .\Set-OwuiApiKey.ps1 -GmsaAccount 'FIRMA\gmsa-owuisync$'
#>
[CmdletBinding(DefaultParameterSetName = 'Admin')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Admin')]
    [string] $GmsaAccount,

    [Parameter(Mandatory, ParameterSetName = 'Konto')]
    [System.Management.Automation.PSCredential] $ServiceAccountCredential,

    [Parameter(ParameterSetName = 'Admin')]
    [Parameter(ParameterSetName = 'Konto')]
    [ValidateSet('CurrentUser', 'LocalMachine')]
    [string] $Scope = 'CurrentUser',

    [Parameter(ParameterSetName = 'Admin')]
    [Parameter(ParameterSetName = 'Konto')]
    [securestring] $ApiKey,

    [Parameter(ParameterSetName = 'Admin')]
    [Parameter(ParameterSetName = 'Konto')]
    [string] $InstallDir = (Join-Path $env:ProgramFiles 'owui-folder-sync'),

    [Parameter(ParameterSetName = 'Admin')]
    [Parameter(ParameterSetName = 'Konto')]
    [Parameter(ParameterSetName = 'Import')]
    [string] $DataDir = (Join-Path $env:ProgramData 'owui-folder-sync'),

    [Parameter(ParameterSetName = 'Admin')]
    [Parameter(ParameterSetName = 'Konto')]
    [Parameter(ParameterSetName = 'Import')]
    [string] $KeyFile = (Join-Path $env:ProgramData 'owui-folder-sync\api-key.dpapi'),

    [Parameter(Mandatory, ParameterSetName = 'Import')]
    [string] $ImportTransferFile
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Security

$protectedData = [System.Security.Cryptography.ProtectedData]
$scopeMachine = [System.Security.Cryptography.DataProtectionScope]::LocalMachine
$scopeUser = [System.Security.Cryptography.DataProtectionScope]::CurrentUser

function Clear-ByteArray([byte[]] $Bytes) {
    if ($Bytes) { [Array]::Clear($Bytes, 0, $Bytes.Length) }
}

# ---------------------------------------------------------------------------
# Teil 2: läuft als gMSA in der einmaligen Aufgabe
# ---------------------------------------------------------------------------
if ($PSCmdlet.ParameterSetName -eq 'Import') {
    $status = Join-Path $DataDir 'logs\api-key-import.txt'
    $plain = $null
    try {
        $blob = [System.IO.File]::ReadAllBytes($ImportTransferFile)
        $plain = $protectedData::Unprotect($blob, $null, $scopeMachine)
        # Wie owui-folder-sync store-api-key: CryptProtectData ohne Entropie, Benutzerkontext.
        $userBlob = $protectedData::Protect($plain, $null, $scopeUser)
        $tmpFile = "$KeyFile.neu"
        [System.IO.File]::WriteAllBytes($tmpFile, $userBlob)
        $check = $protectedData::Unprotect([System.IO.File]::ReadAllBytes($tmpFile), $null, $scopeUser)
        $same = $check.Length -eq $plain.Length
        for ($i = 0; $same -and $i -lt $plain.Length; $i++) {
            $same = $check[$i] -eq $plain[$i]
        }
        Clear-ByteArray $check
        if (-not $same) { throw 'Kontrolle fehlgeschlagen: entschlüsselter Key weicht ab.' }
        Move-Item -LiteralPath $tmpFile -Destination $KeyFile -Force
        Set-Content -LiteralPath $status -Encoding UTF8 -Value (
            "{0:yyyy-MM-dd HH:mm:ss} OK: API-Key für {1} gespeichert ({2})" -f
            (Get-Date), [System.Security.Principal.WindowsIdentity]::GetCurrent().Name, $KeyFile)
        exit 0
    }
    catch {
        Set-Content -LiteralPath $status -Encoding UTF8 -Value (
            "{0:yyyy-MM-dd HH:mm:ss} FEHLER als {1}: {2}" -f
            (Get-Date), [System.Security.Principal.WindowsIdentity]::GetCurrent().Name, $_.Exception.Message)
        exit 1
    }
    finally {
        Clear-ByteArray $plain
    }
}

# ---------------------------------------------------------------------------
# Teil 1: läuft als Administrator
# ---------------------------------------------------------------------------
Import-Module (Join-Path $PSScriptRoot 'OwuiFolderSync.Deploy.psm1') -Force
Assert-OwuiAdministrator
$defaults = Get-OwuiDefault
if ($PSCmdlet.ParameterSetName -eq 'Konto') {
    $svc = Resolve-OwuiPasswordAccount -Name $ServiceAccountCredential.UserName
    $svc.Credential = $ServiceAccountCredential
}
else {
    $svc = Resolve-OwuiGmsa -Name $GmsaAccount
}

if (-not (Test-Path -LiteralPath $DataDir)) {
    throw "$DataDir fehlt. Bitte zuerst Initialize-OwuiDataDir.ps1 ausführen."
}
$keyDir = Split-Path -Parent $KeyFile
if (-not (Test-Path -LiteralPath $keyDir)) {
    throw "Der Ordner $keyDir fehlt."
}

if ($ApiKey) {
    $secure = $ApiKey
}
else {
    Write-OwuiStep 'API-Key eingeben'
    Write-OwuiInfo 'API-Key des Open-WebUI-Dienstkontos (Einstellungen > Konto > API-Schlüssel).'
    $secure = Read-Host -Prompt '    API-Key' -AsSecureString
}
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
$plain = $null
try {
    $text = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim()
    if (-not $text) { throw 'Kein API-Key eingegeben.' }
    if (-not $text.StartsWith('sk-')) {
        Write-Warning 'Open-WebUI-API-Keys beginnen normalerweise mit "sk-". Bitte prüfen, ob der richtige Wert eingegeben wurde.'
    }
    $plain = [System.Text.Encoding]::UTF8.GetBytes($text)
    Remove-Variable text
}
finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}

function Save-KeyForGmsa([string] $ProgramDir) {
    # CurrentUser-Weg: Übergabedatei + einmalige Aufgabe unter dem gMSA
    Write-OwuiStep "API-Key mit DPAPI für $($svc.Account) speichern"
    $selfScript = Join-Path $ProgramDir 'app\deploy\windows\Set-OwuiApiKey.ps1'
    if (-not (Test-Path -LiteralPath $selfScript)) {
        throw "$selfScript fehlt. Bitte zuerst Install-OwuiProgram.ps1 ausführen."
    }
    $transfer = Join-Path $DataDir ('api-key-uebergabe-' + [guid]::NewGuid().ToString('N') + '.tmp')
    $taskName = 'API-Key speichern (einmalig)'
    $status = Join-Path $DataDir 'logs\api-key-import.txt'
    try {
        # Übergabedatei: leer anlegen, Rechte setzen, erst dann den Inhalt schreiben.
        [System.IO.File]::WriteAllBytes($transfer, [byte[]]@())
        Set-OwuiAcl -Path $transfer -AccountSid $svc.Sid -AccountRights Read
        [System.IO.File]::WriteAllBytes($transfer, $protectedData::Protect($plain, $null, $scopeMachine))
        Remove-Item -LiteralPath $status -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $KeyFile) {
            # Eine vorhandene Datei (z. B. aus -Scope LocalMachine, nur lesbar) muss das gMSA ersetzen dürfen.
            Set-OwuiAcl -Path $KeyFile -AccountSid $svc.Sid -AccountRights Modify
        }

        $arguments = ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -ImportTransferFile "{1}" -KeyFile "{2}" -DataDir "{3}"' -f
            $selfScript, $transfer, $KeyFile, $DataDir)
        $action = New-ScheduledTaskAction -Execute (Get-OwuiPowerShellExe) -Argument $arguments -WorkingDirectory $DataDir
        $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 10) `
            -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        Register-OwuiTask -TaskPath $defaults.TaskPath -TaskName $taskName -Account $svc `
            -Action $action -Settings $settings

        $result = Invoke-OwuiTaskAndWait -TaskPath $defaults.TaskPath -TaskName $taskName -TimeoutSeconds 300
        $statusText = Get-Content -LiteralPath $status -Raw -ErrorAction SilentlyContinue
        if ($result -ne 0) {
            if (-not $statusText) {
                $statusText = ('keine Statusdatei. Häufige Ursachen: gMSA fehlt das Recht "Anmelden als Batchauftrag", ' +
                    'Server darf das gMSA-Kennwort nicht abrufen, gMSA darf das Skript nicht lesen.')
            }
            throw ("Die Aufgabe unter dem Dienstkonto ist fehlgeschlagen (Ergebnis 0x{0:X}): {1}" -f $result, $statusText)
        }
        Write-OwuiOk $statusText.Trim()
    }
    finally {
        Unregister-ScheduledTask -TaskPath $defaults.TaskPath -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $transfer) {
            # Inhalt überschreiben, dann löschen
            [System.IO.File]::WriteAllBytes($transfer, (New-Object byte[] 4096))
            Remove-Item -LiteralPath $transfer -Force
        }
    }
}

try {
    if ($Scope -eq 'LocalMachine') {
        Write-OwuiStep 'API-Key mit DPAPI (LocalMachine) speichern'
        $blob = $protectedData::Protect($plain, $null, $scopeMachine)
        [System.IO.File]::WriteAllBytes($KeyFile, $blob)
        Set-OwuiAcl -Path $KeyFile -AccountSid $svc.Sid -AccountRights Read
        Write-OwuiOk "$KeyFile (lesbar nur für SYSTEM, Administratoren und $($svc.Account))"
    }
    else {
        Save-KeyForGmsa -ProgramDir $InstallDir
    }
}
finally {
    Clear-ByteArray $plain
}

Write-OwuiInfo 'Prüfen, ob Open WebUI den Key annimmt: mit Portal über "Vorschau" eines Bereichs,'
Write-OwuiInfo 'ohne Portal mit .\Test-OwuiFolderSync.ps1 -RunPlan.'
