# Installation auf Windows Server

Diese Anleitung beschreibt, wie owui-folder-sync auf einem Windows Server in der
AD-Domäne eingerichtet, abgenommen und in Betrieb genommen wird. Die Skripte
liegen unter [`deploy/windows/`](../deploy/windows). Alle Skripte sind
idempotent: Sie lassen sich gefahrlos erneut ausführen, zum Beispiel nach einem
Fehler oder für ein Update.

> **Stand:** Die Skripte sind in GitHub Actions auf einem Windows-Runner geprüft:
> PSScriptAnalyzer, Syntax unter Windows PowerShell 5.1, Aufgaben-Wrapper und
> DPAPI-Kompatibilität mit dem Programm. Dazu spielt der Job „Windows
> (Probe-Installation)“ bei jedem Pull Request eine komplette Installation durch
> (siehe [Probe-Installation in CI](#probe-installation-in-ci)). AD, gMSA und ein
> echter Fileserver lassen sich dort nicht nachstellen. Diese Teile werden erst
> mit der [Abnahme](#schritt-6-abnahme) auf dem Test-Server bestätigt.

## Überblick

| Schritt | Wer | Wo | Skript |
| --- | --- | --- | --- |
| 1. gMSA anlegen | Domänen-Admin | Domänencontroller oder Rechner mit RSAT | `New-OwuiGmsa.ps1` |
| 2. Leserechte auf den Quellordnern | Fileserver-Admin | Fileserver | von Hand (Befehle unten) |
| 3. Programm installieren | lokaler Admin | Sync-Server | `Install-OwuiUv.ps1`, `Install-OwuiProgram.ps1`, `Initialize-OwuiDataDir.ps1`, `Register-OwuiSyncTasks.ps1` (nacheinander) |
| 4. `config.yaml` anpassen | Admin | Sync-Server | Editor, `validate` |
| 5. API-Key speichern | lokaler Admin | Sync-Server | `Set-OwuiApiKey.ps1` |
| 6. Abnahme | Admin | Sync-Server | `Test-OwuiFolderSync.ps1` |
| 7. Tägliche Aufgabe einschalten | lokaler Admin | Sync-Server | `Register-OwuiSyncTasks.ps1 -EnableTask` |

Ergebnis auf dem Server:

| Ort | Inhalt | Rechte |
| --- | --- | --- |
| `C:\Program Files\owui-folder-sync\bin` | `uv.exe` (gepinnte Version) | geerbt (Benutzer: Lesen) |
| `C:\Program Files\owui-folder-sync\python` | Python 3.14, von uv verwaltet | geerbt |
| `C:\Program Files\owui-folder-sync\venv` | virtuelle Umgebung mit owui-folder-sync, Abhängigkeiten exakt laut `uv.lock` | geerbt |
| `C:\Program Files\owui-folder-sync\app` | Kopie des Quellstands (inkl. dieser Skripte) | geerbt |
| `C:\ProgramData\owui-folder-sync` | `config.yaml`, `api-key.dpapi`, `state.json`, `logs\`, oikb-Datenbank | nur SYSTEM, Administratoren, gMSA (Ändern) |
| `C:\ProgramData\owui-folder-sync\config.yaml` | Konfiguration | gMSA nur Lesen |
| Aufgabenplanung `\owui-folder-sync\Synchronisation` | täglich `owui-folder-sync run` als gMSA | |
| Aufgabenplanung `\owui-folder-sync\Probelauf` | `owui-folder-sync plan` als gMSA, nur manuell | |
| Ereignisprotokoll „Anwendung“ | Quelle `owui-folder-sync` | |

## Voraussetzungen

- Windows Server 2016 oder neuer, Mitglied der Domäne, Windows PowerShell 5.1
  (vorinstalliert). Die Skripte laufen in der normalen „Windows PowerShell“,
  nicht zwingend in PowerShell 7.
- Ein KDS-Stammschlüssel in der Domäne (gibt es, sobald irgendwo gMSA genutzt
  werden; sonst legt Schritt 1 ihn an).
- Internetzugang vom Sync-Server während der Installation (nicht im Betrieb):
  - `github.com` und `objects.githubusercontent.com` für uv und Python,
  - `pypi.org` und `files.pythonhosted.org` für die Python-Pakete.

  Über einen Proxy: Vor der Installation in derselben PowerShell
  `$env:HTTPS_PROXY = 'http://proxy:8080'` setzen (uv liest diese Variable,
  `Invoke-WebRequest` nutzt den System-Proxy). Ohne Zugriff auf github.com lässt
  sich die uv-ZIP-Datei vorab laden und mit `-UvZip` übergeben; Python und
  Pakete braucht uv trotzdem.
- In Open WebUI ein **Dienstkonto mit Admin-Rolle** und API-Key (siehe
  [Voraussetzungen in Open WebUI](architecture.md#voraussetzungen-in-open-webui)).
- Der Sync-Server erreicht Open WebUI per HTTPS.

Die Skripte aus dem Repository holen (ZIP von GitHub entpacken oder
`git clone`) und in einer **PowerShell „Als Administrator ausführen“** in den
Ordner `deploy\windows` wechseln. Wurde ein ZIP aus dem Internet geladen, vorher
die Sperre entfernen:

```powershell
Get-ChildItem -Recurse C:\Install\owui-folder-sync | Unblock-File
cd C:\Install\owui-folder-sync\deploy\windows
```

Alle Skripte haben eine eingebaute Hilfe, z. B.
`Get-Help .\Install-OwuiProgram.ps1 -Full`.

## Schritt 1: gMSA im AD anlegen

Auf einem Domänencontroller oder einem Rechner mit dem Modul ActiveDirectory,
als Domänen-Admin (bzw. mit Rechten zum Anlegen von Dienstkonten und Gruppen):

```powershell
.\New-OwuiGmsa.ps1 -ComputerName SRV-OWUISYNC01
```

Das Skript

- prüft den KDS-Stammschlüssel (fehlt er, bricht es mit einem Hinweis ab; mit
  `-CreateKdsRootKey` legt es ihn an, danach bis zu 10 Stunden Replikation
  abwarten),
- legt das gMSA `gmsa-owuisync` an (nur AES für Kerberos) und erlaubt dem
  Sync-Server, sein Kennwort abzurufen. Vorhandene Server bleiben erhalten,
- legt die Gruppe `owui-folder-sync-Lesen` (domänenlokal) an und nimmt das gMSA
  auf. Diese Gruppe wird in Schritt 2 auf den Quellordnern berechtigt.

Name, OU und Gruppe lassen sich anpassen (`-Name`, `-Path`, `-ReadGroupName`).
Am Ende nennt das Skript das Konto für die folgenden Schritte, z. B.
`FIRMA\gmsa-owuisync$`.

## Schritt 2: Leserechte auf den Quellordnern

Die Gruppe `owui-folder-sync-Lesen` braucht auf **jedem** in `config.yaml`
eingetragenen Ordner Leserechte, sowohl auf der Freigabe als auch im
Dateisystem (NTFS). **Keine Schreibrechte:** owui-folder-sync schreibt nie auf
den Fileserver.

Auf dem Fileserver (Beispiel für die Freigabe `Vertrieb` und den Ordner
`D:\Shares\Vertrieb\Handbuch`):

```powershell
# Freigabe: Lesen (nur nötig, wenn die Freigabe nicht ohnehin "Jeder"/"Authentifizierte Benutzer" erlaubt)
Grant-SmbShareAccess -Name Vertrieb -AccountName 'FIRMA\owui-folder-sync-Lesen' -AccessRight Read -Force

# NTFS: Lesen und Ausführen, vererbt auf Unterordner und Dateien
icacls 'D:\Shares\Vertrieb\Handbuch' /grant 'FIRMA\owui-folder-sync-Lesen:(OI)(CI)RX'
```

Hinweise:

- Liegt der Ordner tiefer in der Struktur, braucht das gMSA auf den
  übergeordneten Ordnern mindestens „Ordner durchsuchen“. Das ist in der Regel
  über „Authentifizierte Benutzer“ gegeben.
- Für Einträge im Modus `subfolders` den **übergeordneten** Ordner berechtigen
  (z. B. `\\fs01\Technik\Doku`), damit neue Unterordner automatisch erfasst
  werden.
- Gibt es Unterordner mit unterbrochener Vererbung, fehlt dort das Recht. oikb
  bricht dann die ganze Sammlung ab (siehe
  [bekannte Eigenheit](architecture.md#bekannte-eigenheit-von-oikb)); der
  Probelauf in Schritt 6 zeigt das.
- Neue Gruppenmitgliedschaften gelten für das gMSA ab der nächsten Anmeldung,
  also beim nächsten Start der Aufgabe. Mit Portal erst nach `iisreset`, weil
  der IIS die Anmeldung des App-Pool-Kontos zwischenspeichert (siehe
  [Fehlersuche](#fehlersuche)).

## Schritt 3: Programm installieren

Auf dem Sync-Server als lokaler Admin. Zuerst das gMSA auf dem Server
installieren und prüfen (Modul ActiveDirectory bzw. Feature
`RSAT-AD-PowerShell`):

```powershell
Install-ADServiceAccount gmsa-owuisync
Test-ADServiceAccount gmsa-owuisync   # muss True liefern
```

Dann vier Skripte nacheinander. Jedes macht einen Schritt, zeigt, was es wohin
schreibt, und nennt am Ende den nächsten Aufruf:

```powershell
$install = 'C:\Program Files\owui-folder-sync'
$data    = 'C:\ProgramData\owui-folder-sync'
$konto   = 'FIRMA\gmsa-owuisync$'

.\Install-OwuiUv.ps1          -InstallDir $install
.\Install-OwuiProgram.ps1     -InstallDir $install
.\Initialize-OwuiDataDir.ps1  -InstallDir $install -DataDir $data -ServiceAccount $konto -WithoutPortal
.\Register-OwuiSyncTasks.ps1  -InstallDir $install -DataDir $data -ServiceAccount $konto
```

| Skript | Was es tut |
| --- | --- |
| `Install-OwuiUv.ps1` | lädt uv (Paketmanager für Python) in der gepinnten Version von GitHub, prüft die SHA-256-Prüfsumme, legt `uv.exe` nach `$install\bin`. Ohne GitHub: `-UvZip`. |
| `Install-OwuiProgram.ps1` | kopiert den Quellstand nach `$install\app`, lässt uv Python 3.14 nach `$install\python` und die Abhängigkeiten **exakt laut `uv.lock`** nach `$install\venv` installieren (ohne Entwicklungswerkzeuge). |
| `Initialize-OwuiDataDir.ps1` | legt den Datenordner an und setzt die Rechte (Tabelle oben), legt `config.yaml` an (eine vorhandene bleibt unverändert): mit `-WithoutPortal` aus `config.example.yaml` mit Einträgen unter `sources`, sonst aus `config.portal.example.yaml` für den Betrieb mit Portal (ohne Einträge), registriert die Ereignisquelle `owui-folder-sync`, gibt dem Konto lokal **„Anmelden als Batchauftrag“**. |
| `Register-OwuiSyncTasks.ps1` | legt die beiden geplanten Aufgaben unter dem Konto an. Die tägliche bleibt zunächst **deaktiviert**. `-DailyAt '03:30'` ändert die Uhrzeit. Ein normales Konto (ohne `$`) fragt nach dem Kennwort. |

Andere Ordner als die Vorgabe sind möglich; die Pfade in der neu angelegten
`config.yaml` zeigen dann schon auf den gewählten Datenordner.

> **Recht „Anmelden als Batchauftrag“ per GPO:** Wird dieses Recht in der Domäne
> per Gruppenrichtlinie vergeben, überschreibt die GPO die lokale Einstellung
> beim nächsten `gpupdate`. Dann das gMSA (oder die Gruppe
> `owui-folder-sync-Lesen`) in der GPO ergänzen. Symptom: Die Aufgaben starten
> nicht mehr, „Letztes Ergebnis“ ist `0x80070569` (Anmeldetyp nicht gewährt).

Die Aufgaben rufen `owui-folder-sync` über den kleinen Wrapper
`Invoke-OwuiFolderSync.ps1` auf. Er stellt Python auf UTF-8, schreibt die
Konsolenausgabe nach `C:\ProgramData\owui-folder-sync\logs\letzter-run.txt`
bzw. `letzter-plan.txt` und gibt den Exit-Code (0–3) an die Aufgabenplanung
weiter. Die ausführliche JSON-Logdatei schreibt owui-folder-sync selbst in
denselben Ordner.

## Schritt 4: Konfiguration anpassen

`C:\ProgramData\owui-folder-sync\config.yaml` bearbeiten: URL von Open WebUI und
die Quellordner eintragen. Aufbau und Regeln stehen in
[architecture.md](architecture.md#konfiguration). `api_key_file` bleibt auf
`C:\ProgramData\owui-folder-sync\api-key.dpapi`. Danach prüfen:

```powershell
& 'C:\Program Files\owui-folder-sync\venv\Scripts\owui-folder-sync.exe' --config C:\ProgramData\owui-folder-sync\config.yaml validate
```

Für die Abnahme zunächst **eine Test-Instanz von Open WebUI** und ein oder zwei
kleine Test-Ordner eintragen.

## Schritt 5: API-Key speichern

```powershell
.\Set-OwuiApiKey.ps1 -GmsaAccount 'FIRMA\gmsa-owuisync$'
```

Das Skript fragt den API-Key verdeckt ab und speichert ihn so, dass nur das gMSA
ihn entschlüsseln kann.

### Warum das ein eigenes Skript braucht

owui-folder-sync liest den Key aus einer mit DPAPI verschlüsselten Datei.
DPAPI im Benutzerkontext bindet die Verschlüsselung an das Konto, das
verschlüsselt hat: Nur dieses Konto kann die Datei wieder lesen, auch kein
Administrator, der die Datei kopiert. Das gMSA kann sich aber nicht interaktiv
anmelden, und sein Kennwort kennt niemand. Ein Admin kann also nicht einfach
`owui-folder-sync store-api-key` „als gMSA“ ausführen.

Deshalb arbeitet `Set-OwuiApiKey.ps1` in zwei Teilen:

1. Als Admin: Key verdeckt einlesen und vorläufig mit DPAPI **für den Rechner**
   in eine Übergabedatei schreiben, die nur SYSTEM, Administratoren und das gMSA
   lesen dürfen.
2. Eine **einmalige geplante Aufgabe unter dem gMSA** entschlüsselt die
   Übergabedatei, verschlüsselt den Key mit DPAPI **für das gMSA**, schreibt
   `api-key.dpapi` und prüft, dass sie sich wieder lesen lässt.

Übergabedatei und Aufgabe werden danach in jedem Fall gelöscht. Der Key steht
nie im Klartext auf der Platte, in der Aufgabe oder im Log. Das Ergebnis (ohne
Key) steht in `logs\api-key-import.txt`.

Was man dazu wissen sollte:

- **Profil des gMSA:** DPAPI legt den Schlüssel im Profil des gMSA ab
  (`C:\Users\gmsa-owuisync$\AppData\Roaming\Microsoft\Protect`). Das Profil
  entsteht beim ersten Start einer Aufgabe. Es darf nicht gelöscht werden; wird
  der Server neu aufgesetzt oder das Profil entfernt, `Set-OwuiApiKey.ps1`
  einfach erneut ausführen.
- **Kennwortwechsel:** Das gMSA wechselt sein Kennwort automatisch (Vorgabe alle
  30 Tage). Windows verschlüsselt die DPAPI-Schlüssel dabei neu, und für
  Domänenkonten gibt es zusätzlich die DPAPI-Sicherung auf den
  Domänencontrollern. Der Key sollte also auch nach einem Wechsel lesbar
  bleiben. Das prüfen wir in der Abnahme (Punkt C3). Falls nicht: Der Lauf
  bricht mit Ereignis 1003 und Exit-Code 3 ab („DPAPI-Entschlüsselung
  fehlgeschlagen“); dann `Set-OwuiApiKey.ps1` erneut ausführen und den
  Ausweichweg erwägen.
- **Ausweichweg `-Scope LocalMachine`:** Der Key wird mit DPAPI für den
  **Rechner** verschlüsselt und direkt geschrieben, ohne Aufgabe. Dann hängt
  nichts mehr am Profil oder am Kennwort des gMSA. Dafür kann jeder Prozess auf
  diesem Server den Key entschlüsseln, der die Datei lesen darf. Geschützt ist er
  dann nur noch durch die NTFS-Rechte (SYSTEM, Administratoren, gMSA). Auf einem
  Server, der nur für diesen Zweck da ist, ist das vertretbar. owui-folder-sync
  liest beide Varianten ohne Änderung.
- Ein Administrator des Servers kann in beiden Fällen an den Key kommen (z. B.
  über eine eigene Aufgabe als gMSA). DPAPI schützt vor dem Kopieren der Datei
  und vor anderen Konten, nicht vor lokalen Admins.

**Key wechseln:** In Open WebUI einen neuen Key erzeugen,
`Set-OwuiApiKey.ps1` erneut ausführen, den alten Key in Open WebUI löschen.

## Schritt 6: Abnahme

`Test-OwuiFolderSync.ps1` prüft die Installation und startet auf Wunsch die
Aufgaben unter dem gMSA. Es zeigt am Ende eine Tabelle mit OK, WARNUNG und
FEHLER.

```powershell
.\Test-OwuiFolderSync.ps1 -GmsaAccount 'FIRMA\gmsa-owuisync$' -TestEventLog -RunPlan
```

Abnahme-Checkliste (zuerst gegen die Test-Instanz):

### A. Installation

- [ ] A1 `New-OwuiGmsa.ps1` ohne Fehler, Konto und Gruppe im AD vorhanden.
- [ ] A2 `Test-ADServiceAccount` erfolgreich, die vier Installationsskripte ohne Fehler.
- [ ] A3 `Test-OwuiFolderSync.ps1` zeigt keine FEHLER (WARNUNG für die noch
      deaktivierte tägliche Aufgabe ist erwartet).
- [ ] A4 Rechte auf `C:\ProgramData\owui-folder-sync`: nur SYSTEM,
      Administratoren und das gMSA (Spalte „Rechte Datenordner“).
- [ ] A5 Erneuter Aufruf der vier Skripte läuft ohne Fehler durch und ändert
      `config.yaml` nicht (Idempotenz).

### B. Fileserver und UNC-Pfade

- [ ] B1 `-RunPlan` endet mit Exit-Code 0 oder 1. Die Ausgabe listet alle
      erwarteten Sammlungen, kein Eintrag „nicht erreichbar“.
- [ ] B2 Im Modus `subfolders` erscheinen alle Unterordner außer den
      ausgeschlossenen.
- [ ] B3 Gegenprobe: einen Ordner ohne Rechte für die Lesegruppe eintragen →
      Probelauf meldet ihn als nicht erreichbar (Ereignis 2003), andere
      Einträge laufen weiter. Danach wieder entfernen.
- [ ] B4 Das gMSA hat **keine** Schreibrechte: auf einem Quellordner unter
      Eigenschaften → Sicherheit → Erweitert → „Effektiver Zugriff“ das gMSA
      prüfen.

### C. API-Key und DPAPI

- [ ] C1 B1 erfolgreich heißt: Das gMSA konnte den Key entschlüsseln und Open
      WebUI hat ihn mit Admin-Rolle angenommen.
- [ ] C2 Gegenprobe als Admin:
      `& 'C:\Program Files\owui-folder-sync\venv\Scripts\owui-folder-sync.exe' plan`
      in der eigenen Sitzung bricht mit „DPAPI-Entschlüsselung fehlgeschlagen“
      ab (der Key gehört nur dem gMSA). Entfällt bei `-Scope LocalMachine`.
- [ ] C3 Nach dem ersten Kennwortwechsel des gMSA (Vorgabe alle 30 Tage)
      prüfen, dass die Läufe weiter mit Exit-Code 0 oder 1 enden. Datum des
      letzten Wechsels:
      `Get-ADServiceAccount gmsa-owuisync -Properties PasswordLastSet`.
      Das ist der Punkt, an dem DPAPI unter gMSA scheitern könnte; einen
      Wechsel von Hand erzwingen lässt sich bei gMSA nicht ohne Weiteres
      (`Reset-ADServiceAccountPassword` gilt nur für einfache MSA). Dieser
      Punkt wird deshalb nach der Inbetriebnahme abgehakt.

### D. Ereignisprotokoll

- [ ] D1 Mit `-TestEventLog`: In der Ereignisanzeige unter Windows-Protokolle →
      Anwendung steht ein Eintrag der Quelle `owui-folder-sync` mit ID 1, und
      der Text ist lesbar (kein Hinweis „Die Beschreibung der Ereignis-ID … wurde
      nicht gefunden“).
- [ ] D2 Nach dem Probelauf steht dort ein Eintrag mit ID 1000 oder 1001
      („Probelauf beendet …“). Damit ist gezeigt, dass das gMSA ins Protokoll
      schreiben darf.
- [ ] D3 Die vorhandene Überwachung ist auf die Ereignis-IDs 1002, 1003 und
      2001–2012 eingerichtet (Liste in
      [architecture.md](architecture.md#logging-und-überwachung)).

### E. Erster Lauf

- [ ] E1 `.\Test-OwuiFolderSync.ps1 -GmsaAccount 'FIRMA\gmsa-owuisync$' -RunSync`
      (die deaktivierte Aufgabe wird dafür kurz eingeschaltet) endet mit Exit-Code
      0 oder 1; Ereignis 1000 bzw. 1001.
- [ ] E2 In Open WebUI: Sammlungen mit den erwarteten Namen, Beschreibung nur
      mit dem Text aus `description` (sonst leer), Besitzer ist das Dienstkonto, Leserecht
      genau für die Gruppen aus `read_groups` (und Lese- und Schreibrecht für
      `write_groups`, falls gesetzt), Dateien vollständig.
- [ ] E3 Ein Benutzer aus einer Lesegruppe meldet sich per ADFS an und sieht die
      Sammlung, ein Benutzer ohne die Gruppe sieht sie nicht.
- [ ] E4 Ein zweiter Lauf direkt danach überträgt nichts (Probelauf zeigt
      keine Änderungen).
- [ ] E5 Eine Datei auf dem Test-Share ändern, eine hinzufügen, eine löschen →
      nächster Lauf übernimmt genau das.
- [ ] E6 Sperre: Aufgabe „Synchronisation“ starten und während sie läuft
      `owui-folder-sync run` ein zweites Mal starten (z. B. `-RunSync` in einem
      zweiten Fenster) → der zweite Lauf endet mit einer Warnung.
- [ ] E7 Logdatei unter `C:\ProgramData\owui-folder-sync\logs\` vorhanden,
      Konsolenausgabe in `letzter-run.txt`.

### F. Inbetriebnahme

- [ ] F1 `config.yaml` auf die Produktiv-Instanz und die echten Ordner
      umstellen, `validate`, `Set-OwuiApiKey.ps1` mit dem Produktiv-Key, dann
      `-RunPlan` und Ergebnis mit dem Fachbereich durchsehen.
- [ ] F2 Tägliche Aufgabe einschalten:
      `.\Register-OwuiSyncTasks.ps1 -InstallDir $install -DataDir $data -ServiceAccount $konto -EnableTask`
- [ ] F3 In der Aufgabenplanung steht „Nächste Laufzeit“ zur geplanten Uhrzeit;
      am nächsten Morgen „Letztes Ergebnis“ 0 (oder 1) und Ereignis 1000/1001.

## Self-Service-Portal (optional)

Das Portal (Bereiche im Browser pflegen, Sofort-Replikation, Zeitpläne) wird
nach diesen Schritten mit `Install-OwuiPortal.ps1` installiert. Mit dem Portal
startet dessen Zeitsteuerung im App-Pool die Läufe; das Skript übernimmt die
Uhrzeit der täglichen Aufgabe als Zeitplan und schaltet die Aufgabe aus. Voraussetzungen, SPN,
Start mit normalem Dienstkonto und Umstieg auf gMSA: [portal.md](portal.md).

**Test-Server ohne gMSA:** Schritt für Schritt mit einem normalen Dienstkonto in
[test-ohne-gmsa.md](test-ohne-gmsa.md).

## Probe-Installation in CI

Der Job „Windows (Probe-Installation)“ in
[`.github/workflows/pr-checks.yml`](../.github/workflows/pr-checks.yml) führt
die Schritte 3 bis 6 auf einem frischen Windows-Runner aus, mit diesen
Unterschieden zum Server:

| Server | CI |
| --- | --- |
| gMSA (`-GmsaAccount`) | lokales Konto ohne Adminrechte mit zufälligem Kennwort (`-ServiceAccountCredential`) |
| Fileserver `\\fs01\…` | lokale SMB-Freigabe, gelesen über `\\localhost\owui-ci\…`; nur das Dienstkonto darf lesen |
| Open WebUI | Attrappe [`tests/windows/mock_openwebui.py`](../tests/windows/mock_openwebui.py), weil die Runner keine Linux-Container haben |

Geprüft werden: Installation inklusive Rechten und Aufgaben, API-Key per DPAPI
unter dem Dienstkonto (der Admin kann ihn nicht entschlüsseln), Probelauf und
zwei Läufe als geplante Aufgaben unter dem Dienstkonto, Exit-Code 3 bei falschem
API-Key und die Einträge im Ereignisprotokoll. Danach installiert der Job das
Portal mit `Install-OwuiPortal.ps1` als Anwendung in einer vorhandenen
IIS-Website und prüft Anmeldung, Bereich anlegen, Sofort-Replikation, Verlauf,
Recycling des App-Pools während eines Laufs, Abbrechen und den Wächter (siehe
[portal.md](portal.md#entwicklung)). Ob owui-folder-sync die echte API von Open
WebUI richtig bedient, prüft der Integrationstest gegen Open WebUI in Docker.

Ein normales Konto mit Kennwort (`-ServiceAccount 'FIRMA\svc-owui-sync'`, bei
`Set-OwuiApiKey.ps1` `-ServiceAccountCredential`) kann man auf einem
Test-Server ohne gMSA verwenden, siehe [test-ohne-gmsa.md](test-ohne-gmsa.md). Für den Betrieb ist er nicht gedacht: Das Kennwort liegt dann in der
Aufgabenplanung und wechselt nicht automatisch.

## Update

Schritt für Schritt mit Portal: [update.md](update.md).

Neuen Stand des Repositorys entpacken und das Programm aktualisieren (uv nur,
wenn sich dessen Version geändert hat; das Skript meldet sonst „bereits
installiert“). Mit Portal danach `Install-OwuiPortal.ps1`, siehe update.md.

```powershell
.\Install-OwuiUv.ps1
.\Install-OwuiProgram.ps1
```

`Install-OwuiProgram.ps1` bricht ab, wenn gerade eine Synchronisation läuft, und
baut das Programm immer aus dem neuen Quellstand neu. `config.yaml`, API-Key,
Zustand und Logs bleiben erhalten, der Zustand der täglichen Aufgabe (aktiv oder
nicht) ebenfalls. Danach `-RunPlan` ausführen. Vor größeren Updates
(insbesondere einer neuen oikb-Version) die Abnahme auf dem Test-Server
wiederholen.

## Fehlersuche

| Symptom | Ursache und Abhilfe |
| --- | --- |
| Nach einem Update läuft noch der alte Stand (z. B. „Schema-Version 2“ bei `portal init-db`, unbekannter Befehl `orphans`) | Install-OwuiProgram.ps1 vor Dezember 2026 hat das Paket bei gleicher Versionsnummer nicht neu gebaut. Einmal `Remove-Item "$install\venv","$install\uv-cache" -Recurse -Force` (uv hält das alte Paket auch im Zwischenspeicher) und `Install-OwuiProgram.ps1` erneut ausführen; neuere Versionen des Skripts bauen immer neu. |
| Aufgabe: „Letztes Ergebnis“ `0x80070569` | Recht „Anmelden als Batchauftrag“ fehlt (GPO prüfen, siehe Schritt 3). |
| Aufgabe: `0x8007052E` oder startet nicht | Server darf das Kennwort des gMSA nicht abrufen: `New-OwuiGmsa.ps1 -ComputerName …`, dann `Test-ADServiceAccount gmsa-owuisync`. |
| Exit-Code 3, „API-Key-Datei nicht lesbar“ | `Set-OwuiApiKey.ps1` noch nicht ausgeführt oder `api_key_file` zeigt woanders hin. |
| Exit-Code 3, „DPAPI-Entschlüsselung fehlgeschlagen“ | Key wurde für ein anderes Konto gespeichert (z. B. als Admin mit `store-api-key`) oder das Profil des gMSA fehlt: `Set-OwuiApiKey.ps1` erneut ausführen. |
| Ereignis 2003, Ordner nicht erreichbar | Die Meldung nennt den Windows-Fehler: 5 = Freigabe- oder NTFS-Recht für die Lesegruppe fehlt, 2/3 = Tippfehler im Pfad, 53/67 = Server oder Freigabe nicht gefunden, 1326 = Anmeldung fehlgeschlagen. |
| Windows-Fehler 5 (Zugriff verweigert), obwohl `runas /netonly /user:<Dienstkonto> "cmd /k dir \\…"` den Ordner zeigt | Das Dienstkonto ist erst kürzlich in die berechtigte Gruppe gekommen. Der IIS hält die Anmeldung des App-Pool-Kontos samt Gruppen zwischengespeichert, Aufträge aus dem Portal laufen also noch mit den alten Gruppen. `iisreset` ausführen (Recyceln des App-Pools reicht oft nicht), notfalls den Server neu starten. |
| Ereignis 2002 mit Dateiname | Einzelne Datei nicht lesbar (Rechte, Sperre); Sammlung bleibt unverändert. |
| `Set-OwuiApiKey.ps1`: Aufgabe fehlgeschlagen | Meldung in `logs\api-key-import.txt`; meist die beiden ersten Zeilen dieser Tabelle. |
| „413 Request Entity Too Large“, Hinweis auf Proxy | Der Webserver vor Open WebUI nimmt so große Uploads nicht an, siehe [Upload-Grenze am Proxy](#upload-grenze-am-proxy). |
| „The read operation timed out“ | Open WebUI braucht länger als `openwebui.timeout` (Vorgabe 120 Sekunden), etwa bei großen Dateien. In `config.yaml` z. B. `timeout: 600` unter `openwebui` setzen. |
| „502 Bad Gateway“, „503“ oder „504 Gateway Timeout“ | Der Proxy vor Open WebUI hat aufgegeben, oft wegen seines eigenen Zeitlimits. Den Abgleich wiederholt der Sync nach 5 und 15 Sekunden, Uploads oikb selbst. Bleibt der Fehler, Zeitlimit am Proxy erhöhen; der nächste Lauf holt das Fehlende nach. |
| Umlaute in `letzter-*.txt` falsch | Datei als UTF-8 öffnen (z. B. `Get-Content -Encoding UTF8`). |

Von Hand unter dem gMSA starten: `Start-ScheduledTask -TaskPath '\owui-folder-sync\' -TaskName Probelauf`
und danach `logs\letzter-plan.txt` lesen. Der direkte Aufruf von
`owui-folder-sync.exe` in einer Admin-Sitzung läuft unter dem Admin-Konto, also
ohne Zugriff auf den Key des gMSA und mit anderen Rechten auf den Shares.

### Upload-Grenze am Proxy

Steht vor Open WebUI ein IIS (mit ARR oder URL Rewrite) oder ein anderer
Reverse-Proxy, begrenzt er die Größe einer Anfrage. Ein IIS nimmt ohne eigene
Einstellung höchstens **30.000.000 Byte (etwa 28,6 MB)** an. Größere Dateien
scheitern mit „413 Request Entity Too Large“ und dem IIS-Text „The page was not
displayed because the request entity is too large“, bei jedem Lauf erneut.

Werte auf dem IIS lesen (Admin-PowerShell, `SITE` = Website mit der Bindung
auf 443). Ein leerer Abschnitt bedeutet: Vorgabe.

```powershell
$appcmd = "$env:windir\system32\inetsrv\appcmd.exe"
& $appcmd list config "SITE" -section:system.webServer/security/requestFiltering | Select-String requestLimits
& $appcmd list config "SITE" -section:system.webServer/serverRuntime
& $appcmd list config "SITE" -section:system.webServer/security/access
```

Zwei Wege:

- **Sync anpassen (ohne Eingriff am Proxy):** `max_file_size` knapp unter die
  Grenze setzen, beim IIS-Standard `max_file_size: 28mb` unter `defaults` oder
  je Bereich im Portal „Größte Datei“. Größere Dateien werden übersprungen, die
  Sammlung läuft ohne Fehler durch. Die Dateien fehlen dann in der Sammlung.
- **Grenze am Proxy erhöhen** (mit den Betreibern abstimmen, größere Uploads
  belasten den Server): `requestLimits.maxAllowedContentLength`, bei
  `sslFlags` mit Client-Zertifikaten zusätzlich `serverRuntime/uploadReadAheadSize`;
  nginx: `client_max_body_size`. Für große Dateien auch `openwebui.timeout`
  erhöhen (z. B. 600).

## Deinstallation

```powershell
Unregister-ScheduledTask -TaskPath '\owui-folder-sync\' -TaskName Synchronisation -Confirm:$false
Unregister-ScheduledTask -TaskPath '\owui-folder-sync\' -TaskName Probelauf -Confirm:$false
Unregister-ScheduledTask -TaskPath '\owui-folder-sync\' -TaskName Ueberwachung -Confirm:$false  # nur mit Portal
# mit Portal vorher im IIS-Manager die Website bzw. Anwendung und den App-Pool owui-folder-sync-portal entfernen
Remove-EventLog -Source owui-folder-sync
Remove-Item -Recurse 'C:\Program Files\owui-folder-sync'
# Konfiguration, Zustand und Logs nur löschen, wenn sie nicht mehr gebraucht werden:
# Remove-Item -Recurse C:\ProgramData\owui-folder-sync
```

Im AD: gMSA und Gruppe löschen (`Remove-ADServiceAccount`, `Remove-ADGroup`) und
die Rechte auf den Fileservern entfernen. Die Sammlungen in Open WebUI bleiben
bestehen und werden bei Bedarf dort gelöscht.
