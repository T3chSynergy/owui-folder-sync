# Hinweise für Claude

## Öffentliches Repository

Dieses Repository ist **öffentlich**. Nichts darf hinein, was über die
Organisation dahinter etwas Internes verrät oder vertraulich ist:

- keine Zugangsdaten, API-Keys, Kennwörter, Zertifikate oder Fingerabdrücke,
- keine echten Server-, Domänen-, Freigabe-, Gruppen- oder Kontonamen, keine
  IP-Adressen, URLs oder Pfade aus dem Betrieb,
- keine Inhalte aus Logs, Fehlermeldungen oder Screenshots des Betriebs, keine
  Namen von Abteilungen, Ordnern oder Sammlungen aus der Praxis,
- keine E-Mail-Adressen oder sonstigen persönlichen Daten.

Das gilt für Code, Doku, Tests, Commit-Nachrichten, PR-Texte und Kommentare.
Beispiele nutzen Platzhalter (`FIRMA`, `fs01`, `firma.local`,
`svc-owui-sync`, `gmsa-owuisync`, `OWUI-KB-Vertrieb`). Erlaubt sind der
Vorname des Maintainers und die GitHub-Konten der Mitwirkenden (z. B.
`masa3418`). Im Zweifel nachfragen statt einchecken.

## Projekt

Einweg-Sync von Fileserver-Ordnern in Wissenssammlungen von Open WebUI, mit
Self-Service-Portal. Einstieg: [README.md](README.md), Konzept:
[docs/architecture.md](docs/architecture.md), Portal:
[docs/portal.md](docs/portal.md), Installation und Update:
[docs/installation-windows.md](docs/installation-windows.md),
[docs/update.md](docs/update.md).

| Teil | Ort | Technik |
| --- | --- | --- |
| Sync (CLI) | `src/owui_folder_sync/` | Python 3.14, uv, oikb (exakt gepinnt) |
| Portal | `portal/` | ASP.NET Core (.NET 10) im IIS |
| Installation | `deploy/windows/` | Windows PowerShell 5.1 |
| Gemeinsame Datenbank | `src/owui_folder_sync/portal_schema.sql` | SQLite, Version in `PRAGMA user_version` |

## Arbeitsweise

- **Sprache:** Antworten, Doku, Commit-Nachrichten, PR-Texte und
  Bedienoberfläche auf Deutsch. Kurz und verständlich für Admins.
- **Änderungen** immer über einen Pull Request mit der Vorlage aus
  `.github/pull_request_template.md` („Was ändert sich?“, „Wie wurde
  getestet?“, Checkliste). Doku im selben PR anpassen, wenn sich Verhalten
  oder Konfiguration ändert.
- **Mergen nur, wenn der Maintainer es ausdrücklich sagt** und die CI auf dem aktuellen
  Stand grün ist.
- Eine Änderung am Schema von `portal.db` braucht eine Migration in
  `portal.py`, die höhere `SchemaVersion` auch in `PortalStore.cs` und einen
  Test, dass vorhandene Daten erhalten bleiben.

## Prüfungen vor jedem Push

```bash
uv run pytest -q tests
uv run mypy
uvx pre-commit run --all-files          # ruff, Markdown, YAML, gitleaks …
cd portal && dotnet build -warnaserror && dotnet test \
  && dotnet format OwuiFolderSync.Portal.slnx --verify-no-changes
```

PowerShell-Skripte prüft die CI unter Windows (PSScriptAnalyzer und
Probe-Installation).

## Dateiformate

- PowerShell (`.ps1`, `.psm1`, `.psd1`): **UTF-8 mit BOM und CRLF**, sonst
  liest Windows PowerShell 5.1 Umlaute falsch. Beim Bearbeiten BOM und
  Zeilenenden erhalten.
- Alles andere: UTF-8 ohne BOM, LF (siehe `.editorconfig`). C#-Dateien, die
  schon eine BOM haben, behalten sie.
