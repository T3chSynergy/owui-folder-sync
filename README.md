# owui-folder-sync

Tägliche Einweg-Synchronisation von Ordnern auf unseren Fileservern in
Wissenssammlungen (Knowledge Collections) von [Open WebUI](https://openwebui.com).

> **Status:** Der Kern ist fertig (`validate`, `plan`, `run`) und gegen eine
> echte Open WebUI in Docker getestet. Installationsskripte und Anleitung für
> Windows Server liegen vor ([docs/installation-windows.md](docs/installation-windows.md));
> die Abnahme auf dem Server (UNC-Pfade, gMSA, Aufgabenplanung,
> Ereignisprotokoll) steht noch aus.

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
5. den **zeitgesteuerten Betrieb** sowie Logging.

### Zwei Modi je Quellordner

| Modus | Verhalten | Beispiel |
| --- | --- | --- |
| **Einzelordner** | Ein bestimmter Ordner (inkl. aller Unterordner) wird zu **einer** Wissenssammlung. | `\\fs01\Vertrieb\Handbuch` → Sammlung „Vertrieb – Handbuch“ |
| **Unterordner** | Jeder Unterordner der **ersten Ebene** eines Ordners wird zu einer **eigenen** Wissenssammlung. | `\\fs01\Technik\Doku\Anlage-A`, `…\Anlage-B` → zwei Sammlungen |

Im Unterordner-Modus entstehen neue Sammlungen automatisch, sobald auf dem
Fileserver ein neuer Unterordner angelegt wird.

## Betrieb

- Läuft als **geplante Aufgabe auf einem Windows Server** in derselben
  Active-Directory-Domäne wie die Fileserver.
- Zugriff auf die Fileserver per **SMB** mit einem eigenen Dienstkonto (gMSA), das auf den
  freigegebenen Ordnern nur **Leserechte** benötigt.
- Verbindung zu Open WebUI über einen API-Schlüssel eines dafür vorgesehenen
  Kontos.
- Zugangsdaten werden **nicht im Repository** gespeichert (siehe
  [SECURITY.md](SECURITY.md)).
- Einrichtung, Abnahme-Checkliste und Update: [docs/installation-windows.md](docs/installation-windows.md)
- Update einer bestehenden Installation (kurz): [docs/update.md](docs/update.md)
  mit den PowerShell-Skripten unter [deploy/windows](deploy/windows).

## Architektur

Aufbau, Konfiguration, Rechte, Betrieb und Tests sind in
[docs/architecture.md](docs/architecture.md) beschrieben. Die wichtigsten
Entscheidungen:

- **Python**, oikb wird als gepinnte Bibliothek eingebunden.
- **Löschungen werden gespiegelt.** Eine Sicherung verhindert Massenlöschungen,
  wenn ein Share nicht erreichbar oder plötzlich leer ist.
- **Verwaiste Sammlungen** (Ordner gelöscht oder umbenannt) werden nur gemeldet,
  nicht gelöscht. In der Beschreibung der Sammlung steht nur Ihr eigener Text.
- **Leserechte** je Bereich über eigene AD-Gruppen. Sie kommen per OIDC aus
  ADFS nach Open WebUI; fehlt eine Gruppe noch (niemand hat sich angemeldet),
  legt das Tool sie mit exakt diesem Namen an. Besitzer der Sammlungen ist ein
  Admin-Dienstkonto.
- **Ein Modell je Sammlung** auf Wunsch: Mit `model_template` (ID eines Modells
  in Open WebUI) legt der Sync je Sammlung einmalig ein Modell nach diesem
  Vorbild an, mit der Sammlung als Wissen und denselben Leserechten. Danach
  pflegt er nur noch Wissen und Rechte.
- **Vorhandene Sammlungen** lassen sich über `adopt` (ID der Sammlung)
  übernehmen; Dateien mit gleichem Namen, Ordner und Inhalt werden dabei nicht
  neu hochgeladen. `plan` zeigt vorher genau, was sich ändert.
- **Dateitypen** als Positivliste und ein **Größenlimit** (Vorgabe 1 GB), beides
  global und je Eintrag einstellbar.
- **Täglicher Lauf** über die Windows-Aufgabenplanung unter einem gMSA, mit
  Portal über dessen Zeitpläne.
- **Self-Service-Portal** (optional, ASP.NET Core im IIS mit Windows-Anmeldung):
  Admins legen Bereiche an und ordnen Windows-Gruppen zu; die Fachbereiche
  schalten Unterordner an und aus, pflegen Dateitypen und Ausschlussliste und
  stoßen eine Sofort-Replikation an. Der App-Pool ist zugleich der Sync-Dienst:
  Zeitpläne je Bereich und für den Gesamtlauf, Abbrechen laufender
  Synchronisationen, Wächter. Mit Verlauf, Änderungsprotokoll und Befehlen
  vor/nach der Replikation. Siehe [docs/portal.md](docs/portal.md).

## Entwicklung

Voraussetzungen: Python 3.14 und [uv](https://docs.astral.sh/uv/).

```bash
uv sync                      # virtuelle Umgebung inkl. Entwicklungswerkzeugen anlegen
uv run owui-folder-sync --config config.example.yaml validate
uv run pytest                # Tests (Integrationstests ohne Open WebUI übersprungen)
uv run mypy                  # Typprüfung
uv run ruff check .          # Linter
uv run ruff format .         # Formatierung
```

Die Konfiguration ist in [config.example.yaml](config.example.yaml) und in
[docs/architecture.md](docs/architecture.md#konfiguration) beschrieben. Ohne
`--config` liest das Tool die Datei aus der Umgebungsvariable
`OWUI_FOLDER_SYNC_CONFIG`, sonst `C:\ProgramData\owui-folder-sync\config.yaml`
(unter Windows) bzw. `config.yaml` im aktuellen Ordner.

### Integrationstests

Sie laufen gegen eine echte Open WebUI in Docker (in GitHub Actions als eigener
Job). Lokal, **nur gegen eine frische Test-Instanz**:

```bash
docker run -d --name owui-test -p 3000:8080 -e WEBUI_SECRET_KEY=test \
  -e ENABLE_API_KEYS=true -e OFFLINE_MODE=true -e HF_HUB_OFFLINE=1 \
  -e ENABLE_OLLAMA_API=false -e ENABLE_OPENAI_API=false \
  openwebui/open-webui:0.13.5
OWUI_TEST_URL=http://localhost:3000 uv run pytest tests/integration
```

Die Windows-Seite (Installationsskripte, Aufgabenplanung, DPAPI, UNC-Pfade,
Ereignisprotokoll) spielt der Job „Windows (Probe-Installation)“ bei jedem Pull
Request auf einem Windows-Runner durch, mit einem lokalen Konto statt gMSA und
einer Open-WebUI-Attrappe, siehe
[Probe-Installation in CI](docs/installation-windows.md#probe-installation-in-ci).

### Befehle

| Befehl | Zweck |
| --- | --- |
| `validate` | Konfiguration prüfen und zusammenfassen, ohne Open WebUI anzufassen |
| `plan [--source NAME]` | Zeigen, was ein Lauf ändern würde (ändert nichts) |
| `run [--source NAME] [--allow-mass-delete]` | Synchronisation ausführen |
| `orphans [--json] [--delete ID]` | Verwaiste Sammlungen auflisten; mit `--delete` eine davon samt Dateien in Open WebUI löschen (nur ausdrücklich, nie automatisch) |
| `store-api-key` | API-Key von der Standardeingabe lesen und in `api_key_file` speichern (unter Windows DPAPI-verschlüsselt für das ausführende Konto) |

Den API-Key liest das Tool aus `api_key_file` oder, falls gesetzt, aus der
Umgebungsvariable `OWUI_FOLDER_SYNC_API_KEY`.

Exit-Codes: 0 = alles in Ordnung, 1 = Warnungen, 2 = einzelne Sammlungen
fehlgeschlagen, 3 = Lauf abgebrochen (z. B. Konfiguration fehlerhaft).

## Mitarbeit

Jeder Pull Request wird automatisch per GitHub Actions geprüft: Python (ruff,
mypy, pytest), Markdown, YAML, Workflow-Dateien, Datei-Hygiene und Suche nach
versehentlich eingecheckten Geheimnissen. Dieselben Prüfungen lassen sich lokal
ausführen:

```bash
uvx pre-commit install          # prüft künftig automatisch vor jedem Commit
uvx pre-commit run --all-files  # einmalig alle Dateien prüfen
uv run mypy && uv run pytest    # Typen und Tests (laufen nicht im pre-commit-Hook)
```

## Lizenz

[MIT](LICENSE)
