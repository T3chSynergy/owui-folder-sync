"""Alarme hinter einer kleinen Schnittstelle.

Welcher Kanal später dazukommt (Teams, E-Mail …), ist noch offen. Deshalb kennt
der Rest des Programms nur ``Alerter.send(alert)``. Heute gibt es:

- ``LogAlerter``: schreibt jeden Alarm ins Log (immer aktiv),
- ``WindowsEventLogAlerter``: schreibt ins Windows-Ereignisprotokoll (nur Windows).

Ein neuer Kanal ist eine weitere Klasse mit ``send`` und wird in
``default_alerter`` ergänzt.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from typing import ClassVar, Protocol

log = logging.getLogger("owui_folder_sync.alerts")

EVENT_SOURCE = "owui-folder-sync"


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class EventId(IntEnum):
    """Ereignis-IDs im Windows-Ereignisprotokoll, damit die Überwachung filtern kann."""

    RUN_OK = 1000
    RUN_WARNINGS = 1001
    RUN_FAILED = 1002
    RUN_ABORTED = 1003
    DELETE_GUARD = 2001
    COLLECTION_FAILED = 2002
    SOURCE_UNREACHABLE = 2003
    GROUP_PROBLEM = 2004
    ORPHANED = 2005
    FILES_SKIPPED = 2006
    AREA_INVALID = 2007
    HOOK_FAILED = 2008
    PORTAL_PROBLEM = 2009
    SCHEDULER_PROBLEM = 2010
    NAME_TAKEN = 2011
    MODEL_PROBLEM = 2012


@dataclass(frozen=True)
class Alert:
    severity: Severity
    event_id: EventId
    message: str
    collection: str | None = None


class Alerter(Protocol):
    def send(self, alert: Alert) -> None: ...


_LEVELS = {Severity.INFO: logging.INFO, Severity.WARNING: logging.WARNING}


class LogAlerter:
    def send(self, alert: Alert) -> None:
        log.log(
            _LEVELS.get(alert.severity, logging.ERROR),
            alert.message,
            extra={"event_id": int(alert.event_id), "collection": alert.collection},
        )


class WindowsEventLogAlerter:  # pragma: no cover - nur unter Windows, Abnahme dort
    """Schreibt in das Anwendungsprotokoll mit der Quelle ``owui-folder-sync``.

    Die Quelle sollte bei der Installation registriert werden
    (``New-EventLog -LogName Application -Source owui-folder-sync``); sonst
    erscheint der Text mit einem Hinweis auf eine fehlende Beschreibung, wird aber
    trotzdem protokolliert.
    """

    _TYPES: ClassVar[dict[Severity, int]] = {
        Severity.INFO: 0x0004,
        Severity.WARNING: 0x0002,
        Severity.ERROR: 0x0001,
    }

    def __init__(self) -> None:
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        self._ctypes = ctypes
        advapi = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
        self._register = advapi.RegisterEventSourceW
        self._register.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        self._register.restype = wintypes.HANDLE
        self._report = advapi.ReportEventW
        self._report.argtypes = [
            wintypes.HANDLE,
            wintypes.WORD,
            wintypes.WORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.WORD,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.LPCWSTR),
            ctypes.c_void_p,
        ]
        self._deregister = advapi.DeregisterEventSource
        self._handle = self._register(None, EVENT_SOURCE)

    def send(self, alert: Alert) -> None:
        if not self._handle:
            return
        text = f"[{alert.collection}] {alert.message}" if alert.collection else alert.message
        strings = (self._ctypes.c_wchar_p * 1)(text[:31000])
        self._report(
            self._handle,
            self._TYPES[alert.severity],
            0,
            int(alert.event_id),
            None,
            1,
            0,
            self._ctypes.cast(strings, self._ctypes.POINTER(self._ctypes.c_wchar_p)),
            None,
        )


class MultiAlerter:
    """Verteilt einen Alarm an mehrere Kanäle; ein defekter Kanal stoppt die anderen nicht."""

    def __init__(self, *alerters: Alerter) -> None:
        self.alerters = list(alerters)

    def send(self, alert: Alert) -> None:
        for alerter in self.alerters:
            try:
                alerter.send(alert)
            except Exception:
                log.exception("Alarmkanal %s fehlgeschlagen", type(alerter).__name__)


def default_alerter() -> MultiAlerter:
    alerters: list[Alerter] = [LogAlerter()]
    if os.name == "nt":  # pragma: no cover - nur unter Windows
        try:
            alerters.append(WindowsEventLogAlerter())
        except OSError:
            log.warning("Windows-Ereignisprotokoll nicht verfügbar", exc_info=True)
    return MultiAlerter(*alerters)


class RecordingAlerter:
    """Merkt sich alle Alarme (für die Zusammenfassung und für Tests)."""

    def __init__(self) -> None:
        self.alerts: list[Alert] = []

    def send(self, alert: Alert) -> None:
        self.alerts.append(alert)
