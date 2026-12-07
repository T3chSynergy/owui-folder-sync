# Update einer bestehenden Installation

Kurzanleitung, um Sync und Portal auf einen neuen Stand von `main` zu bringen.
Konfiguration, API-Key, `state.json`, `portal.db`, Logs und
`appsettings.Production.json` bleiben dabei erhalten.

## Vorbereitung

- **PowerShell ISE als Administrator** starten (Rechtsklick → „Als
  Administrator ausführen“). Die Skripte brauchen Adminrechte; ISE zeigt
  Fortschritt und Fehlermeldungen übersichtlich an.
- Der Programmordner ist typischerweise `C:\Program Files\owui-folder-sync`.
  Das ist die Vorgabe aller Skripte; `-InstallDir` nur angeben, wenn bei der
  Installation ein anderer Ordner gewählt wurde (dann bei jedem Skript denselben).
  Nicht verwechseln mit dem IIS-Ordner: Das Portal liegt darunter in `portal`.
- Neuen Stand holen:
  1. Repository-Stand von `main` herunterladen (GitHub: „Code → Download ZIP“)
     und entpacken, z. B. nach `C:\Install\owui-folder-sync`.
  2. Portal: Artefakt `owui-portal` aus dem letzten erfolgreichen
     GitHub-Actions-Lauf auf `main` herunterladen und nach
     `C:\Install\owui-portal` entpacken (alten Inhalt vorher löschen).

In ISE die Sperre der heruntergeladenen Dateien entfernen und in den
Skriptordner wechseln:

```powershell
Get-ChildItem -Recurse C:\Install | Unblock-File
Set-Location C:\Install\owui-folder-sync\deploy\windows
```

## 1. Programm (Sync) aktualisieren

```powershell
.\Install-OwuiUv.ps1        # meldet "bereits installiert", wenn uv unverändert ist
.\Install-OwuiProgram.ps1
```

Das Skript bricht ab, wenn gerade eine Synchronisation läuft; kurz warten und
erneut starten. Es baut das Programm immer aus dem neuen Quellstand neu.

## 2. Portal aktualisieren

```powershell
$cred = Get-Credential 'FIRMA\svc-owui-sync'
.\Install-OwuiPortal.ps1 -ServiceAccountCredential $cred -PortalPath C:\Install\owui-portal `
    -SiteName 'Default Web Site' -AppPath /owui-sync
```

Dieselben Werte für `-SiteName` und `-AppPath` wie bei der Installation
verwenden (bzw. `-HostName` bei einer eigenen Website, mit gMSA `-GmsaAccount`
statt `-ServiceAccountCredential`). Das Skript hebt dabei auch `portal.db` auf
die neue Schema-Version. Ohne Einstellungs-Parameter (`-AdminGroups`,
`-DefaultDomain`, `-OpenWebUiUrl`, `-MinMinutesBetweenRuns` …) bleibt
`appsettings.Production.json` unverändert.

## 3. Prüfen

```powershell
& 'C:\Program Files\owui-folder-sync\venv\Scripts\owui-folder-sync.exe' --help
.\Test-OwuiFolderSync.ps1 -ServiceAccount 'FIRMA\svc-owui-sync' -RunPlan
```

(mit gMSA: `-GmsaAccount 'FIRMA\gmsa-owuisync$'` statt `-ServiceAccount`)

- Die Hilfe listet alle Befehle des neuen Stands (z. B. `orphans`).
- Der Probelauf zeigt, was der nächste Lauf ändern würde, ohne etwas zu ändern.
- Im Portal einen Bereich öffnen und „Vorschau“ anklicken. Bei großen
  Bereichen kann das Minuten dauern (alle Dateien werden gelesen); bricht sie
  nach 300 Sekunden ab, `PreviewTimeoutSeconds` erhöhen
  ([portal.md](portal.md#einstellungen)).

## Wenn noch der alte Stand läuft

Ältere Versionen von `Install-OwuiProgram.ps1` (vor Dezember 2026) haben das
Programm bei gleicher Versionsnummer nicht neu gebaut, sondern eine
zwischengespeicherte Kopie wieder eingespielt. Erkennbar z. B. an „Schema-Version
2“ beim Portal-Skript oder einem unbekannten Befehl. Einmalig beheben:

```powershell
Remove-Item 'C:\Program Files\owui-folder-sync\venv','C:\Program Files\owui-folder-sync\uv-cache' -Recurse -Force
.\Install-OwuiProgram.ps1
```

Danach Schritt 2 wiederholen.
