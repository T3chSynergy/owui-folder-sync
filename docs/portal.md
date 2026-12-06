# Self-Service-Portal

Das Portal ist eine kleine Webanwendung im IIS (ASP.NET Core, .NET 10) mit
Windows-Anmeldung. Admins legen darin **Bereiche** an (Ordner auf dem
Fileserver → Wissenssammlung in Open WebUI) und ordnen ihnen Windows-Gruppen
zu. Die Mitglieder dieser Gruppen pflegen ihren Bereich selbst:

- sehen, welcher Ordner eingebunden ist und welche Unterordner erkannt wurden,
- schalten einzelne Unterordner an und aus,
- pflegen die Liste der Dateitypen und eine Ausschlussliste für Ordner- und
  Dateinamen,
- sehen vorab, was sich ändern würde (Vorschau mit `plan`),
- stoßen eine **Sofort-Replikation** an,
- sehen die letzten Läufe und die zugehörigen Wissenssammlungen (mit Link in
  Open WebUI).

Die Synchronisation selbst bleibt das Python-Programm. Portal und Sync teilen
sich nur die Datenbank `portal.db`; das Portal ruft Open WebUI nie selbst auf.

## Rollen

| Rolle | Wer | Darf |
| --- | --- | --- |
| Admin | Mitglieder der Gruppen in `Portal:AdminGroups` | alle Bereiche anlegen, ändern, löschen; Windows-Gruppen, Lesegruppen, Befehle davor/danach, Löschschutz, `adopt`; Verlauf aller Läufe und Änderungsprotokoll |
| Bearbeiter | Mitglieder der **Bearbeiter-Gruppen** eines Bereichs | nur ihre Bereiche: Unterordner an/aus, Dateitypen, Ausschlussliste, Vorschau, Sofort-Replikation, Verlauf des Bereichs |
| alle anderen | angemeldete Windows-Benutzer | sehen eine leere Übersicht |

Die **Lesegruppen** (wer die Sammlung in Open WebUI lesen darf) sind etwas
anderes als die Bearbeiter-Gruppen: Sie heißen wie im ADFS-Gruppen-Claim und
werden vom Sync in Open WebUI gesetzt, siehe [architecture.md](architecture.md).

Gruppen ohne Domäne (`OWUI-KB-Vertrieb-Pflege`) werden mit `Portal:DefaultDomain`
ergänzt. Die Mitgliedschaft prüft Windows anhand des Anmelde-Tokens
(verschachtelte Gruppen zählen mit). Eine neue Mitgliedschaft wirkt erst nach
erneuter Anmeldung am Rechner des Benutzers.

## Bereiche

Ein Bereich entspricht einem Eintrag unter `sources` in `config.yaml` und hat
dieselben Einstellungen (Modus `folder` oder `subfolders`, Dateitypen,
Größenlimit, Löschschutz, `adopt`, Lesegruppen). Der Sync liest bei jedem Lauf
alle eingeschalteten Bereiche aus `portal.db` und hängt sie an die Einträge aus
`config.yaml` an.

- **Unterordner an/aus** (nur Modus „Unterordner“): ausgeschaltete Unterordner
  werden keine eigene Sammlung. Eine schon vorhandene Sammlung wird beim
  nächsten Lauf als „verwaist“ markiert, nicht gelöscht. Unterordner, die der
  Admin unter „Ausgenommen“ einträgt, können Bearbeiter nicht einschalten.
- **Dateitypen**: Muster wie `*.pdf`. Ohne eigene Liste gilt `defaults.include`
  aus `config.yaml`. Mit `Portal:AllowedFileTypes` wählen Bearbeiter nur aus
  dieser Liste.
- **Ausschlussliste**: Ordner- und Dateinamen mit Platzhaltern (`~$*`,
  `_Archiv`, `*.tmp`); Muster mit `/` gelten als Pfad (`Projekte/alt`).
  Ausgeschlossene Ordner werden beim Einlesen gar nicht erst betreten. Ohne
  eigene Liste gilt `defaults.ignore`.
- **Prüfungen**: Beim Speichern prüft das Portal Name, Pfad, Muster und
  Bearbeiter-Gruppen (gibt es sie in Windows?) und dass sich der Ordner nicht mit
  einem anderen Bereich überschneidet. „Prüfen“ ruft zusätzlich
  `owui-folder-sync validate` auf und findet so auch Überschneidungen mit den
  Einträgen aus `config.yaml`. Ein ungültiger Bereich (z. B. nach einer
  Änderung an `config.yaml`) wird vom Sync übersprungen (Ereignis 2007); in
  diesem Lauf werden dann keine Sammlungen als verwaist markiert.
- **Löschen**: Der Bereich verschwindet aus dem Portal, seine Sammlungen
  bleiben in Open WebUI und werden beim nächsten Lauf als verwaist markiert.

## Befehle vor und nach der Replikation

Nur Admins tragen je Bereich (oder in `config.yaml` je Eintrag unter `hooks`)
einen Befehl **davor** und einen **danach** ein. Beide laufen unter dem
Dienstkonto über `cmd /c`, mit Zeitlimit (Vorgabe 600 Sekunden).

| Variable | Inhalt |
| --- | --- |
| `OWUI_SYNC_PHASE` | `before` oder `after` |
| `OWUI_SYNC_ENTRY` | Name des Bereichs |
| `OWUI_SYNC_PATH` | Ordner des Bereichs |
| `OWUI_SYNC_STATUS` | nur danach: `ok`, `warnings`, `failed`, `blocked`, `skipped` |

- Schlägt der Befehl **davor** fehl (Exit-Code ≠ 0, Zeitlimit), wird der Bereich
  in diesem Lauf nicht repliziert und wie ein nicht erreichbarer Ordner
  behandelt: nichts wird gelöscht oder als verwaist markiert.
- Der Befehl **danach** läuft immer (außer beim Probelauf), auch wenn die
  Replikation fehlgeschlagen ist; das Ergebnis steht in `OWUI_SYNC_STATUS`.
- Fehler beider Befehle stehen im Verlauf und lösen Ereignis 2008 aus.

## Sofort-Replikation

1. Der Bearbeiter klickt „Jetzt replizieren“. Das Portal trägt einen Auftrag in
   `portal.db` ein und startet die geplante Aufgabe `\owui-folder-sync\Sofort`
   (`schtasks /Run`). Ein zweiter Klick, solange ein Auftrag offen ist, wird
   abgewiesen; zwischen zwei Aufträgen eines Bereichs liegen mindestens
   `Portal:MinMinutesBetweenRuns` Minuten (Vorgabe 10).
2. Die Aufgabe ruft `owui-folder-sync run --queued` auf. Läuft gerade der
   tägliche Lauf, wartet sie bis zu 60 Minuten auf die Sperre.
3. Sie arbeitet alle offenen Aufträge nacheinander ab, jeden nur für seinen
   Bereich. Mehrere Aufträge desselben Bereichs werden zusammengefasst.
4. Wird die Aufgabe gestartet, während sie läuft, startet sie danach noch einmal
   (Einstellung „In Warteschlange einreihen“). So geht kein Auftrag verloren.
   Lässt sie sich nicht starten, bleibt der Auftrag stehen und wird beim
   nächsten Start der Aufgabe abgearbeitet.

Damit das Portal die Aufgabe starten darf, gibt `Install-OwuiFolderSync.ps1`
dem Dienstkonto das Recht „Lesen und Ausführen“ auf genau diese Aufgabe.

## Verlauf und Protokoll

- **Verlauf** (`/admin/verlauf`, je Bereich auf seiner Seite): jeder Lauf mit
  Auslöser (täglich, Sofort mit Benutzer, Kommandozeile), Dauer, Exit-Code und
  Ergebnis je Bereich und Sammlung (neu, geändert, gelöscht, Meldungen).
- **Wissenssammlungen**: je Bereich die zugehörigen Sammlungen mit ID, Stand
  und Link in Open WebUI (`Portal:OpenWebUiUrl`).
- **Änderungsprotokoll** (`/admin/protokoll`): wer wann welchen Bereich
  angelegt, geändert (mit alten und neuen Werten), gelöscht oder eine
  Replikation angestoßen hat.

## Datenbank `portal.db`

SQLite-Datei im Datenordner (`C:\ProgramData\owui-folder-sync\portal.db`), im
WAL-Modus, damit Portal und Sync gleichzeitig darauf zugreifen können. Das
Schema steht in `src/owui_folder_sync/portal_schema.sql` (Version 1, in
`PRAGMA user_version`). Wer was schreibt:

| Tabelle | Schreibt |
| --- | --- |
| `areas`, `audit` | Portal |
| `jobs` | Portal legt an, Sync setzt den Status |
| `runs`, `run_areas`, `collections` | Sync |

`owui-folder-sync portal init-db` legt die Datei an bzw. hebt sie auf die
aktuelle Version. Passt die Version nicht, zeigt das Portal eine Fehlerseite und
der Sync bricht ab, statt mit einem falschen Schema zu arbeiten. Zur Sicherung
reicht es, die Datei mit dem Datenordner zu sichern.

## Installation

Voraussetzungen auf dem Server, auf dem owui-folder-sync schon installiert ist
([installation-windows.md](installation-windows.md)):

- [.NET 10 Hosting Bundle](https://dotnet.microsoft.com/download/dotnet/10.0)
  (installiert das ASP.NET Core Module für IIS; **nach** IIS installieren oder
  danach reparieren),
- ein DNS-Name für das Portal (z. B. `owui-sync.firma.local`) und ein
  Zertifikat dafür im Speicher „Computer → Eigene Zertifikate“,
- eine AD-Gruppe für die Portal-Admins.

Den Programmstand erzeugt `dotnet publish portal/src/OwuiFolderSync.Portal -c
Release -o C:\Temp\owui-portal`, oder er kommt als Artefakt `owui-portal` aus
GitHub Actions. Dann zuerst den Sync aktualisieren (legt die Aufgabe „Sofort“
an) und danach das Portal installieren:

```powershell
cd C:\Temp\owui-folder-sync\deploy\windows
$cred = Get-Credential 'FIRMA\svc-owui-sync'
.\Install-OwuiFolderSync.ps1 -ServiceAccountCredential $cred
.\Install-OwuiPortal.ps1 -ServiceAccountCredential $cred `
    -PortalPath C:\Temp\owui-portal -HostName owui-sync.firma.local `
    -CertificateThumbprint <Fingerabdruck> -AdminGroups 'FIRMA\OWUI-Sync-Admins'
```

`Install-OwuiPortal.ps1` installiert IIS mit Windows-Authentifizierung, kopiert
das Portal nach `C:\Program Files\owui-folder-sync\portal`, schreibt
`appsettings.Production.json`, ergänzt `config.yaml` um den Abschnitt `portal`,
legt `portal.db` an, richtet den App-Pool `owui-folder-sync-portal` unter dem
Dienstkonto und die Website `owui-folder-sync` (HTTPS, nur
Windows-Authentifizierung) ein. Erneut ausgeführt aktualisiert es die
Programmdateien und lässt die Einstellungen stehen.

Das Portal läuft unter **demselben Dienstkonto** wie der Sync. Es braucht
dieselben Leserechte auf den Ordnern (Unterordner anzeigen, Vorschau),
Schreibrechte auf `portal.db` und das Recht, die Aufgabe „Sofort“ zu starten.

### Kerberos (SPN)

Damit die Anmeldung per Kerberos statt NTLM läuft, muss ein Domänen-Admin den
SPN für den Portal-Namen auf das Dienstkonto setzen:

```powershell
setspn -S HTTP/owui-sync.firma.local FIRMA\svc-owui-sync
```

Der Name muss ein A-Record sein (kein CNAME), sonst fragt der Browser ein
Ticket für den Zielnamen an. Damit Browser ohne Nachfrage anmelden, gehört der
Name in die Zone „Lokales Intranet“ (Gruppenrichtlinie). Das Skript prüft den
SPN und gibt den Befehl aus, falls er fehlt.

### Einstellungen

`appsettings.Production.json` im Programmordner des Portals (vom Skript
geschrieben, bei Updates unverändert):

| Einstellung | Bedeutung |
| --- | --- |
| `Database` | Pfad zu `portal.db` |
| `AdminGroups` | Windows-Gruppen der Admins |
| `DefaultDomain` | Domäne für Gruppen ohne Präfix |
| `OpenWebUiUrl` | Adresse von Open WebUI für Links auf Sammlungen |
| `ImmediateTask` | Aufgabe für die Sofort-Replikation (`\owui-folder-sync\Sofort`) |
| `MinMinutesBetweenRuns` | Mindestabstand zwischen zwei Sofort-Replikationen eines Bereichs |
| `AllowedFileTypes` | optional: Dateitypen, aus denen Bearbeiter wählen dürfen |
| `SyncExecutable`, `SyncConfig` | für Vorschau und Prüfung (`owui-folder-sync plan`/`validate`) |
| `PreviewTimeoutSeconds` | Zeitlimit der Vorschau |

Nach einer Änderung den App-Pool recyceln.

## Start mit normalem Dienstkonto

Schritt-für-Schritt-Anleitung für einen Test-Server: [test-ohne-gmsa.md](test-ohne-gmsa.md).

Für einen schnellen Start laufen Sync und Portal unter einem **normalen
Domänenkonto mit Kennwort** (z. B. `FIRMA\svc-owui-sync`). Das Konto braucht:

- Leserechte auf den Quellordnern (Freigabe und NTFS),
- „Kennwort läuft nie ab“ oder einen festen Prozess für den Kennwortwechsel,
- keine Adminrechte auf dem Server (die Skripte vergeben, was nötig ist:
  Anmelden als Batchauftrag, Rechte auf dem Datenordner).

Das Kennwort steht danach in der Aufgabenplanung (drei Aufgaben) und im App-Pool.
**Bei einem Kennwortwechsel** beide Skripte mit dem neuen Kennwort erneut
ausführen (`Install-OwuiFolderSync.ps1` und `Install-OwuiPortal.ps1`, jeweils
`-ServiceAccountCredential`). Den API-Key muss man dabei nicht neu speichern:
DPAPI bleibt bei einem regulären Kennwortwechsel lesbar (nicht aber, wenn ein
Admin das Kennwort zurücksetzt; dann `Set-OwuiApiKey.ps1` erneut ausführen).

## Umstieg auf gMSA

Später übernimmt ein gMSA das normale Konto. Alle Skripte kennen beide
Varianten (`-GmsaAccount` statt `-ServiceAccountCredential`); Daten, Bereiche
und Verlauf bleiben erhalten. Ablauf:

1. **gMSA anlegen** (Domänen-Admin), mit Abrufrecht für den Server:
   `.\New-OwuiGmsa.ps1 -Name gmsa-owuisync -ComputerName <Server>`; Server neu starten
   oder `klist -li 0x3e7 purge`, dann `Test-ADServiceAccount gmsa-owuisync$`.
2. **Leserechte** auf den Quellordnern für das gMSA vergeben (am einfachsten
   über die Lesegruppe aus `New-OwuiGmsa.ps1`, in die auch das alte Konto
   gehört). Prüfen, dass das gMSA alle Ordner der Bereiche lesen kann.
3. **Sync umstellen**: `.\Install-OwuiFolderSync.ps1 -GmsaAccount
   'FIRMA\gmsa-owuisync$'`. Das trägt das gMSA in alle Aufgaben ein, gibt ihm
   die Rechte auf dem Datenordner und das Startrecht auf „Sofort“.
4. **API-Key neu speichern**: `.\Set-OwuiApiKey.ps1 -GmsaAccount
   'FIRMA\gmsa-owuisync$'`. Der alte Key ist per DPAPI an das alte Konto
   gebunden und für das gMSA nicht lesbar.
5. **Portal umstellen**: `.\Install-OwuiPortal.ps1 -GmsaAccount
   'FIRMA\gmsa-owuisync$' -PortalPath <Stand> -HostName owui-sync.firma.local
   -CertificateThumbprint <Fingerabdruck>` (setzt den App-Pool auf das gMSA,
   leeres Kennwort).
6. **SPN umziehen** (Domänen-Admin):

   ```powershell
   setspn -D HTTP/owui-sync.firma.local FIRMA\svc-owui-sync
   setspn -S HTTP/owui-sync.firma.local FIRMA\gmsa-owuisync$
   ```

7. **Abnahme**: `.\Test-OwuiFolderSync.ps1 -ServiceAccount 'FIRMA\gmsa-owuisync$'
   -RunPlan`, im Portal eine Vorschau und eine Sofort-Replikation eines
   kleinen Bereichs auslösen, Verlauf prüfen.
8. **Altes Konto** aus der Lesegruppe nehmen und deaktivieren (nach ein paar
   Tagen löschen). Alte Rechte auf dem Datenordner entfernen
   (`icacls C:\ProgramData\owui-folder-sync /remove FIRMA\svc-owui-sync`).

Die Rechte, die die Skripte vergeben (Datenordner „Ändern“, `config.yaml`
„Lesen“, Startrecht auf die Aufgabe „Sofort“, Anmelden als Batchauftrag),
gelten danach für das gMSA.

## Entwicklung

```bash
cd portal
dotnet build
dotnet test
dotnet format --verify-no-changes
```

Die Tests starten das Portal im Speicher (ohne IIS) mit einer Test-Anmeldung
(Benutzer und Gruppen aus HTTP-Headern), einer Datenbank aus derselben
Schema-Datei wie der Sync und Attrappen für Aufgabenplanung und CLI. Die
Probe-Installation in GitHub Actions (`windows-install`) installiert das Portal
zusätzlich in einem echten IIS unter einem lokalen Dienstkonto, legt einen
Bereich über die Weboberfläche an, löst eine Sofort-Replikation aus und prüft
Ergebnis, Befehl danach und Verlauf.
