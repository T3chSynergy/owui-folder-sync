"""Eigenes Modell je Sammlung aus einer Vorlage (``model_template``).

Die Vorlage ist ein normales Modell in Open WebUI (Grundmodell, Systemprompt,
Werkzeuge, Fähigkeiten, Bild …). Für jede Sammlung eines Eintrags mit
``model_template`` legt der Sync einmalig ein Modell nach diesem Vorbild an:
Name wie die Sammlung, die Sammlung als Wissen angehängt (zusätzlich zum Wissen
der Vorlage), Leserechte wie die Sammlung. Im Systemprompt und in der
Beschreibung werden ``{name}``, ``{description}`` und ``{subfolder}`` ersetzt.

Danach pflegt der Sync nur noch zwei Dinge: Die Sammlung muss als Wissen
angehängt sein, und die Rechte entsprechen denen der Sammlung. Alles andere
dürfen Fachbereiche in Open WebUI anpassen. Fehlt das Modell, wird es neu
angelegt. Entfällt die Vorlage im Eintrag, bleibt das Modell in Open WebUI,
wird aber nicht mehr gepflegt.
"""

from __future__ import annotations

import copy
import logging
from typing import Any

from owui_folder_sync.config import Mode
from owui_folder_sync.discovery import Target
from owui_folder_sync.owui import Knowledge, Model, OpenWebUI, OpenWebUIError, read_only
from owui_folder_sync.reconcile import CollectionAction, ModelStep, ReconcilePlan, describe
from owui_folder_sync.state import State

log = logging.getLogger("owui_folder_sync.models")

MODEL_ID_PREFIX = "owui-folder-sync-"


def model_id_for(target: Target) -> str:
    """Feste Modell-ID je Quellordner (bleibt gleich, auch wenn ``state.json`` fehlt)."""
    return f"{MODEL_ID_PREFIX}{target.hash}"


def _subfolder(target: Target) -> str:
    if target.source.mode is not Mode.SUBFOLDERS:
        return ""
    return target.path.replace("/", "\\").rstrip("\\").rsplit("\\", 1)[-1]


def _fill(text: str, target: Target) -> str:
    values = {
        "{name}": target.name,
        "{description}": describe(target),
        "{subfolder}": _subfolder(target),
    }
    for placeholder, value in values.items():
        text = text.replace(placeholder, value)
    return text


def knowledge_item(kb: Knowledge) -> dict[str, Any]:
    """Eintrag in ``meta.knowledge``, wie ihn die Oberfläche von Open WebUI anlegt."""
    return {"id": kb.id, "name": kb.name, "description": kb.description, "type": "collection"}


def from_template(template: Model, target: Target, kb: Knowledge, model_id: str) -> Model:
    meta = copy.deepcopy(template.meta)
    params = copy.deepcopy(template.params)
    if isinstance(meta.get("description"), str):
        meta["description"] = _fill(meta["description"], target)
    if isinstance(params.get("system"), str):
        params["system"] = _fill(params["system"], target)
    knowledge = [k for k in meta.get("knowledge") or [] if isinstance(k, dict)]
    if kb.id not in {k.get("id") for k in knowledge}:
        knowledge.append(knowledge_item(kb))
    meta["knowledge"] = knowledge
    return Model(model_id, target.name, template.base_model_id, meta, params)


class _Templates:
    def __init__(self, client: OpenWebUI) -> None:
        self.client = client
        self.cache: dict[str, Model | None] = {}

    def get(self, template_id: str) -> Model:
        if template_id not in self.cache:
            self.cache[template_id] = self.client.get_model(template_id)
        template = self.cache[template_id]
        if template is None:
            raise OpenWebUIError(f"Modellvorlage {template_id!r} gibt es in Open WebUI nicht")
        if not template.base_model_id:
            raise OpenWebUIError(
                f"Modellvorlage {template_id!r} beruht auf keinem Grundmodell; als Vorlage "
                "ein eigenes Modell (Arbeitsbereich → Modelle) wählen"
            )
        return template


def sync_models(plan: ReconcilePlan, client: OpenWebUI, state: State, *, dry_run: bool) -> None:
    """Modelle der Sammlungen anlegen bzw. Wissen und Rechte angleichen.

    Ergebnis je Sammlung in ``action.model``; Fehler betreffen nur das Modell.
    """
    templates = _Templates(client)
    for action in plan.collections:
        if action.error is None:
            _sync_model(action, client, state, templates, dry_run=dry_run)


def _sync_model(
    action: CollectionAction,
    client: OpenWebUI,
    state: State,
    templates: _Templates,
    *,
    dry_run: bool,
) -> None:
    target = action.target
    extra = {"collection": target.name}
    entry = state.entries.get(target.key)
    current = entry.model_id if entry else None
    template_id = target.source.model_template
    if template_id is None:
        if current:
            action.model = ModelStep(current, released=True)
            log.warning(
                "Keine Modellvorlage mehr: Modell %s bleibt in Open WebUI, wird aber nicht mehr "
                "gepflegt",
                current,
                extra=extra,
            )
            if not dry_run and entry is not None:
                entry.model_id = None
        return

    model_id = current or model_id_for(target)
    step = ModelStep(model_id)
    action.model = step
    try:
        existing = client.get_model(model_id)
        if existing is None:
            template = templates.get(template_id)
            step.created = True
            if dry_run or action.kb is None:
                return
            model = from_template(template, target, action.kb, model_id)
            client.create_model(
                Model(
                    model.id,
                    model.name,
                    model.base_model_id,
                    model.meta,
                    model.params,
                    read_only(action.grants or frozenset()),
                )
            )
            log.info("Modell %s aus Vorlage %r angelegt", model_id, template_id, extra=extra)
        elif action.kb is not None:
            if action.kb.id not in existing.knowledge_ids:
                step.knowledge_added = True
                if not dry_run:
                    meta = dict(existing.meta)
                    meta["knowledge"] = [
                        *[k for k in meta.get("knowledge") or [] if isinstance(k, dict)],
                        knowledge_item(action.kb),
                    ]
                    client.update_model_meta(existing, meta)
                    log.info("Sammlung als Wissen am Modell %s angehängt", model_id, extra=extra)
            if action.grants is not None and existing.grants != read_only(action.grants):
                step.grants_changed = True
                if not dry_run:
                    client.set_model_access(model_id, read_only(action.grants))
                    log.info("Rechte am Modell %s angeglichen", model_id, extra=extra)
    except OpenWebUIError as exc:
        step.error = str(exc)
        return
    if not dry_run and entry is not None:
        entry.model_id = model_id
