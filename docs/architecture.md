# Architektur

Dieses Dokument beschreibt, wie owui-folder-sync aufgebaut ist und betrieben
wird. Es hält die Entscheidungen fest, die mit dem Fachbereich abgestimmt
wurden (Stand: Dezember 2026).

## Ziel in einem Satz

Ausgewählte Ordner auf den Fileservern werden **einmal täglich und nur in eine
Richtung** (Fileserver → Open WebUI) in Wissenssammlungen repliziert. Jede
Sammlung ist nur für die zuständigen Bereiche **lesend** freigegeben.

## Grundprinzipien

1. **Der Fileserver bleibt führend.** Die Mitarbeitenden arbeiten weiter auf dem
   Fileserver. In Open WebUI wird nichts von Hand gepflegt, was der Sync
   verwaltet.
2. **oikb ergänzen statt nachbauen.** Die Übertragung der Dateien übernimmt
   [oikb](https://github.com/open-webui/oikb), das Sync-Werkzeug des
   Open-WebUI-Projekts. Wir bauen nur, was oikb nicht kann.
3. **Lieber nichts tun als falsch löschen.** Im Zweifel (Share nicht erreichbar,
   Ordner plötzlich leer, ungewöhnlich viele Löschungen) bleibt die Sammlung
   unverändert und es wird ein Alarm ausgelöst.

## Was oikb kann und was fehlt

Grundlage ist oikb 0.6.1 (benötigt Open WebUI ab 0.9.6).

| Aufgabe | oikb | owui-folder-sync |
| --- | --- | --- |
| Ordner rekursiv einlesen, Prüfsumme (SHA-256) je Datei | ✅ | – |
| Nur neue und geänderte Dateien hochladen | ✅ | – |
| Auf dem Fileserver gelöschte Dateien aus der Sammlung entfernen | ✅ (immer, nicht abschaltbar) | Schutz vor Massenlöschung |
| Ordnerstruktur innerhalb der Sammlung abbilden | ✅ | – |
| Sammlung **anlegen** | ❌ (braucht eine fertige `kb-id`) | ✅ |
| Unterordner der 1. Ebene als eigene Sammlungen erkennen | ❌ | ✅ |
| **Leserechte** für Gruppen setzen | ❌ | ✅ |
| Verwaiste Sammlungen erkennen und melden | ❌ | ✅ |
| Täglicher Lauf, Logging, Alarm | teilweise (Daemon) | ✅ (Aufgabenplanung) |

Für die Lücken braucht owui-folder-sync nur wenige, stabile Aufrufe der
Open-WebUI-API:

| Zweck | Aufruf |
| --- | --- |
| Gruppen auflisten (Name → ID) | `GET /api/v1/groups/` |
| Sammlungen auflisten | `GET /api/v1/knowledge/` |
| Sammlung anlegen | `POST /api/v1/knowledge/create` |
| Leserechte setzen | `POST /api/v1/knowledge/{id}/access/update` |
| Beschreibung ändern (Markierung „verwaist“) | `POST /api/v1/knowledge/{id}/update` |

Alles andere (Diff, Upload, Löschen von Dateien) läuft ausschließlich über oikb.

## Überblick

```text
                 Windows Server (AD-Domäne)
                 Aufgabenplanung, täglich, läuft als gMSA
                 ┌──────────────────────────────────────────────┐
\\fs01\...  ◄────┤ owui-folder-sync                             │
 (SMB, nur       │  1. config.yaml lesen                        │
  lesen)         │  2. Quellordner ermitteln                    │
                 │  3. Sammlungen anlegen, Leserechte setzen ───┼──► Open WebUI
                 │  4. je Sammlung: oikb Probelauf → Prüfung    │     (HTTPS,
                 │  5. je Sammlung: oikb Sync ──────────────────┼──►  API-Key)
                 │  6. verwaiste Sammlungen markieren           │
                 │  7. Zusammenfassung, Log, Exit-Code          │
                 └──────────────────────────────────────────────┘
```

## Komponenten

| Modul | Aufgabe |
| --- | --- |
| `config` | `config.yaml` laden und prüfen (Schema, Pflichtfelder, doppelte Namen) |
| `discovery` | Aus den Einträgen die konkrete Liste der Quellordner bilden |
| `owui` | Kleiner Client für die oben genannten Open-WebUI-Aufrufe |
| `reconcile` | Sammlungen anlegen, Rechte angleichen, verwaiste Sammlungen markieren |
| `sync` | oikb je Sammlung aufrufen, inkl. Probelauf und Löschschutz |
| `state` | Zuordnung Quellordner → Sammlungs-ID lokal speichern |
| `cli` | Einstiegspunkt `owui-folder-sync run` / `plan` / `validate` |

### Sprache und Laufzeit

- **Python** (aktuell 3.14), weil oikb ein Python-Paket ist (≥ 3.11) und direkt
  als Bibliothek eingebunden werden kann.
- oikb wird **auf eine exakte Version gepinnt**. Wir nutzen seine Python-Funktion
  `run_sync(client, FilesystemConnector(pfad), kb_id, dry_run=…)`. Sie liefert ein
  strukturiertes Ergebnis (hinzugefügt, geändert, gelöscht, Fehler), sodass wir
  keine Konsolenausgabe auswerten müssen. Da das keine offiziell dokumentierte
  Schnittstelle ist, wird jedes oikb-Update erst mit dem Integrationstest (siehe
  unten) geprüft, bevor der Pin angehoben wird.
- Paketverwaltung mit `uv` und Lockfile. Auf dem Server liegt eine eigene
  virtuelle Umgebung.

## Konfiguration

Eine Datei `config.yaml` (ohne Geheimnisse) beschreibt, was synchronisiert wird.
Beispiel:

```yaml
openwebui:
  url: https://openwebui.example.local
  api_key_file: C:\ProgramData\owui-folder-sync\api-key.dpapi

defaults:
  include: ["*.pdf", "*.docx", "*.xlsx", "*.pptx", "*.txt", "*.md"]
  max_file_size: 50mb
  max_delete_ratio: 0.3   # mehr als 30 % Löschungen → Sammlung nicht anfassen

sources:
  # Modus "folder": ein Ordner wird genau eine Sammlung
  - name: "Vertrieb – Handbuch"
    path: \\fs01\Vertrieb\Handbuch
    mode: folder
    read_groups: ["OWUI-KB-Vertrieb"]

  # Modus "subfolders": jeder Unterordner der 1. Ebene wird eine Sammlung
  - name: "Technik – {subfolder}"
    path: \\fs01\Technik\Doku
    mode: subfolders
    exclude: ["_Archiv", "Vorlagen"]
    read_groups: ["OWUI-KB-Technik"]
```

Regeln:

- `name` ist der Anzeigename der Sammlung in Open WebUI. Im Modus `subfolders`
  wird `{subfolder}` durch den Ordnernamen ersetzt.
- `read_groups` enthält **Gruppennamen**, wie sie in Open WebUI heißen. Das Tool
  löst sie in IDs auf. Existiert eine Gruppe nicht, wird die betroffene Sammlung
  weder angelegt noch geändert und der Lauf meldet einen Fehler.
- Ein Ordner darf nur von einem Eintrag erfasst werden. Überschneidungen
  (z. B. ein Einzelordner innerhalb eines Unterordner-Eintrags) lehnt
  `validate` ab.
- `exclude` gibt es nur im Modus `subfolders`: Es nennt Unterordner der 1. Ebene,
  die keine eigene Sammlung werden (ohne Groß-/Kleinschreibung, `*` und `?` als
  Platzhalter erlaubt).
- `include`, `max_file_size` und `max_delete_ratio` stehen unter `defaults` und
  lassen sich je Eintrag überschreiben. `include` und `max_file_size` werden an
  oikb weitergereicht; ohne Angabe überträgt oikb alle Dateien. Einzelne Dateien
  oder Ordner innerhalb einer Sammlung schließt eine `.oikbignore`-Datei im
  Quellordner aus, die oikb auswertet. Office-Sperrdateien
  (`~$…`), versteckte Dateien und `Thumbs.db` überspringt oikb ohnehin.

## Sammlungen und Rechte

### Identität einer Sammlung

Jeder Quellordner hat einen stabilen Schlüssel: den normalisierten UNC-Pfad
(klein geschrieben, ohne abschließenden Backslash).

- Die Zuordnung Schlüssel → Sammlungs-ID liegt lokal in
  `C:\ProgramData\owui-folder-sync\state.json`.
- Zusätzlich trägt die Beschreibung jeder Sammlung eine Markierung
  `[owui-folder-sync:<kurzer Hash des Schlüssels>]`. Geht die lokale Datei
  verloren, lässt sich die Zuordnung daraus wiederherstellen. Sammlungen ohne
  diese Markierung fasst das Tool nie an.

### Rechte

- Besitzer aller Sammlungen ist ein eigenes **Open-WebUI-Dienstkonto mit
  Admin-Rolle**. Damit kann es Gruppen frei Leserechte geben.
- Je Fachbereich, der synchronisieren möchte, wird eine **eigene AD-Gruppe**
  angelegt (z. B. `OWUI-KB-Vertrieb`). Diese Gruppen müssen in Open WebUI
  vorhanden sein, z. B. über die LDAP- oder SSO-Gruppensynchronisation von Open
  WebUI.
- Die Rechte werden **deklarativ** gesetzt: Jede Sammlung erhält genau die in
  `read_groups` genannten Gruppen mit Leserecht, nichts weiter. Von Hand in Open
  WebUI ergänzte Rechte werden beim nächsten Lauf wieder entfernt. Schreibrechte
  vergibt das Tool nie.

### Verwaiste Sammlungen

Verschwindet ein Quellordner (gelöscht, umbenannt oder aus `config.yaml`
entfernt), wird die zugehörige Sammlung **nicht gelöscht**:

- Die Beschreibung erhält den Zusatz `VERWAIST seit <Datum>`.
- Der Lauf protokolliert eine Warnung und führt die Sammlung in der
  Zusammenfassung auf.
- Ein Admin entscheidet und löscht bei Bedarf von Hand in Open WebUI.

Ein umbenannter Unterordner erscheint damit als neue Sammlung (wird neu
indexiert), die alte bleibt als „verwaist“ bestehen. Taucht der Ordner wieder
auf, wird die Markierung entfernt und die Sammlung weiter genutzt.

## Ablauf eines Laufs

1. **Konfiguration** laden und prüfen. Bei Fehlern sofort abbrechen.
2. **Quellordner ermitteln.** Ist ein Wurzelpfad (Share) nicht erreichbar, werden
   alle Sammlungen dieses Eintrags übersprungen. Fehlende Unterordner gelten dann
   **nicht** als verwaist.
3. **Abgleich in Open WebUI:** fehlende Sammlungen anlegen, Rechte angleichen,
   verwaiste Sammlungen markieren.
4. **Probelauf je Sammlung** mit oikb (`dry_run=True`) und **Löschschutz:**
   - Quellordner leer, aber Sammlung hat Dateien → überspringen, Alarm.
   - Anteil der zu löschenden Dateien > `max_delete_ratio` → überspringen, Alarm.
5. **Sync je Sammlung** mit oikb. Die Sammlungen laufen nacheinander; ein Fehler
   in einer Sammlung stoppt die anderen nicht.
6. **Zusammenfassung** schreiben und mit passendem Exit-Code beenden.

Für eine Freigabe nach einem Alarm (z. B. ein Bereich hat bewusst viel
aufgeräumt) gibt es `owui-folder-sync run --source <name> --allow-mass-delete`.

### Bekannte Eigenheit von oikb

Kann oikb eine einzelne Datei nicht lesen (z. B. gesperrt oder fehlende
NTFS-Rechte), bricht der Scan der **ganzen** Sammlung ab. owui-folder-sync
fängt das ab und meldet Datei und Sammlung. Ziel ist, das Problem zusätzlich
upstream bei oikb zu melden (Datei überspringen statt abbrechen).

## Betrieb

| Thema | Entscheidung |
| --- | --- |
| Server | Windows Server in derselben AD-Domäne wie die Fileserver |
| Start | **Aufgabenplanung**, täglich nachts (z. B. 02:00), kein Dauerdienst |
| Konto | **gMSA** (Group Managed Service Account), Recht „Als Batchauftrag anmelden“ |
| Zugriff Fileserver | SMB über UNC-Pfade, Kerberos über das gMSA, nur **Lese**rechte (Share + NTFS) |
| Zugriff Open WebUI | HTTPS mit API-Key des Admin-Dienstkontos |
| API-Key | Mit DPAPI für das gMSA verschlüsselt in `C:\ProgramData\owui-folder-sync\`, NTFS-Rechte nur für gMSA und Admins |
| Parallelität | Ein Lauf zur Zeit (Sperrdatei). Läuft der Vorgänger noch, endet der neue Lauf mit Warnung |
| Installation | Python-Umgebung unter `C:\Program Files\owui-folder-sync\`, Konfiguration unter `C:\ProgramData\owui-folder-sync\` |

Der oikb-Daemon (eigener Scheduler mit HTTP-Schnittstelle) ist für einen
täglichen Lauf nicht nötig. Die Aufgabenplanung braucht keinen offenen Port und
ist für Windows-Admins vertraut.

## Logging und Überwachung

- **Logdatei** im JSON-Format (eine Zeile je Ereignis) unter
  `C:\ProgramData\owui-folder-sync\logs\`, täglich rotiert, 30 Tage aufbewahrt.
- **Windows-Ereignisprotokoll** (Quelle `owui-folder-sync`): ein Eintrag je Lauf
  mit Zusammenfassung; Warnungen und Fehler mit eigener Ereignis-ID, damit die
  vorhandene Überwachung darauf reagieren kann.
- **Exit-Codes** für die Aufgabenplanung:

| Code | Bedeutung |
| --- | --- |
| 0 | Alles erfolgreich |
| 1 | Lauf vollständig, aber mit Warnungen (verwaiste Sammlungen, übersprungene Dateien) |
| 2 | Mindestens eine Sammlung fehlgeschlagen oder durch den Löschschutz übersprungen |
| 3 | Lauf abgebrochen (Konfiguration fehlerhaft, Open WebUI nicht erreichbar, Sperre) |

- Optional: Benachrichtigung per Webhook (z. B. Teams) bei Code ≥ 2.

## Tests

| Ebene | Inhalt | Wo |
| --- | --- | --- |
| Unit-Tests (pytest) | Konfiguration, Ordnerermittlung, Namensschema, Löschschutz, Zustand; Open WebUI und oikb gemockt | lokal und in GitHub Actions |
| Integrationstest | Echte Open WebUI (gepinnte Version) in Docker, Testordner auf der Platte; prüft Anlegen, Rechte, Sync, Löschung, verwaist, Löschschutz | GitHub Actions bzw. Cloud-Sandbox |
| Abnahme auf Windows | UNC-Pfade, gMSA, Aufgabenplanung, Ereignisprotokoll gegen eine Test-Instanz | einmalig und vor größeren Updates auf einem Test-Server |

Ein Samba-Container ist für die Integrationstests nicht nötig: oikb sieht nur
einen Dateipfad. Die Windows-spezifischen Teile werden in der Abnahme geprüft.

## Offene Punkte

- Welche Dateitypen und welche Maximalgröße sollen übertragen werden? Die Werte
  im Beispiel oben sind ein Vorschlag.
- Auf welchem Weg kommen die AD-Gruppen nach Open WebUI (LDAP oder SSO)? Das
  muss vor dem ersten Bereich eingerichtet sein.
- Welcher Kanal für Alarme (nur Ereignisprotokoll oder zusätzlich Teams/E-Mail)?
