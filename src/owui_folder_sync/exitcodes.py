"""Exit-Codes für die Windows-Aufgabenplanung (siehe docs/architecture.md)."""

from enum import IntEnum


class ExitCode(IntEnum):
    OK = 0
    """Alles erfolgreich."""
    WARNINGS = 1
    """Lauf vollständig, aber mit Warnungen (verwaiste Sammlungen, übersprungene Dateien)."""
    PARTIAL_FAILURE = 2
    """Mindestens eine Sammlung fehlgeschlagen oder durch den Löschschutz übersprungen."""
    ABORTED = 3
    """Lauf abgebrochen (Konfiguration fehlerhaft, Open WebUI nicht erreichbar, Sperre)."""
