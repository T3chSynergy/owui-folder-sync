"""Befehle vor und nach der Replikation eines Eintrags (``hooks``).

Typische Anwendung: vor der Replikation einen Export in den Quellordner schreiben
oder ein Laufwerk verbinden, danach aufräumen oder eine Nachricht schicken.

Die Befehle pflegt nur der Admin (in ``config.yaml`` oder im Portal). Sie laufen
unter dem Konto des Syncs über die Shell des Systems (``cmd /c`` unter Windows).
Dem Befehl stehen diese Umgebungsvariablen zur Verfügung:

| Variable | Inhalt |
| --- | --- |
| ``OWUI_SYNC_PHASE`` | ``before`` oder ``after`` |
| ``OWUI_SYNC_ENTRY`` | Name des Eintrags bzw. Bereichs |
| ``OWUI_SYNC_PATH`` | konfigurierter Ordner |
| ``OWUI_SYNC_STATUS`` | nur ``after``: ``ok``, ``warnings``, ``failed``, ``blocked``, |
| | ``skipped`` oder ``cancelled`` |
"""

from __future__ import annotations

import logging
import os
import subprocess
from dataclasses import dataclass

from owui_folder_sync.config import Source

log = logging.getLogger("owui_folder_sync.hooks")

_MAX_OUTPUT = 2000


@dataclass(frozen=True)
class HookResult:
    ok: bool
    message: str


def _tail(text: str) -> str:
    text = text.strip()
    return text if len(text) <= _MAX_OUTPUT else "…" + text[-_MAX_OUTPUT:]


def run_hook(source: Source, phase: str, status: str | None = None) -> HookResult | None:
    """Befehl ``phase`` (``before``/``after``) des Eintrags ausführen.

    ``None``, wenn für diese Phase kein Befehl eingetragen ist.
    """
    hooks = source.hooks
    command = getattr(hooks, phase, None) if hooks else None
    if not command or hooks is None:
        return None
    env = dict(os.environ)
    env.update(
        OWUI_SYNC_PHASE=phase,
        OWUI_SYNC_ENTRY=source.name,
        OWUI_SYNC_PATH=source.path,
    )
    if status is not None:
        env["OWUI_SYNC_STATUS"] = status
    what = "vor" if phase == "before" else "nach"
    log.info("Befehl %s der Replikation: %s", what, command, extra={"collection": source.name})
    try:
        proc = subprocess.run(  # noqa: S602 - Befehl kommt ausschließlich vom Admin
            command,
            shell=True,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=hooks.timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return HookResult(
            False, f"Befehl {what} der Replikation nach {hooks.timeout} s abgebrochen"
        )
    except OSError as exc:
        return HookResult(False, f"Befehl {what} der Replikation nicht ausführbar: {exc}")
    output = _tail(proc.stdout + ("\n" + proc.stderr if proc.stderr else ""))
    if output:
        log.info("Ausgabe: %s", output, extra={"collection": source.name})
    if proc.returncode != 0:
        detail = f": {output.splitlines()[-1]}" if output else ""
        return HookResult(
            False,
            f"Befehl {what} der Replikation endete mit Exit-Code {proc.returncode}{detail}",
        )
    return HookResult(True, f"Befehl {what} der Replikation erfolgreich")
