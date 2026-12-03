r"""Lokaler Zustand: Zuordnung Quellordner-Schlüssel → Sammlungs-ID.

Der Zustand ist nur ein Zwischenspeicher. Maßgeblich ist die Markierung
``[owui-folder-sync:<hash>]`` in der Beschreibung jeder Sammlung; geht
``state.json`` verloren, baut der nächste Lauf die Zuordnung daraus neu auf.
Zusätzlich merkt sich der Zustand den Pfad, damit eine verwaiste Sammlung ihrem
Eintrag zugeordnet werden kann (z. B. um sie bei nicht erreichbarem Share nicht
als verwaist zu markieren).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

STATE_VERSION = 1


@dataclass
class Entry:
    kb_id: str
    path: str
    source: str


class State:
    def __init__(self, entries: dict[str, Entry] | None = None) -> None:
        self.entries: dict[str, Entry] = entries or {}

    @classmethod
    def load(cls, file: Path) -> State:
        """Zustand lesen. Fehlt die Datei oder ist sie defekt, beginnt der Zustand leer."""
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
            raw = data["collections"]
            return cls({k: Entry(**v) for k, v in raw.items()})
        except FileNotFoundError:
            return cls()
        except OSError, ValueError, KeyError, TypeError:
            # Kein Abbruch: Die Markierungen in Open WebUI reichen zur Wiederherstellung.
            return cls()

    def save(self, file: Path) -> None:
        """Atomar schreiben (erst temporäre Datei, dann ersetzen)."""
        file.parent.mkdir(parents=True, exist_ok=True)
        tmp = file.with_suffix(file.suffix + ".tmp")
        payload = {
            "version": STATE_VERSION,
            "collections": {k: asdict(v) for k, v in sorted(self.entries.items())},
        }
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(file)

    def by_kb_id(self) -> dict[str, tuple[str, Entry]]:
        return {e.kb_id: (k, e) for k, e in self.entries.items()}
