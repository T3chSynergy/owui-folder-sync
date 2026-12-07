"""Verwaiste Sammlungen (samt ihrem Modell) auflisten und auf Wunsch eines Admins löschen.

Verwaist ist eine Sammlung, deren Quellordner bzw. Bereich es nicht mehr gibt
(``orphaned_since`` in ``state.json``). Der Sync löscht sie nie von sich aus;
das geschieht nur ausdrücklich über ``owui-folder-sync orphans --delete <ID>``
(im Portal: Admin-Seite „Verwaiste Sammlungen“).
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass

from owui_folder_sync import portal
from owui_folder_sync.config import Config
from owui_folder_sync.owui import OpenWebUI
from owui_folder_sync.runner import LOCK_FILE, STATE_FILE
from owui_folder_sync.runtime import RunLock, state_dir
from owui_folder_sync.state import State

log = logging.getLogger("owui_folder_sync.orphans")


@dataclass(frozen=True)
class Orphan:
    kb_id: str
    name: str
    path: str
    source: str
    since: str
    files: int | None
    exists: bool
    model_id: str | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def list_orphans(config: Config, owui: OpenWebUI) -> list[Orphan]:
    """Verwaiste Sammlungen laut ``state.json``, mit Name und Dateizahl aus Open WebUI."""
    state = State.load(state_dir(config) / STATE_FILE)
    kbs = {kb.id: kb for kb in owui.list_knowledge()}
    out = []
    for key, e in sorted(state.entries.items()):
        if e.orphaned_since is None or key.startswith("legacy:"):
            continue
        kb = kbs.get(e.kb_id)
        out.append(
            Orphan(
                kb_id=e.kb_id,
                name=kb.name if kb else "",
                path=e.path,
                source=e.source,
                since=e.orphaned_since,
                files=kb.file_count if kb else None,
                exists=kb is not None,
                model_id=e.model_id,
            )
        )
    return sorted(out, key=lambda o: (o.since, o.name.lower()))


class OrphanError(Exception):
    """Die Sammlung ist nicht als verwaist bekannt."""


def delete_orphan(config: Config, owui: OpenWebUI, kb_id: str) -> str:
    """Verwaiste Sammlung in Open WebUI löschen und aus Zustand und portal.db entfernen.

    Hält die Sperre gegen parallele Läufe, damit kein Lauf ``state.json`` gleichzeitig
    schreibt. Löscht nur, was im Zustand als verwaist steht.
    """
    folder = state_dir(config)
    with RunLock(folder / LOCK_FILE):
        state_file = folder / STATE_FILE
        state = State.load(state_file)
        found = [(k, e) for k, e in state.entries.items() if e.kb_id == kb_id]
        if not found or any(e.orphaned_since is None for _, e in found):
            raise OrphanError(
                f"Sammlung {kb_id} ist nicht als verwaist bekannt; gelöscht wird nur, "
                "was der letzte Gesamtlauf als verwaist gemeldet hat."
            )
        existed = owui.delete_knowledge(kb_id)
        models = sorted({e.model_id for _, e in found if e.model_id})
        for model_id in models:
            if owui.delete_model(model_id):
                log.info("Modell %s zur verwaisten Sammlung gelöscht", model_id)
        for key, _ in found:
            del state.entries[key]
        state.save(state_file)
        if config.portal is not None:
            try:
                with portal.connect(config.portal.database) as conn:
                    conn.execute("DELETE FROM collections WHERE kb_id = ?", (kb_id,))
            except portal.PortalError as exc:
                log.warning("portal.db nicht aktualisiert: %s", exc)
    path = found[0][1].path
    if existed:
        msg = f"Verwaiste Sammlung {kb_id} ({path}) in Open WebUI gelöscht."
    else:
        msg = f"Sammlung {kb_id} ({path}) gab es in Open WebUI nicht mehr; Eintrag entfernt."
    if models:
        msg += f" Modell {', '.join(models)} ebenfalls gelöscht."
    log.info(msg)
    return msg
