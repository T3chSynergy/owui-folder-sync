# owui-folder-sync

Tägliche Einweg-Synchronisation von Ordnern auf unseren Fileservern in
Wissenssammlungen (Knowledge Collections) von [Open WebUI](https://openwebui.com).

> **Status:** Frühe Planungsphase. Es gibt noch keinen lauffähigen Code; dieses
> README beschreibt das Ziel und die bisher getroffenen Entscheidungen.

## Worum geht es?

Unsere Fileserver stellen für die verschiedenen Bereiche Ordnerablagen bereit.
Die Mitarbeitenden pflegen und nutzen ihre Dateien weiterhin **dort**. Zusätzlich
sollen ausgewählte Ordner in Open WebUI als Wissenssammlung zur Verfügung stehen,
damit die KI bei Fragen zu diesen Inhalten unterstützen kann.

- **Führendes System bleibt der Fileserver.** Daten werden nicht verschoben,
  sondern nur nach Open WebUI repliziert (Einweg: Fileserver → Open WebUI).
- **Täglicher Abgleich.** Änderungen auf dem Fileserver landen spätestens am
  nächsten Tag in der Wissenssammlung.
- **Lesender Zugriff je Bereich.** Jede Wissenssammlung wird in Open WebUI über
  Berechtigungen nur für die zuständigen Bereiche (Gruppen) lesend freigegeben.

## Funktionsweise

```text
Fileserver (SMB)                     owui-folder-sync                Open WebUI
\\fs01\Vertrieb\Handbuch    ──►  Konfiguration lesen        ──►  Sammlung "Vertrieb – Handbuch"
\\fs01\Technik\Doku\*       ──►  Ordner ermitteln           ──►  Sammlung je Unterordner
                                  oikb aufrufen (Sync)            Leserechte für Bereichsgruppe
```

Für die eigentliche Übertragung nutzen wir **oikb**
([Knowledge Base Sync](https://docs.openwebui.com/features/knowledge-base-sync)),
das offizielle Werkzeug des Open-WebUI-Projekts. Da oikb vom Open-WebUI-Projekt
selbst gepflegt wird, müssen wir uns nicht mit den Details der Open-WebUI-API
beschäftigen. Dieses Projekt kümmert sich um:

1. die **Konfiguration**, welche Ordner zu welchen Sammlungen werden,
2. das **Ermitteln der Ordner** (inkl. Unterordner-Modus),
3. das **Steuern von oikb** für jede Sammlung,
4. das **Setzen der Leseberechtigungen** für die zuständigen Bereiche,
5. den **zeitgesteuerten Betrieb** als Dienst sowie Logging.

### Zwei Modi je Quellordner

| Modus | Verhalten | Beispiel |
| --- | --- | --- |
| **Einzelordner** | Ein bestimmter Ordner (inkl. aller Unterordner) wird zu **einer** Wissenssammlung. | `\\fs01\Vertrieb\Handbuch` → Sammlung „Vertrieb – Handbuch“ |
| **Unterordner** | Jeder Unterordner der **ersten Ebene** eines Ordners wird zu einer **eigenen** Wissenssammlung. | `\\fs01\Technik\Doku\Anlage-A`, `…\Anlage-B` → zwei Sammlungen |

Im Unterordner-Modus entstehen neue Sammlungen automatisch, sobald auf dem
Fileserver ein neuer Unterordner angelegt wird.

## Betrieb

- Läuft als **Dienst bzw. geplante Aufgabe auf einem Windows Server** in derselben
  Active-Directory-Domäne wie die Fileserver.
- Zugriff auf die Fileserver per **SMB** mit einem eigenen Dienstkonto, das auf den
  freigegebenen Ordnern nur **Leserechte** benötigt.
- Verbindung zu Open WebUI über einen API-Schlüssel eines dafür vorgesehenen
  Kontos.
- Zugangsdaten werden **nicht im Repository** gespeichert (siehe
  [SECURITY.md](SECURITY.md)).

## Offene Punkte

- **Löschungen:** Vorschlag ist, Dateien, die auf dem Fileserver gelöscht werden,
  auch aus der Wissenssammlung zu entfernen (echte Spiegelung). Noch nicht
  bestätigt.
- **Umbenennen/Entfernen von Unterordnern** im Unterordner-Modus: Sammlung
  archivieren, löschen oder behalten?
- **Programmiersprache und Konfigurationsformat** sind noch nicht festgelegt.
  oikb ist ein Python-Paket, daher liegt Python nahe.
- **Zuordnung Bereich → Open-WebUI-Gruppe** (z. B. über AD-Gruppen, falls Open
  WebUI per LDAP/SSO angebunden ist).
- **Dateitypen und Größenlimits**, die übertragen werden sollen.

## Mitarbeit

Jeder Pull Request wird automatisch per GitHub Actions geprüft (Markdown, YAML,
Workflow-Dateien, Datei-Hygiene und Suche nach versehentlich eingecheckten
Geheimnissen). Dieselben Prüfungen lassen sich lokal ausführen:

```bash
pip install pre-commit
pre-commit install          # prüft künftig automatisch vor jedem Commit
pre-commit run --all-files  # einmalig alle Dateien prüfen
```

Sobald eine Programmiersprache festgelegt ist, werden Linter und Tests dafür in
`.pre-commit-config.yaml` bzw. `.github/workflows/pr-checks.yml` ergänzt.

## Lizenz

[MIT](LICENSE)
