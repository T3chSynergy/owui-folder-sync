r"""Lokaler Zustand: Zuordnung Quellordner-Schlüssel → Sammlungs-ID.

Der Zustand ist die maßgebliche Zuordnung, welche Sammlung in Open WebUI zu
welchem Quellordner gehört. In Open WebUI selbst steht dazu nichts: Name und
Beschreibung sieht dort auch die KI (sie wählt danach die Sammlung aus), und
eigene Metadaten nimmt die API nicht an. Geht ``state.json`` verloren, stellt
der Runner die Zuordnung der Portal-Bereiche aus ``portal.db`` wieder her;
Einträge aus ``config.yaml`` lassen sich mit ``adopt`` wieder zuordnen.

Ältere Versionen schrieben die Markierung ``[owui-folder-sync:<hash>]`` in die
Beschreibung. Sie wird beim Übergang noch einmal gelesen und dann entfernt.

Verwaiste Sammlungen (Quellordner bzw. Bereich weg) bleiben mit dem Datum im
Zustand (``orphaned_since``); in Open WebUI wird nichts an ihnen geändert.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

STATE_VERSION = 2


@dataclass
class Entry:
    kb_id: str
    path: str
    source: str
    orphaned_since: str | None = None
    model_id: str | None = None
    """Eigenes Modell aus ``model_template`` mit dieser Sammlung als Wissen."""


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
            # Kein Abbruch: Der Runner stellt die Zuordnung soweit möglich wieder her
            # (portal.db, alte Markierungen, adopt).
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
