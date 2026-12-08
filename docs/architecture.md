# Architektur

Dieses Dokument beschreibt, wie owui-folder-sync aufgebaut ist und betrieben
wird. Es hält die Entscheidungen fest, die mit dem Fachbereich abgestimmt
wurden (Stand: Dezember 2026).

## Ziel in einem Satz

Ausgewählte Ordner auf den Fileservern werden **zeitgesteuert (in der Regel
einmal täglich) und nur in eine Richtung** (Fileserver → Open WebUI) in
Wissenssammlungen repliziert. Jede Sammlung ist nur für die zuständigen Bereiche
**lesend** freigegeben (optional mit Schreibrecht für einzelne Gruppen, damit sie
den Inhalt der Sammlung sehen). Bereiche pflegen Admins und Fachbereiche im
Self-Service-Portal; dort lassen sich Läufe auch sofort starten und abbrechen.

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
| **Lese- und Schreibrechte** für Gruppen setzen | ❌ | ✅ |
| Verwaiste Sammlungen erkennen, melden und auf Wunsch löschen | ❌ | ✅ |
| Ein Modell je Sammlung aus einer Vorlage | ❌ | ✅ |
| Zeitpläne, Sofort-Replikation, Abbrechen, Logging, Alarm | teilweise (Daemon) | ✅ (Portal bzw. Aufgabenplanung) |

Für die Lücken braucht owui-folder-sync nur wenige, stabile Aufrufe der
Open-WebUI-API:

| Zweck | Aufruf |
| --- | --- |
| Erreichbarkeit, API-Key und Admin-Rolle prüfen | `GET /api/v1/users/default/permissions` |
| Gruppen auflisten (Name → ID) | `GET /api/v1/groups/` |
| Fehlende Gruppe anlegen | `POST /api/v1/groups/create` |
| Sammlungen auflisten (seitenweise) | `GET /api/v1/knowledge/?page=n` |
| Sammlung anlegen | `POST /api/v1/knowledge/create` |
| Rechte setzen (Lesen, Schreiben) | `POST /api/v1/knowledge/{id}/access/update` |
| Name/Beschreibung ändern | `POST /api/v1/knowledge/{id}/update` |
| Verwaiste Sammlung löschen (nur ausdrücklich) | `DELETE /api/v1/knowledge/{id}/delete` |
| Modell lesen (404 = fehlt) | `GET /api/v1/models/model?id=…` |
| Modell anlegen, angleichen, Rechte setzen, löschen | `POST /api/v1/models/create`, `…/models/model/update`, `…/models/model/access/update`, `…/models/model/delete` |

Alles andere (Diff, Upload, Löschen einzelner Dateien) läuft ausschließlich über
oikb.
Geprüft mit Open WebUI 0.13.5.

### Voraussetzungen in Open WebUI

- API-Keys sind eingeschaltet (`ENABLE_API_KEYS=true`). Ist die Einschränkung
  der Endpunkte für API-Keys aktiv, müssen die Pfade oben und die
  oikb-Pfade (`/api/v1/knowledge/…`, `/api/v1/files/…`) freigegeben sein, mit
  Modellvorlagen auch `/api/v1/models/…`.
- Das Dienstkonto hat die Rolle **admin** und einen API-Key.
- OIDC-Gruppenverwaltung ist eingeschaltet (`ENABLE_OAUTH_GROUP_MANAGEMENT=true`,
  Gruppen-Claim aus ADFS), siehe [Gruppen aus ADFS](#gruppen-aus-adfs-über-oidc).

## Überblick

```text
                 Windows Server (AD-Domäne), Dienstkonto (gMSA)
                 Portal im IIS: Zeitpläne, Sofort-Replikation
                 (ohne Portal: Aufgabenplanung, täglich)
                 ┌──────────────────────────────────────────────┐
\\fs01\...  ◄────┤ owui-folder-sync                             │
 (SMB, nur       │  1. config.yaml und Bereiche (portal.db)     │
  lesen)         │  2. Quellordner ermitteln                    │
                 │  3. Sammlungen anlegen, Rechte setzen ───────┼──► Open WebUI
                 │  4. Modelle aus der Vorlage (optional) ──────┼──►  (HTTPS,
                 │  5. je Sammlung: oikb Probelauf → Prüfung    │     API-Key)
                 │  6. je Sammlung: oikb Sync ──────────────────┼──►
                 │  7. verwaiste Sammlungen melden              │
                 │  8. Zusammenfassung, Verlauf, Log, Exit-Code │
                 └──────────────────────────────────────────────┘
```

## Komponenten

| Modul | Aufgabe |
| --- | --- |
| `config` | `config.yaml` laden und prüfen (Schema, Pflichtfelder, doppelte Namen) |
| `discovery` | Aus den Einträgen die konkrete Liste der Quellordner bilden |
| `owui` | Kleiner Client für die oben genannten Open-WebUI-Aufrufe |
| `reconcile` | Gruppen auflösen/anlegen, Sammlungen anlegen, Rechte angleichen, verwaiste Sammlungen melden |
| `models` | Modell je Sammlung aus der Modellvorlage anlegen, Wissen und Rechte angleichen |
| `sync` | Quellordner einlesen und filtern, oikb-Probelauf, Löschschutz, oikb-Sync |
| `state` | Zuordnung Quellordner → Sammlungs-ID lokal speichern |
| `alerts` | Alarme hinter einer kleinen Schnittstelle (heute Log und Windows-Ereignisprotokoll) |
| `logs` | JSON-Logdatei mit täglicher Rotation, Konsolenausgabe |
| `runtime` | Ablageorte, API-Key (DPAPI), Sperre gegen parallele Läufe |
| `runner` | Ablauf von `plan` und `run`, Abbrechen und Stand für das Portal, Zusammenfassung, Exit-Code |
| `portal` | Portal-Datenbank `portal.db`: Bereiche lesen, Aufträge abholen, Stand und Verlauf schreiben |
| `jobqueue` | `run --queued`: Aufträge aus dem Portal (Zeitpläne, Sofort-Replikation) nacheinander abarbeiten |
| `watchdog` | `portal check-scheduler`: meldet, wenn die Zeitsteuerung im Portal steht (Ereignis 2010) |
| `hooks` | Befehle vor und nach der Replikation eines Eintrags |
| `cli` | Einstiegspunkt `owui-folder-sync validate` / `plan` / `run` / `orphans` / `store-api-key` / `portal init-db` / `portal check-scheduler` / `portal ensure-schedule` |
| `orphans` | Verwaiste Sammlungen auflisten und auf ausdrücklichen Wunsch löschen |

Dazu kommt das **Self-Service-Portal** (ASP.NET Core im IIS, `portal/`), über das
Admins Bereiche anlegen und Fachbereiche ihre Unterordner, Dateitypen und
Ausschlüsse pflegen. Es ist in [portal.md](portal.md) beschrieben.

### Sprache und Laufzeit

- **Python** (aktuell 3.14), weil oikb ein Python-Paket ist (≥ 3.11) und direkt
  als Bibliothek eingebunden werden kann.
- oikb wird **auf eine exakte Version gepinnt**. Wir nutzen von oikb den
  `FilesystemConnector` (Ordner einlesen, Prüfsummen, `.oikbignore`), den
  `OikbClient` (`sync_diff` für den Probelauf) und `run_sync(…)` für den Sync. Sie
  liefern strukturierte Ergebnisse (hinzugefügt, geändert, gelöscht, Fehler),
  sodass wir keine Konsolenausgabe auswerten müssen. Da das keine offiziell dokumentierte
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
  create_missing_groups: true   # Vorgabe
  # timeout: 120                # Sekunden je Anfrage, Vorgabe 120

# runtime:                      # optional, Vorgabe unter Windows:
#   state_dir: C:\ProgramData\owui-folder-sync
#   log_dir: C:\ProgramData\owui-folder-sync\logs

defaults:
  include: ["*.pdf", "*.docx", "*.xlsx", "*.pptx", "*.txt", "*.md"]
  max_file_size: 1gb          # Vorgabe: 1gb, also praktisch ohne Grenze
  max_delete_ratio: 0.3       # mehr als 30 % Löschungen → Sammlung nicht anfassen
  delete_guard_min_files: 5   # … sofern mindestens 5 Dateien gelöscht würden

sources:
  # Modus "folder": ein Ordner wird genau eine Sammlung
  - name: "Vertrieb – Handbuch"
    path: \\fs01\Vertrieb\Handbuch
    mode: folder
    read_groups: ["OWUI-KB-Vertrieb"]
    description: "Vertriebshandbuch mit Preisen, Prozessen und Vorlagen"

  # Modus "subfolders": jeder Unterordner der 1. Ebene wird eine Sammlung
  - name: "Technik – {subfolder}"
    path: \\fs01\Technik\Doku
    mode: subfolders
    exclude: ["_Archiv", "Vorlagen"]
    read_groups: ["OWUI-KB-Technik"]
    include: ["*.pdf", "*.txt"]   # überschreibt die Vorgabe für diesen Eintrag
    max_file_size: 200mb
```

Regeln:

- `name` ist der Anzeigename der Sammlung in Open WebUI. Im Modus `subfolders`
  wird `{subfolder}` durch den Ordnernamen ersetzt.
- `read_groups` enthält **Gruppennamen**, exakt so, wie ADFS sie im
  Gruppen-Claim liefert (Groß-/Kleinschreibung zählt). Das Tool löst sie in IDs
  auf und legt fehlende Gruppen an (siehe
  [Gruppen aus ADFS](#gruppen-aus-adfs-über-oidc)).
- `write_groups` (optional) nennt Gruppen, die Lese- **und Schreibrecht** an den
  Sammlungen bekommen. Open WebUI zeigt den Inhalt einer Sammlung (die
  eingelesenen Dateien) nur mit Schreibrecht; dafür ist die Liste gedacht.
  Änderungen, die diese Gruppen in Open WebUI an der Sammlung vornehmen,
  überschreibt der nächste Lauf. Namen und Anlegen wie bei `read_groups`.
- `description` (optional) ist die Beschreibung der Sammlung in Open WebUI. Open
  WebUI und die Sprachmodelle nutzen Name und Beschreibung, um die passende
  Sammlung zu wählen. Deshalb steht dort **nur dieser Text** (ohne Angabe bleibt
  sie leer), keine Kennung und kein Status des Tools.
- Ein Ordner darf nur von einem Eintrag erfasst werden. Überschneidungen
  (z. B. ein Einzelordner innerhalb eines Unterordner-Eintrags) lehnt
  `validate` ab.
- `exclude` gibt es nur im Modus `subfolders`: Es nennt Unterordner der 1. Ebene,
  die keine eigene Sammlung werden (ohne Groß-/Kleinschreibung, `*` und `?` als
  Platzhalter erlaubt).
- `disabled_subfolders` nennt ausgeschaltete Unterordner der 1. Ebene (im Portal
  „Unterordner an/aus“). Im Modus `folder` fällt ihr Inhalt aus der Sammlung, im
  Modus `subfolders` werden sie keine Sammlung.
- `include`, `ignore`, `max_file_size`, `max_delete_ratio` und
  `delete_guard_min_files` stehen unter `defaults` und lassen sich **je Eintrag
  überschreiben**. Ein Wert
  am Eintrag ersetzt die Vorgabe vollständig (Listen werden nicht
  zusammengeführt).
- `include` ist eine **Positivliste** (Whitelist) von Dateimustern. Verglichen
  wird ohne Groß-/Kleinschreibung, `*.pdf` trifft also auch `Bericht.PDF`. Ein
  Muster ohne `/` gilt für den Dateinamen, ein Muster mit `/` für den Pfad
  innerhalb des Quellordners (z. B. `Handbuch/*.md`). Ohne `include` werden alle
  Dateitypen übertragen; eine leere Liste lehnt `validate` ab.
- `max_file_size` begrenzt die Größe je Datei (`512kb`, `200mb`, `1gb` oder
  Bytes). Die Vorgabe ist **1 GB** und greift damit praktisch nicht; das Limit
  ist vorbereitet, falls es später gebraucht wird. Zu große Dateien werden
  übersprungen und als Warnung gemeldet. Steht vor Open WebUI ein IIS mit
  Standardeinstellung, nimmt er nur Uploads bis etwa 28,6 MB an; dann
  `max_file_size: 28mb` setzen (siehe Fehlersuche in
  [installation-windows.md](installation-windows.md#upload-grenze-am-proxy)).
- Den Filter wendet owui-folder-sync auf die von oikb eingelesene Dateiliste an,
  bevor oikb den Unterschied zur Sammlung berechnet. Eine Datei, die aus dem
  Filter fällt (z. B. weil `include` enger wird), wird deshalb aus der Sammlung
  entfernt; der Löschschutz greift auch hier.
- `ignore` ist die **Ausschlussliste** für Ordner- und Dateinamen (ohne
  Groß-/Kleinschreibung, `*` und `?`). Ein Muster ohne `/` gilt für jeden
  Bestandteil des Pfads (`_Archiv` schließt den Ordner überall aus, `*.tmp` die
  Dateien), mit `/` für den Pfad im Quellordner (`Handbuch/alt`), mit `/` am Ende
  nur für Ordner (`*_flat/`). Ausgeschlossene Ordner werden gar nicht erst
  eingelesen; im Modus `subfolders` wird ein ausgeschlossener Unterordner der
  1. Ebene keine Sammlung. Der Probelauf nennt je Sammlung die Ordner, die nicht
  eingelesen wurden.
- Zusätzlich wertet oikb eine `.oikbignore`-Datei im Quellordner aus.
  Office-Sperrdateien (`~$…`), versteckte Dateien und `Thumbs.db` überspringt
  oikb ohnehin.
- `model_template` (optional) erzeugt je Sammlung ein Modell, siehe
  [Ein Modell je Sammlung](#ein-modell-je-sammlung-model_template).
- `hooks` (optional) sind Befehle vor und nach der Replikation eines Eintrags,
  siehe [portal.md](portal.md#befehle-vor-und-nach-der-replikation).

## Sammlungen und Rechte

### Identität einer Sammlung

Jeder Quellordner hat einen stabilen Schlüssel: den normalisierten UNC-Pfad
(klein geschrieben, ohne abschließenden Backslash).

- Die Zuordnung Schlüssel → Sammlungs-ID liegt nur lokal in
  `C:\ProgramData\owui-folder-sync\state.json` (bei Bereichen aus dem Portal
  zusätzlich in `portal.db`). In Open WebUI wird nichts dafür gespeichert, weil
  die Beschreibung den Sprachmodellen gehört.
- Sammlungen, die nicht in `state.json` stehen, fasst das Tool nie an, auch wenn
  sie denselben Namen tragen. Gibt es in Open WebUI schon eine fremde Sammlung
  mit demselben Namen, legt das Tool trotzdem eine eigene an und meldet eine
  **Warnung** (Ereignis 2011): Namen ändern oder die vorhandene mit `adopt`
  übernehmen.
- **`state.json` gehört in die Datensicherung.** Geht sie verloren, stellt der
  nächste Lauf die Zuordnung der Portal-Bereiche aus `portal.db` wieder her.
  Für Einträge aus `config.yaml` würden neue Sammlungen angelegt; vorher die
  vorhandenen mit `adopt` wieder zuordnen (`plan` zeigt `[neu]`, wenn etwas
  fehlt).
- Ältere Versionen haben eine Markierung `[owui-folder-sync:…]` und
  „VERWAIST seit …“ in die Beschreibung geschrieben. Der erste Lauf mit dieser
  Version übernimmt die Zuordnung daraus in `state.json` und entfernt den Text.
- Name und Beschreibung werden wie die Rechte deklarativ gesetzt: Ändert sich
  `name` in der Konfiguration, wird die Sammlung umbenannt, nicht neu angelegt.
- **Ordner umgezogen** (`path` eines Eintrags geändert, z. B. neuer Fileserver
  oder anderer Servername): Hat ein Ordner noch keine Sammlung, sucht das Tool
  eine Zuordnung **desselben Eintrags** (gleicher `name`), deren Ordner nicht
  mehr konfiguriert ist. Im Modus `folder` ist das die eine Sammlung des
  Eintrags, im Modus `subfolders` die des gleichnamigen Unterordners. Ist die
  Wahl eindeutig, zieht die Sammlung mit um (`plan` zeigt `[Ordner umgezogen]`),
  übertragen wird nur der Unterschied. Ändern sich `path` und `name` zugleich,
  entstehen neue Sammlungen.

### Ein Modell je Sammlung (`model_template`)

Optional bekommt jede Sammlung eines Eintrags bzw. Bereichs ein eigenes Modell
in Open WebUI, damit sich Teams direkt „ihr“ Modell aussuchen können:

```yaml
  - name: "Technik – {subfolder}"
    path: \\fs01\Technik\Doku
    mode: subfolders
    read_groups: ["OWUI-KB-Technik"]
    model_template: "vorlage-technik"   # ID eines Modells in Open WebUI
```

- **Vorlage** ist ein normales Modell in Open WebUI (Arbeitsbereich → Modelle),
  gebaut mit allem, was die Oberfläche bietet: Grundmodell, Systemprompt,
  Parameter, Werkzeuge, Fähigkeiten, Vorschläge, Bild. Die Vorlage selbst am
  besten nur für Admins freigeben. Sie muss auf einem Grundmodell beruhen.
- **Anlegen** (einmalig je Sammlung): Kopie der Vorlage mit dem Namen der
  Sammlung und der festen ID `owui-folder-sync-<Hash des Ordners>`. Im
  Systemprompt und in der Beschreibung werden `{name}`, `{description}` und
  `{subfolder}` ersetzt. Als Wissen hängt die Sammlung daran (zusätzlich zu
  Wissen, das schon an der Vorlage hängt), die Rechte sind die der Sammlung.
- **Danach** prüft jeder Lauf nur noch, ob die Sammlung als Wissen angehängt ist
  und die Rechte stimmen, und gleicht beides an. Name, Prompt, Parameter und
  alles andere dürfen Fachbereiche in Open WebUI ändern; spätere Änderungen an
  der Vorlage wirken nicht auf schon angelegte Modelle. Wird das Modell von Hand
  gelöscht, legt der nächste Lauf es neu an.
- **Vorlage entfernt:** Das Modell bleibt in Open WebUI, wird aber nicht mehr
  gepflegt (Warnung im Lauf). **Sammlung verwaist:** Das Modell gehört weiter
  dazu und wird mit `orphans --delete` bzw. im Portal unter „Verwaist“
  zusammen mit der Sammlung gelöscht.
- Fehlt die Vorlage oder schlägt etwas am Modell fehl, meldet der Lauf eine
  Warnung (Ereignis 2012); die Sammlung selbst wird trotzdem synchronisiert.
- Die Zuordnung Sammlung → Modell steht in `state.json` (und `portal.db`).

### Vorhandene Sammlungen übernehmen

Gibt es für einen Ordner schon eine von Hand gepflegte Sammlung, kann das Tool
sie übernehmen, statt eine neue anzulegen. Dazu bekommt der Eintrag `adopt` mit
der ID der Sammlung (zu sehen in der Adresse der Sammlung in Open WebUI,
`…/workspace/knowledge/<ID>`):

```yaml
  - name: "Vertrieb – Handbuch"
    path: \\fs01\Vertrieb\Handbuch
    mode: folder
    read_groups: ["OWUI-KB-Vertrieb"]
    adopt: "3f0c…-ID-der-Sammlung"

  - name: "Technik – {subfolder}"
    path: \\fs01\Technik\Doku
    mode: subfolders
    read_groups: ["OWUI-KB-Technik"]
    adopt:                       # Unterordner → ID (ohne Groß-/Kleinschreibung)
      Anlage-A: "8b21…"
      Anlage-B: "c94e…"
```

Ablauf:

1. `owui-folder-sync plan` zeigt je übernommener Sammlung, was sich ändert:
   bisheriger und künftiger Name, welche Rechte entfallen und welche neu
   dazukommen, wie viele Dateien neu, geändert, gelöscht oder unverändert sind,
   welche Dateien an anderer Stelle neu hochgeladen werden und die Namen der
   Dateien, die entfernt würden.
2. Der erste `run` setzt Name, Beschreibung und Rechte aus der
   Konfiguration und gleicht den Inhalt an. Ab dann ist die Sammlung eine
   normale, verwaltete Sammlung; `adopt` darf stehen bleiben oder entfernt
   werden.

Was mit den vorhandenen Dateien passiert (geprüft mit Open WebUI 0.13.5 und
oikb 0.6.1): Open WebUI vergleicht über **Ordner innerhalb der Sammlung,
Dateiname und SHA-256 des Inhalts**. Beim normalen Hochladen in der Oberfläche
speichert Open WebUI diesen Hash bereits.

| Datei in der Sammlung | Ergebnis |
| --- | --- |
| gleicher Name, gleicher Inhalt, gleicher Ordner wie auf dem Fileserver | bleibt, wird **nicht** neu hochgeladen |
| gleicher Name und Ordner, anderer Inhalt (oder ohne Hash, z. B. aus alten Versionen) | wird einmal ersetzt |
| gleicher Name, aber anderer Ordner (typisch: in der Oberfläche flach hochgeladen, auf dem Fileserver in Unterordnern) | wird entfernt und am richtigen Ort neu hochgeladen |
| gibt es auf dem Fileserver nicht (oder fällt aus dem Filter) | wird entfernt |

Danach spiegelt die Sammlung den Ordner: Was nur in der Sammlung lag, ist weg.

Weitere Regeln:

- Der **Löschschutz** gilt auch bei der Übernahme. Er zählt nur Dateien, die
  wirklich verschwinden; eine Datei, die unter gleichem Namen an anderer Stelle
  neu hochgeladen wird, zählt nicht als Löschung. Sperrt er, werden Name und
  Rechte trotzdem übernommen, die Dateien bleiben unverändert. Freigabe wie
  sonst mit `run --source <Name> --allow-mass-delete`.
- Gehört die Sammlung laut `state.json` schon zu einem anderen Quellordner,
  oder gibt es die ID nicht, wird nichts übernommen und ein Fehler gemeldet.
- Nennt `adopt` einen Unterordner, den es nicht gibt, meldet der Lauf eine
  Warnung.
- **Besitzer** bleibt, wer die Sammlung angelegt hat (die API kann den
  Besitzer nicht ändern). Dieses Konto behält damit Schreibzugriff. Soll nur
  noch der Sync schreiben, die Sammlung besser neu anlegen lassen oder den
  Besitzer bitten, nichts mehr von Hand zu ändern.

### Rechte

- Besitzer aller Sammlungen ist ein eigenes **Open-WebUI-Dienstkonto mit
  Admin-Rolle**. Damit kann es Gruppen frei Lese- und Schreibrechte geben.
- Je Fachbereich, der synchronisieren möchte, wird eine **eigene AD-Gruppe**
  angelegt (z. B. `OWUI-KB-Vertrieb`), die ADFS beim Anmelden als Gruppen-Claim
  mitliefert.
- Die Rechte werden **deklarativ** gesetzt: Jede Sammlung erhält genau die in
  `read_groups` genannten Gruppen mit Leserecht und die in `write_groups`
  genannten mit Lese- und Schreibrecht, nichts weiter. Von Hand in Open WebUI
  ergänzte Rechte werden beim nächsten Lauf wieder entfernt. Modelle aus
  `model_template` bekommen dieselben Rechte wie ihre Sammlung; Schreibgruppen
  können das Modell also ändern (Wissen und Rechte gleicht der Sync wieder an).

### Gruppen aus ADFS über OIDC

Die Anwender melden sich per OIDC über ADFS an Open WebUI an. ADFS liefert die
Gruppen im Token; Open WebUI legt fehlende Gruppen dabei selbst an und trägt den
Benutzer ein. Die Zuordnung läuft **über den exakten Gruppennamen**
(geprüft im Quellcode von Open WebUI 0.13.5, `update_user_groups`).

Daraus folgt eine Lücke: Solange sich noch niemand aus einer Gruppe angemeldet
hat, gibt es die Gruppe in Open WebUI nicht, und das Tool könnte keine
Leserechte vergeben.

**Entscheidung: Das Tool legt fehlende Gruppen selbst an** (mit exakt dem Namen
aus `read_groups` bzw. `write_groups`, Schalter `create_missing_groups`, Vorgabe
an).

- Meldet sich später jemand aus der Gruppe an, findet Open WebUI die Gruppe über
  den Namen und trägt ihn ein. Es entsteht keine doppelte Gruppe, und die
  Leserechte gelten ab der ersten Anmeldung.
- Das funktioniert auch, wenn in Open WebUI das automatische Anlegen von Gruppen
  (`ENABLE_OAUTH_GROUP_CREATION`) ausgeschaltet ist; dann ist es sogar nötig.
- Die Alternative „warnen und beim nächsten Lauf erneut versuchen“ hätte die
  Sammlung bis zur ersten Anmeldung nicht angelegt oder ohne Rechte gelassen und
  jede Nacht einen Fehler gemeldet.
- Risiko Tippfehler: Eine falsch geschriebene Gruppe bekäme nie Mitglieder. Das
  Tool listet deshalb Gruppen ohne Mitglieder in jeder Zusammenfassung auf. Gibt
  es eine Gruppe, die sich **nur in der Groß-/Kleinschreibung** unterscheidet,
  legt das Tool nichts an und meldet einen Fehler, weil OIDC exakt vergleicht.
- Gibt es einen Gruppennamen in Open WebUI mehrfach, wird die Sammlung nicht
  angefasst und ein Fehler gemeldet.
- Mit `create_missing_groups: false` wird eine fehlende Gruppe zum Fehler; die
  betroffene Sammlung wird dann weder angelegt noch geändert.

Wichtig für die Einrichtung: In `read_groups` und `write_groups` muss der Name stehen, den ADFS im
Claim schickt (je nach Claim-Regel z. B. `OWUI-KB-Vertrieb` oder
`DOMAIN\OWUI-KB-Vertrieb`).

### Verwaiste Sammlungen

Verschwindet ein Unterordner (gelöscht oder umbenannt) oder wird ein Eintrag
aus `config.yaml` entfernt, wird die zugehörige Sammlung **nicht gelöscht**:

- In Open WebUI ändert sich nichts. Das Datum steht in `state.json`, der Lauf
  protokolliert eine Warnung (Ereignis 2005, „verwaist seit <Datum>“) und führt
  die Sammlung in der Zusammenfassung und im Portal auf.
- Ein Admin entscheidet und löscht bei Bedarf: im Portal unter „Verwaist“
  (`/admin/verwaist`) oder mit `owui-folder-sync orphans --delete <ID>`. Gelöscht
  wird nur, was in `state.json` als verwaist steht; Sammlung samt Dateien in Open
  WebUI und der Eintrag in `state.json` und `portal.db` verschwinden. Der Befehl
  hält dieselbe Sperre wie ein Lauf. Von Hand in Open WebUI zu löschen geht
  auch; der nächste Gesamtlauf räumt dann den Eintrag in `state.json` auf.
- Ändert ein Admin den **Modus** eines Eintrags bzw. Bereichs, gehören die
  Sammlungen zu anderen Ordnern: Es entstehen neue (alles wird neu hochgeladen)
  und die bisherigen werden verwaist. Das Portal weist vor dem Speichern darauf
  hin. Ein geänderter **Ordner** dagegen behält die Sammlungen (siehe
  [Identität einer Sammlung](#identität-einer-sammlung)); verwaist werden nur
  Unterordner, die es am neuen Ort nicht gibt.

Ein umbenannter Unterordner erscheint damit als neue Sammlung (wird neu
indexiert), die alte bleibt als „verwaist“ bestehen. Taucht der Ordner wieder
auf, wird die Sammlung weiter genutzt.

Fehlt dagegen der **konfigurierte Ordner selbst** (Einzelordner oder Wurzel
eines Unterordner-Eintrags), lässt sich nicht unterscheiden, ob er gelöscht oder
der Share nur nicht erreichbar ist. Dann wird der Eintrag übersprungen, mit
Fehler gemeldet und **nichts** als verwaist markiert. Soll so ein Ordner wirklich
entfallen, wird der Eintrag aus `config.yaml` entfernt. Mit `--source` wird
ebenfalls nichts als verwaist markiert, weil der Lauf nur einen Teil sieht.

## Ablauf eines Laufs

1. **Konfiguration** laden und prüfen. Bei Fehlern sofort abbrechen.
2. **Sperre** setzen (nur `run`), API-Key lesen, Open WebUI und Admin-Rolle
   prüfen. Scheitert das, bricht der Lauf ab (Exit-Code 3).
3. **Quellordner ermitteln.** Ist ein Wurzelpfad (Share) nicht erreichbar, werden
   alle Sammlungen dieses Eintrags übersprungen. Fehlende Unterordner gelten dann
   **nicht** als verwaist. Die Meldung nennt den Grund von Windows mit
   Fehlernummer und einen Hinweis (z. B. 5 = Zugriff verweigert, 53/67 = Server
   oder Freigabe nicht gefunden).
4. **Abgleich in Open WebUI:** fehlende Gruppen und Sammlungen anlegen, Name,
   Beschreibung und Rechte angleichen, Modelle aus der Vorlage anlegen bzw.
   Wissen und Rechte angleichen, verwaiste Sammlungen melden.
5. **Je Sammlung** (nacheinander; ein Fehler stoppt die anderen nicht):
   1. Quellordner **einmal** mit oikb einlesen (ausgeschlossene Ordner werden
      nicht betreten) und nach `ignore`, `include` und `max_file_size` filtern.
   2. **Probelauf**: oikb berechnet mit derselben Dateiliste, was neu, geändert
      und gelöscht würde (`sync_diff`, ändert nichts). Antwortet ein Proxy vor
      Open WebUI dabei mit 502, 503 oder 504, wiederholt der Sync den Abgleich
      nach 5 und 15 Sekunden, bevor die Sammlung als fehlgeschlagen gilt.
   3. **Löschschutz:**
      - Quellordner (nach Filter) leer, aber Sammlung hat Dateien →
        überspringen, Alarm.
      - Mehr als `max_delete_ratio` der vorhandenen Dateien würden gelöscht und
        mindestens `delete_guard_min_files` Dateien → überspringen, Alarm. Die
        Mindestanzahl verhindert, dass kleine Sammlungen bei jeder Aufräumaktion
        gesperrt werden (2 von 4 Dateien wären schon 50 %). Als gelöscht zählt
        nur, was wirklich verschwindet: Wird eine Datei unter gleichem Namen an
        anderer Stelle neu hochgeladen (z. B. weil ein Unterordner umbenannt
        wurde), ist das keine Löschung.
   4. **Sync** mit oikb und genau dieser Dateiliste.
6. **Zustand** speichern, **Zusammenfassung** und Verlauf (`portal.db`)
   schreiben und mit passendem Exit-Code beenden.

**Abbrechen und Stand (Aufträge aus dem Portal):** Vor jeder Sammlung und, über
oikb, vor jeder Datei prüft der Lauf, ob im Portal „Abbrechen“ gedrückt wurde
(höchstens alle 5 Sekunden eine Abfrage an `portal.db`). Dann endet er nach der
Datei, die gerade hochgeladen wird; die Sammlung steht auf „abgebrochen“, der
nächste Lauf holt den Rest nach, und nichts wird als verwaist markiert.
Hochgeladene Dateien werden gezählt; etwa einmal pro Minute steht ein grober
Stand am Auftrag („Sammlung 2 von 5: …, 120 von 800 Datei(en) hochgeladen“).

`owui-folder-sync plan` führt die Schritte 1, 3, 4 und 5.1–5.3 aus, ohne etwas
zu verändern (auch keine Gruppen), und zeigt das Ergebnis.

Mit `--source` bzw. `--entry` (so startet das Portal einen Bereich) zählen
Bericht, Exit-Code und Abschlussmeldung nur die ausgewählten Einträge. Ein nicht
erreichbarer Ordner eines anderen Bereichs lässt den Lauf also nicht scheitern.

Für eine Freigabe nach einem Alarm (z. B. ein Bereich hat bewusst viel
aufgeräumt) gibt es `owui-folder-sync run --source <name> --allow-mass-delete`.
`<name>` ist der Name der Sammlung (ohne Groß-/Kleinschreibung).

### Bekannte Eigenheit von oikb

Kann oikb eine einzelne Datei nicht lesen (z. B. gesperrt oder fehlende
NTFS-Rechte), bricht der Scan der **ganzen** Sammlung ab. owui-folder-sync
fängt das ab, meldet Datei und Sammlung und lässt die Sammlung unverändert.
Das ist für den Löschschutz sogar richtig: Würde die Datei nur übersprungen,
sähe oikb sie als gelöscht an und entfernte sie aus der Sammlung. Ein Wunsch an
oikb wäre deshalb „Datei überspringen **und** nicht löschen“.

oikb merkt sich Dateien, die Open WebUI nicht verarbeiten konnte, in einer
kleinen SQLite-Datei. Sie liegt unter `<state_dir>\oikb\`.

## Betrieb

| Thema | Entscheidung |
| --- | --- |
| Server | Windows Server in derselben AD-Domäne wie die Fileserver |
| Start | Mit Portal: **Zeitsteuerung im App-Pool** des Portals (Zeitpläne je Bereich und Gesamtlauf, Sofort-Replikation), startet den Sync als eigenen Prozess. Ohne Portal: **Aufgabenplanung**, täglich nachts (z. B. 02:00) |
| Konto | **gMSA** (Group Managed Service Account), Recht „Als Batchauftrag anmelden“; App-Pool und Aufgaben laufen unter diesem Konto (Test-Server auch mit normalem Konto) |
| Zugriff Fileserver | SMB über UNC-Pfade, Kerberos über das gMSA, nur **Lese**rechte (Share + NTFS) |
| Zugriff Open WebUI | HTTPS mit API-Key des Admin-Dienstkontos |
| API-Key | Mit DPAPI für das gMSA verschlüsselt in `C:\ProgramData\owui-folder-sync\`, NTFS-Rechte nur für gMSA und Admins |
| Parallelität | Ein Lauf zur Zeit (Sperrdatei). Läuft der Vorgänger noch, endet ein von Hand oder per Aufgabe gestarteter Lauf mit Warnung; Aufträge aus dem Portal warten bis zu `Portal:WaitForLockMinutes` |
| Installation | Python-Umgebung und Portal unter `C:\Program Files\owui-folder-sync\` (Vorgabe aller Skripte), Konfiguration, Zustand und `portal.db` unter `C:\ProgramData\owui-folder-sync\` |

Wie das auf dem Server eingerichtet wird (Skripte, Rechte, API-Key unter dem
gMSA, Abnahme), steht in [installation-windows.md](installation-windows.md),
das Portal in [portal.md](portal.md), Updates in [update.md](update.md).

Der oikb-Daemon (eigener Scheduler mit HTTP-Schnittstelle) wird nicht genutzt.
Die Zeitsteuerung übernimmt das Portal, das ohnehin im IIS läuft; ohne Portal
die Aufgabenplanung. Beides braucht keinen zusätzlichen offenen Port.

## Logging und Überwachung

- **Logdatei** im JSON-Format (eine Zeile je Ereignis) unter
  `C:\ProgramData\owui-folder-sync\logs\`, täglich rotiert, 30 Tage aufbewahrt.
- **Windows-Ereignisprotokoll** (Quelle `owui-folder-sync`, bei der
  Installation mit `New-EventLog -LogName Application -Source owui-folder-sync`
  registrieren): ein Eintrag je Lauf mit Zusammenfassung; Warnungen und Fehler
  mit eigener Ereignis-ID, damit die vorhandene Überwachung darauf reagieren
  kann.

| Ereignis-ID | Bedeutung |
| --- | --- |
| 1000 / 1001 / 1002 | Lauf beendet: alles gut / mit Warnungen / mit Fehlern |
| 1003 | Lauf abgebrochen |
| 2001 | Löschschutz hat eine Sammlung gesperrt |
| 2002 | Sammlung fehlgeschlagen (Datei nicht lesbar, API-Fehler …) |
| 2003 | Eintrag übersprungen, Ordner/Share nicht erreichbar |
| 2004 | Problem mit einer Lese- oder Schreibgruppe |
| 2005 | Sammlung verwaist |
| 2006 | Dateien über dem Größenlimit übersprungen |
| 2007 | Bereich aus dem Portal ungültig, übersprungen (verwaiste Sammlungen werden in diesem Lauf nicht markiert) |
| 2008 | Befehl vor oder nach der Replikation fehlgeschlagen |
| 2009 | Problem mit der Portal-Datenbank |
| 2010 | Zeitsteuerung im Portal meldet sich nicht oder ein Auftrag wartet zu lange (`portal check-scheduler`) |
| 2011 | In Open WebUI gibt es schon eine fremde Sammlung mit demselben Namen (es wird trotzdem eine eigene angelegt) |
| 2012 | Modell aus der Modellvorlage nicht angelegt oder nicht angeglichen (z. B. Vorlage fehlt) |

- **Alarmkanal:** Alarme laufen über eine kleine Schnittstelle (`alerts.Alerter`
  mit einer Methode `send`). Heute gehen sie ins Log und ins
  Ereignisprotokoll. Ein weiterer Kanal (Teams, E-Mail) ist eine zusätzliche
  Klasse, ohne dass sich der Ablauf ändert.
- **Exit-Codes** für die Aufgabenplanung:

| Code | Bedeutung |
| --- | --- |
| 0 | Alles erfolgreich |
| 1 | Lauf vollständig, aber mit Warnungen (verwaiste Sammlungen, übersprungene Dateien) |
| 2 | Mindestens eine Sammlung fehlgeschlagen oder durch den Löschschutz übersprungen |
| 3 | Lauf abgebrochen (Konfiguration fehlerhaft, Open WebUI nicht erreichbar, Sperre, Abbrechen im Portal) |

- Später optional: Benachrichtigung per Webhook (z. B. Teams) oder E-Mail bei
  Code ≥ 2, siehe Alarmkanal oben.

## Tests

| Ebene | Inhalt | Wo |
| --- | --- | --- |
| Unit-Tests (pytest) | Konfiguration, Ordnerermittlung, Namensschema, Löschschutz, Zustand, Portal-Datenbank, Aufträge, Abbrechen, Modelle; gegen eine Open-WebUI-Attrappe | lokal und in GitHub Actions |
| Portal-Tests (`dotnet test`) | Seiten, Rechte, Zeitsteuerung, Prüfungen; Portal im Speicher mit Test-Anmeldung | lokal und in GitHub Actions |
| Probe-Installation | Alle Skripte, Aufgaben, DPAPI, Portal im echten IIS, Sofort-Replikation, Recycling, Abbrechen; Windows-Runner mit lokalem Konto und Attrappe | GitHub Actions (Windows) |
| Integrationstest | Echte Open WebUI (`openwebui/open-webui:0.13.5`) in Docker, Testordner auf der Platte; prüft Anlegen, Gruppen, Rechte, Sync, Filter, Löschung, verwaist, Löschschutz, nicht erreichbaren Share, verlorenen Zustand | GitHub Actions (eigener Job) bzw. lokal mit `OWUI_TEST_URL` |
| Abnahme auf Windows | UNC-Pfade, gMSA, Aufgabenplanung, Ereignisprotokoll gegen eine Test-Instanz | einmalig und vor größeren Updates auf einem Test-Server |

Ein Samba-Container ist für die Integrationstests nicht nötig: oikb sieht nur
einen Dateipfad. Die Windows-spezifischen Teile werden in der Abnahme geprüft.

## Offene Punkte

- Welcher zusätzliche Kanal für Alarme (Teams, E-Mail)? Die Schnittstelle ist
  vorbereitet, heute gibt es Log und Ereignisprotokoll.
- Welche Dateitypen genau in die Positivliste gehören, legen die Bereiche fest;
  die Werte im Beispiel sind ein Vorschlag.

Entschieden (Dezember 2026): Dateitypen als Positivliste, global und je Eintrag;
Größenlimit global und je Eintrag mit sehr hoher Vorgabe (1 GB); Gruppen kommen
per OIDC aus ADFS, fehlende Gruppen legt das Tool vorab an.
