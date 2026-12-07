#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Schritt 2 der Installation: installiert owui-folder-sync mit Python und Paketen.

.DESCRIPTION
    Voraussetzung: uv aus Schritt 1 (Install-OwuiUv.ps1) liegt in <InstallDir>\bin.

    Das Skript
    1. kopiert den Quellstand (dieses Repository) nach <InstallDir>\app,
    2. lässt uv Python in der Version aus .python-version nach <InstallDir>\python
       installieren (eigenes Python, ein vorhandenes Python bleibt unberührt,
       kein Eintrag in PATH oder Registry),
    3. lässt uv die Pakete exakt in den Versionen aus uv.lock in die virtuelle
       Umgebung <InstallDir>\venv installieren. Danach gibt es
       <InstallDir>\venv\Scripts\owui-folder-sync.exe.

    Download-Quellen von uv: Python von github.com (python-build-standalone),
    Pakete von pypi.org. Über einen Proxy vorher $env:HTTPS_PROXY setzen.
    Den Zwischenspeicher legt uv in <InstallDir>\uv-cache ab.

    Konten, Rechte, Konfiguration und Aufgaben richtet dieses Skript nicht ein
    (Schritte 3 und 4). Erneut ausgeführt aktualisiert es auf den neuen
    Quellstand.

.PARAMETER InstallDir
    Programmordner. Vorgabe: "C:\Program Files\owui-folder-sync".

.PARAMETER SourcePath
    Ordner mit dem Quellstand (enthält pyproject.toml und uv.lock).
    Vorgabe: zwei Ebenen über diesem Skript, also die Wurzel des Repositorys.

.EXAMPLE
    .\Install-OwuiProgram.ps1 -InstallDir 'C:\Program Files\owui-folder-sync'
#>
[CmdletBinding()]
param(
    [string] $InstallDir = (Join-Path $env:ProgramFiles 'owui-folder-sync'),

    [string] $SourcePath = (Join-Path $PSScriptRoot '..\..')
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

Import-Module (Join-Path $PSScriptRoot 'OwuiFolderSync.Deploy.psm1') -Force
$defaults = Get-OwuiDefault

$SourcePath = (Resolve-Path -LiteralPath $SourcePath).Path
foreach ($required in 'pyproject.toml', 'uv.lock', '.python-version', 'src', 'deploy\windows\Invoke-OwuiFolderSync.ps1') {
    if (-not (Test-Path -LiteralPath (Join-Path $SourcePath $required))) {
        throw "Im Quellordner '$SourcePath' fehlt '$required'. Bitte -SourcePath auf die Wurzel des Repositorys setzen."
    }
}
$uvExe = Join-Path $InstallDir 'bin\uv.exe'
if (-not (Test-Path -LiteralPath $uvExe)) {
    throw "uv fehlt ($uvExe). Zuerst Schritt 1 ausführen: .\Install-OwuiUv.ps1 -InstallDir '$InstallDir'"
}
$appDir = Join-Path $InstallDir 'app'
$pythonDir = Join-Path $InstallDir 'python'
$venvDir = Join-Path $InstallDir 'venv'
$cacheDir = Join-Path $InstallDir 'uv-cache'
$toolExe = Join-Path $venvDir 'Scripts\owui-folder-sync.exe'

# Ein laufender Sync benutzt die Programmdateien.
$runTask = Get-ScheduledTask -TaskPath $defaults.TaskPath -TaskName $defaults.RunTaskName -ErrorAction SilentlyContinue
if ($runTask -and $runTask.State -eq 'Running') {
    throw 'Die Synchronisation läuft gerade. Bitte das Ende abwarten und das Skript dann erneut starten.'
}
if (Test-Path -LiteralPath $toolExe) {
    $running = @(Get-Process -ErrorAction SilentlyContinue | Where-Object {
            try { $_.Path -and $_.Path.StartsWith($InstallDir, [StringComparison]::OrdinalIgnoreCase) } catch { $false }
        })
    if ($running) {
        throw "Programme aus $InstallDir laufen gerade (z. B. ein Sync aus dem Portal: $($running[0].Name), Prozess $($running[0].Id)). Bitte das Ende abwarten."
    }
}

Write-OwuiStep "Quellstand nach $appDir"
# robocopy /MIR spiegelt den Quellstand; Exit-Codes unter 8 bedeuten Erfolg.
& robocopy.exe $SourcePath $appDir /MIR /NFL /NDL /NJH /NJS /NP `
    /XD .git .venv venv __pycache__ .pytest_cache .mypy_cache .ruff_cache logs state `
    /XF config.yaml '*.dpapi' | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy ist fehlgeschlagen (Exit-Code $LASTEXITCODE)." }
Get-ChildItem -LiteralPath $appDir -Recurse -File -Include '*.ps1', '*.psm1' | Unblock-File
Write-OwuiOk 'kopiert.'

# uv nur mit eigenen Ordnern unter $InstallDir betreiben, unabhängig vom Profil des Admins.
$uvEnv = [ordered]@{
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
    Write-OwuiStep "Python $pyVersion nach $pythonDir"
    Invoke-OwuiNative -FilePath $uvExe -Description 'uv python install' `
        -ArgumentList @('python', 'install', $pyVersion, '--no-bin', '--no-registry')

    Write-OwuiStep "Pakete laut uv.lock nach $venvDir"
    # --reinstall-package: Bei einem Update ändert sich meist nur der Quellcode, nicht die
    # Versionsnummer; ohne den Schalter hielte uv das Paket für aktuell und behielte den
    # alten Stand im venv.
    Invoke-OwuiNative -FilePath $uvExe -Description 'uv sync' `
        -ArgumentList @('sync', '--project', $appDir, '--locked', '--no-dev', '--no-editable',
            '--reinstall-package', 'owui-folder-sync', '--python', $pyVersion)
}
finally {
    foreach ($k in $savedEnv.Keys) {
        [Environment]::SetEnvironmentVariable($k, $savedEnv[$k], 'Process')
    }
}
if (-not (Test-Path -LiteralPath $toolExe)) { throw "$toolExe fehlt nach der Installation." }
Write-OwuiOk (& $toolExe --version)
Write-OwuiInfo "Programm:  $toolExe"
Write-OwuiInfo "Nächster Schritt: .\Initialize-OwuiDataDir.ps1 -InstallDir '$InstallDir' -DataDir <Datenordner> -ServiceAccount <Konto>"
