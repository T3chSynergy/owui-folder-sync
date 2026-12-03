"""Abgleich in Open WebUI: Gruppen auflösen, Sammlungen anlegen, Namen und Rechte
angleichen, verwaiste Sammlungen markieren.

Zuerst wird ein ``ReconcilePlan`` berechnet, der nichts verändert (``plan``).
``apply`` führt ihn anschließend aus (``run``).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from owui_folder_sync.config import Config, is_same_or_inside
from owui_folder_sync.discovery import Target, Unreachable
from owui_folder_sync.owui import Grant, Group, Knowledge, OpenWebUI, OpenWebUIError, read_grants
from owui_folder_sync.state import Entry, State

log = logging.getLogger("owui_folder_sync.reconcile")

MARKER_PATTERN = re.compile(r"\[owui-folder-sync:([0-9a-f]{12})\]")
ORPHAN_PATTERN = re.compile(r"^VERWAIST seit (\d{4}-\d{2}-\d{2})\.\s*")
DEFAULT_DESCRIPTION = (
    "Wird automatisch vom Fileserver übernommen. Änderungen bitte im Quellordner "
    "vornehmen, nicht in Open WebUI."
)
GROUP_DESCRIPTION = (
    "Angelegt von owui-folder-sync für Leserechte auf Wissenssammlungen. "
    "Mitglieder trägt Open WebUI bei der Anmeldung über OIDC ein."
)


def marker(target_hash: str) -> str:
    return f"[owui-folder-sync:{target_hash}]"


def describe(target: Target) -> str:
    base = target.source.description or DEFAULT_DESCRIPTION
    return f"{base}\n\n{marker(target.hash)}"


def marker_of(description: str) -> str | None:
    match = MARKER_PATTERN.search(description)
    return match.group(1) if match else None


def orphaned_since(description: str) -> str | None:
    match = ORPHAN_PATTERN.match(description)
    return match.group(1) if match else None


def orphan_description(description: str, date: str) -> str:
    return f"VERWAIST seit {date}. {description}"


# --------------------------------------------------------------------------- #
# Gruppen
# --------------------------------------------------------------------------- #


@dataclass
class GroupResolution:
    ids: dict[str, str] = field(default_factory=dict)
    """Gruppenname → ID für vorhandene (oder im Lauf angelegte) Gruppen."""
    to_create: list[str] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    without_members: list[str] = field(default_factory=list)


def resolve_groups(
    names: Iterable[str], groups: list[Group], create_missing: bool
) -> GroupResolution:
    """Gruppennamen in IDs auflösen.

    Open WebUI ordnet OIDC-Gruppen **exakt** über den Namen zu (Groß-/Kleinschreibung
    zählt). Deshalb vergleicht das Tool ebenso exakt: Eine Gruppe, die nur in der
    Schreibweise abweicht, ist ein Konfigurationsfehler und wird nicht angelegt,
    sonst gäbe es zwei Gruppen und die Leserechte gingen ins Leere.
    """
    res = GroupResolution()
    by_name: dict[str, list[Group]] = {}
    for g in groups:
        by_name.setdefault(g.name, []).append(g)
    for name in sorted(set(names)):
        found = by_name.get(name, [])
        if len(found) > 1:
            res.errors[name] = (
                f"Gruppe {name!r} gibt es in Open WebUI {len(found)}-mal; bitte Doppel entfernen"
            )
        elif found:
            res.ids[name] = found[0].id
            if found[0].member_count == 0:
                res.without_members.append(name)
        else:
            similar = sorted(g.name for g in groups if g.name.lower() == name.lower())
            if similar:
                res.errors[name] = (
                    f"Gruppe {name!r} nicht gefunden, aber {', '.join(map(repr, similar))} "
                    "(Groß-/Kleinschreibung muss exakt dem OIDC-Gruppennamen entsprechen)"
                )
            elif create_missing:
                res.to_create.append(name)
            else:
                res.errors[name] = (
                    f"Gruppe {name!r} gibt es in Open WebUI nicht (noch niemand aus der Gruppe "
                    "hat sich angemeldet?); 'create_missing_groups' ist ausgeschaltet"
                )
    return res


# --------------------------------------------------------------------------- #
# Plan
# --------------------------------------------------------------------------- #


@dataclass
class CollectionAction:
    target: Target
    kb: Knowledge | None = None
    create: bool = False
    adopt: bool = False
    """Vorhandene Sammlung ohne Markierung wird übernommen (``adopt``)."""
    update_meta: bool = False
    reappeared: bool = False
    grants: frozenset[Grant] | None = None
    """Gewünschte Rechte; ``None``, solange noch anzulegende Gruppen fehlen."""
    grants_change: bool = False
    error: str | None = None

    @property
    def kb_id(self) -> str | None:
        return self.kb.id if self.kb else None


@dataclass
class OrphanAction:
    kb: Knowledge
    since: str | None
    """Datum der vorhandenen Markierung; ``None`` = wird jetzt markiert."""


@dataclass
class ReconcilePlan:
    groups: GroupResolution
    collections: list[CollectionAction]
    orphans: list[OrphanAction]
    duplicate_names: list[str]
    group_names: dict[str, str] = field(default_factory=dict)
    """Gruppen-ID → Name, um Rechte lesbar anzuzeigen."""


def describe_grants(grants: Iterable[Grant], group_names: dict[str, str]) -> list[str]:
    """Rechte lesbar machen, z. B. ``Gruppe 'OWUI-KB-Vertrieb' lesen``."""
    out = []
    for g in sorted(grants, key=lambda x: (x.principal_type, x.principal_id, x.permission)):
        right = "lesen" if g.permission == "read" else "schreiben"
        if g.principal_type == "group":
            who = f"Gruppe {group_names.get(g.principal_id, g.principal_id)!r}"
        elif g.principal_id == "*":
            who = "alle Benutzer"
        else:
            who = f"Benutzer {g.principal_id}"
        out.append(f"{who} {right}")
    return out


def _adopt(action: CollectionAction, kb_by_id: dict[str, Knowledge]) -> None:
    """Vorhandene Sammlung für ``adopt`` prüfen und übernehmen."""
    target = action.target
    kb = kb_by_id.get(target.adopt_id or "")
    if kb is None:
        action.error = (
            f"Zu übernehmende Sammlung {target.adopt_id!r} gibt es in Open WebUI nicht "
            "(ID falsch, oder Sammlung gelöscht? Dann 'adopt' aus der Konfiguration entfernen)"
        )
    elif (other := marker_of(kb.description)) is not None and other != target.hash:
        action.error = (
            f"Sammlung {kb.name!r} ({kb.id}) gehört schon zu einem anderen Quellordner "
            f"({marker(other)}) und kann nicht übernommen werden"
        )
    else:
        action.kb = kb
        action.adopt = True


def _desired_grants(target: Target, groups: GroupResolution) -> frozenset[Grant] | None:
    if any(g not in groups.ids for g in target.source.read_groups):
        return None
    return read_grants([groups.ids[g] for g in target.source.read_groups])


def _find_orphans(
    managed: dict[str, list[Knowledge]],
    all_targets: list[Target],
    unreachable: list[Unreachable],
    state: State,
) -> list[OrphanAction]:
    orphans: list[OrphanAction] = []
    desired = {t.hash for t in all_targets}
    unreachable_keys = [u.source.key for u in unreachable]
    state_by_id = state.by_kb_id()
    for h, kbs in sorted(managed.items()):
        if h in desired:
            continue
        for kb in kbs:
            known = state_by_id.get(kb.id)
            if unreachable_keys and (
                known is None or any(is_same_or_inside(known[0], root) for root in unreachable_keys)
            ):
                # Share nicht erreichbar: lieber nicht als verwaist markieren.
                continue
            orphans.append(OrphanAction(kb, orphaned_since(kb.description)))
    return orphans


def build_plan(  # noqa: PLR0912, PLR0913
    config: Config,
    state: State,
    *,
    targets: list[Target],
    all_targets: list[Target],
    unreachable: list[Unreachable],
    groups: list[Group],
    knowledge: list[Knowledge],
    handle_orphans: bool,
) -> ReconcilePlan:
    """Berechnen, was in Open WebUI zu tun ist, ohne etwas zu verändern.

    ``targets`` sind die zu bearbeitenden Quellordner (bei ``--source`` nur einer),
    ``all_targets`` alle gefundenen; nur Sammlungen außerhalb davon können verwaist
    sein.
    """
    names = {g for t in targets for g in t.source.read_groups}
    resolution = resolve_groups(names, groups, config.openwebui.create_missing_groups)

    managed: dict[str, list[Knowledge]] = {}
    for kb in knowledge:
        if (h := marker_of(kb.description)) is not None:
            managed.setdefault(h, []).append(kb)
    kb_by_id = {kb.id: kb for kb in knowledge}

    actions: list[CollectionAction] = []
    for target in targets:
        action = CollectionAction(target)
        actions.append(action)
        group_errors = [
            resolution.errors[g] for g in target.source.read_groups if g in resolution.errors
        ]
        if group_errors:
            action.error = "; ".join(group_errors)
            continue

        candidates = managed.get(target.hash, [])
        entry = state.entries.get(target.key)
        if entry and entry.kb_id in kb_by_id and kb_by_id[entry.kb_id] not in candidates:
            action.error = (
                f"Sammlung {entry.kb_id} trägt die Markierung {marker(target.hash)} nicht mehr "
                "in der Beschreibung. Markierung wiederherstellen oder die Sammlung in "
                "Open WebUI löschen (wird dann neu angelegt)"
            )
            continue
        if entry and any(kb.id == entry.kb_id for kb in candidates):
            action.kb = kb_by_id[entry.kb_id]
        elif len(candidates) == 1:
            action.kb = candidates[0]
        elif len(candidates) > 1:
            ids = ", ".join(kb.id for kb in candidates)
            action.error = (
                f"Mehrere Sammlungen tragen die Markierung {marker(target.hash)} ({ids}); "
                "bitte überzählige in Open WebUI löschen"
            )
            continue
        elif target.adopt_id:
            _adopt(action, kb_by_id)
            if action.error:
                continue
        else:
            action.create = True

        action.grants = _desired_grants(target, resolution)
        if action.kb is not None:
            action.reappeared = orphaned_since(action.kb.description) is not None
            action.update_meta = action.kb.name != target.name or action.kb.description != describe(
                target
            )
            action.grants_change = action.grants is None or action.kb.grants != action.grants

    orphans = _find_orphans(managed, all_targets, unreachable, state) if handle_orphans else []

    seen: dict[str, int] = {}
    for t in all_targets:
        seen[t.name.lower()] = seen.get(t.name.lower(), 0) + 1
    duplicates = sorted(t.name for t in all_targets if seen[t.name.lower()] > 1)

    return ReconcilePlan(resolution, actions, orphans, duplicates, {g.id: g.name for g in groups})


# --------------------------------------------------------------------------- #
# Ausführen
# --------------------------------------------------------------------------- #


def _apply_collection(
    action: CollectionAction, groups: GroupResolution, client: OpenWebUI, state: State
) -> None:
    target = action.target
    group_errors = [groups.errors[g] for g in target.source.read_groups if g in groups.errors]
    if group_errors:
        action.error = "; ".join(group_errors)
        return
    grants = _desired_grants(target, groups)
    if grants is None:  # pragma: no cover - durch die Prüfung oben ausgeschlossen
        action.error = "Lesegruppen nicht auflösbar"
        return
    action.grants = grants
    extra = {"collection": target.name}
    try:
        if action.kb is None:
            action.kb = client.create_knowledge(target.name, describe(target), grants)
            log.info("Sammlung angelegt (%s)", action.kb.id, extra=extra)
        else:
            if action.update_meta:
                client.update_knowledge(action.kb.id, target.name, describe(target))
                if action.adopt:
                    log.info(
                        "Vorhandene Sammlung %s übernommen (bisher %r)",
                        action.kb.id,
                        action.kb.name,
                        extra=extra,
                    )
                elif action.reappeared:
                    log.info(
                        "Quellordner ist wieder da, Markierung „verwaist“ entfernt", extra=extra
                    )
                else:
                    log.info("Name/Beschreibung angeglichen", extra=extra)
            action.grants_change = action.kb.grants != grants
            if action.grants_change:
                client.set_access(action.kb.id, grants)
                log.info(
                    "Leserechte angeglichen: %s", ", ".join(target.source.read_groups), extra=extra
                )
    except OpenWebUIError as exc:
        action.error = str(exc)
        return
    state.entries[target.key] = Entry(action.kb.id, target.path, target.source.name)


def apply_plan(plan: ReconcilePlan, client: OpenWebUI, state: State, today: str) -> None:
    """Plan in Open WebUI umsetzen. Fehler einzelner Sammlungen landen in ``action.error``."""
    for name in plan.groups.to_create:
        try:
            group = client.create_group(name, GROUP_DESCRIPTION)
        except OpenWebUIError as exc:
            plan.groups.errors[name] = f"Gruppe {name!r} konnte nicht angelegt werden: {exc}"
            continue
        plan.groups.ids[name] = group.id
        plan.group_names[group.id] = name
        log.info("Gruppe %r angelegt (noch ohne Mitglieder)", name)
    plan.groups.to_create = [n for n in plan.groups.to_create if n not in plan.groups.ids]

    for action in plan.collections:
        if not action.error:
            _apply_collection(action, plan.groups, client, state)

    for orphan in plan.orphans:
        if orphan.since is not None:
            continue
        try:
            client.update_knowledge(
                orphan.kb.id, orphan.kb.name, orphan_description(orphan.kb.description, today)
            )
            orphan.since = today
        except OpenWebUIError as exc:
            log.error(
                "Markierung „verwaist“ fehlgeschlagen: %s",
                exc,
                extra={"collection": orphan.kb.name},
            )
