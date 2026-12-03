"""Ablauf von ``plan`` und ``run`` (siehe docs/architecture.md, „Ablauf eines Laufs“)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import TextIO

import httpx
from oikb.client import OikbClient

from owui_folder_sync import runtime
from owui_folder_sync.alerts import Alert, Alerter, EventId, Severity
from owui_folder_sync.config import Config
from owui_folder_sync.discovery import Discovery, Target, discover
from owui_folder_sync.exitcodes import ExitCode
from owui_folder_sync.owui import OpenWebUI, OpenWebUIError
from owui_folder_sync.reconcile import CollectionAction, ReconcilePlan, apply_plan, build_plan
from owui_folder_sync.state import State
from owui_folder_sync.sync import (
    Preview,
    ScanError,
    SyncOutcome,
    check_delete_guard,
    execute,
    prepare_oikb,
    preview,
    scan,
)

log = logging.getLogger("owui_folder_sync.runner")

STATE_FILE = "state.json"
LOCK_FILE = "owui-folder-sync.lock"


class Status(StrEnum):
    OK = "ok"
    BLOCKED = "blocked"
    FAILED = "failed"


@dataclass
class CollectionReport:
    target: Target
    action: CollectionAction
    status: Status = Status.OK
    message: str | None = None
    preview: Preview | None = None
    outcome: SyncOutcome | None = None
    files_found: int = 0
    skipped_type: int = 0
    skipped_size: list[str] = field(default_factory=list)

    @property
    def has_warnings(self) -> bool:
        o = self.outcome
        return bool(self.skipped_size or (o and (o.warnings or o.skipped_failed)))


@dataclass
class Report:
    dry_run: bool
    exit_code: ExitCode = ExitCode.OK
    aborted: str | None = None
    discovery: Discovery | None = None
    plan: ReconcilePlan | None = None
    collections: list[CollectionReport] = field(default_factory=list)


@dataclass(frozen=True)
class Options:
    dry_run: bool
    source: str | None = None
    allow_mass_delete: bool = False


class Runner:
    def __init__(
        self,
        config: Config,
        alerter: Alerter,
        api_key: str | None = None,
        today: date | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = config
        self.alerter = alerter
        self.api_key = api_key
        self.today = (today or date.today()).isoformat()
        self.transport = transport
        self.state_dir = runtime.state_dir(config)

    def _alert(
        self, severity: Severity, event: EventId, message: str, collection: str | None = None
    ) -> None:
        self.alerter.send(Alert(severity, event, message, collection))

    # ------------------------------------------------------------------ #

    def run(self, options: Options) -> Report:
        report = Report(dry_run=options.dry_run)
        try:
            if options.dry_run:
                self._run(options, report)
            else:
                with runtime.RunLock(self.state_dir / LOCK_FILE):
                    self._run(options, report)
        except (runtime.LockError, runtime.ApiKeyError, OpenWebUIError, _AbortError) as exc:
            report.aborted = str(exc)
        except Exception as exc:
            log.exception("Unerwarteter Fehler")
            report.aborted = f"Unerwarteter Fehler: {exc}"
        report.exit_code = self._exit_code(report)
        self._final_alert(report)
        return report

    def _run(self, options: Options, report: Report) -> None:
        api_key = self.api_key or runtime.load_api_key(self.config)
        url = str(self.config.openwebui.url)
        timeout = self.config.openwebui.timeout
        state_file = self.state_dir / STATE_FILE
        state = State.load(state_file)

        with (
            OpenWebUI(url, api_key, timeout, transport=self.transport) as owui,
            _oikb_client(url, api_key, timeout, self.transport) as oikb,
        ):
            owui.check_admin()

            discovery = discover(self.config)
            report.discovery = discovery
            targets = discovery.targets
            if options.source is not None:
                targets = [t for t in targets if t.name.lower() == options.source.lower()]
                if not targets:
                    hint = "".join(
                        f"; nicht erreichbar: {u.source.name} ({u.reason})"
                        for u in discovery.unreachable
                    )
                    raise _AbortError(f"Keine Sammlung namens {options.source!r} gefunden{hint}")

            for u in discovery.unreachable:
                if options.source is None or u.source is targets[0].source:
                    self._alert(
                        Severity.ERROR,
                        EventId.SOURCE_UNREACHABLE,
                        f"Eintrag übersprungen: {u.reason}",
                        u.source.name,
                    )

            plan = build_plan(
                self.config,
                state,
                targets=targets,
                all_targets=discovery.targets,
                unreachable=discovery.unreachable,
                groups=owui.list_groups(),
                knowledge=owui.list_knowledge(),
                handle_orphans=options.source is None,
            )
            report.plan = plan
            if not options.dry_run:
                prepare_oikb(self.state_dir)
                apply_plan(plan, owui, state, self.today)
                state.save(state_file)

            for name in plan.groups.to_create:
                log.info("Gruppe %r würde angelegt", name)
            for name in plan.groups.without_members:
                log.info("Gruppe %r hat noch keine Mitglieder (noch niemand angemeldet?)", name)
            for name in plan.duplicate_names:
                log.warning("Sammlungsname %r kommt mehrfach vor", name)
            for orphan in plan.orphans:
                if orphan.since is None and not options.dry_run:
                    continue  # Markieren fehlgeschlagen, bereits protokolliert
                since = orphan.since or self.today
                self._alert(
                    Severity.WARNING,
                    EventId.ORPHANED,
                    f"Sammlung ist verwaist (seit {since}), Quellordner fehlt. "
                    "Nicht gelöscht; bei Bedarf von Hand in Open WebUI löschen",
                    orphan.kb.name,
                )

            for action in plan.collections:
                report.collections.append(self._sync_one(action, oikb, options))
            if not options.dry_run:
                state.save(state_file)

    def _sync_one(
        self, action: CollectionAction, oikb: OikbClient, options: Options
    ) -> CollectionReport:
        target = action.target
        rep = CollectionReport(target, action)
        name = target.name
        if action.error:
            rep.status, rep.message = Status.FAILED, action.error
            event = EventId.GROUP_PROBLEM if "Gruppe" in action.error else EventId.COLLECTION_FAILED
            self._alert(Severity.ERROR, event, action.error, name)
            return rep
        try:
            s = scan(target.path, target.settings)
        except ScanError as exc:
            rep.status, rep.message = Status.FAILED, str(exc)
            self._alert(Severity.ERROR, EventId.COLLECTION_FAILED, str(exc), name)
            return rep
        rep.files_found, rep.skipped_type, rep.skipped_size = (
            s.found,
            s.skipped_type,
            s.skipped_size,
        )
        if s.skipped_size:
            self._alert(
                Severity.WARNING,
                EventId.FILES_SKIPPED,
                f"{len(s.skipped_size)} Datei(en) über dem Größenlimit übersprungen: "
                + "; ".join(s.skipped_size[:10])
                + (" …" if len(s.skipped_size) > 10 else ""),
                name,
            )
        try:
            rep.preview = preview(oikb, action.kb_id, s.manifest)
            reason = check_delete_guard(rep.preview, len(s.manifest), target.settings)
            if reason and options.allow_mass_delete:
                log.warning(
                    "Löschschutz für diesen Lauf aufgehoben: %s", reason, extra={"collection": name}
                )
                reason = None
            if reason:
                rep.status, rep.message = Status.BLOCKED, reason
                self._alert(Severity.ERROR, EventId.DELETE_GUARD, f"Löschschutz: {reason}", name)
                return rep
            if options.dry_run:
                return rep
            assert action.kb_id is not None  # noqa: S101 - apply_plan hat angelegt
            rep.outcome = execute(oikb, s, action.kb_id)
        except Exception as exc:  # eine Sammlung darf die anderen nie stoppen
            log.debug("Sync fehlgeschlagen", exc_info=True, extra={"collection": name})
            rep.status, rep.message = Status.FAILED, f"Sync fehlgeschlagen: {exc}"
            self._alert(Severity.ERROR, EventId.COLLECTION_FAILED, rep.message, name)
            return rep
        o = rep.outcome
        log.info(
            "Sync: %d neu, %d geändert, %d gelöscht, %d unverändert",
            o.added,
            o.modified,
            o.deleted,
            o.unchanged,
            extra={"collection": name},
        )
        if o.errors:
            rep.status = Status.FAILED
            rep.message = f"{len(o.errors)} Fehler: " + "; ".join(o.errors[:5])
            self._alert(Severity.ERROR, EventId.COLLECTION_FAILED, rep.message, name)
        for w in o.warnings:
            log.warning(w, extra={"collection": name})
        if o.skipped_failed:
            log.warning(
                "%d Datei(en) konnte Open WebUI nicht verarbeiten (werden übersprungen, bis sie "
                "sich ändern)",
                o.skipped_failed,
                extra={"collection": name},
            )
        return rep

    # ------------------------------------------------------------------ #

    @staticmethod
    def _exit_code(report: Report) -> ExitCode:
        if report.aborted:
            return ExitCode.ABORTED
        if any(c.status is not Status.OK for c in report.collections) or (
            report.discovery and report.discovery.unreachable
        ):
            return ExitCode.PARTIAL_FAILURE
        if any(c.has_warnings for c in report.collections) or (
            report.plan and (report.plan.orphans or report.plan.duplicate_names)
        ):
            return ExitCode.WARNINGS
        return ExitCode.OK

    def _final_alert(self, report: Report) -> None:
        if report.aborted:
            self._alert(Severity.ERROR, EventId.RUN_ABORTED, f"Lauf abgebrochen: {report.aborted}")
            return
        failed = sum(c.status is not Status.OK for c in report.collections)
        skipped = len(report.discovery.unreachable) if report.discovery else 0
        text = (
            f"{'Probelauf' if report.dry_run else 'Lauf'} beendet: "
            f"{len(report.collections)} Sammlung(en), {failed} fehlgeschlagen/gesperrt, "
            f"{skipped} Eintrag/Einträge nicht erreichbar, Exit-Code {int(report.exit_code)}"
        )
        if report.exit_code is ExitCode.OK:
            self._alert(Severity.INFO, EventId.RUN_OK, text)
        elif report.exit_code is ExitCode.WARNINGS:
            self._alert(Severity.WARNING, EventId.RUN_WARNINGS, text)
        else:
            self._alert(Severity.ERROR, EventId.RUN_FAILED, text)


class _AbortError(Exception):
    pass


def _oikb_client(
    url: str, api_key: str, timeout: float, transport: httpx.BaseTransport | None
) -> OikbClient:
    client = OikbClient(url, api_key, timeout=timeout)
    if transport is not None:  # nur für Tests: gleiche Attrappe wie für unseren Client
        client._http = httpx.Client(
            base_url=f"{url.rstrip('/')}/api/v1",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
            transport=transport,
        )
    return client


# --------------------------------------------------------------------------- #
# Ausgabe
# --------------------------------------------------------------------------- #


def print_report(report: Report, out: TextIO) -> None:  # noqa: PLR0912
    title = "Plan (Probelauf, nichts wurde geändert)" if report.dry_run else "Zusammenfassung"
    print(title, file=out)
    print("=" * len(title), file=out)
    if report.aborted:
        print(f"Abgebrochen: {report.aborted}", file=out)
        print(f"Exit-Code: {int(report.exit_code)}", file=out)
        return
    plan = report.plan
    if plan and plan.groups.to_create:
        what = "Würde Gruppen anlegen" if report.dry_run else "Gruppen nicht angelegt (Fehler)"
        print(f"{what}: {', '.join(plan.groups.to_create)}", file=out)
    for c in report.collections:
        a = c.action
        flags = []
        if a.create:
            flags.append("neu" if report.dry_run else "angelegt")
        if a.reappeared:
            flags.append("wieder da")
        elif a.update_meta:
            flags.append("Name/Beschreibung")
        if a.grants_change and not a.create:
            flags.append("Rechte")
        head = f"- {c.target.name}" + (f" [{', '.join(flags)}]" if flags else "")
        print(head, file=out)
        if c.status is Status.FAILED:
            print(f"    FEHLER: {c.message}", file=out)
        elif c.status is Status.BLOCKED:
            print(f"    GESPERRT (Löschschutz): {c.message}", file=out)
        if c.outcome:
            o = c.outcome
            print(
                f"    Dateien: +{o.added} ~{o.modified} -{o.deleted}, {o.unchanged} unverändert",
                file=out,
            )
        elif c.preview:
            p = c.preview
            print(
                f"    Dateien: +{p.added} ~{p.modified} -{p.deleted}, {p.unchanged} unverändert",
                file=out,
            )
        if c.skipped_type:
            print(f"    {c.skipped_type} Datei(en) nicht in der Positivliste (include)", file=out)
        if c.skipped_size:
            print(f"    {len(c.skipped_size)} Datei(en) über dem Größenlimit", file=out)
    if report.discovery:
        for u in report.discovery.unreachable:
            print(f"- {u.source.name}: ÜBERSPRUNGEN, {u.reason}", file=out)
    if plan:
        for orphan in plan.orphans:
            since = orphan.since or "heute"
            print(f"- {orphan.kb.name}: VERWAIST seit {since} (nicht gelöscht)", file=out)
        if plan.groups.without_members:
            print(
                "Hinweis: Gruppen ohne Mitglieder (füllen sich bei der ersten Anmeldung): "
                + ", ".join(plan.groups.without_members),
                file=out,
            )
    print(f"Exit-Code: {int(report.exit_code)}", file=out)
