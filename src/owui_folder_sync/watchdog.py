"""Wächter für die Zeitsteuerung im Portal (``portal check-scheduler``).

Die Zeitpläne führt das Portal im IIS aus: Es legt fällige Aufträge an und
startet den Sync als eigenen Prozess. Steht das Portal (App-Pool gestoppt,
Absturz, falsches Kennwort), fiele der tägliche Lauf unbemerkt aus. Deshalb kann
eine eigene geplante Aufgabe stündlich diesen Wächter aufrufen. Er meldet
(Ereignis 2010):

- das Lebenszeichen der Zeitsteuerung ist älter als ``max_age`` Minuten, obwohl
  Zeitpläne eingeschaltet sind,
- ein Auftrag wartet länger als ``max_wait`` Minuten (das Portal startet den
  Sync nicht).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from owui_folder_sync import portal
from owui_folder_sync.alerts import Alert, Alerter, EventId, Severity
from owui_folder_sync.config import Config
from owui_folder_sync.exitcodes import ExitCode

log = logging.getLogger("owui_folder_sync.watchdog")


def check_scheduler(
    config: Config,
    alerter: Alerter,
    *,
    max_age: float = 15.0,
    max_wait: float = 30.0,
    now: datetime | None = None,
) -> tuple[ExitCode, list[str]]:
    """Gibt Exit-Code und die gefundenen Probleme zurück (leer = alles gut)."""
    if config.portal is None:
        return ExitCode.OK, []
    current = now or datetime.now(UTC)
    try:
        with portal.connect(config.portal.database) as conn:
            state = portal.scheduler_state(conn)
    except portal.PortalError as exc:
        problem = f"Portal-Datenbank nicht lesbar: {exc}"
        alerter.send(Alert(Severity.ERROR, EventId.SCHEDULER_PROBLEM, problem))
        return ExitCode.ABORTED, [problem]
    problems: list[str] = []
    if state.enabled_schedules:
        if state.heartbeat is None:
            problems.append(
                "Die Zeitsteuerung des Portals hat sich noch nie gemeldet; "
                "geplante Läufe finden nicht statt (läuft der App-Pool?)."
            )
        elif current - state.heartbeat > timedelta(minutes=max_age):
            since = state.heartbeat.astimezone().strftime("%d.%m.%Y %H:%M")
            problems.append(
                f"Die Zeitsteuerung des Portals hat sich seit {since} nicht gemeldet; "
                "geplante Läufe finden nicht statt (läuft der App-Pool?)."
            )
    if state.oldest_queued and current - state.oldest_queued > timedelta(minutes=max_wait):
        since = state.oldest_queued.astimezone().strftime("%d.%m.%Y %H:%M")
        problems.append(
            f"Ein Auftrag wartet seit {since}; das Portal startet den Sync offenbar nicht."
        )
    for problem in problems:
        alerter.send(Alert(Severity.ERROR, EventId.SCHEDULER_PROBLEM, problem))
    if not problems:
        log.info("Zeitsteuerung in Ordnung (%d Zeitplan/Zeitpläne aktiv)", state.enabled_schedules)
    return (ExitCode.PARTIAL_FAILURE if problems else ExitCode.OK), problems
