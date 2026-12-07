#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Schritt 1 der Installation: installiert uv, den Paketmanager für Python.

.DESCRIPTION
    uv (https://github.com/astral-sh/uv) installiert im nächsten Schritt
    (Install-OwuiProgram.ps1) Python und die Python-Pakete. Dieses Skript macht
    nur eines: uv.exe in der angegebenen Version nach <InstallDir>\bin legen.
    Es ändert nichts am System (kein PATH, keine Registry, kein Dienst).

    Quelle: das GitHub-Release von uv. Die Datei wird gegen die veröffentlichte
    SHA-256-Prüfsumme geprüft. Ohne Zugriff auf github.com die ZIP-Datei
    vorher selbst laden und mit -UvZip angeben.

    Erneut ausgeführt: Ist die Version schon da, passiert nichts; sonst wird
    uv.exe ersetzt.

.PARAMETER InstallDir
    Programmordner von owui-folder-sync. Vorgabe: "C:\Program Files\owui-folder-sync".
    uv landet in <InstallDir>\bin.

.PARAMETER UvVersion
    Gewünschte uv-Version. Vorgabe: die getestete Version.

.PARAMETER UvZip
    Optional: vorab geladene uv-x86_64-pc-windows-msvc.zip (für Server ohne
    Zugriff auf github.com). Die Prüfsumme muss man dann selbst prüfen.

.EXAMPLE
    .\Install-OwuiUv.ps1 -InstallDir 'C:\Program Files\owui-folder-sync'
#>
[CmdletBinding()]
param(
    [string] $InstallDir = (Join-Path $env:ProgramFiles 'owui-folder-sync'),

    [ValidatePattern('^\d+\.\d+\.\d+$')]
    [string] $UvVersion = '0.11.32',

    [string] $UvZip
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # Invoke-WebRequest ist mit Fortschrittsbalken sehr langsam

Import-Module (Join-Path $PSScriptRoot 'OwuiFolderSync.Deploy.psm1') -Force

$binDir = Join-Path $InstallDir 'bin'
$uvExe = Join-Path $binDir 'uv.exe'

Write-OwuiStep "uv $UvVersion nach $binDir"
if (Test-Path -LiteralPath $uvExe) {
    $current = (& $uvExe --version) -replace '^uv\s+(\S+).*$', '$1'
    if ($current -eq $UvVersion) {
        Write-OwuiOk "uv $UvVersion ist bereits installiert: $uvExe"
        exit 0
    }
    Write-OwuiInfo "Vorhanden ist uv $current, wird durch $UvVersion ersetzt."
}
foreach ($dir in $InstallDir, $binDir) {
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir | Out-Null
        Write-OwuiInfo "Ordner angelegt: $dir"
    }
}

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
        Write-OwuiOk "Prüfsumme stimmt ($actual)."
    }
    $unpacked = Join-Path $tmp 'unpacked'
    Expand-Archive -LiteralPath $zip -DestinationPath $unpacked
    $found = Get-ChildItem -LiteralPath $unpacked -Recurse -Filter 'uv.exe' | Select-Object -First 1
    if (-not $found) { throw 'uv.exe wurde im Archiv nicht gefunden.' }
    # uv.exe und uvx.exe (bzw. was das Archiv sonst an .exe enthält)
    Get-ChildItem -LiteralPath $found.DirectoryName -Filter '*.exe' | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination $binDir -Force
        Write-OwuiInfo "kopiert: $(Join-Path $binDir $_.Name)"
    }
}
finally {
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
}
Write-OwuiOk (& $uvExe --version)
Write-OwuiInfo "Nächster Schritt: .\Install-OwuiProgram.ps1 -InstallDir '$InstallDir'"
