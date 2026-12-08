"""Ablauf von ``plan`` und ``run`` (siehe docs/architecture.md, „Ablauf eines Laufs“)."""

from __future__ import annotations

import io
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from enum import StrEnum
from typing import TextIO

import httpx
from oikb.client import OikbClient

from owui_folder_sync import portal, runtime
from owui_folder_sync.alerts import Alert, Alerter, EventId, Severity
from owui_folder_sync.config import Config, Mode, Source, merge_sources
from owui_folder_sync.discovery import Discovery, Target, discover
from owui_folder_sync.exitcodes import ExitCode
from owui_folder_sync.hooks import run_hook
from owui_folder_sync.models import sync_models
from owui_folder_sync.owui import OpenWebUI, OpenWebUIError
from owui_folder_sync.reconcile import (
    CollectionAction,
    ModelStep,
    ReconcilePlan,
    apply_plan,
    build_plan,
    describe_grants,
)
from owui_folder_sync.state import Entry, State
from owui_folder_sync.sync import (
    Preview,
    RetryingOikbClient,
    Scan,
    ScanError,
    SyncOutcome,
    check_delete_guard,
    error_hints,
    execute,
    prepare_oikb,
    preview,
    scan,
    sync_cancelled_error,
)

log = logging.getLogger("owui_folder_sync.runner")

STATE_FILE = "state.json"
LOCK_FILE = "owui-folder-sync.lock"
CANCEL_CHECK_SECONDS = 5.0
"""So oft wird beim Hochladen höchstens in portal.db nachgesehen, ob abgebrochen wurde."""
PROGRESS_SECONDS = 60.0
"""So oft wird höchstens ein Stand in portal.db geschrieben."""


class Status(StrEnum):
    OK = "ok"
    BLOCKED = "blocked"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class CollectionReport:
    target: Target
    action: CollectionAction
    status: Status = Status.OK
    message: str | None = None
    preview: Preview | None = None
    outcome: SyncOutcome | None = None
    files_found: int = 0
    skipped_ignored: int = 0
    skipped_type: int = 0
    skipped_size: list[str] = field(default_factory=list)
    skipped_dirs: list[str] = field(default_factory=list)

    @property
    def has_warnings(self) -> bool:
        o = self.outcome
        model = self.action.model
        return bool(
            self.skipped_size
            or self.action.name_taken
            or (model and (model.error or model.released))
            or (o and (o.warnings or o.skipped_failed))
        )


@dataclass
class EntryReport:
    """Ergebnis je Eintrag bzw. Bereich (für Befehle danach und den Verlauf im Portal)."""

    source: Source
    status: str = "ok"
    messages: list[str] = field(default_factory=list)
    hook_before: str | None = None
    hook_after: str | None = None


@dataclass
class Report:
    dry_run: bool
    exit_code: ExitCode = ExitCode.OK
    aborted: str | None = None
    discovery: Discovery | None = None
    plan: ReconcilePlan | None = None
    collections: list[CollectionReport] = field(default_factory=list)
    entries: list[EntryReport] = field(default_factory=list)
    area_errors: list[str] = field(default_factory=list)
    area_ids: dict[str, int] = field(default_factory=dict)
    """Name des Eintrags (klein) → ID des Bereichs im Portal."""
    run_id: int | None = None
    """ID im Verlauf des Portals (nur bei echten Läufen mit Portal)."""
    cancelled: bool = False
    """Im Portal abgebrochen; die restlichen Sammlungen wurden ausgelassen."""


@dataclass(frozen=True)
class Options:
    dry_run: bool
    source: str | None = None
    """Nur die Sammlung mit diesem Namen."""
    entry: str | None = None
    """Nur der Eintrag bzw. Bereich mit diesem Namen (alle seine Sammlungen)."""
    allow_mass_delete: bool = False
    trigger: str = "cli"
    """Auslöser für den Verlauf: ``scheduled``, ``manual`` (Portal) oder ``cli``."""

    @property
    def partial(self) -> bool:
        return self.source is not None or self.entry is not None


class RunControl:
    """Abbrechen und Fortschritt für einen Lauf aus dem Portal.

    oikb fragt sehr oft (vor jeder Datei, mehrfach), ob abgebrochen werden soll.
    ``cancel`` wird deshalb höchstens alle ``cancel_every`` Sekunden wirklich
    gefragt (Datenbankabfrage), ein ``True`` bleibt bestehen. Der Fortschritt geht
    beim ersten Mal sofort und danach höchstens alle ``progress_every`` Sekunden an
    ``progress`` (ein grober Stand reicht, spart Schreibzugriffe auf portal.db).
    """

    def __init__(
        self,
        cancel: Callable[[], bool] | None = None,
        progress: Callable[[str], None] | None = None,
        *,
        cancel_every: float | None = None,
        progress_every: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._cancel = cancel
        self._progress = progress
        self._cancel_every = CANCEL_CHECK_SECONDS if cancel_every is None else cancel_every
        self._progress_every = PROGRESS_SECONDS if progress_every is None else progress_every
        self._clock = clock
        self._cancelled = False
        self._cancel_checked: float | None = None
        self._progress_written: float | None = None

    def cancelled(self, *, now: bool = False) -> bool:
        """Abbrechen angefordert? ``now=True`` fragt ohne Wartezeit (zwischen Sammlungen)."""
        if self._cancelled or self._cancel is None:
            return self._cancelled
        t = self._clock()
        if now or self._cancel_checked is None or t - self._cancel_checked >= self._cancel_every:
            self._cancel_checked = t
            self._cancelled = bool(self._cancel())
        return self._cancelled

    def report(self, text: str) -> None:
        """Stand melden, wenn seit der letzten Meldung genug Zeit vergangen ist."""
        if self._progress is None:
            return
        t = self._clock()
        if self._progress_written is not None and t - self._progress_written < self._progress_every:
            return
        self._progress_written = t
        try:
            self._progress(text)
        except Exception:  # der Fortschritt darf den Lauf nie stören
            log.debug("Fortschritt nicht gespeichert", exc_info=True)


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
        self._control = RunControl()
        self._uploaded = 0
        self._to_upload = 0

    def _alert(
        self, severity: Severity, event: EventId, message: str, collection: str | None = None
    ) -> None:
        self.alerter.send(Alert(severity, event, message, collection))

    # ------------------------------------------------------------------ #

    def run(
        self,
        options: Options,
        *,
        hold_lock: bool = True,
        cancel: Callable[[], bool] | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> Report:
        """Lauf ausführen. ``hold_lock=False``, wenn der Aufrufer die Sperre schon hält.

        ``cancel`` wird vor jeder Sammlung und (über oikb) vor jeder Datei gefragt;
        liefert es ``True``, endet der Lauf nach der Datei, die gerade hochgeladen
        wird (Abbrechen im Portal). Was fehlt, holt der nächste Lauf nach.
        ``progress`` bekommt etwa einmal pro Minute einen kurzen Stand als Text.
        """
        report = Report(dry_run=options.dry_run)
        self._control = RunControl(cancel, progress)
        run_id = self._start_history(options)
        try:
            if options.dry_run or not hold_lock:
                self._run(options, report)
            else:
                with runtime.RunLock(self.state_dir / LOCK_FILE):
                    self._run(options, report)
        except (
            runtime.LockError,
            runtime.ApiKeyError,
            OpenWebUIError,
            portal.PortalError,
            _AbortError,
        ) as exc:
            report.aborted = str(exc)
        except Exception as exc:
            log.exception("Unerwarteter Fehler")
            report.aborted = f"Unerwarteter Fehler: {exc}"
        report.exit_code = self._exit_code(report)
        self._final_alert(report)
        if run_id is not None:
            report.run_id = run_id
            self._finish_history(report)
        return report

    # -- Bereiche aus dem Portal ----------------------------------------- #

    def _effective_config(self, report: Report) -> Config:
        """``config.yaml`` plus eingeschaltete Bereiche aus dem Portal."""
        if self.config.portal is None:
            return self.config
        with portal.connect(self.config.portal.database) as conn:
            areas = portal.load_areas(conn)
        config, errors = merge_sources(self.config, areas.sources)
        report.area_ids = {
            k: v for k, v in areas.ids.items() if any(s.name.lower() == k for s in config.sources)
        }
        report.area_errors = areas.errors + errors
        for err in report.area_errors:
            self._alert(Severity.ERROR, EventId.AREA_INVALID, f"Bereich übersprungen: {err}")
        return config

    def _start_history(self, options: Options) -> int | None:
        if options.dry_run or self.config.portal is None:
            return None
        selection = options.entry or options.source
        try:
            with portal.connect(self.config.portal.database) as conn:
                return portal.start_run(conn, options.trigger, selection)
        except portal.PortalError as exc:
            self._alert(
                Severity.WARNING, EventId.PORTAL_PROBLEM, f"Verlauf nicht gespeichert: {exc}"
            )
            return None

    def _finish_history(self, report: Report) -> None:
        assert self.config.portal is not None and report.run_id is not None  # noqa: S101
        out = io.StringIO()
        print_report(report, out)
        areas: list[portal.AreaResult] = []
        for e in report.entries:
            area_id = report.area_ids.get(e.source.name.lower())
            if area_id is None:
                continue
            counts = [
                c.outcome for c in report.collections if c.target.source is e.source and c.outcome
            ]
            areas.append(
                portal.AreaResult(
                    area_id,
                    e.status,
                    "; ".join(e.messages) or None,
                    sum(o.added for o in counts),
                    sum(o.modified for o in counts),
                    sum(o.deleted for o in counts),
                )
            )
        collections: list[portal.CollectionResult] = []
        for c in report.collections:
            area_id = report.area_ids.get(c.target.source.name.lower())
            if area_id is None:
                continue
            o = c.outcome
            subfolder = (
                c.target.path.replace("/", "\\").rstrip("\\").rsplit("\\", 1)[-1]
                if c.target.source.mode is Mode.SUBFOLDERS
                else None
            )
            collections.append(
                portal.CollectionResult(
                    area_id=area_id,
                    path_key=c.target.key,
                    subfolder=subfolder,
                    name=c.target.name,
                    kb_id=c.action.kb_id,
                    model_id=(
                        c.action.model.model_id
                        if c.action.model and not c.action.model.released
                        else None
                    ),
                    status=c.status.value,
                    message=c.message,
                    added=o.added if o else 0,
                    modified=o.modified if o else 0,
                    deleted=o.deleted if o else 0,
                    unchanged=o.unchanged if o else 0,
                )
            )
        try:
            with portal.connect(self.config.portal.database) as conn:
                portal.finish_run(
                    conn,
                    report.run_id,
                    exit_code=int(report.exit_code),
                    aborted=report.aborted,
                    summary=out.getvalue(),
                    areas=areas,
                    collections=collections,
                )
                if report.plan:
                    portal.mark_orphaned(
                        conn,
                        [o.kb.id for o in report.plan.orphans],
                        self.today,
                    )
        except portal.PortalError as exc:
            self._alert(
                Severity.WARNING, EventId.PORTAL_PROBLEM, f"Verlauf nicht gespeichert: {exc}"
            )

    # -- Auswahl und Befehle vor/nach ------------------------------------ #

    def _selected_entries(self, config: Config, options: Options) -> list[Source]:
        if options.entry is not None:
            src = config.find_source(options.entry)
            if src is None:
                raise _AbortError(f"Kein Eintrag/Bereich namens {options.entry!r} gefunden")
            return [src]
        if options.source is not None:
            found = [
                t.source
                for t in discover(config).targets
                if t.name.lower() == options.source.lower()
            ]
            return found[:1]
        return list(config.sources)

    def _hooks_before(self, entries: list[EntryReport], options: Options) -> dict[str, str]:
        failed: dict[str, str] = {}
        for e in entries:
            if options.dry_run:
                if e.source.hooks and e.source.hooks.before:
                    log.info(
                        "Befehl vor der Replikation würde ausgeführt: %s",
                        e.source.hooks.before,
                        extra={"collection": e.source.name},
                    )
                continue
            result = run_hook(e.source, "before")
            if result is None:
                continue
            e.hook_before = result.message
            if not result.ok:
                failed[e.source.name.lower()] = result.message
                self._alert(Severity.ERROR, EventId.HOOK_FAILED, result.message, e.source.name)
        return failed

    def _hooks_after(self, entries: list[EntryReport], options: Options) -> None:
        if options.dry_run:
            return
        for e in entries:
            result = run_hook(e.source, "after", e.status)
            if result is None:
                continue
            e.hook_after = result.message
            if not result.ok:
                e.messages.append(result.message)
                if e.status == "ok":
                    e.status = "warnings"
                self._alert(Severity.WARNING, EventId.HOOK_FAILED, result.message, e.source.name)

    @staticmethod
    def _entry_status(e: EntryReport, report: Report) -> None:
        reps = [c for c in report.collections if c.target.source is e.source]
        unreachable = [
            u
            for u in (report.discovery.unreachable if report.discovery else [])
            if u.source is e.source
        ]
        e.messages += [u.reason for u in unreachable]
        e.messages += [f"{c.target.name}: {c.message}" for c in reps if c.message]
        if unreachable or any(c.status is Status.FAILED for c in reps):
            e.status = "failed"
        elif any(c.status is Status.BLOCKED for c in reps):
            e.status = "blocked"
        elif any(c.has_warnings for c in reps):
            e.status = "warnings"

    # -- Ablauf ---------------------------------------------------------- #

    def _run(self, options: Options, report: Report) -> None:
        config = self._effective_config(report)
        api_key = self.api_key or runtime.load_api_key(config)
        url = str(config.openwebui.url)
        timeout = config.openwebui.timeout
        state_file = self.state_dir / STATE_FILE
        state = State.load(state_file)
        self._restore_from_portal(config, state)

        with (
            OpenWebUI(url, api_key, timeout, transport=self.transport) as owui,
            _oikb_client(url, api_key, timeout, self.transport) as oikb,
        ):
            owui.check_admin()

            report.entries = [EntryReport(s) for s in self._selected_entries(config, options)]
            failed_hooks = self._hooks_before(report.entries, options)

            discovery = discover(config, skip=failed_hooks)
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
            elif options.entry is not None:
                selected = report.entries[0].source
                targets = [t for t in targets if t.source is selected]

            selected_sources = {id(e.source) for e in report.entries}
            # Bericht und Exit-Code nur für die Auswahl; die Planung sieht weiter alles
            report.discovery = _only_selected(discovery, selected_sources)
            for u in discovery.unreachable:
                if id(u.source) in selected_sources and u.source.name.lower() not in failed_hooks:
                    self._alert(
                        Severity.ERROR,
                        EventId.SOURCE_UNREACHABLE,
                        f"Eintrag übersprungen: {u.reason}",
                        u.source.name,
                    )

            handle_orphans = not options.partial
            if handle_orphans and report.area_errors:
                handle_orphans = False
                log.warning(
                    "Fehlerhafte Bereiche im Portal: In diesem Lauf wird keine Sammlung als "
                    "verwaist markiert"
                )
            plan = build_plan(
                config,
                state,
                targets=targets,
                all_targets=discovery.targets,
                unreachable=discovery.unreachable,
                groups=owui.list_groups(),
                knowledge=owui.list_knowledge(),
                handle_orphans=handle_orphans,
            )
            report.plan = plan
            if not options.dry_run:
                prepare_oikb(self.state_dir)
                apply_plan(plan, owui, state, self.today)
                state.save(state_file)
            sync_models(plan, owui, state, dry_run=options.dry_run)
            if not options.dry_run:
                state.save(state_file)

            self._log_plan_notes(plan, discovery, options)
            self._sync_all(plan, oikb, options, report)
            if not options.dry_run:
                state.save(state_file)

            for e in report.entries:
                self._entry_status(e, report)
                if report.cancelled and e.status == "ok":
                    e.status = "cancelled"
            self._hooks_after(report.entries, options)
            if report.cancelled:
                report.aborted = "Abgebrochen (im Portal angefordert)"

    def _restore_from_portal(self, config: Config, state: State) -> None:
        """Fehlende Zuordnungen der Portal-Bereiche aus ``portal.db`` übernehmen."""
        if config.portal is None:
            return
        try:
            with portal.connect(config.portal.database) as conn:
                known = portal.collection_ids(conn)
        except portal.PortalError as exc:
            log.warning("Zuordnung aus portal.db nicht lesbar: %s", exc)
            return
        taken = {e.kb_id for e in state.entries.values()}
        restored = 0
        for key, (kb_id, name) in known.items():
            if key not in state.entries and kb_id not in taken:
                state.entries[key] = Entry(kb_id, key, name)
                taken.add(kb_id)
                restored += 1
        if restored:
            log.warning(
                "%d Zuordnung(en) aus portal.db wiederhergestellt (state.json fehlte?)", restored
            )

    def _sync_all(
        self, plan: ReconcilePlan, oikb: OikbClient, options: Options, report: Report
    ) -> None:
        total = len(plan.collections)
        for i, action in enumerate(plan.collections, 1):
            if self._control.cancelled(now=True):
                report.cancelled = True
                log.warning("Lauf abgebrochen (im Portal angefordert)")
                return
            self._control.report(f"Sammlung {i} von {total}: {action.target.name}")
            rep = self._sync_one(action, oikb, options, f"Sammlung {i} von {total}")
            report.collections.append(rep)
            if rep.status is Status.CANCELLED:
                report.cancelled = True
                log.warning("Lauf abgebrochen (im Portal angefordert)")
                return

    def _log_plan_notes(self, plan: ReconcilePlan, discovery: Discovery, options: Options) -> None:
        for name in plan.groups.to_create:
            log.info("Gruppe %r würde angelegt", name)
        for name in plan.groups.without_members:
            log.info("Gruppe %r hat noch keine Mitglieder (noch niemand angemeldet?)", name)
        for name in plan.duplicate_names:
            log.warning("Sammlungsname %r kommt mehrfach vor", name)
        for src, sub in discovery.unknown_adopt:
            log.warning(
                "'adopt' nennt den Unterordner %r, den es nicht gibt",
                sub,
                extra={"collection": src.name},
            )
        for orphan in plan.orphans:
            since = orphan.since or self.today
            self._alert(
                Severity.WARNING,
                EventId.ORPHANED,
                f"Sammlung ist verwaist (seit {since}), Quellordner fehlt. "
                "Nicht gelöscht; bei Bedarf von Hand in Open WebUI löschen",
                orphan.kb.name,
            )

    def _sync_one(
        self, action: CollectionAction, oikb: OikbClient, options: Options, step: str = ""
    ) -> CollectionReport:
        target = action.target
        rep = CollectionReport(target, action)
        name = target.name
        if action.error:
            rep.status, rep.message = Status.FAILED, action.error
            event = EventId.GROUP_PROBLEM if "Gruppe" in action.error else EventId.COLLECTION_FAILED
            self._alert(Severity.ERROR, event, action.error, name)
            return rep
        if action.name_taken:
            self._alert(Severity.WARNING, EventId.NAME_TAKEN, name_taken_text(action), name)
        if action.model and action.model.error:
            self._alert(
                Severity.WARNING,
                EventId.MODEL_PROBLEM,
                f"Modell {action.model.model_id}: {action.model.error}",
                name,
            )
        try:
            s = scan(target.path, target.settings)
        except ScanError as exc:
            rep.status, rep.message = Status.FAILED, str(exc)
            self._alert(Severity.ERROR, EventId.COLLECTION_FAILED, str(exc), name)
            return rep
        rep.files_found, rep.skipped_ignored, rep.skipped_type, rep.skipped_size = (
            s.found,
            s.skipped_ignored,
            s.skipped_type,
            s.skipped_size,
        )
        rep.skipped_dirs = s.skipped_dirs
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
            label = f"{step}: {name}" if step else name
            rep.outcome = self._execute(oikb, s, action.kb_id, rep.preview, label)
        except Exception as exc:  # eine Sammlung darf die anderen nie stoppen
            self._sync_failed(rep, exc)
            return rep
        self._log_outcome(rep, rep.outcome)
        return rep

    def _sync_failed(self, rep: CollectionReport, exc: Exception) -> None:
        name = rep.target.name
        if isinstance(exc, sync_cancelled_error()):
            rep.status = Status.CANCELLED
            rep.message = (
                f"abgebrochen (im Portal) nach {self._uploaded} von {self._to_upload} "
                "hochzuladenden Datei(en); der Rest folgt beim nächsten Lauf"
            )
            log.warning(rep.message, extra={"collection": name})
            return
        log.debug("Sync fehlgeschlagen", exc_info=True, extra={"collection": name})
        rep.status = Status.FAILED
        rep.message = " ".join([f"Sync fehlgeschlagen: {exc}", *error_hints([str(exc)])])
        self._alert(Severity.ERROR, EventId.COLLECTION_FAILED, rep.message, name)

    def _log_outcome(self, rep: CollectionReport, o: SyncOutcome) -> None:
        name = rep.target.name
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
            rep.message = " ".join(
                [f"{len(o.errors)} Fehler: " + "; ".join(o.errors[:5]), *error_hints(o.errors)]
            )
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

    def _execute(
        self, oikb: OikbClient, s: Scan, kb_id: str, p: Preview, prefix: str
    ) -> SyncOutcome:
        """oikb ausführen, dabei Uploads zählen und Abbrechen weiterreichen."""
        self._uploaded = 0
        self._to_upload = p.added + p.modified

        def uploaded() -> None:
            self._uploaded += 1
            self._control.report(
                f"{prefix}, {self._uploaded} von {self._to_upload} Datei(en) hochgeladen"
            )

        return execute(oikb, s, kb_id, cancel=self._control.cancelled, on_upload=uploaded)

    # ------------------------------------------------------------------ #

    @staticmethod
    def _exit_code(report: Report) -> ExitCode:
        if report.aborted:
            return ExitCode.ABORTED
        if (
            any(c.status is not Status.OK for c in report.collections)
            or (report.discovery and report.discovery.unreachable)
            or report.area_errors
        ):
            return ExitCode.PARTIAL_FAILURE
        if (
            any(c.has_warnings for c in report.collections)
            or (report.plan and (report.plan.orphans or report.plan.duplicate_names))
            or (report.discovery and report.discovery.unknown_adopt)
            or any(e.status == "warnings" for e in report.entries)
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


def _only_selected(discovery: Discovery, selected: set[int]) -> Discovery:
    """Nicht erreichbare Einträge und Hinweise nur der ausgewählten Einträge (ohne
    Auswahl sind das alle)."""
    return replace(
        discovery,
        unreachable=[u for u in discovery.unreachable if id(u.source) in selected],
        unknown_adopt=[(src, sub) for src, sub in discovery.unknown_adopt if id(src) in selected],
    )


def _oikb_client(
    url: str, api_key: str, timeout: float, transport: httpx.BaseTransport | None
) -> OikbClient:
    client = RetryingOikbClient(url, api_key, timeout=timeout)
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


def print_report(report: Report, out: TextIO) -> None:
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
        _print_collection(c, report, out)
    if report.discovery:
        for src, sub in report.discovery.unknown_adopt:
            print(f"- {src.name}: 'adopt' nennt unbekannten Unterordner {sub!r}", file=out)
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


def _print_details(c: CollectionReport, plan: ReconcilePlan | None, out: TextIO) -> None:
    """Bei Übernahme und Rechteänderung zeigen, was sich genau ändert."""
    a, kb = c.action, c.action.kb
    if kb is None:
        return
    if a.adopt:
        print(f"    Vorhandene Sammlung {kb.id}, bisher {kb.name!r}", file=out)
        if kb.name != c.target.name:
            print(f"    Name: {kb.name!r} → {c.target.name!r}", file=out)
        print("    Beschreibung: wird aus der Konfiguration gesetzt (mit Markierung)", file=out)
    if a.moved_from:
        print(f"    Bisheriger Ordner: {a.moved_from} (Sammlung {kb.id} bleibt)", file=out)
    if a.grants_change:
        names = plan.group_names if plan else {}
        if a.grants is None:  # Gruppen werden erst angelegt
            removed = describe_grants(kb.grants, names)
            src = c.target.source
            added = [f"Gruppe {g!r} lesen" for g in src.all_groups]
            added += [f"Gruppe {g!r} schreiben" for g in src.write_groups]
        else:
            removed = describe_grants(kb.grants - a.grants, names)
            added = describe_grants(a.grants - kb.grants, names)
        if removed:
            print(f"    Rechte entfallen: {', '.join(removed)}", file=out)
        if added:
            print(f"    Rechte neu: {', '.join(added)}", file=out)


def _print_model(m: ModelStep, dry_run: bool, out: TextIO) -> None:
    if m.error:
        print(f"    WARNUNG Modell {m.model_id}: {m.error}", file=out)
    elif m.released:
        print(f"    Modell {m.model_id}: keine Vorlage mehr, wird nicht mehr gepflegt", file=out)
    else:
        steps = []
        if m.created:
            steps.append("wird angelegt" if dry_run else "angelegt")
        if m.knowledge_added:
            steps.append("Sammlung als Wissen anhängen" if dry_run else "Sammlung angehängt")
        if m.grants_changed:
            steps.append("Rechte angleichen" if dry_run else "Rechte angeglichen")
        print(f"    Modell {m.model_id}: {', '.join(steps) or 'unverändert'}", file=out)


def name_taken_text(a: CollectionAction) -> str:
    return (
        "In Open WebUI gibt es schon eine andere Sammlung mit diesem Namen "
        f"({', '.join(a.name_taken)}). Sie bleibt unangetastet, aber Nutzer und Sprachmodelle "
        "sehen zwei gleichnamige Sammlungen: Namen ändern oder die vorhandene mit 'adopt' "
        "übernehmen."
    )


def _print_collection(c: CollectionReport, report: Report, out: TextIO) -> None:  # noqa: PLR0912
    plan = report.plan
    a = c.action
    flags = []
    if a.create:
        flags.append("neu" if report.dry_run else "angelegt")
    if a.adopt:
        flags.append("übernehmen" if report.dry_run else "übernommen")
    elif a.moved_from:
        flags.append("Ordner umgezogen")
    elif a.reappeared:
        flags.append("wieder da")
    elif a.update_meta:
        flags.append("Name/Beschreibung")
    if a.grants_change and not a.create:
        flags.append("Rechte")
    head = f"- {c.target.name}" + (f" [{', '.join(flags)}]" if flags else "")
    print(head, file=out)
    _print_details(c, plan, out)
    if a.name_taken:
        print(f"    WARNUNG: {name_taken_text(a)}", file=out)
    if a.model:
        _print_model(a.model, report.dry_run, out)
    if c.status is Status.FAILED:
        print(f"    FEHLER: {c.message}", file=out)
    elif c.status is Status.BLOCKED:
        print(f"    GESPERRT (Löschschutz): {c.message}", file=out)
    elif c.status is Status.CANCELLED:
        print(f"    ABGEBROCHEN: {c.message}", file=out)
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
    if c.preview and c.preview.moved:
        print(
            f"    davon {c.preview.moved} Datei(en) an anderer Stelle (Unterordner) "
            "neu hochgeladen",
            file=out,
        )
    if c.preview and c.preview.removed_names and (report.dry_run or c.action.adopt):
        names = c.preview.removed_names
        more = f" … (+{len(names) - 10})" if len(names) > 10 else ""
        print(f"    Entfernt: {', '.join(names[:10])}{more}", file=out)
    _print_skipped(c, out)


def _print_skipped(c: CollectionReport, out: TextIO) -> None:
    if c.skipped_dirs:
        names = c.skipped_dirs
        more = f" … (+{len(names) - 20})" if len(names) > 20 else ""
        print(
            f"    {len(names)} Ordner nicht eingelesen (Ausschlussliste oder ausgeschaltet): "
            f"{', '.join(names[:20])}{more}",
            file=out,
        )
    if c.skipped_ignored:
        print(f"    {c.skipped_ignored} Datei(en) über die Ausschlussliste ausgelassen", file=out)
    if c.skipped_type:
        print(f"    {c.skipped_type} Datei(en) nicht in der Positivliste (include)", file=out)
    if c.skipped_size:
        print(f"    {len(c.skipped_size)} Datei(en) über dem Größenlimit", file=out)
