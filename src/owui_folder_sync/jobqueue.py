"""Aufträge aus dem Portal abarbeiten (``run --queued``).

Das Portal legt je Klick („Jetzt replizieren“) und je fälligem Zeitplan einen
Auftrag in ``portal.db`` an und startet die geplante Aufgabe „Sofort“. Diese ruft
``owui-folder-sync run --queued`` auf, als eigener Prozess unter dem Dienstkonto
(ein Recycling des App-Pools bricht den Lauf also nicht ab):

1. Sperre holen; läuft gerade ein anderer Lauf, bis ``wait`` Sekunden warten.
2. Aufträge, die noch als „läuft“ stehen (Absturz), als abgebrochen markieren.
3. Offene Aufträge der Reihe nach ausführen (je Bereich oder als Gesamtlauf über
   alle Einträge und Bereiche), Ergebnis zurückschreiben.
   Aufträge, die währenddessen dazukommen, werden im selben Aufruf mit erledigt.
"""

from __future__ import annotations

import functools
import logging
import time
from collections.abc import Callable

from owui_folder_sync import portal, runtime
from owui_folder_sync.config import Config
from owui_folder_sync.exitcodes import ExitCode
from owui_folder_sync.runner import LOCK_FILE, Options, Report, Runner, Status

log = logging.getLogger("owui_folder_sync.jobqueue")

POLL_SECONDS = 15.0


def job_status(report: Report) -> str:
    if report.cancelled:
        return portal.JobStatus.CANCELLED
    if report.aborted:
        return portal.JobStatus.ABORTED
    if any(c.status is Status.BLOCKED for c in report.collections):
        return portal.JobStatus.BLOCKED
    if report.exit_code >= ExitCode.PARTIAL_FAILURE:
        return portal.JobStatus.FAILED
    if report.exit_code == ExitCode.WARNINGS:
        return portal.JobStatus.WARNINGS
    return portal.JobStatus.DONE


def _message(report: Report) -> str | None:
    msgs = [m for e in report.entries for m in e.messages]
    if report.cancelled:
        return "; ".join([report.aborted or "Abgebrochen", *msgs])[:2000]
    if report.aborted:
        return report.aborted
    return "; ".join(msgs)[:2000] or None


def _acquire(lock: runtime.RunLock, wait: float, sleep: Callable[[float], None]) -> bool:
    deadline = time.monotonic() + wait
    while True:
        try:
            lock.__enter__()
        except runtime.LockError:
            if time.monotonic() >= deadline:
                return False
            log.info("Anderer Lauf aktiv, warte auf die Sperre …")
            sleep(min(POLL_SECONDS, max(0.0, deadline - time.monotonic())))
        else:
            return True


def process_queue(
    config: Config,
    make_runner: Callable[[], Runner],
    wait: float = 3600.0,
    sleep: Callable[[float], None] = time.sleep,
) -> ExitCode:
    """Alle offenen Aufträge abarbeiten. Gibt den schlechtesten Exit-Code zurück."""
    if config.portal is None:
        log.error("'run --queued' braucht den Abschnitt 'portal' in der Konfiguration")
        return ExitCode.ABORTED
    db = config.portal.database
    lock = runtime.RunLock(runtime.state_dir(config) / LOCK_FILE)
    if not _acquire(lock, wait, sleep):
        log.warning("Sperre nicht frei geworden; Aufträge bleiben in der Warteschlange")
        return ExitCode.WARNINGS
    worst = ExitCode.OK
    try:
        with portal.connect(db) as conn:
            if stale := portal.reset_stale_jobs(conn):
                log.warning("%d unterbrochene(r) Auftrag/Aufträge als abgebrochen markiert", stale)
        while True:
            with portal.connect(db) as conn:
                job = portal.claim_next_job(conn)
                name = portal.area_name(conn, job.area_id) if job and job.area_id else None
            if job is None:
                break
            if job.area_id is not None and name is None:
                with portal.connect(db) as conn:
                    portal.finish_job(
                        conn, job, portal.JobStatus.ABORTED, None, "Bereich gibt es nicht mehr"
                    )
                continue
            what = f"Bereich {name!r}" if name else "Gesamtlauf"
            log.info("Auftrag %d: %s, angefordert von %s", job.id, what, job.requested_by)
            report = make_runner().run(
                Options(dry_run=False, entry=name, trigger=job.trigger),
                hold_lock=False,
                cancel=functools.partial(portal.cancel_requested, db, job),
                progress=functools.partial(portal.set_job_progress, db, job),
            )
            with portal.connect(db) as conn:
                portal.finish_job(conn, job, job_status(report), report.run_id, _message(report))
            worst = max(worst, report.exit_code)
    except portal.PortalError as exc:
        log.error("Warteschlange nicht lesbar: %s", exc)
        return ExitCode.ABORTED
    finally:
        lock.__exit__(None, None, None)
    return worst
