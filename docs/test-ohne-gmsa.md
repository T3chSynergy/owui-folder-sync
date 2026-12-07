# Test-Server mit normalem Dienstkonto (ohne gMSA)

Diese Anleitung baut owui-folder-sync und das Self-Service-Portal auf einem
Test-Server auf. Statt eines gMSA wird ein **normales Domänenkonto mit
Kennwort** verwendet. Die Skripte sind dieselben wie für den Betrieb; sie
bekommen den Namen des Kontos (`-ServiceAccount`) und fragen das Kennwort nur
dort ab, wo Windows es speichern muss (geplante Aufgaben, App-Pool).

Hintergründe zu den einzelnen Schritten stehen in
[installation-windows.md](installation-windows.md) und [portal.md](portal.md).
Den späteren Umstieg auf ein gMSA beschreibt
[portal.md, „Umstieg auf gMSA“](portal.md#umstieg-auf-gmsa).

Im Beispiel heißen die Dinge so (bitte durch eure Namen ersetzen):

| Was | Beispiel |
| --- | --- |
| Domäne | `FIRMA` |
| Dienstkonto | `FIRMA\svc-owui-sync` |
| Gruppe mit Leserechten auf den Ordnern | `FIRMA\owui-folder-sync-Lesen` |
| Gruppe der Portal-Admins | `FIRMA\OWUI-Sync-Admins` |
| Test-Server / Portal-Name | `owui-test.firma.local` |
| Test-Ordner | `\\fs01\Test\Handbuch`, `\\fs01\Test\Technik` |

## Voraussetzungen auf dem Test-Server

- Windows Server 2016 oder neuer in der Domäne, Windows PowerShell 5.1
  (vorinstalliert).
- **Python muss nicht installiert sein.** Schritt 3 installiert zuerst den
  Paketmanager uv (eigenes Skript) und damit ein eigenes Python 3.14 nach
  `C:\Program Files\owui-folder-sync\python` und die Pakete in eine eigene
  Umgebung (`...\venv`). Ein schon vorhandenes Python auf dem Server wird nicht
  benutzt und nicht verändert.
- Dafür braucht der Server **während der Installation Internetzugang** zu
  `github.com` und `objects.githubusercontent.com` (uv und Python) sowie
  `pypi.org` und `files.pythonhosted.org` (Pakete). Über einen Proxy vorher in
  derselben PowerShell `$env:HTTPS_PROXY = 'http://proxy:8080'` setzen. Im
  Betrieb braucht der Sync nur noch Open WebUI.
- Für das Portal (Schritt 7) zusätzlich das
  [.NET 10 Hosting Bundle](https://dotnet.microsoft.com/download/dotnet/10.0),
  siehe dort.
- Der Server erreicht die Test-Instanz von Open WebUI per HTTPS.

Details und der Weg ohne github.com (`-UvZip`):
[installation-windows.md, „Voraussetzungen“](installation-windows.md#voraussetzungen).

## Überblick

| Schritt | Wer | Was |
| --- | --- | --- |
| 1 | Domänen-Admin | Dienstkonto und Gruppen bereitstellen |
| 2 | Fileserver-Admin | Leserechte auf den Test-Ordnern |
| 3 | lokaler Admin | Sync installieren (vier Skripte nacheinander) |
| 4 | Admin | `config.yaml` für die Test-Instanz von Open WebUI |
| 5 | lokaler Admin | API-Key speichern |
| 6 | Admin | Sync testen (Probelauf, echter Lauf) |
| 7 | lokaler Admin | Portal installieren |
| 8 | Domänen-Admin | SPN für Kerberos (für den ersten Test optional) |
| 9 | Admin und Bearbeiter | Portal testen |

## 1. Dienstkonto und Gruppen

Vom Domänen-Admin, auf dem üblichen Weg:

- **Dienstkonto** (z. B. `FIRMA\svc-owui-sync`): normales Benutzerkonto, ohne
  Adminrechte in der Domäne und auf dem Server. Kennwort läuft nicht ab (oder
  ein fester Ablauf für den Wechsel, siehe [Kennwort ändern](#kennwort-ändern)).
- **Lesegruppe** (z. B. `FIRMA\owui-folder-sync-Lesen`) mit dem Dienstkonto als
  Mitglied. Die Leserechte auf den Ordnern gehen an die Gruppe, nicht an das
  Konto. Beim späteren Umstieg auf ein gMSA kommt dieses einfach in dieselbe
  Gruppe.
- **Gruppe der Portal-Admins** (z. B. `FIRMA\OWUI-Sync-Admins`).
- **Bearbeitergruppe** je Bereich (z. B. `FIRMA\Test-Pflege`) mit einem
  Testkonto, das nicht in den Admins ist.
- **Lesegruppen in Open WebUI**: die Gruppen, die später die Sammlungen lesen
  dürfen. Sie heißen so wie im ADFS-Gruppen-Claim von Open WebUI.

Neue Gruppenmitgliedschaften gelten erst nach der nächsten Anmeldung.

## 2. Leserechte auf den Test-Ordnern

Die Lesegruppe braucht auf jedem Test-Ordner **Lesen** auf der Freigabe und
**Lesen/Ausführen** in NTFS (für Ordner, Unterordner und Dateien). Schreibrechte
braucht sie nicht. Das Portal läuft unter demselben Konto und liest damit die
Unterordner.

## 3. Sync installieren

Auf dem Test-Server in einer PowerShell „Als Administrator ausführen“, im
Ordner `deploy\windows` des entpackten Repositorys. Die Installation besteht
aus vier Skripten, die nacheinander laufen. Jedes macht einen Schritt, zeigt,
was es wohin schreibt, und nennt am Ende den nächsten Aufruf. Jedes lässt sich
gefahrlos erneut ausführen. Die Ordner stehen bei jedem Aufruf ausdrücklich da:

```powershell
$install = 'C:\Program Files\owui-folder-sync'
$data    = 'C:\ProgramData\owui-folder-sync'
$konto   = 'FIRMA\svc-owui-sync'
```

### 3a. uv installieren

```powershell
.\Install-OwuiUv.ps1 -InstallDir $install
```

Lädt uv (Paketmanager für Python) in der getesteten Version von GitHub, prüft
die SHA-256-Prüfsumme und legt `uv.exe` nach `$install\bin`. Sonst nichts: kein
PATH, keine Registry, kein Dienst. Ohne Zugriff auf GitHub die ZIP-Datei selbst
laden und mit `-UvZip` angeben.

### 3b. Programm mit Python installieren

```powershell
.\Install-OwuiProgram.ps1 -InstallDir $install
```

Kopiert den Quellstand nach `$install\app`, lässt uv Python 3.14 nach
`$install\python` und die Pakete laut `uv.lock` nach `$install\venv`
installieren. Danach gibt es `$install\venv\Scripts\owui-folder-sync.exe`. Das
dauert beim ersten Mal ein paar Minuten.

### 3c. Datenordner, Rechte und Konfiguration

```powershell
.\Initialize-OwuiDataDir.ps1 -InstallDir $install -DataDir $data -ServiceAccount $konto
```

Legt `$data` und `$data\logs` an. Zugriff haben nur SYSTEM, Administratoren und
das Dienstkonto (Ändern). Legt `config.yaml` aus der Vorlage an (das Konto darf
sie nur lesen), registriert die Ereignisquelle „owui-folder-sync“ und gibt dem
Konto lokal „Anmelden als Batchauftrag“ (für die geplanten Aufgaben). Wird
dieses Recht per GPO verwaltet, das Konto bzw. die Lesegruppe dort eintragen.

### 3d. Geplante Aufgaben

```powershell
.\Register-OwuiSyncTasks.ps1 -InstallDir $install -DataDir $data -ServiceAccount $konto
```

Fragt das Kennwort des Kontos ab (die Aufgabenplanung speichert es selbst) und
legt unter `\owui-folder-sync\` zwei Aufgaben an: „Synchronisation“ (täglich,
noch **ausgeschaltet**) und „Probelauf“ (nur von Hand, ändert nichts).

## 4. Konfiguration

`C:\ProgramData\owui-folder-sync\config.yaml` anpassen: URL der
**Test-Instanz** von Open WebUI und einen kleinen Test-Ordner unter `sources`
(im Beispiel `\\fs01\Test\Handbuch`). Solange das Portal noch nicht installiert
ist, braucht `config.yaml` mindestens einen Eintrag. `\\fs01\Test\Technik` kommt
in Schritt 9 als Bereich über das Portal dazu und darf deshalb nicht auch in
`config.yaml` stehen (Ordner dürfen sich nicht überschneiden). Prüfen:

```powershell
& 'C:\Program Files\owui-folder-sync\venv\Scripts\owui-folder-sync.exe' `
    --config C:\ProgramData\owui-folder-sync\config.yaml validate
```

## 5. API-Key speichern

```powershell
$cred = Get-Credential $konto
.\Set-OwuiApiKey.ps1 -ServiceAccountCredential $cred
```

Das Skript braucht das Kennwort, weil es den Key unter dem Dienstkonto
verschlüsselt. `$cred` in derselben PowerShell offen lassen, Schritt 7 braucht
es wieder. Es fragt den API-Key verdeckt ab und speichert ihn so, dass nur
`svc-owui-sync` ihn entschlüsseln kann. Wird das Kennwort des Kontos später von
einem Admin **zurückgesetzt** (nicht regulär geändert), diesen Schritt
wiederholen.

## 6. Sync testen

```powershell
.\Test-OwuiFolderSync.ps1 -ServiceAccount 'FIRMA\svc-owui-sync' -TestEventLog -RunPlan
```

Prüft Installation, Rechte, Ereignisprotokoll, API-Key und startet einen
Probelauf unter dem Konto. Der Probelauf ändert nichts. Das Ergebnis steht in
`C:\ProgramData\owui-folder-sync\logs\letzter-plan.txt`. Danach ein echter Lauf
gegen die Test-Instanz:

```powershell
.\Test-OwuiFolderSync.ps1 -ServiceAccount 'FIRMA\svc-owui-sync' -RunSync
```

Die weiteren Punkte der [Abnahme-Checkliste](installation-windows.md#schritt-6-abnahme)
gelten genauso. Nur die gMSA-Punkte entfallen.

## 7. Portal installieren

Voraussetzungen:

- [.NET 10 Hosting Bundle](https://dotnet.microsoft.com/download/dotnet/10.0)
  installieren, **nachdem** IIS installiert ist. Ist IIS noch nicht da, das
  Skript einmal laufen lassen (es installiert IIS und bricht dann mit dem
  Hinweis auf das Hosting Bundle ab), dann das Hosting Bundle installieren und
  das Skript erneut starten.
- Das veröffentlichte Portal: Artefakt `owui-portal` aus dem letzten
  GitHub-Actions-Lauf auf `main` herunterladen und entpacken (z. B. nach
  `C:\Install\owui-portal`), oder selbst bauen mit
  `dotnet publish portal/src/OwuiFolderSync.Portal -c Release -o C:\Install\owui-portal`.
- Ein DNS-Eintrag (A-Record) `owui-test.firma.local` auf den Test-Server.

Mit Zertifikat (empfohlen, auch im Test):

```powershell
.\Install-OwuiPortal.ps1 -ServiceAccountCredential $cred `
    -PortalPath C:\Install\owui-portal -HostName owui-test.firma.local `
    -CertificateThumbprint <Fingerabdruck aus Cert:\LocalMachine\My> `
    -AdminGroups 'FIRMA\OWUI-Sync-Admins'
```

Ohne Zertifikat, nur für einen ersten Test: statt `-CertificateThumbprint` den
Schalter `-AllowHttp` angeben (Port 80).

Das Skript richtet den App-Pool `owui-folder-sync-portal` unter
`FIRMA\svc-owui-sync` ein (Kennwort im App-Pool, Benutzerprofil wird geladen)
und stellt ihn auf **Dauerbetrieb** (startet mit dem IIS, kein
Leerlauf-Timeout, kein Recycling nach Zeit, Anwendungsinitialisierung). Der
App-Pool ist ab jetzt auch der Sync-Dienst: Er führt die Zeitpläne aus und
startet die Synchronisation. Dazu die Website mit nur Windows-Authentifizierung.
Es schreibt `appsettings.Production.json`, ergänzt `config.yaml` um den
Abschnitt `portal` und legt `portal.db` an.

Die Uhrzeit der täglichen Aufgabe „Synchronisation“ übernimmt es als Zeitplan
„Gesamtlauf“ und schaltet die Aufgabe aus. Da sie im Test noch aus war, ist
auch der Zeitplan zunächst aus. Dazu kommt die Aufgabe „Ueberwachung“, die
stündlich prüft, ob die Zeitsteuerung läuft (Ereignis 2010). Am Ende ruft das
Skript die Seite einmal auf.

## 8. SPN für Kerberos

Ohne SPN funktioniert die Anmeldung trotzdem, dann über NTLM. Für den ersten
Test reicht das. Damit es so läuft wie später im Betrieb (Kerberos), setzt ein
Domänen-Admin den SPN auf das **Dienstkonto**, nicht auf den Server:

```powershell
setspn -Q HTTP/owui-test.firma.local            # liegt er schon woanders?
setspn -S HTTP/owui-test.firma.local FIRMA\svc-owui-sync
```

- Liegt `HTTP/owui-test.firma.local` schon auf einem anderen Konto (z. B. dem
  Computerkonto), dort zuerst mit `setspn -D` entfernen. Doppelte SPNs brechen
  Kerberos.
- Den Portal-Namen per Gruppenrichtlinie in die Zone „Lokales Intranet“
  aufnehmen, sonst fragt der Browser nach Benutzer und Kennwort.
- Prüfen: Seite im Browser öffnen, dann in einer Eingabeaufforderung `klist`.
  Dort muss ein Ticket für `HTTP/owui-test.firma.local` stehen.

## 9. Portal testen

1. **Als Admin** (Mitglied von `OWUI-Sync-Admins`) `https://owui-test.firma.local`
   öffnen. Oben stehen „Zeitpläne“, „Verlauf“, „Protokoll“ und „Neuer Bereich“.
   Unter „Zeitpläne“ muss das letzte Lebenszeichen der Zeitsteuerung wenige
   Sekunden alt sein.
2. **Bereich anlegen:** Name (z. B. `Technik – {subfolder}`), Ordner
   `\\fs01\Test\Technik`, Modus „Unterordner“, Bearbeiter `FIRMA\Test-Pflege`,
   Lesegruppe in Open WebUI. Optional einen Befehl danach, z. B.
   `echo %OWUI_SYNC_ENTRY% %OWUI_SYNC_STATUS%> C:\ProgramData\owui-folder-sync\logs\hook-test.txt`.
   Speichern, dann den Bereich erneut öffnen: „Konfiguration prüfen“ muss
   „gültig“ melden.
3. **Als Bearbeiter** (Testkonto in `FIRMA\Test-Pflege`) anmelden. Der Bereich
   erscheint mit den erkannten Unterordnern. Einen Unterordner ausschalten, die
   Ausschlussliste ändern, „Vorschau“ ansehen.
4. **„Jetzt replizieren“:** Nach kurzer Zeit steht die Sofort-Replikation auf
   „fertig“ (Seite neu laden). In Open WebUI sind die Sammlungen da, die
   ausgeschaltete fehlt bzw. ist als verwaist markiert.
5. **Abbrechen:** Unter „Zeitpläne“ „Gesamtlauf jetzt starten“ und gleich
   danach in der Warteschlange „Abbrechen“. Der Auftrag endet nach der
   Sammlung, die gerade läuft, mit „abgebrochen (im Portal)“.
6. **Zeitplan:** Als Admin einen Zeitplan für den Bereich anlegen, zwei Minuten
   in der Zukunft. Zum Termin erscheint ein Auftrag mit Auslöser „Zeitplan“ und
   wird abgearbeitet. Danach den Zeitplan „Gesamtlauf“ auf die gewünschte
   Uhrzeit stellen und einschalten.
7. **Recycling:** Einen Gesamtlauf starten und, während er läuft, im
   IIS-Manager den App-Pool recyceln. Der Lauf läuft weiter und endet mit
   „fertig“; das Lebenszeichen unter „Zeitpläne“ ist danach wieder aktuell.
8. **Verlauf und Protokoll** (als Admin): Läufe mit Auslöser
   „Sofort-Replikation“ bzw. „Zeitplan“ und dem Benutzer, im Protokoll die
   Änderungen des Bearbeiters, Abbrüche und Zeitpläne.
9. Ein Konto ohne passende Gruppe sieht keine Bereiche.

## Fehlersuche

| Symptom | Ursache und Abhilfe |
| --- | --- |
| HTTP 500.19 oder 500.30 | Hosting Bundle fehlt oder wurde vor IIS installiert: Hosting Bundle reparieren, `iisreset`. Details im Ereignisprotokoll „Anwendung“, Quelle „IIS AspNetCore Module V2“. |
| HTTP 503 | App-Pool gestoppt, meist falsches Kennwort: `Install-OwuiPortal.ps1` mit richtigem `$cred` erneut ausführen. |
| Browser fragt nach Kennwort | Name nicht in der Zone „Lokales Intranet“, oder SPN doppelt bzw. auf dem falschen Konto (`setspn -Q`). |
| Admin-Menü fehlt | Konto nicht in `OWUI-Sync-Admins` oder seit der Aufnahme nicht neu angemeldet. Gruppenname in `appsettings.Production.json` prüfen. |
| „Ordner nicht gefunden oder nicht erreichbar“ | Dienstkonto hat keine Leserechte auf dem Ordner (Schritt 2). |
| Sofort-Replikation bleibt auf „wartet“ | Unter „Zeitpläne“ das Lebenszeichen prüfen. Ist es alt, läuft der App-Pool nicht (Kennwort, Ereignisprotokoll „Anwendung“). Sonst `logs\letzter-queued.txt` ansehen; dort steht, warum der Sync nicht startet. |
| Zeitplan löst nicht aus | Zeitplan und Bereich eingeschaltet? Zeiten sind Ortszeit des Servers. Ein Termin vor dem Anlegen oder Ändern des Zeitplans wird nicht nachgeholt. |
| Aufgaben starten nicht, `0x80070569` | „Anmelden als Batchauftrag“ wird per GPO überschrieben: Konto oder Lesegruppe in der GPO ergänzen. |

## Kennwort ändern

Das Kennwort steckt in den Aufgaben (Synchronisation, Probelauf, Ueberwachung)
und im App-Pool. Nach einer Änderung
beide Installationsskripte mit dem neuen Kennwort erneut ausführen:

```powershell
$cred = Get-Credential 'FIRMA\svc-owui-sync'
.\Register-OwuiSyncTasks.ps1 -InstallDir $install -DataDir $data -ServiceAccount $konto -Credential $cred
.\Install-OwuiPortal.ps1 -ServiceAccountCredential $cred -PortalPath C:\Install\owui-portal -HostName owui-test.firma.local `
    -CertificateThumbprint <Fingerabdruck>
```

Ohne die Einstellungs-Parameter bleibt `appsettings.Production.json` unverändert.
Den API-Key muss man nur nach einem **Zurücksetzen** des Kennworts neu speichern
(Schritt 5).
