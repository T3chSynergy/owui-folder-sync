# owui-folder-sync

Zeitgesteuerte Einweg-Synchronisation von Ordnern auf unseren Fileservern in
Wissenssammlungen (Knowledge Collections) von [Open WebUI](https://openwebui.com),
mit Self-Service-Portal für die Fachbereiche.

> **Status:** Sync und Portal sind fertig und gegen eine echte Open WebUI in
> Docker sowie in einer Probe-Installation auf Windows getestet. Auf einem
> Test-Server läuft der Betrieb mit Portal und normalem Dienstkonto
> ([docs/test-ohne-gmsa.md](docs/test-ohne-gmsa.md)). Die Abnahme mit gMSA
> ([docs/installation-windows.md](docs/installation-windows.md)) steht noch aus.

## Worum geht es?

Unsere Fileserver stellen für die verschiedenen Bereiche Ordnerablagen bereit.
Die Mitarbeitenden pflegen und nutzen ihre Dateien weiterhin **dort**. Zusätzlich
sollen ausgewählte Ordner in Open WebUI als Wissenssammlung zur Verfügung stehen,
damit die KI bei Fragen zu diesen Inhalten unterstützen kann.

- **Führendes System bleibt der Fileserver.** Daten werden nicht verschoben,
  sondern nur nach Open WebUI repliziert (Einweg: Fileserver → Open WebUI).
- **Zeitgesteuerter Abgleich.** Änderungen auf dem Fileserver landen mit dem
  nächsten Lauf in der Wissenssammlung (in der Regel täglich, nach Zeitplan je
  Bereich oder sofort auf Knopfdruck im Portal).
- **Lesender Zugriff je Bereich.** Jede Wissenssammlung wird in Open WebUI über
  Berechtigungen nur für die zuständigen Bereiche (Gruppen) lesend freigegeben.
  Optionale Schreibgruppen sehen zusätzlich, welche Dateien wie eingelesen
  wurden.

![Bereichsseite im Self-Service-Portal: Unterordner an- und ausschalten, Dateitypen pflegen, sofort replizieren](docs/bilder/portal-bereich.png)

*Bereichsseite im Self-Service-Portal (Beispieldaten): Fachbereiche schalten
Unterordner an und aus, pflegen Dateitypen und Ausschlussliste und stoßen eine
Replikation an.*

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
4. das **Setzen der Rechte** für die zuständigen Bereiche (Lesen, optional
   Schreiben),
5. auf Wunsch ein **Modell je Sammlung** aus einer Vorlage,
6. den **zeitgesteuerten Betrieb** mit Portal, Logging und Alarmen.

### Zwei Modi je Quellordner

| Modus | Verhalten | Beispiel |
| --- | --- | --- |
| **Einzelordner** | Ein bestimmter Ordner (inkl. aller Unterordner) wird zu **einer** Wissenssammlung. | `\\fs01\Vertrieb\Handbuch` → Sammlung „Vertrieb – Handbuch“ |
| **Unterordner** | Jeder Unterordner der **ersten Ebene** eines Ordners wird zu einer **eigenen** Wissenssammlung. | `\\fs01\Technik\Doku\Anlage-A`, `…\Anlage-B` → zwei Sammlungen |

Im Unterordner-Modus entstehen neue Sammlungen automatisch, sobald auf dem
Fileserver ein neuer Unterordner angelegt wird.

## Betrieb

- Läuft auf einem **Windows Server** in derselben Active-Directory-Domäne wie
  die Fileserver. Mit Portal startet dessen Zeitsteuerung im IIS-App-Pool die
  Läufe, ohne Portal eine geplante Aufgabe.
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
- **Verwaiste Sammlungen** (Ordner gelöscht oder umbenannt) werden gemeldet und
  nur auf ausdrücklichen Wunsch eines Admins gelöscht (`orphans --delete` oder
  Portal). In der Beschreibung der Sammlung steht nur der Text aus `description`.
- **Ordner umgezogen** (z. B. neuer Fileserver): Ändert sich nur der Pfad eines
  Eintrags bzw. Bereichs, ziehen seine Sammlungen mit um. Übertragen wird nur
  der Unterschied; Modelle und Links bleiben erhalten.
- **Leserechte** je Bereich über eigene AD-Gruppen, optional **Schreibgruppen**
  mit Lese- und Schreibrecht (nur damit zeigt Open WebUI den Inhalt einer
  Sammlung an). Die Gruppen kommen per OIDC aus ADFS nach Open WebUI; fehlt eine
  noch (niemand hat sich angemeldet), legt das Tool sie mit exakt diesem Namen
  an. Besitzer der Sammlungen ist ein Admin-Dienstkonto.
- **Ein Modell je Sammlung** auf Wunsch: Mit `model_template` (ID eines Modells
  in Open WebUI) legt der Sync je Sammlung einmalig ein Modell nach diesem
  Vorbild an, mit der Sammlung als Wissen und denselben Rechten wie die
  Sammlung. Danach pflegt er nur noch Wissen und Rechte.
- **Vorhandene Sammlungen** lassen sich über `adopt` (ID der Sammlung)
  übernehmen; Dateien mit gleichem Namen, Ordner und Inhalt werden dabei nicht
  neu hochgeladen. `plan` zeigt vorher genau, was sich ändert.
- **Dateitypen** als Positivliste, eine **Ausschlussliste** für Ordner- und
  Dateinamen und ein **Größenlimit** (Vorgabe 1 GB), alles global und je
  Eintrag einstellbar. Steht vor Open WebUI ein IIS mit Standardeinstellung,
  nimmt er nur etwa 28,6 MB je Datei an, siehe
  [Upload-Grenze am Proxy](docs/installation-windows.md#upload-grenze-am-proxy).
- **Zeitsteuerung** über die Zeitpläne des Portals unter einem gMSA, ohne Portal
  über die Windows-Aufgabenplanung.
- **Self-Service-Portal** (optional, ASP.NET Core im IIS mit Windows-Anmeldung):
  Admins legen Bereiche an und ordnen Windows-Gruppen zu; die Fachbereiche
  schalten Unterordner an und aus, pflegen Dateitypen und Ausschlussliste und
  stoßen eine Sofort-Replikation an. Fehler beim Speichern stehen gesammelt oben
  auf der Seite, die Schaltfläche zum Speichern bleibt beim Scrollen sichtbar.
  Der App-Pool ist zugleich der Sync-Dienst:
  Zeitpläne je Bereich und für den Gesamtlauf, grober Stand laufender
  Synchronisationen und Abbrechen nach der aktuellen Datei, Wächter. Mit
  Verlauf, Änderungsprotokoll, verwaisten Sammlungen und Befehlen vor/nach der
  Replikation. Siehe [docs/portal.md](docs/portal.md).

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
| `plan [--source NAME \| --entry NAME]` | Zeigen, was ein Lauf ändern würde (ändert nichts); `--entry` wählt einen Eintrag bzw. Bereich |
| `run [--source NAME \| --entry NAME] [--allow-mass-delete]` | Synchronisation ausführen |
| `run --queued [--wait MIN]` | Aufträge aus dem Portal abarbeiten (startet das Portal selbst) |
| `orphans [--json] [--delete ID]` | Verwaiste Sammlungen auflisten; mit `--delete` eine davon samt Dateien in Open WebUI löschen (nur ausdrücklich, nie automatisch) |
| `store-api-key` | API-Key von der Standardeingabe lesen und in `api_key_file` speichern (unter Windows DPAPI-verschlüsselt für das ausführende Konto) |
| `portal init-db` | `portal.db` anlegen oder auf die aktuelle Schema-Version heben |
| `portal check-scheduler` | Wächter: Ereignis 2010, wenn die Zeitsteuerung des Portals steht |
| `portal ensure-schedule --time HH:MM` | Zeitplan für den Gesamtlauf anlegen, falls es keinen gibt (nutzt `Install-OwuiPortal.ps1`) |

Den API-Key liest das Tool aus `api_key_file` oder, falls gesetzt, aus der
Umgebungsvariable `OWUI_FOLDER_SYNC_API_KEY`.

Exit-Codes: 0 = alles in Ordnung, 1 = Warnungen, 2 = einzelne Sammlungen
fehlgeschlagen, 3 = Lauf abgebrochen (z. B. Konfiguration fehlerhaft oder
Abbrechen im Portal).

## Mitarbeit

Jeder Pull Request wird automatisch per GitHub Actions geprüft: Python (ruff,
mypy, pytest), Portal (.NET: Build, Tests, Format), Integrationstest gegen Open
WebUI in Docker, PowerShell-Skripte und Probe-Installation auf Windows,
Markdown, YAML, Workflow-Dateien, Datei-Hygiene und Suche nach versehentlich
eingecheckten Geheimnissen. Dieselben Prüfungen lassen sich lokal
ausführen:

```bash
uvx pre-commit install          # prüft künftig automatisch vor jedem Commit
uvx pre-commit run --all-files  # einmalig alle Dateien prüfen
uv run mypy && uv run pytest    # Typen und Tests (laufen nicht im pre-commit-Hook)
```

## Lizenz

[MIT](LICENSE)
