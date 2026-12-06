# Test-Server mit normalem Dienstkonto (ohne gMSA)

Diese Anleitung baut owui-folder-sync und das Self-Service-Portal auf einem
Test-Server auf. Statt eines gMSA wird ein **normales Domänenkonto mit
Kennwort** verwendet. Die Skripte sind dieselben wie für den Betrieb. Statt
`-GmsaAccount` bekommen sie jeweils das Konto mit Kennwort
(`-ServiceAccountCredential`) bzw. dessen Namen (`-ServiceAccount`).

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
- **Python muss nicht installiert sein.** `Install-OwuiFolderSync.ps1` (Schritt 3)
  holt den Paketmanager uv, installiert damit ein eigenes Python 3.14 nach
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
| 1 | Domänen-Admin | Dienstkonto und Gruppen anlegen |
| 2 | Fileserver-Admin | Leserechte auf den Test-Ordnern |
| 3 | lokaler Admin | Sync installieren |
| 4 | Admin | `config.yaml` für die Test-Instanz von Open WebUI |
| 5 | lokaler Admin | API-Key speichern |
| 6 | Admin | Sync testen (Probelauf, echter Lauf) |
| 7 | lokaler Admin | Portal installieren |
| 8 | Domänen-Admin | SPN für Kerberos (für den ersten Test optional) |
| 9 | Admin und Bearbeiter | Portal testen |

## 1. Dienstkonto und Gruppen anlegen

Domänen-Admin, z. B. auf einem Rechner mit RSAT:

```powershell
$pw = Read-Host 'Kennwort für svc-owui-sync' -AsSecureString
New-ADUser -Name svc-owui-sync -SamAccountName svc-owui-sync `
    -Description 'owui-folder-sync (Test, später gMSA)' `
    -AccountPassword $pw -Enabled $true -PasswordNeverExpires $true -CannotChangePassword $true

New-ADGroup -Name owui-folder-sync-Lesen -GroupScope Global -GroupCategory Security `
    -Description 'Leserechte für owui-folder-sync auf den Quellordnern'
Add-ADGroupMember -Identity owui-folder-sync-Lesen -Members svc-owui-sync

New-ADGroup -Name OWUI-Sync-Admins -GroupScope Global -GroupCategory Security `
    -Description 'Admins im Self-Service-Portal von owui-folder-sync'
Add-ADGroupMember -Identity OWUI-Sync-Admins -Members <eigenes Konto>
```

- Das Konto braucht **keine** Adminrechte, weder in der Domäne noch auf dem
  Server. Die Skripte geben ihm auf dem Server, was es braucht.
- Gruppe für die Bearbeiter eines Bereichs (z. B. `FIRMA\Test-Pflege`) gleich
  mit anlegen und ein Testkonto aufnehmen, das **nicht** in den Admins ist.
- Die Lesegruppe heißt bewusst wie die, die `New-OwuiGmsa.ps1` später anlegt.
  Beim Umstieg kommt nur das gMSA in dieselbe Gruppe.
- Neue Gruppenmitgliedschaften gelten erst nach der nächsten Anmeldung. Für
  das eigene Konto also einmal ab- und anmelden, bevor das Portal getestet wird.

## 2. Leserechte auf den Test-Ordnern

Auf dem Fileserver Freigabe und NTFS für die Lesegruppe, nur lesen
(Einzelheiten in [installation-windows.md, Schritt 2](installation-windows.md#schritt-2-leserechte-auf-den-quellordnern)):

```powershell
Grant-SmbShareAccess -Name Test -AccountName 'FIRMA\owui-folder-sync-Lesen' -AccessRight Read -Force
icacls 'D:\Shares\Test' /grant 'FIRMA\owui-folder-sync-Lesen:(OI)(CI)RX'
```

Für das Portal gilt dasselbe: Es läuft unter demselben Konto und liest damit die
Unterordner.

## 3. Sync installieren

Auf dem Test-Server in einer PowerShell „Als Administrator ausführen“, im
Ordner `deploy\windows` des entpackten Repositorys:

```powershell
$cred = Get-Credential 'FIRMA\svc-owui-sync'
.\Install-OwuiFolderSync.ps1 -ServiceAccountCredential $cred
```

Das Skript installiert uv, Python und die Pakete (siehe Voraussetzungen; das
dauert beim ersten Mal ein paar Minuten). Es gibt dem Konto „Anmelden als
Batchauftrag“ und Rechte auf
`C:\ProgramData\owui-folder-sync` (Ändern, `config.yaml` nur Lesen). Dann legt es
zwei Aufgaben unter dem Konto an: „Synchronisation“ (täglich, noch
ausgeschaltet) und „Probelauf“. Die Warnung zum Konto mit Kennwort ist hier
erwartet.

`$cred` in derselben PowerShell offen lassen, die Schritte 5 und 7 brauchen es
wieder.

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
.\Set-OwuiApiKey.ps1 -ServiceAccountCredential $cred
```

Fragt den API-Key verdeckt ab und speichert ihn so, dass nur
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
.\Install-OwuiFolderSync.ps1 -ServiceAccountCredential $cred
.\Install-OwuiPortal.ps1 -ServiceAccountCredential $cred -PortalPath C:\Install\owui-portal -HostName owui-test.firma.local `
    -CertificateThumbprint <Fingerabdruck>
```

Ohne die Einstellungs-Parameter bleibt `appsettings.Production.json` unverändert.
Den API-Key muss man nur nach einem **Zurücksetzen** des Kennworts neu speichern
(Schritt 5).
