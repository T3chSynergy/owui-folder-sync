#Requires -Version 5.1
<#
.SYNOPSIS
    Startet owui-folder-sync aus einer geplanten Aufgabe und behält die Ausgabe.

.DESCRIPTION
    Wird von den geplanten Aufgaben "\owui-folder-sync\Synchronisation",
    "\owui-folder-sync\Probelauf" und "\owui-folder-sync\Ueberwachung" aufgerufen
    (unter dem Dienstkonto). Der Wrapper

    - setzt Python auf UTF-8 (sonst scheitern Umlaute und Sonderzeichen in der
      Ausgabe, wenn sie in eine Datei umgeleitet wird),
    - setzt den Pfad zur Konfiguration,
    - schreibt die Konsolenausgabe nach <DataDir>\logs\letzter-<Befehl>.txt
      (die ausführliche JSON-Logdatei schreibt owui-folder-sync selbst),
    - beendet sich mit dem Exit-Code von owui-folder-sync (0-3), damit er in der
      Aufgabenplanung als "Letztes Ergebnis" erscheint.

    Kann zur Fehlersuche auch von Hand gestartet werden; dann läuft es unter dem
    eigenen Konto (ohne Zugriff auf den API-Key des gMSA).

.PARAMETER Command
    validate, plan, run, queued (= run --queued: Aufträge aus dem Portal
    abarbeiten) oder check (= portal check-scheduler: Wächter für die
    Zeitsteuerung im Portal).

.PARAMETER Arguments
    Weitere Argumente, z. B. @('--source', 'Vertrieb – Handbuch').
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidateSet('validate', 'plan', 'run', 'queued', 'check')]
    [string] $Command,

    [string[]] $Arguments = @(),

    [string] $InstallDir = (Join-Path $env:ProgramFiles 'owui-folder-sync'),

    [string] $DataDir = (Join-Path $env:ProgramData 'owui-folder-sync')
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$exe = Join-Path $InstallDir 'venv\Scripts\owui-folder-sync.exe'
$logDir = Join-Path $DataDir 'logs'
$outFile = Join-Path $logDir "letzter-$Command.txt"
$errFile = Join-Path $logDir "letzter-$Command.stderr.txt"

$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:OWUI_FOLDER_SYNC_CONFIG = Join-Path $DataDir 'config.yaml'

function Write-FallbackEvent([string] $Message) {
    # Nur falls owui-folder-sync gar nicht starten konnte; sonst schreibt das Tool selbst.
    try {
        Write-EventLog -LogName Application -Source 'owui-folder-sync' -EventId 1003 -EntryType Error -Message $Message
    }
    catch {
        Write-Error $Message -ErrorAction Continue
    }
}

try {
    if (-not (Test-Path -LiteralPath $logDir)) {
        New-Item -ItemType Directory -Path $logDir | Out-Null
    }
    if (-not (Test-Path -LiteralPath $exe)) {
        throw "owui-folder-sync ist nicht installiert: $exe fehlt."
    }

    # Argumente für Start-Process quoten (Namen mit Leerzeichen bei --source).
    $cliArgs = switch ($Command) {
        'queued' { @('run', '--queued') + $Arguments }
        'check' { @('portal', 'check-scheduler') + $Arguments }
        default { @($Command) + $Arguments }
    }
    $quoted = foreach ($a in $cliArgs) {
        if ($a -match '[\s"]') { '"' + ($a -replace '"', '\"') + '"' } else { $a }
    }
    $started = Get-Date
    $proc = Start-Process -FilePath $exe -ArgumentList $quoted -NoNewWindow -PassThru `
        -RedirectStandardOutput $outFile -RedirectStandardError $errFile
    $null = $proc.Handle  # nötig, damit ExitCode nach dem Ende verfügbar ist
    $proc.WaitForExit()
    $code = $proc.ExitCode

    # Fehlerausgabe an die Ausgabedatei anhängen, damit alles in einer Datei steht.
    $stderr = Get-Content -LiteralPath $errFile -Raw -Encoding UTF8 -ErrorAction SilentlyContinue
    if ($stderr) {
        Add-Content -LiteralPath $outFile -Encoding UTF8 -Value "`r`n--- Fehlerausgabe ---`r`n$stderr"
    }
    Remove-Item -LiteralPath $errFile -ErrorAction SilentlyContinue
    Add-Content -LiteralPath $outFile -Encoding UTF8 -Value (
        "`r`n--- owui-folder-sync $Command, gestartet {0:yyyy-MM-dd HH:mm:ss}, Konto {1}, Exit-Code {2} ---" -f
        $started, [System.Security.Principal.WindowsIdentity]::GetCurrent().Name, $code)
    exit $code
}
catch {
    Write-FallbackEvent "owui-folder-sync $Command konnte nicht gestartet werden: $($_.Exception.Message)"
    exit 3
}
