# Test-Server mit normalem Dienstkonto (ohne gMSA)

Diese Anleitung baut owui-folder-sync und das Self-Service-Portal auf einem
Test-Server auf. Statt eines gMSA wird ein **normales Domänenkonto mit
Kennwort** verwendet. Die Skripte sind dieselben wie für den Betrieb; sie
bekommen den Namen des Kontos (`-ServiceAccount`) und fragen das Kennwort nur
dort ab, wo Windows es speichern muss (API-Key, App-Pool).

Der Sync wird hier gleich über das Portal betrieben: Der App-Pool startet die
Läufe, geplante Aufgaben für den Sync braucht es nicht. Der erste Test läuft
deshalb im Portal (Schritt 7), und das Portal zeigt dort auch, was fehlt.

Das Portal kommt als **Anwendung in eine vorhandene IIS-Website** (z. B.
`/owui-sync`). Bindungen, Zertifikat und die übrigen Anwendungen der Site
bleiben unverändert.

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
| Test-Server (IIS mit HTTPS-Site und Zertifikat) | `owui-test.firma.local`, Site `Default Web Site` |
| Adresse des Portals | `https://owui-test.firma.local/owui-sync/` |
| Test-Ordner | `\\fs01\Test\Technik` |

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
- Für das Portal (Schritt 6) zusätzlich das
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
| 3 | lokaler Admin | Sync installieren (drei Skripte nacheinander) |
| 4 | Admin | `config.yaml` für die Test-Instanz von Open WebUI |
| 5 | lokaler Admin | API-Key speichern |
| 6 | lokaler Admin | Portal als Anwendung in die vorhandene Website installieren |
| 7 | Admin und Bearbeiter | Portal und Sync testen |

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
- optional **Schreibgruppen in Open WebUI**: Sie bekommen zusätzlich
  Schreibrecht und sehen damit in Open WebUI, welche Dateien wie eingelesen
  wurden.

Neue Gruppenmitgliedschaften gelten erst nach der nächsten Anmeldung. Für das
Dienstkonto heißt das, sobald das Portal läuft: erst nach `iisreset` (siehe
[Fehlersuche](#fehlersuche)).

## 2. Leserechte auf den Test-Ordnern

Die Lesegruppe braucht auf jedem Test-Ordner **Lesen** auf der Freigabe und
**Lesen/Ausführen** in NTFS (für Ordner, Unterordner und Dateien). Schreibrechte
braucht sie nicht. Das Portal läuft unter demselben Konto und liest damit die
Unterordner.

## 3. Sync installieren

Auf dem Test-Server in einer PowerShell „Als Administrator ausführen“, im
Ordner `deploy\windows` des entpackten Repositorys. Die Installation besteht
aus drei Skripten, die nacheinander laufen. Jedes macht einen Schritt, zeigt,
was es wohin schreibt, und nennt am Ende den nächsten Aufruf. Jedes lässt sich
gefahrlos erneut ausführen. `C:\Program Files\owui-folder-sync` ist die Vorgabe
für `-InstallDir`; hier stehen die Ordner zur Übersicht trotzdem ausdrücklich da:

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
das Dienstkonto (Ändern). Legt `config.yaml` aus der Vorlage für den Betrieb
mit Portal an (`config.portal.example.yaml`: ohne Einträge unter `sources`, das
Konto darf sie nur lesen), registriert die Ereignisquelle „owui-folder-sync“ und gibt dem
Konto lokal „Anmelden als Batchauftrag“ (für das Speichern des API-Keys und
die Aufgabe „Ueberwachung“). Wird
dieses Recht per GPO verwaltet, das Konto bzw. die Lesegruppe dort eintragen.

## 4. Konfiguration

In `C:\ProgramData\owui-folder-sync\config.yaml` nur die Adresse der
**Test-Instanz** von Open WebUI eintragen (`openwebui.url`). Ordner kommen
hier nicht hinein: Welche Ordner in welche Sammlung gehen, legt ihr in
Schritt 7 im Portal als Bereiche an. Prüfen:

```powershell
& 'C:\Program Files\owui-folder-sync\venv\Scripts\owui-folder-sync.exe' `
    --config C:\ProgramData\owui-folder-sync\config.yaml validate
```

Bis das Portal installiert ist, meldet `validate` den Hinweis, dass
`portal.db` noch fehlt (Exit-Code 1). Das ist in Ordnung.

## 5. API-Key speichern

```powershell
$cred = Get-Credential $konto
.\Set-OwuiApiKey.ps1 -ServiceAccountCredential $cred
```

Das Skript braucht das Kennwort, weil es den Key unter dem Dienstkonto
verschlüsselt. `$cred` in derselben PowerShell offen lassen, Schritt 6 braucht
es wieder. Es fragt den API-Key verdeckt ab und speichert ihn so, dass nur
`svc-owui-sync` ihn entschlüsseln kann. Wird das Kennwort des Kontos später von
einem Admin **zurückgesetzt** (nicht regulär geändert), diesen Schritt
wiederholen.

## 6. Portal installieren

Voraussetzungen:

- IIS mit der Website, in die das Portal kommt (im Beispiel `Default Web Site`
  mit HTTPS-Bindung und Zertifikat für `owui-test.firma.local`).
- [.NET 10 Hosting Bundle](https://dotnet.microsoft.com/download/dotnet/10.0),
  installiert **nachdem** IIS da war. Fehlt es, bricht das Skript mit einem
  Hinweis ab.
- Das veröffentlichte Portal: Artefakt `owui-portal` aus dem letzten
  GitHub-Actions-Lauf auf `main` herunterladen und entpacken (z. B. nach
  `C:\Install\owui-portal`), oder selbst bauen mit
  `dotnet publish portal/src/OwuiFolderSync.Portal -c Release -o C:\Install\owui-portal`.

```powershell
.\Install-OwuiPortal.ps1 -ServiceAccountCredential $cred `
    -PortalPath C:\Install\owui-portal -SiteName 'Default Web Site' -AppPath /owui-sync `
    -AdminGroups 'FIRMA\OWUI-Sync-Admins' -OpenWebUiUrl https://owui-test.firma.local
```

`-OpenWebUiUrl` ist die Adresse der Open-WebUI-Instanz für die Links auf
Sammlungen und Modelle. Wechselt die Instanz, das Skript mit dem neuen Wert
erneut ausführen (oder den Wert in `appsettings.Production.json` ändern und den
App-Pool recyceln).

Das Skript

- ergänzt fehlende IIS-Features (Windows-Authentifizierung,
  Anwendungsinitialisierung) und prüft das Hosting Bundle,
- legt den eigenen App-Pool `owui-folder-sync-portal` unter
  `FIRMA\svc-owui-sync` an (Kennwort im App-Pool, Benutzerprofil wird geladen)
  und stellt ihn auf **Dauerbetrieb** (startet mit dem IIS, kein
  Leerlauf-Timeout, kein Recycling nach Zeit). Der App-Pool ist ab jetzt auch
  der Sync-Dienst: Er führt die Zeitpläne aus und startet die Synchronisation,
- legt in der Site die Anwendung `/owui-sync` mit diesem App-Pool an, lädt sie
  beim Start des App-Pools (Anwendungsinitialisierung) und schaltet für sie
  allein anonyme Anmeldung aus und Windows-Authentifizierung ein. An Site,
  Bindungen und Zertifikat ändert es nichts,
- schreibt `appsettings.Production.json`, ergänzt `config.yaml` um den
  Abschnitt `portal` und legt `portal.db` an,
- legt die Aufgabe „Ueberwachung“ an, die stündlich prüft, ob die
  Zeitsteuerung läuft (Ereignis 2010),
- ruft am Ende `https://owui-test.firma.local/owui-sync/` einmal auf.

Kerberos läuft wie bei der Site: Die Tickets entschlüsselt das
Computerkonto, ein SPN auf dem Dienstkonto ist nicht nötig. Nur wenn die Site
`useAppPoolCredentials` nutzt, warnt das Skript, weil das Portal unter einem
anderen Konto läuft als die Site. Damit der Browser ohne Rückfrage anmeldet,
muss der Server-Name in der Zone „Lokales Intranet“ stehen (meist schon so).

Erbt die Anwendung aus der `web.config` der Site Einstellungen, die stören
(z. B. Umleitungen oder Module), diese in der Site mit
`<location path="." inheritInChildApplications="false">` einschließen.

## 7. Portal und Sync testen

1. **Als Admin** (Mitglied von `OWUI-Sync-Admins`) `https://owui-test.firma.local/owui-sync/`
   öffnen. Oben stehen „Zeitpläne“, „Verlauf“, „Verwaist“, „Protokoll“ und
   „Neuer Bereich“.
   Unter „Zeitpläne“ muss das letzte Lebenszeichen der Zeitsteuerung wenige
   Sekunden alt sein.
2. **Bereich anlegen:** Name (z. B. `Technik – {subfolder}`), Ordner
   `\\fs01\Test\Technik`, Modus „Unterordner“, Bearbeiter `FIRMA\Test-Pflege`,
   Lesegruppe in Open WebUI, auf Wunsch eine Schreibgruppe. Optional einen Befehl danach, z. B.
   `echo %OWUI_SYNC_ENTRY% %OWUI_SYNC_STATUS%> C:\ProgramData\owui-folder-sync\logs\hook-test.txt`.
   Speichern, dann den Bereich erneut öffnen: „Konfiguration prüfen“ muss
   „gültig“ melden.
3. **Erster Lauf, Vorschau:** Im Bereich „Vorschau“ klicken. Die Vorschau
   läuft unter dem Dienstkonto, fragt Open WebUI ab und ändert nichts. Damit
   ist sie der erste Test von Leserechten, API-Key und Verbindung. Klappt
   etwas nicht, steht dort, was fehlt und was zu tun ist (siehe
   [Fehlersuche](#fehlersuche)).
4. **Als Bearbeiter** (Testkonto in `FIRMA\Test-Pflege`) anmelden. Der Bereich
   erscheint mit den erkannten Unterordnern. Einen Unterordner ausschalten, die
   Ausschlussliste ändern (z. B. `*_alt`), speichern, „Vorschau“ ansehen: Sie
   nennt die Ordner, die nicht eingelesen werden. Ordner der 1. Ebene auf der
   Ausschlussliste stehen in der Liste mit „Ausschlussliste“.
5. **„Jetzt replizieren“:** Nach kurzer Zeit steht die Sofort-Replikation auf
   „fertig“ (Seite neu laden). In Open WebUI sind die Sammlungen da, die
   ausgeschaltete fehlt bzw. steht im Protokoll als „verwaist“ (in Open WebUI
   bleibt sie unverändert). Schlägt der Lauf fehl, steht die Meldung am Auftrag.
   Bearbeiter können erst nach 10 Minuten wieder sofort replizieren, Admins
   jederzeit. Den Abstand ändert
   `.\Install-OwuiPortal.ps1 … -MinMinutesBetweenRuns 2` (0 = keine Sperre).
6. **Abbrechen:** Unter „Zeitpläne“ „Gesamtlauf jetzt starten“ und gleich
   danach in der Warteschlange „Abbrechen“. Der Auftrag endet nach der Datei,
   die gerade hochgeladen wird, mit „abgebrochen (im Portal)“. Bei einer großen
   Sammlung steht in der Warteschlange vorher etwa einmal pro Minute ein Stand
   („… x von y Datei(en) hochgeladen“). Der nächste Lauf lädt den Rest hoch.
7. **Zeitplan:** Als Admin einen Zeitplan für den Bereich anlegen, zwei Minuten
   in der Zukunft. Zum Termin erscheint ein Auftrag mit Auslöser „Zeitplan“ und
   wird abgearbeitet. Danach einen Zeitplan für den Gesamtlauf zur gewünschten
   Uhrzeit anlegen.
8. **Recycling:** Einen Gesamtlauf starten und, während er läuft, im
   IIS-Manager den App-Pool recyceln. Der Lauf läuft weiter und endet mit
   „fertig“; das Lebenszeichen unter „Zeitpläne“ ist danach wieder aktuell.
9. **Verlauf und Protokoll** (als Admin): Läufe mit Auslöser
   „Sofort-Replikation“ bzw. „Zeitplan“ und dem Benutzer, im Protokoll die
   Änderungen des Bearbeiters, Abbrüche und Zeitpläne.
10. **Verwaist** (als Admin): Nach einem Gesamtlauf steht die Sammlung des
    ausgeschalteten Unterordners unter „Verwaist“. „Endgültig löschen“
    ankreuzen und löschen; in Open WebUI ist sie danach weg.
11. **Modellvorlage** (optional, als Admin): In Open WebUI ein Modell als
    Vorlage anlegen, seine ID (steht unter dem Namen im Modell-Editor) beim
    Bereich unter „Modellvorlage“ eintragen, replizieren. Je Sammlung gibt es
    dann ein Modell mit der Sammlung als Wissen; die Bereichsseite verlinkt es.
12. Ein Konto ohne passende Gruppe sieht keine Bereiche.

## Fehlersuche

| Symptom | Ursache und Abhilfe |
| --- | --- |
| HTTP 500.19 oder 500.30 | Hosting Bundle fehlt oder wurde vor IIS installiert: Hosting Bundle reparieren, `iisreset`. Details im Ereignisprotokoll „Anwendung“, Quelle „IIS AspNetCore Module V2“. |
| HTTP 503 | App-Pool gestoppt, meist falsches Kennwort: `Install-OwuiPortal.ps1` mit richtigem `$cred` erneut ausführen. |
| Browser fragt nach Kennwort | Name nicht in der Zone „Lokales Intranet“, oder die Site nutzt `useAppPoolCredentials` (Warnung des Skripts). |
| HTTP 500.19 nur unter `/owui-sync` | Die Anwendung erbt aus der `web.config` der Site etwas, das sie nicht kennt (Modul, Handler, Umleitung): dort `inheritInChildApplications="false"` setzen. |
| Admin-Menü fehlt | Konto nicht in `OWUI-Sync-Admins` oder seit der Aufnahme nicht neu angemeldet. Gruppenname in `appsettings.Production.json` prüfen. |
| „… nicht erreichbar: … (Windows-Fehler N)“ | Die Meldung nennt den Grund von Windows: 5 = Zugriff verweigert (Leserechte für das Dienstkonto, Schritt 2), 53/67 = Server oder Freigabe nicht gefunden, 1326 = Anmeldung fehlgeschlagen. Test als Dienstkonto: `runas /netonly /user:FIRMA\svc-owui-sync "cmd /k dir \\fs01\Freigabe\Ordner"`. Klappt der Test, aber das Portal meldet weiter Fehler 5: Das Konto ist erst kürzlich in die Lesegruppe gekommen, `iisreset` ausführen. |
| „API-Key fehlt“ oder „lässt sich nicht entschlüsseln“ | Schritt 5 wiederholen. „Nicht entschlüsseln“ heißt meist: unter einem anderen Konto gespeichert oder Kennwort zurückgesetzt. |
| „API-Key ungültig oder Dienstkonto ohne Admin-Rolle“ | In Open WebUI mit einem Admin-Konto einen API-Key erzeugen (API-Keys müssen eingeschaltet sein), Schritt 5 wiederholen. |
| „Open WebUI nicht erreichbar“ | `openwebui.url` in `config.yaml`, Firewall, Proxy und Zertifikat prüfen. |
| `CERTIFICATE_VERIFY_FAILED` | Das Zertifikat von Open WebUI stammt von einer CA, der der Server nicht vertraut. Der Sync prüft gegen den Zertifikatspeicher von Windows: Die interne Stamm-CA (und ggf. Zwischen-CA) muss beim Computer unter „Vertrauenswürdige Stammzertifizierungsstellen“ bzw. „Zwischenzertifizierungsstellen“ liegen, meist per GPO. |
| Auftrag bleibt auf „wartet“ | Unter „Zeitpläne“ das Lebenszeichen prüfen. Ist es alt, läuft der App-Pool nicht (Kennwort, Ereignisprotokoll „Anwendung“). Startet der Sync, nimmt den Auftrag aber nicht an (z. B. `config.yaml` fehlerhaft), steht am Auftrag „beim letzten Start nicht übernommen“ mit den letzten Zeilen aus `logs\letzter-queued.txt`. |
| Zeitplan löst nicht aus | Zeitplan und Bereich eingeschaltet? Zeiten sind Ortszeit des Servers. Ein Termin vor dem Anlegen oder Ändern des Zeitplans wird nicht nachgeholt. |
| API-Key speichern oder „Ueberwachung“ scheitert mit `0x80070569` | „Anmelden als Batchauftrag“ wird per GPO überschrieben: Konto oder Lesegruppe in der GPO ergänzen. |

## Kennwort ändern

Das Kennwort steckt im App-Pool und in der Aufgabe „Ueberwachung“. Nach einer
Änderung das Portal-Skript mit dem neuen Kennwort erneut ausführen:

```powershell
$cred = Get-Credential 'FIRMA\svc-owui-sync'
.\Install-OwuiPortal.ps1 -ServiceAccountCredential $cred -PortalPath C:\Install\owui-portal `
    -SiteName 'Default Web Site' -AppPath /owui-sync
```

Ohne die Einstellungs-Parameter bleibt `appsettings.Production.json` unverändert;
angegebene Parameter (z. B. `-MinMinutesBetweenRuns`) ersetzen nur ihren Wert.
Den API-Key muss man nur nach einem **Zurücksetzen** des Kennworts neu speichern
(Schritt 5).
