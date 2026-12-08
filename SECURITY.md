# Sicherheitsrichtlinie

## Sicherheitslücken melden

Bitte melde Sicherheitslücken **nicht** über öffentliche Issues oder Pull
Requests.

Nutze stattdessen die private Meldefunktion von GitHub:
**Security → Report a vulnerability** in diesem Repository
([Privately reporting a security vulnerability](https://docs.github.com/de/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)).

Hilfreich sind:

- eine Beschreibung der Lücke und ihrer möglichen Auswirkungen,
- Schritte zum Nachstellen,
- betroffene Version bzw. Commit,
- falls vorhanden, ein Vorschlag zur Behebung.

Wir bestätigen den Eingang in der Regel innerhalb von 5 Werktagen und halten dich
über den Fortschritt auf dem Laufenden.

## Unterstützte Versionen

Das Projekt befindet sich in einer frühen Phase. Sicherheitskorrekturen erfolgen
ausschließlich auf dem Branch `main`.

## Sicherheitsgrundsätze für dieses Projekt

Das Werkzeug liest Dateien von internen Fileservern und überträgt sie an Open
WebUI. Dabei gilt:

- **Keine Geheimnisse im Repository.** Passwörter, API-Schlüssel und
  Verbindungsdaten gehören auf den Server (der API-Key mit DPAPI verschlüsselt,
  siehe [installation-windows.md](docs/installation-windows.md#schritt-5-api-key-speichern)),
  nie in Git. Jeder Pull Request wird automatisch auf eingecheckte Geheimnisse
  geprüft.
- **Minimale Rechte.** Das SMB-Dienstkonto erhält nur Leserechte auf den
  freizugebenden Ordnern. Der Open-WebUI-API-Schlüssel gehört zu einem eigenen
  Konto, nicht zu einer Person.
- **Berechtigungen dürfen nicht ausgeweitet werden.** Eine Wissenssammlung darf
  nur für die Bereiche freigegeben werden, die auch auf dem Quellordner
  berechtigt sind. Sammlungen sind nie öffentlich.
- **Einweg-Synchronisation.** Das Werkzeug schreibt nie auf den Fileserver.
- **Portal nur mit Windows-Anmeldung.** Es lässt sich nicht in fremde Seiten
  einbetten (Schutz gegen Clickjacking, siehe [portal.md](docs/portal.md#installation)).
- **Protokolle ohne Inhalte.** Logs enthalten Pfade und Status, aber keine
  Dateiinhalte und keine Zugangsdaten.

Ein versehentlich eingechecktes Geheimnis gilt als kompromittiert: Bitte sofort
widerrufen bzw. ändern. Das Entfernen aus der Git-Historie allein reicht nicht.
