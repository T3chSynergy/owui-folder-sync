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
- stoßen eine **Sofort-Replikation** an und können sie abbrechen,
- sehen die letzten Läufe und die zugehörigen Wissenssammlungen (mit Link in
  Open WebUI).

![Bereichsseite eines Bearbeiters mit Replikation, Zeitplänen und Unterordnern](bilder/portal-bereich.png)

Admins legen außerdem **Zeitpläne** an, je Bereich und für den Gesamtlauf. Der
App-Pool des Portals ist damit zugleich der **Sync-Dienst**: Er führt die
Zeitpläne aus, startet die Synchronisation und kann sie abbrechen. Rechte auf
geplante Windows-Aufgaben braucht er dafür nicht. Er muss dafür dauerhaft
laufen (siehe [Dauerbetrieb im IIS](#dauerbetrieb-im-iis)).

Die Synchronisation selbst bleibt das Python-Programm. Portal und Sync teilen
sich nur die Datenbank `portal.db`; das Portal ruft Open WebUI nie selbst auf.

## Rollen

| Rolle | Wer | Darf |
| --- | --- | --- |
| Admin | Mitglieder der Gruppen in `Portal:AdminGroups` | alle Bereiche anlegen, ändern, löschen; Windows-Gruppen, Lese- und Schreibgruppen, Befehle davor/danach, Löschschutz, `adopt`; Zeitpläne, Gesamtlauf starten, alle Aufträge abbrechen; verwaiste Sammlungen löschen; Verlauf aller Läufe und Änderungsprotokoll |
| Bearbeiter | Mitglieder der **Bearbeiter-Gruppen** eines Bereichs | nur ihre Bereiche: Unterordner an/aus, Dateitypen, Ausschlussliste, Vorschau, Sofort-Replikation und deren Abbruch, Zeitpläne und Verlauf des Bereichs ansehen |
| alle anderen | angemeldete Windows-Benutzer | sehen eine leere Übersicht |

Die **Lesegruppen** (wer die Sammlung in Open WebUI lesen darf) sind etwas
anderes als die Bearbeiter-Gruppen: Sie heißen wie im ADFS-Gruppen-Claim und
werden vom Sync in Open WebUI gesetzt, siehe [architecture.md](architecture.md).
Die optionalen **Schreibgruppen** bekommen zusätzlich Schreibrecht. Open WebUI
zeigt nur damit den Inhalt einer Sammlung an, also welche Dateien wie
eingelesen wurden. Änderungen dort überschreibt der nächste Lauf.

Gruppen ohne Domäne (`OWUI-KB-Vertrieb-Pflege`) werden mit `Portal:DefaultDomain`
ergänzt. Die Mitgliedschaft prüft Windows anhand des Anmelde-Tokens
(verschachtelte Gruppen zählen mit). Eine neue Mitgliedschaft wirkt erst nach
erneuter Anmeldung am Rechner des Benutzers.

## Bereiche

Ein Bereich entspricht einem Eintrag unter `sources` in `config.yaml` und hat
dieselben Einstellungen (Modus `folder` oder `subfolders`, Dateitypen,
Größenlimit, Löschschutz, `adopt`, Lese- und Schreibgruppen). Der Sync liest bei jedem Lauf
alle eingeschalteten Bereiche aus `portal.db` und hängt sie an die Einträge aus
`config.yaml` an.

Mit Portal gehören **keine Einträge** nach `config.yaml` (`sources: []`, so legt
es `Initialize-OwuiDataDir.ps1` aus `config.portal.example.yaml` an). Einträge
dort sieht das Portal nicht, man kann sie dort nicht ändern, und ihre Ordner
kann niemand mehr als Bereich anlegen. Sinnvoll sind sie nur ohne Portal oder
für wenige zentrale Einträge, die bewusst nur per Datei geändert werden sollen.

- **Unterordner an/aus** (Unterordner der 1. Ebene): Im Modus „Unterordner“
  wird ein ausgeschalteter Unterordner keine eigene Sammlung; eine schon
  vorhandene wird beim nächsten Lauf als „verwaist“ markiert, nicht gelöscht.
  Im Modus „Ordner“ fällt sein Inhalt aus der Sammlung. Unterordner, die der
  Admin unter „Ausgenommen“ einträgt (nur Modus „Unterordner“), können
  Bearbeiter nicht einschalten.
- **Dateitypen**: Muster wie `*.pdf`. Ohne eigene Liste gilt `defaults.include`
  aus `config.yaml`. Mit `Portal:AllowedFileTypes` wählen Bearbeiter nur aus
  dieser Liste.
- **Ausschlussliste**: Ordner- und Dateinamen mit Platzhaltern (`~$*`,
  `_Archiv`, `*.tmp`); Muster mit `/` gelten als Pfad (`Projekte/alt`).
  Ein `/` am Ende beschränkt ein Muster auf Ordner (`*_flat/` schließt Ordner
  wie `Vertrieb_flat` aus, aber keine Datei `notiz_flat`). Ausgeschlossene
  Ordner werden beim Einlesen gar nicht erst betreten. Im Modus „Unterordner“
  wird ein ausgeschlossener Unterordner der 1. Ebene keine Sammlung; eine schon
  vorhandene gilt danach als „verwaist“. In der Liste der Unterordner steht so
  ein Ordner mit „Ausschlussliste“ und lässt sich nicht einschalten. Ohne eigene
  Liste gilt `defaults.ignore` (die Liste der Unterordner kennt diese Vorgabe
  nicht und zeigt den Ordner dann als eingeschaltet).
- **Prüfungen**: Beim Speichern prüft das Portal Name, Pfad, Muster und
  Bearbeiter-Gruppen (gibt es sie in Windows?) und dass sich der Ordner nicht mit
  einem anderen Bereich überschneidet. Findet es etwas, speichert es nichts und
  zeigt oben auf der Seite alle Fehler auf einmal („Nicht gespeichert. Bitte
  diese Angaben prüfen“), jeweils mit Link zum Feld. Die Schaltfläche zum
  Speichern sitzt in einer Leiste, die beim Scrollen am unteren Rand sichtbar
  bleibt. „Konfiguration prüfen“ (nur Admins) ruft zusätzlich
  `owui-folder-sync validate` für den gespeicherten Stand auf und findet so auch
  Überschneidungen mit den Einträgen aus `config.yaml`; das Ergebnis steht oben.
  Ein ungültiger Bereich (z. B. nach einer
  Änderung an `config.yaml`) wird vom Sync übersprungen (Ereignis 2007); in
  diesem Lauf werden dann keine Sammlungen als verwaist markiert.
- **Modellvorlage** (nur Admins, optional): ID eines Modells in Open WebUI.
  Der Sync legt dann je Sammlung des Bereichs einmalig ein eigenes Modell nach
  diesem Vorbild an, mit der Sammlung als Wissen und denselben Rechten wie die
  Sammlung (Schreibgruppen dürfen das Modell also ändern); die Bereichsseite
  verlinkt es („Modell“). Danach pflegt der Sync nur Wissen und Rechte. Details in [architecture.md](architecture.md#ein-modell-je-sammlung-model_template).
- **Ordner ändern** (nur Admins), z. B. beim Umzug auf einen anderen
  Fileserver: Die Sammlungen ziehen mit um. Im Modus „Unterordner“ behält jeder
  Unterordner die Sammlung des gleichnamigen bisherigen Unterordners. Hochgeladen
  wird nur, was sich unterscheidet; was am neuen Ort fehlt, wird aus der Sammlung
  gelöscht (Löschschutz). Den Namen des Bereichs nicht im selben Schritt ändern,
  sonst entstehen neue Sammlungen. Das Portal weist oben auf der Seite darauf
  hin und speichert erst, wenn die Bestätigung angekreuzt ist. `plan` und die
  Vorschau zeigen danach `[Ordner umgezogen]` mit dem bisherigen Ordner.
- **Modus ändern** (nur Admins): Die Sammlungen gehören dann zu anderen
  Ordnern. Beim nächsten Lauf entstehen neue Sammlungen (alles wird neu
  hochgeladen und indexiert), die bisherigen werden verwaist. Das Portal zeigt
  das vor dem Speichern an. Modus und Name (mit oder ohne `{subfolder}`) in
  einem Schritt ändern. Beim Moduswechsel werden „Vorhandene Sammlung
  übernehmen“ und, beim Wechsel auf „Einzelordner“, die ausgenommenen
  Unterordner geleert.
- **Löschen**: Der Bereich verschwindet aus dem Portal, seine Sammlungen
  bleiben in Open WebUI und werden beim nächsten Lauf als verwaist markiert.
- **Verwaiste Sammlungen** (`/admin/verwaist`, Menü „Verwaist“): Liste aller
  verwaisten Sammlungen (auch aus `config.yaml`) mit Ordner, Datum und
  Dateizahl. Ein Admin löscht eine davon samt Dateien in Open WebUI, nachdem er
  „Endgültig löschen“ angekreuzt hat (ruft `owui-folder-sync orphans --delete`
  auf, Eintrag im Änderungsprotokoll). Läuft gerade eine Replikation, wird das
  Löschen abgewiesen und kann danach wiederholt werden.

## Befehle vor und nach der Replikation

Nur Admins tragen je Bereich (oder in `config.yaml` je Eintrag unter `hooks`)
einen Befehl **davor** und einen **danach** ein. Beide laufen unter dem
Dienstkonto über `cmd /c`, mit Zeitlimit (Vorgabe 600 Sekunden).

| Variable | Inhalt |
| --- | --- |
| `OWUI_SYNC_PHASE` | `before` oder `after` |
| `OWUI_SYNC_ENTRY` | Name des Bereichs |
| `OWUI_SYNC_PATH` | Ordner des Bereichs |
| `OWUI_SYNC_STATUS` | nur danach: `ok`, `warnings`, `failed`, `blocked`, `skipped`, `cancelled` |

- Schlägt der Befehl **davor** fehl (Exit-Code ≠ 0, Zeitlimit), wird der Bereich
  in diesem Lauf nicht repliziert und wie ein nicht erreichbarer Ordner
  behandelt: nichts wird gelöscht oder als verwaist markiert.
- Der Befehl **danach** läuft immer (außer beim Probelauf), auch wenn die
  Replikation fehlgeschlagen ist; das Ergebnis steht in `OWUI_SYNC_STATUS`.
- Fehler beider Befehle stehen im Verlauf und lösen Ereignis 2008 aus.

## Zeitpläne und Aufträge

Alles, was synchronisiert werden soll, wird ein **Auftrag** in `portal.db`. Die
Zeitsteuerung im App-Pool prüft alle 20 Sekunden
(`Portal:SchedulerIntervalSeconds`), ob ein Termin fällig ist oder ein Auftrag
wartet, und startet dann `owui-folder-sync run --queued` als eigenen Prozess.
Der arbeitet alle wartenden Aufträge nacheinander ab.

- **Zeitpläne** (`/admin/zeitplaene`): je Bereich beliebig viele, dazu der
  **Gesamtlauf** aller Einträge aus `config.yaml` und aller Bereiche. Jeder
  Zeitplan hat eine Uhrzeit (Ortszeit des Servers), Wochentage und einen
  Schalter. Nur der Gesamtlauf markiert nicht mehr vorhandene Sammlungen als
  „verwaist“; ein Bereichs-Zeitplan synchronisiert nur seinen Bereich.
- **Sofort-Replikation**: „Jetzt replizieren“ auf der Bereichsseite legt einen
  Auftrag an; die Zeitsteuerung startet ihn sofort. Ein zweiter Klick, solange
  ein Auftrag des Bereichs wartet oder läuft, wird abgewiesen; zwischen zwei
  Sofort-Replikationen liegen für Bearbeiter mindestens
  `Portal:MinMinutesBetweenRuns` Minuten (Vorgabe 10, 0 = keine Sperre; setzen mit
  `Install-OwuiPortal.ps1 -MinMinutesBetweenRuns`). Für Admins gilt diese Sperre
  nicht. Admins starten unter „Zeitpläne“ auch einen Gesamtlauf von Hand.
- **Genau einmal**: Ein Termin wird in der Datenbank als ausgelöst markiert
  (Vergleich und Tausch), bevor der Auftrag entsteht. Laufen beim Recycling kurz
  zwei Arbeitsprozesse, löst trotzdem nur einer den Termin aus. Wartet oder läuft
  für dasselbe Ziel schon ein Auftrag, wird der Termin übersprungen.
- **Ein Sync zur Zeit**: Eine Startsperre in `portal.db` (Prozess des zuletzt
  gestarteten Syncs) verhindert einen zweiten Start, solange der erste läuft.
  Zusätzlich hält der Sync seine Sperrdatei; ein von Hand gestarteter Lauf auf
  dem Server und ein Auftrag laufen nie gleichzeitig (der spätere wartet bis zu
  `Portal:WaitForLockMinutes` Minuten).
- **Verpasste Termine**: War das Portal zum Termin nicht aktiv (Neustart des
  Servers, Wartung), holt es den zuletzt verpassten Termin nach, wenn er höchstens
  `Portal:CatchUpHours` Stunden (Vorgabe 12) zurückliegt. Ältere Termine
  verfallen. Wird ein Zeitplan geändert, zählen nur Termine danach.
- **Abbrechen**: Ein wartender Auftrag wird sofort storniert. Ein laufender
  bekommt den Status „wird abgebrochen“ und endet nach der Datei, die er gerade
  hochlädt (der Sync sieht höchstens alle 5 Sekunden in `portal.db` nach; Status
  „abgebrochen (im Portal)“, Befehl danach mit `OWUI_SYNC_STATUS=cancelled`).
  Was noch fehlt, holt der nächste Lauf nach. Während des Einlesens eines großen
  Ordners greift der Abbruch erst, wenn das Einlesen fertig ist. Reagiert er
  nach `Portal:HardCancelMinutes` Minuten (Vorgabe 10) noch nicht, beendet das
  Portal den Prozess hart. Ein abgebrochener Lauf markiert nichts als verwaist.
- **Kein Zeitlimit**: Ein Auftrag läuft, bis er fertig ist, auch viele Stunden.
  Ein Zeitlimit hat nur die Vorschau (`Portal:PreviewTimeoutSeconds`).
- **Stand**: Ein laufender Auftrag zeigt in der Warteschlange und beim Bereich
  einen groben Stand, z. B. „Sammlung 2 von 5: Vertrieb, 120 von 800 Datei(en)
  hochgeladen“. Er wird höchstens einmal pro Minute aktualisiert (Seite neu
  laden). Nach dem Ende steht dort wieder das Ergebnis.
- **Abgestürzter Sync**: Ist der Prozess eines laufenden Auftrags verschwunden,
  markiert die Zeitsteuerung den Auftrag als „abgebrochen“ und hängt die
  letzten Zeilen seiner Ausgabe an die Meldung.
- **Sync startet, nimmt aber nichts an**: Endet der Prozess, ohne die Aufträge
  zu übernehmen, die schon vor seinem Start warteten (z. B. `config.yaml`
  fehlerhaft, Sperre nicht frei), bleiben sie in der Warteschlange und werden
  erneut versucht. Am Auftrag steht dann „beim letzten Start nicht übernommen“
  mit den letzten Zeilen der Ausgabe.

Die Ausgabe des zuletzt gestarteten Syncs steht in
`C:\ProgramData\owui-folder-sync\logs\letzter-queued.txt`, die ausführliche
Logdatei wie immer daneben.

### Wächter

Die Zeitsteuerung schreibt bei jedem Durchgang ein Lebenszeichen in `portal.db`.
Die geplante Aufgabe `\owui-folder-sync\Ueberwachung` ruft stündlich
`owui-folder-sync portal check-scheduler` auf und meldet **Ereignis 2010**, wenn

- Zeitpläne eingeschaltet sind, das Lebenszeichen aber älter als 15 Minuten ist
  (App-Pool gestoppt, falsches Kennwort, Absturz), oder
- ein Auftrag länger als 30 Minuten wartet.

## Dauerbetrieb im IIS

Der App-Pool ist der Sync-Dienst und muss immer laufen. `Install-OwuiPortal.ps1`
stellt ihn so ein:

| Einstellung | Wert | Wozu |
| --- | --- | --- |
| App-Pool `startMode` | `AlwaysRunning` | startet mit dem IIS, nicht erst beim ersten Aufruf |
| App-Pool `idleTimeout` | `0` | wird im Leerlauf nicht beendet |
| App-Pool `recycling.periodicRestart.time` | `0` | kein Recycling alle 29 Stunden |
| Website `preloadEnabled` | `true` | lädt die Anwendung (und damit die Zeitsteuerung) sofort; braucht das Feature „Anwendungsinitialisierung“ (`Web-AppInit`) |

Recycelt der IIS den App-Pool trotzdem (Konfigurationsänderung, Update,
Speichergrenze), läuft ein gerade laufender Sync weiter: Das Portal startet ihn
über WMI als eigenständigen Prozess, der nicht zum Arbeitsprozess des IIS
gehört. Der neue Arbeitsprozess übernimmt die Überwachung über die Prozess-ID in
`portal.db`. Bei einem Update hält `Install-OwuiPortal.ps1` den App-Pool kurz an;
auch dann läuft ein Sync weiter.

Die tägliche Windows-Aufgabe `\owui-folder-sync\Synchronisation` übernimmt das
Portal: `Install-OwuiPortal.ps1` legt ihre Uhrzeit als Zeitplan „Gesamtlauf“ an
(ausgeschaltet, wenn die Aufgabe aus war) und schaltet die Aufgabe aus. Mit
`-KeepWindowsTask` bleibt alles wie es ist. Die Aufgabe „Sofort“ früherer
Versionen wird entfernt. Ohne Portal läuft der Sync wie bisher allein über die
tägliche Aufgabe.

## Verlauf und Protokoll

- **Verlauf** (`/admin/verlauf`, je Bereich auf seiner Seite): jeder Lauf mit
  Auslöser (Zeitplan, Sofort-Replikation, Kommandozeile), Dauer, Exit-Code und
  Ergebnis je Bereich und Sammlung (neu, geändert, gelöscht, Meldungen).
- **Wissenssammlungen**: je Bereich die zugehörigen Sammlungen mit ID, Stand
  und Link in Open WebUI (`Portal:OpenWebUiUrl`).
- **Änderungsprotokoll** (`/admin/protokoll`): wer wann welchen Bereich
  angelegt, geändert (mit alten und neuen Werten), gelöscht, eine Replikation
  angestoßen oder abgebrochen, Zeitpläne geändert und verwaiste Sammlungen
  gelöscht hat.

## Datenbank `portal.db`

SQLite-Datei im Datenordner (`C:\ProgramData\owui-folder-sync\portal.db`), im
WAL-Modus, damit Portal und Sync gleichzeitig darauf zugreifen können. Das
Schema steht in `src/owui_folder_sync/portal_schema.sql` (Version 4, in
`PRAGMA user_version`). Wer was schreibt:

| Tabelle | Schreibt |
| --- | --- |
| `areas`, `schedules`, `audit` | Portal |
| `jobs` | Portal legt an und fordert Abbrüche an, Sync setzt den Status |
| `runs`, `run_areas`, `collections` | Sync |
| `meta` | Portal (Lebenszeichen, Startsperre) |

`owui-folder-sync portal init-db` legt die Datei an bzw. hebt sie auf die
aktuelle Version; Bereiche, Aufträge und Verlauf bleiben dabei erhalten.
`Install-OwuiPortal.ps1` macht das bei jedem Update. Passt die Version nicht,
zeigt das Portal eine Fehlerseite und der Sync bricht ab, statt mit einem
falschen Schema zu arbeiten. Zur Sicherung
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

Den Programmstand gibt es als Artefakt `owui-portal` aus GitHub Actions (nach
`C:\Install\owui-portal` entpacken), oder ihn erzeugt `dotnet publish
portal/src/OwuiFolderSync.Portal -c Release -o C:\Install\owui-portal`. Dieser
Ordner wird nur während der Installation gebraucht. Dann zuerst den Sync
aktualisieren und danach das Portal installieren (PowerShell bzw. ISE als
Administrator, `-InstallDir` hat überall die Vorgabe
`C:\Program Files\owui-folder-sync`):

```powershell
cd C:\Install\owui-folder-sync\deploy\windows
$cred = Get-Credential 'FIRMA\svc-owui-sync'
.\Install-OwuiUv.ps1
.\Install-OwuiProgram.ps1
.\Install-OwuiPortal.ps1 -ServiceAccountCredential $cred `
    -PortalPath C:\Install\owui-portal -HostName owui-sync.firma.local `
    -CertificateThumbprint <Fingerabdruck> -AdminGroups 'FIRMA\OWUI-Sync-Admins' `
    -OpenWebUiUrl https://openwebui.firma.local
```

Spätere Updates: [update.md](update.md).

`Install-OwuiPortal.ps1` installiert IIS mit Windows-Authentifizierung und
Anwendungsinitialisierung, kopiert das Portal nach
`C:\Program Files\owui-folder-sync\portal`, schreibt
`appsettings.Production.json`, ergänzt `config.yaml` um den Abschnitt `portal`,
legt `portal.db` an, richtet den App-Pool `owui-folder-sync-portal` unter dem
Dienstkonto für den Dauerbetrieb und die Website `owui-folder-sync` (HTTPS, nur
Windows-Authentifizierung) ein, übernimmt die tägliche Aufgabe als Zeitplan und
legt die Aufgabe „Ueberwachung“ an. Erneut ausgeführt aktualisiert es die
Programmdateien und lässt die Einstellungen stehen.

**In einer vorhandenen Website** (statt eigener Website mit eigenem Namen und
Zertifikat): `-SiteName` und `-AppPath` angeben, z. B.
`-SiteName 'Default Web Site' -AppPath /owui-sync` statt `-HostName` und
`-CertificateThumbprint`. Das Portal wird dann eine Anwendung der Site mit
eigenem App-Pool (`https://<server>/owui-sync/`). Bindungen, Zertifikat und die
übrigen Anwendungen der Site bleiben unverändert; nur für die Anwendung wird
anonyme Anmeldung aus- und Windows-Authentifizierung eingeschaltet. Kerberos
läuft wie bei der Site über das Computerkonto, ein SPN auf dem Dienstkonto
entfällt (der folgende Abschnitt gilt dann nicht). Nutzt die Site
`useAppPoolCredentials`, warnt das Skript. Stören Einstellungen, die die
Anwendung aus der `web.config` der Site erbt, diese dort mit
`<location path="." inheritInChildApplications="false">` einschließen.

Das Portal läuft unter **demselben Dienstkonto** wie der Sync, denn es startet
ihn: Der Sync läuft unter dem Konto des App-Pools und liest den API-Key per DPAPI
aus dessen Benutzerprofil. Das Konto braucht Leserechte auf den Ordnern und
Schreibrechte im Datenordner (Lesegruppe bzw. `Initialize-OwuiDataDir.ps1`).
Kommt das Dienstkonto neu in eine Gruppe, gilt das für Aufträge aus dem Portal
erst nach `iisreset`, weil der IIS die Anmeldung des App-Pool-Kontos
zwischenspeichert (siehe
[Fehlersuche](installation-windows.md#fehlersuche)).

Die `web.config` des Portals verbietet das Einbetten in fremde Seiten
(`X-Frame-Options: DENY`, `Content-Security-Policy: frame-ancestors 'none'`,
Schutz gegen Clickjacking) und setzt `X-Content-Type-Options: nosniff`.

### Kerberos (SPN)

Gilt für die eigene Website (`-HostName`). Damit die Anmeldung per Kerberos statt NTLM läuft, muss ein Domänen-Admin den
SPN für den Portal-Namen auf das Dienstkonto setzen:

```powershell
setspn -S HTTP/owui-sync.firma.local FIRMA\svc-owui-sync
```

Der Name muss ein A-Record sein (kein CNAME), sonst fragt der Browser ein
Ticket für den Zielnamen an. Damit Browser ohne Nachfrage anmelden, gehört der
Name in die Zone „Lokales Intranet“ (Gruppenrichtlinie). Das Skript prüft den
SPN und gibt den Befehl aus, falls er fehlt.

### Einstellungen

`appsettings.Production.json` im Programmordner des Portals
(`C:\Program Files\owui-folder-sync\portal`, vom Skript geschrieben; bei Updates bleibt sie, nur ausdrücklich angegebene Parameter wie
`-AdminGroups` oder `-MinMinutesBetweenRuns` ersetzen einzelne Werte):

| Einstellung | Bedeutung |
| --- | --- |
| `Database` | Pfad zu `portal.db` |
| `AdminGroups` | Windows-Gruppen der Admins |
| `DefaultDomain` | Domäne für Gruppen ohne Präfix |
| `OpenWebUiUrl` | Adresse von Open WebUI für Links auf Sammlungen |
| `MinMinutesBetweenRuns` | Mindestabstand zwischen zwei Sofort-Replikationen eines Bereichs für Bearbeiter (Admins ohne Sperre) |
| `AllowedFileTypes` | optional: Dateitypen, aus denen Bearbeiter wählen dürfen |
| `SyncExecutable`, `SyncConfig` | `owui-folder-sync.exe` und `config.yaml`: Sync, Vorschau und Prüfung |
| `PreviewTimeoutSeconds` | Zeitlimit der Vorschau (Vorgabe 300); die Vorschau liest alle Dateien des Bereichs, bei großen Bereichen erhöhen |
| `SchedulerEnabled` | Zeitsteuerung an (Vorgabe `true`); aus nur, wenn ein anderes Portal sie übernimmt |
| `SchedulerIntervalSeconds` | Prüfintervall der Zeitsteuerung (Vorgabe 20) |
| `CatchUpHours` | verpasste Termine bis zu so vielen Stunden nachholen (Vorgabe 12) |
| `HardCancelMinutes` | nach so vielen Minuten ohne Reaktion auf einen Abbruch den Prozess beenden (Vorgabe 10) |
| `WaitForLockMinutes` | so lange wartet ein gestarteter Sync auf einen anderen Lauf (Vorgabe 60) |
| `LogDirectory` | Ordner für `letzter-queued.txt` (Vorgabe: `logs` neben `config.yaml`) |

Nach einer Änderung den App-Pool recyceln.

## Start mit normalem Dienstkonto

Schritt-für-Schritt-Anleitung für einen Test-Server: [test-ohne-gmsa.md](test-ohne-gmsa.md).

Für einen schnellen Start laufen Sync und Portal unter einem **normalen
Domänenkonto mit Kennwort** (z. B. `FIRMA\svc-owui-sync`). Das Konto braucht:

- Leserechte auf den Quellordnern (Freigabe und NTFS),
- „Kennwort läuft nie ab“ oder einen festen Prozess für den Kennwortwechsel,
- keine Adminrechte auf dem Server (die Skripte vergeben, was nötig ist:
  Anmelden als Batchauftrag, Rechte auf dem Datenordner).

Das Kennwort steht danach in der Aufgabenplanung (Synchronisation, Probelauf,
Ueberwachung) und im App-Pool.
**Bei einem Kennwortwechsel** beide Skripte mit dem neuen Kennwort erneut
ausführen (`Register-OwuiSyncTasks.ps1` mit `-Credential` und
`Install-OwuiPortal.ps1` mit `-ServiceAccountCredential`). Den API-Key muss man dabei nicht neu speichern:
DPAPI bleibt bei einem regulären Kennwortwechsel lesbar (nicht aber, wenn ein
Admin das Kennwort zurücksetzt; dann `Set-OwuiApiKey.ps1` erneut ausführen).

## Umstieg auf gMSA

Später übernimmt ein gMSA das normale Konto. Alle Skripte kennen beide
Varianten (gMSA-Name mit `$` bzw. `-GmsaAccount` statt
`-ServiceAccountCredential`); Daten, Bereiche und Verlauf bleiben erhalten.
Ablauf:

1. **gMSA anlegen** (Domänen-Admin), mit Abrufrecht für den Server:
   `.\New-OwuiGmsa.ps1 -Name gmsa-owuisync -ComputerName <Server>`; Server neu starten
   oder `klist -li 0x3e7 purge`, dann `Test-ADServiceAccount gmsa-owuisync$`.
2. **Leserechte** auf den Quellordnern für das gMSA vergeben (am einfachsten
   über die Lesegruppe aus `New-OwuiGmsa.ps1`, in die auch das alte Konto
   gehört). Prüfen, dass das gMSA alle Ordner der Bereiche lesen kann.
3. **Sync umstellen**: `Install-ADServiceAccount gmsa-owuisync`, dann
   `.\Initialize-OwuiDataDir.ps1` und `.\Register-OwuiSyncTasks.ps1` mit
   `-ServiceAccount 'FIRMA\gmsa-owuisync$'`. Das gibt dem gMSA die Rechte auf
   dem Datenordner und trägt es in die Aufgaben ein.
4. **API-Key neu speichern**: `.\Set-OwuiApiKey.ps1 -GmsaAccount
   'FIRMA\gmsa-owuisync$'`. Der alte Key ist per DPAPI an das alte Konto
   gebunden und für das gMSA nicht lesbar.
5. **Portal umstellen**: `.\Install-OwuiPortal.ps1 -GmsaAccount
   'FIRMA\gmsa-owuisync$' -PortalPath <Stand> -HostName owui-sync.firma.local
   -CertificateThumbprint <Fingerabdruck>` (setzt den App-Pool und die Aufgabe
   „Ueberwachung“ auf das gMSA, leeres Kennwort). Ab jetzt starten alle
   Zeitpläne und Sofort-Replikationen unter dem gMSA.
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
„Lesen“, Anmelden als Batchauftrag), gelten danach für das gMSA.

## Entwicklung

```bash
cd portal
dotnet build
dotnet test
dotnet format --verify-no-changes
```

Die Tests starten das Portal im Speicher (ohne IIS) mit einer Test-Anmeldung
(Benutzer und Gruppen aus HTTP-Headern), einer Datenbank aus derselben
Schema-Datei wie der Sync, einer stellbaren Uhr und Attrappen für den
Prozessstart und die CLI. Die Probe-Installation in GitHub Actions
(`windows-install`) installiert das Portal zusätzlich in einem echten IIS unter
einem lokalen Dienstkonto, legt einen Bereich über die Weboberfläche an, löst
eine Sofort-Replikation aus und prüft Ergebnis, Befehl danach und Verlauf. Dann
recycelt sie den App-Pool während eines laufenden Gesamtlaufs (der Lauf muss
fertig werden), bricht einen Lauf ab und startet den Wächter.
