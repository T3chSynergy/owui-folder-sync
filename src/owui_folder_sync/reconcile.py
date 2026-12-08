"""Abgleich in Open WebUI: Gruppen auflösen, Sammlungen anlegen, Namen und Rechte
angleichen, verwaiste Sammlungen erkennen.

Welche Sammlung zu welchem Quellordner gehört, steht nur im Zustand
(``state.json``, siehe :mod:`owui_folder_sync.state`). Name und Beschreibung in
Open WebUI enthalten nur, was in der Konfiguration bzw. im Portal steht: Open WebUI
bettet beides ein und die KI wählt danach die Sammlung aus.

Zuerst wird ein ``ReconcilePlan`` berechnet, der nichts verändert (``plan``).
``apply`` führt ihn anschließend aus (``run``).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from owui_folder_sync.config import Config, Mode, is_same_or_inside, source_key
from owui_folder_sync.discovery import Target, Unreachable
from owui_folder_sync.owui import Grant, Group, Knowledge, OpenWebUI, OpenWebUIError, read_grants
from owui_folder_sync.state import Entry, State

log = logging.getLogger("owui_folder_sync.reconcile")

MARKER_PATTERN = re.compile(r"\[owui-folder-sync:([0-9a-f]{12})\]")
ORPHAN_PATTERN = re.compile(r"^VERWAIST seit (\d{4}-\d{2}-\d{2})\.\s*")
# Nur noch zum Aufräumen von Beschreibungen älterer Versionen
LEGACY_DESCRIPTION = (
    "Wird automatisch vom Fileserver übernommen. Änderungen bitte im Quellordner "
    "vornehmen, nicht in Open WebUI."
)
GROUP_DESCRIPTION = (
    "Angelegt von owui-folder-sync für Leserechte auf Wissenssammlungen. "
    "Mitglieder trägt Open WebUI bei der Anmeldung über OIDC ein."
)


def describe(target: Target) -> str:
    """Beschreibung in Open WebUI: nur der Text aus Konfiguration bzw. Portal."""
    return target.source.description or ""


def marker_of(description: str) -> str | None:
    """Markierung älterer Versionen (``[owui-folder-sync:<hash>]``), nur für den Übergang."""
    match = MARKER_PATTERN.search(description)
    return match.group(1) if match else None


def legacy_orphaned_since(description: str) -> str | None:
    match = ORPHAN_PATTERN.match(description)
    return match.group(1) if match else None


def clean_legacy_description(description: str) -> str:
    """Kennung, Standardtext und „VERWAIST seit …“ älterer Versionen entfernen."""
    text = ORPHAN_PATTERN.sub("", description)
    text = MARKER_PATTERN.sub("", text).replace(LEGACY_DESCRIPTION, "")
    return text.strip()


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
class ModelStep:
    """Eigenes Modell zur Sammlung (``model_template``), siehe ``models.py``."""

    model_id: str
    created: bool = False
    knowledge_added: bool = False
    grants_changed: bool = False
    released: bool = False
    """Vorlage entfernt: Das Modell bleibt in Open WebUI, wird aber nicht mehr gepflegt."""
    error: str | None = None


@dataclass
class CollectionAction:
    target: Target
    kb: Knowledge | None = None
    create: bool = False
    adopt: bool = False
    """Vorhandene, bisher nicht zugeordnete Sammlung wird übernommen (``adopt``)."""
    moved_from: str | None = None
    """Bisheriger Ordner der Sammlung, wenn der Pfad des Eintrags geändert wurde."""
    update_meta: bool = False
    reappeared: bool = False
    grants: frozenset[Grant] | None = None
    """Gewünschte Rechte; ``None``, solange noch anzulegende Gruppen fehlen."""
    grants_change: bool = False
    error: str | None = None
    name_taken: list[str] = field(default_factory=list)
    model: ModelStep | None = None
    """IDs fremder Sammlungen in Open WebUI mit demselben Namen (nur Warnung)."""

    @property
    def kb_id(self) -> str | None:
        return self.kb.id if self.kb else None


@dataclass
class OrphanAction:
    kb: Knowledge
    key: str
    """Schlüssel im Zustand (Quellordner); ``legacy:<id>`` für alte Markierungen."""
    since: str | None
    """Seit wann verwaist; ``None`` = wird in diesem Lauf verwaist."""
    path: str = ""
    source: str = ""
    legacy_description: str | None = None
    """Bereinigte Beschreibung, falls noch eine alte Markierung zu entfernen ist."""


@dataclass
class ReconcilePlan:
    groups: GroupResolution
    collections: list[CollectionAction]
    orphans: list[OrphanAction]
    duplicate_names: list[str]
    group_names: dict[str, str] = field(default_factory=dict)
    stale_keys: list[str] = field(default_factory=list)
    """Einträge im Zustand, deren Sammlung in Open WebUI gelöscht wurde und deren
    Ordner es nicht mehr gibt: werden entfernt."""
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


def _adopt(action: CollectionAction, kb_by_id: dict[str, Knowledge], state: State) -> None:
    """Vorhandene Sammlung für ``adopt`` prüfen und übernehmen."""
    target = action.target
    kb = kb_by_id.get(target.adopt_id or "")
    owner = state.by_kb_id().get(target.adopt_id or "")
    if kb is None:
        action.error = (
            f"Zu übernehmende Sammlung {target.adopt_id!r} gibt es in Open WebUI nicht "
            "(ID falsch, oder Sammlung gelöscht? Dann 'adopt' aus der Konfiguration entfernen)"
        )
    elif owner is not None and owner[0] != target.key and owner[1].orphaned_since is None:
        action.error = (
            f"Sammlung {kb.name!r} ({kb.id}) gehört schon zu einem anderen Quellordner "
            f"({owner[1].path}) und kann nicht übernommen werden"
        )
    elif (other := marker_of(kb.description)) is not None and other != target.hash:
        action.error = (
            f"Sammlung {kb.name!r} ({kb.id}) gehört laut alter Markierung schon zu einem "
            "anderen Quellordner und kann nicht übernommen werden"
        )
    else:
        action.kb = kb
        action.adopt = True


def _desired_grants(target: Target, groups: GroupResolution) -> frozenset[Grant] | None:
    src = target.source
    if any(g not in groups.ids for g in src.all_groups):
        return None
    ids = {name.lower(): gid for name, gid in groups.ids.items()}
    return read_grants(
        [ids[g.lower()] for g in src.read_groups], [ids[g.lower()] for g in src.write_groups]
    )


def _find_orphans(  # noqa: PLR0913
    legacy: dict[str, list[Knowledge]],
    *,
    all_targets: list[Target],
    unreachable: list[Unreachable],
    state: State,
    kb_by_id: dict[str, Knowledge],
    used: set[str],
) -> list[OrphanAction]:
    """Sammlungen im Zustand (bzw. mit alter Markierung), zu denen es keinen Ordner mehr gibt."""
    orphans: list[OrphanAction] = []
    desired_keys = {t.key for t in all_targets}
    desired_hashes = {t.hash for t in all_targets}
    unreachable_keys = [u.source.key for u in unreachable]
    for key, entry in sorted(state.entries.items()):
        kb = kb_by_id.get(entry.kb_id)
        if key in desired_keys or kb is None or kb.id in used:
            continue
        if unreachable_keys and (
            key.startswith("legacy:") or any(is_same_or_inside(key, r) for r in unreachable_keys)
        ):
            # Share nicht erreichbar: lieber nicht als verwaist behandeln.
            continue
        cleaned = clean_legacy_description(kb.description)
        orphans.append(
            OrphanAction(
                kb,
                key,
                entry.orphaned_since,
                entry.path,
                entry.source,
                cleaned if cleaned != kb.description else None,
            )
        )
    known = {e.kb_id for e in state.entries.values()} | used
    for h, kbs in sorted(legacy.items()):
        if h in desired_hashes:
            continue
        for kb in kbs:
            if kb.id in known or unreachable_keys:
                continue
            orphans.append(
                OrphanAction(
                    kb,
                    f"legacy:{kb.id}",
                    legacy_orphaned_since(kb.description),
                    "",
                    kb.name,
                    clean_legacy_description(kb.description),
                )
            )
    return orphans


def _mark_name_taken(
    actions: list[CollectionAction], knowledge: list[Knowledge], owned: dict[str, str]
) -> None:
    """Fremde Sammlungen mit demselben Namen melden; sie werden nie angefasst."""
    for action in actions:
        if action.error is None:
            name = action.target.name.lower()
            action.name_taken = sorted(
                kb.id
                for kb in knowledge
                if kb.name.lower() == name and kb.id != action.kb_id and kb.id not in owned
            )


def _last_segment(key: str) -> str:
    return key.rstrip("\\").rsplit("\\", 1)[-1]


def _moved_from(
    target: Target, state: State, taken: set[str], kb_by_id: dict[str, Knowledge]
) -> str | None:
    """Bisheriger Schlüssel der Sammlung, wenn der Ordner des Eintrags umgezogen ist.

    Wird der Pfad eines Eintrags geändert (z. B. Umzug auf einen anderen Fileserver),
    behält jede Sammlung ihre Zuordnung: im Modus ``folder`` die eine Sammlung des
    Eintrags, im Modus ``subfolders`` die Sammlung mit demselben Unterordnernamen.
    Infrage kommen nur Zuordnungen desselben Eintrags (gleicher Name), deren Ordner
    kein aktueller Quellordner mehr ist. Ist die Wahl nicht eindeutig, entsteht wie
    bisher eine neue Sammlung.
    """
    src = target.source
    candidates = [
        key
        for key, e in state.entries.items()
        if e.source.lower() == src.name.lower()
        and key not in taken
        and not key.startswith("legacy:")
        and e.kb_id in kb_by_id
    ]
    if src.mode is Mode.SUBFOLDERS:
        wanted = _last_segment(target.key)
        candidates = [k for k in candidates if _last_segment(source_key(k)) == wanted]
    return candidates[0] if len(candidates) == 1 else None


def _move_or_create(
    action: CollectionAction,
    state: State,
    taken: set[str],
    kb_by_id: dict[str, Knowledge],
    claimed: set[str],
) -> None:
    """Sammlung eines umgezogenen Ordners weiterverwenden, sonst neu anlegen."""
    old = _moved_from(action.target, state, taken, kb_by_id)
    if old is None:
        action.create = True
        return
    claimed.add(old)
    entry = state.entries[old]
    action.kb = kb_by_id[entry.kb_id]
    action.moved_from = entry.path
    action.reappeared = entry.orphaned_since is not None


def build_plan(  # noqa: PLR0913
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
    names = {g for t in targets for g in t.source.all_groups}
    resolution = resolve_groups(names, groups, config.openwebui.create_missing_groups)

    # Markierungen älterer Versionen: nur, um noch nicht im Zustand stehende Sammlungen
    # beim Übergang zuzuordnen.
    legacy: dict[str, list[Knowledge]] = {}
    for kb in knowledge:
        if (h := marker_of(kb.description)) is not None:
            legacy.setdefault(h, []).append(kb)
    kb_by_id = {kb.id: kb for kb in knowledge}
    owned = {e.kb_id: k for k, e in state.entries.items()}

    actions: list[CollectionAction] = []
    desired_keys = {t.key for t in all_targets}
    claimed: set[str] = set()
    for target in targets:
        action = CollectionAction(target)
        actions.append(action)
        group_errors = [
            resolution.errors[g] for g in target.source.all_groups if g in resolution.errors
        ]
        if group_errors:
            action.error = "; ".join(group_errors)
            continue

        entry = state.entries.get(target.key)
        candidates = [
            kb for kb in legacy.get(target.hash, []) if owned.get(kb.id) in (None, target.key)
        ]
        if entry and entry.kb_id in kb_by_id:
            action.kb = kb_by_id[entry.kb_id]
            action.reappeared = entry.orphaned_since is not None
        elif len(candidates) == 1:
            action.kb = candidates[0]
        elif len(candidates) > 1:
            ids = ", ".join(kb.id for kb in candidates)
            action.error = (
                f"Mehrere Sammlungen gehören laut alter Markierung zu diesem Ordner ({ids}); "
                "bitte überzählige in Open WebUI löschen"
            )
            continue
        elif target.adopt_id:
            _adopt(action, kb_by_id, state)
            if action.error:
                continue
        else:
            _move_or_create(action, state, desired_keys | claimed, kb_by_id, claimed)

        action.grants = _desired_grants(target, resolution)
        if action.kb is not None:
            action.reappeared = action.reappeared or (
                legacy_orphaned_since(action.kb.description) is not None
            )
            action.update_meta = action.kb.name != target.name or action.kb.description != describe(
                target
            )
            action.grants_change = action.grants is None or action.kb.grants != action.grants

    _mark_name_taken(actions, knowledge, owned)

    used = {a.kb.id for a in actions if a.kb is not None}
    orphans = (
        _find_orphans(
            legacy,
            all_targets=all_targets,
            unreachable=unreachable,
            state=state,
            kb_by_id=kb_by_id,
            used=used,
        )
        if handle_orphans
        else []
    )

    seen: dict[str, int] = {}
    for t in all_targets:
        seen[t.name.lower()] = seen.get(t.name.lower(), 0) + 1
    duplicates = sorted(t.name for t in all_targets if seen[t.name.lower()] > 1)

    stale = (
        sorted(
            k for k, e in state.entries.items() if e.kb_id not in kb_by_id and k not in desired_keys
        )
        if handle_orphans
        else []
    )
    return ReconcilePlan(
        resolution, actions, orphans, duplicates, {g.id: g.name for g in groups}, stale
    )


# --------------------------------------------------------------------------- #
# Ausführen
# --------------------------------------------------------------------------- #


def _apply_collection(
    action: CollectionAction, groups: GroupResolution, client: OpenWebUI, state: State
) -> None:
    target = action.target
    group_errors = [groups.errors[g] for g in target.source.all_groups if g in groups.errors]
    if group_errors:
        action.error = "; ".join(group_errors)
        return
    grants = _desired_grants(target, groups)
    if grants is None:  # pragma: no cover - durch die Prüfung oben ausgeschlossen
        action.error = "Gruppen nicht auflösbar"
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
            _log_reuse(action, action.kb, extra)
            action.grants_change = action.kb.grants != grants
            if action.grants_change:
                client.set_access(action.kb.id, grants)
                log.info(
                    "Rechte angeglichen: %s",
                    ", ".join(describe_grants(grants, {v: k for k, v in groups.ids.items()})),
                    extra=extra,
                )
    except OpenWebUIError as exc:
        action.error = str(exc)
        return
    # Eine übernommene oder umgezogene Sammlung, die bisher unter anderem Schlüssel stand
    previous = state.entries.get(target.key)
    for key, entry in list(state.entries.items()):
        if entry.kb_id == action.kb.id and key != target.key:
            previous = previous or entry
            del state.entries[key]
    state.entries[target.key] = Entry(
        action.kb.id,
        target.path,
        target.source.name,
        model_id=previous.model_id if previous else None,
    )


def _log_reuse(action: CollectionAction, kb: Knowledge, extra: dict[str, str]) -> None:
    if action.moved_from:
        log.info("Ordner umgezogen (bisher %s), Sammlung bleibt", action.moved_from, extra=extra)
    if not action.update_meta:
        return
    if action.adopt:
        log.info("Vorhandene Sammlung %s übernommen (bisher %r)", kb.id, kb.name, extra=extra)
    elif action.reappeared:
        log.info("Quellordner ist wieder da, nicht mehr verwaist", extra=extra)
    else:
        log.info("Name/Beschreibung angeglichen", extra=extra)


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
        if orphan.legacy_description is not None:
            # Alte Markierung und „VERWAIST seit …“ aus der Beschreibung entfernen
            try:
                client.update_knowledge(orphan.kb.id, orphan.kb.name, orphan.legacy_description)
            except OpenWebUIError as exc:
                log.error(
                    "Alte Markierung nicht entfernt: %s", exc, extra={"collection": orphan.kb.name}
                )
        if orphan.since is None:
            orphan.since = today
        previous = state.entries.get(orphan.key)
        state.entries[orphan.key] = Entry(
            orphan.kb.id,
            orphan.path,
            orphan.source,
            orphaned_since=orphan.since,
            model_id=previous.model_id if previous else None,
        )
    for key in plan.stale_keys:
        state.entries.pop(key, None)
