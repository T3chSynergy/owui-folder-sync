r"""Datenbank des Self-Service-Portals (``portal.db``, SQLite).

Das Portal (ASP.NET Core im IIS, siehe ``portal/``) und dieses Werkzeug teilen sich
eine SQLite-Datei. Die Aufteilung ist fest:

| Tabelle | schreibt | Inhalt |
| --- | --- | --- |
| ``areas`` | Portal | Bereiche: Ordner, Modus, Gruppen, Einstellungen, Befehle |
| ``schedules`` | Portal | Zeitpläne (Gesamtlauf und je Bereich) |
| ``jobs`` | Portal legt an, Sync setzt Status | Warteschlange: Sofort- und geplante Läufe |
| ``meta`` | Portal | Lebenszeichen der Zeitsteuerung |
| ``audit`` | Portal | wer hat wann was geändert oder ausgelöst |
| ``runs``, ``run_areas`` | Sync | Verlauf der Läufe je Bereich |
| ``collections`` | Sync | Zuordnung Bereich → Wissenssammlung in Open WebUI |

Das Schema legt ``owui-folder-sync portal init-db`` an bzw. hebt es an
(``PRAGMA user_version``). Das Portal prüft die Version beim Start.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from owui_folder_sync.config import Source, _format_errors

SCHEMA_VERSION = 4

_SCHEMA = files("owui_folder_sync").joinpath("portal_schema.sql").read_text(encoding="utf-8")


class JobStatus:
    QUEUED = "queued"
    RUNNING = "running"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"
    DONE = "done"
    WARNINGS = "warnings"
    FAILED = "failed"
    BLOCKED = "blocked"
    ABORTED = "aborted"


class PortalError(Exception):
    """Die Portal-Datenbank fehlt, ist nicht lesbar oder hat eine unbekannte Version."""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@contextmanager
def connect(path: str | Path, *, create: bool = False) -> Iterator[sqlite3.Connection]:
    """Verbindung mit WAL, Fremdschlüsseln und Wartezeit bei Sperren.

    Ohne ``create`` muss die Datei existieren und die erwartete Schema-Version haben.
    """
    file = Path(path)
    if not create and not file.is_file():
        raise PortalError(f"Portal-Datenbank nicht gefunden: {file} (anlegen mit 'portal init-db')")
    try:
        conn = sqlite3.connect(file, timeout=30, isolation_level=None)
    except sqlite3.Error as exc:
        raise PortalError(f"Portal-Datenbank nicht lesbar: {file}: {exc}") from exc
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        if not create:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version != SCHEMA_VERSION:
                raise PortalError(
                    f"Portal-Datenbank hat Schema-Version {version}, erwartet "
                    f"{SCHEMA_VERSION} (anheben mit 'portal init-db')"
                )
        yield conn
    except sqlite3.Error as exc:
        raise PortalError(f"Fehler in der Portal-Datenbank {file}: {exc}") from exc
    finally:
        conn.close()


def init_db(path: str | Path) -> int:
    """Schema anlegen oder anheben. Gibt die Schema-Version zurück."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with connect(path, create=True) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise PortalError(
                f"Portal-Datenbank ist neuer (Version {version}) als dieses Werkzeug "
                f"({SCHEMA_VERSION})"
            )
        if version == 1:
            _migrate_1_to_2(conn)
        if 0 < version < 3:
            _migrate_to_3(conn)
        if 0 < version < 4:
            _migrate_to_4(conn)
        conn.executescript(_SCHEMA)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return SCHEMA_VERSION


_MIGRATE_1_2_HEAD = """
BEGIN IMMEDIATE;
ALTER TABLE jobs RENAME TO jobs_v1;
DROP INDEX IF EXISTS jobs_status;
"""
_MIGRATE_1_2_TAIL = """
INSERT INTO jobs (id, area_id, trigger, requested_by, requested_at, status,
                  started_at, finished_at, run_id, message)
SELECT id, area_id, 'manual', requested_by, requested_at, status,
       started_at, finished_at, run_id, message FROM jobs_v1;
DROP TABLE jobs_v1;
COMMIT;
"""


def _migrate_1_to_2(conn: sqlite3.Connection) -> None:
    """Version 2: Zeitpläne; Aufträge auch für den Gesamtlauf (area_id NULL).

    SQLite kann NOT NULL nicht nachträglich entfernen, daher wird ``jobs`` neu
    aufgebaut (die neue Tabelle legt das Schema-Skript danach an).
    """
    script = _MIGRATE_1_2_HEAD + _SCHEMA + _MIGRATE_1_2_TAIL
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.executescript(script)
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _migrate_to_4(conn: sqlite3.Connection) -> None:
    """Version 4: Schreibgruppen je Bereich."""
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(areas)")}
    if "write_groups" not in columns:
        conn.execute("ALTER TABLE areas ADD COLUMN write_groups TEXT NOT NULL DEFAULT '[]'")


def _migrate_to_3(conn: sqlite3.Connection) -> None:
    """Version 3: Modellvorlage je Bereich, Modell-ID je Sammlung."""
    for table, column in (("areas", "model_template"), ("collections", "model_id")):
        columns = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")


# --------------------------------------------------------------------------- #
# Bereiche
# --------------------------------------------------------------------------- #


def _json(value: str | None) -> Any:
    return None if value is None or value == "" else json.loads(value)


def _area_data(row: sqlite3.Row) -> dict[str, Any]:
    data: dict[str, Any] = {
        "name": row["name"],
        "path": row["path"],
        "mode": row["mode"],
        "read_groups": _json(row["read_groups"]) or [],
        "write_groups": _json(row["write_groups"]) or [],
        "exclude": _json(row["exclude"]) or [],
        "disabled_subfolders": _json(row["disabled_subfolders"]) or [],
    }
    optional = {
        "description": row["description"],
        "include": _json(row["include"]),
        "ignore": _json(row["ignore"]),
        "adopt": _json(row["adopt"]),
        "model_template": row["model_template"] or None,
        "max_file_size": row["max_file_size"],
        "max_delete_ratio": row["max_delete_ratio"],
        "delete_guard_min_files": row["delete_guard_min_files"],
    }
    data.update({k: v for k, v in optional.items() if v is not None})
    if row["hook_before"] or row["hook_after"]:
        hooks: dict[str, Any] = {"before": row["hook_before"], "after": row["hook_after"]}
        if row["hook_timeout"]:
            hooks["timeout"] = row["hook_timeout"]
        data["hooks"] = {k: v for k, v in hooks.items() if v}
    return data


@dataclass
class Areas:
    sources: list[tuple[str, Source]]
    """Gültige Bereiche als (Bezeichnung für Meldungen, Eintrag)."""
    ids: dict[str, int]
    """Name des Eintrags (klein) → ID des Bereichs."""
    errors: list[str]


def load_areas(conn: sqlite3.Connection) -> Areas:
    """Eingeschaltete Bereiche lesen. Ungültige Bereiche werden gemeldet, nicht geladen."""
    result = Areas([], {}, [])
    for row in conn.execute("SELECT * FROM areas WHERE enabled = 1 ORDER BY id"):
        label = f"Bereich {row['name']!r} (ID {row['id']})"
        try:
            src = Source.model_validate(_area_data(row))
        except ValidationError as exc:
            result.errors += [f"{label}: {e}" for e in _format_errors(exc)]
            continue
        except ValueError as exc:  # JSON in einer Spalte defekt
            result.errors.append(f"{label}: Daten nicht lesbar: {exc}")
            continue
        result.sources.append((label, src))
        result.ids[src.name.lower()] = row["id"]
    return result


def area_name(conn: sqlite3.Connection, area_id: int) -> str | None:
    row = conn.execute("SELECT name FROM areas WHERE id = ?", (area_id,)).fetchone()
    return None if row is None else str(row["name"])


# --------------------------------------------------------------------------- #
# Warteschlange
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Job:
    id: int
    area_id: int | None
    """``None`` = Gesamtlauf."""
    requested_by: str
    trigger: str = "manual"
    """``manual`` (Klick im Portal) oder ``scheduled`` (Zeitplan)."""


def reset_stale_jobs(conn: sqlite3.Connection) -> int:
    """Aufträge, die noch als „läuft“ stehen, obwohl kein Lauf aktiv ist (Absturz).

    Nur aufrufen, während die Sperre gehalten wird.
    """
    cur = conn.execute(
        "UPDATE jobs SET status = ?, finished_at = ?, message = ? WHERE status IN (?, ?)",
        (
            JobStatus.ABORTED,
            now(),
            "Lauf wurde unterbrochen",
            JobStatus.RUNNING,
            JobStatus.CANCELLING,
        ),
    )
    return cur.rowcount


def claim_next_job(conn: sqlite3.Connection) -> Job | None:
    """Ältesten offenen Auftrag nehmen und auf „läuft“ setzen.

    Weitere offene Aufträge für denselben Bereich (bzw. weitere Gesamtläufe) werden
    mit erledigt, sie würden nur dasselbe noch einmal tun.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT id, area_id, requested_by, trigger FROM jobs WHERE status = ? "
            "ORDER BY id LIMIT 1",
            (JobStatus.QUEUED,),
        ).fetchone()
        if row is None:
            conn.execute("COMMIT")
            return None
        conn.execute(
            "UPDATE jobs SET status = ?, started_at = ?, pid = ?, message = NULL "
            "WHERE status = ? AND area_id IS ?",
            (JobStatus.RUNNING, now(), os.getpid(), JobStatus.QUEUED, row["area_id"]),
        )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return Job(row["id"], row["area_id"], row["requested_by"], row["trigger"])


def finish_job(
    conn: sqlite3.Connection, job: Job, status: str, run_id: int | None, message: str | None
) -> None:
    conn.execute(
        "UPDATE jobs SET status = ?, finished_at = ?, run_id = ?, message = ? "
        "WHERE status IN (?, ?) AND area_id IS ?",
        (status, now(), run_id, message, JobStatus.RUNNING, JobStatus.CANCELLING, job.area_id),
    )


def set_job_progress(path: str | Path, job: Job, text: str) -> None:
    """Groben Stand des laufenden Auftrags fürs Portal speichern (Spalte ``message``)."""
    with connect(path) as conn:
        conn.execute(
            "UPDATE jobs SET message = ? WHERE status IN (?, ?) AND area_id IS ?",
            (text[:2000], JobStatus.RUNNING, JobStatus.CANCELLING, job.area_id),
        )


def cancel_requested(path: str | Path, job: Job) -> bool:
    """Wurde im Portal „Abbrechen“ für diesen Auftrag gedrückt?"""
    try:
        with connect(path) as conn:
            row = conn.execute(
                "SELECT 1 FROM jobs WHERE status = ? AND area_id IS ? LIMIT 1",
                (JobStatus.CANCELLING, job.area_id),
            ).fetchone()
    except PortalError:
        return False  # im Zweifel weiterlaufen; der Lauf selbst bleibt korrekt
    return row is not None


# --------------------------------------------------------------------------- #
# Verlauf und Zuordnung zu Sammlungen
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class AreaResult:
    area_id: int
    status: str
    message: str | None = None
    added: int = 0
    modified: int = 0
    deleted: int = 0


@dataclass(frozen=True)
class CollectionResult:
    area_id: int
    path_key: str
    subfolder: str | None
    name: str
    kb_id: str | None
    status: str
    message: str | None
    added: int
    modified: int
    deleted: int
    unchanged: int
    model_id: str | None = None


def start_run(conn: sqlite3.Connection, trigger: str, selection: str | None) -> int:
    cur = conn.execute(
        "INSERT INTO runs (started_at, trigger, selection) VALUES (?, ?, ?)",
        (now(), trigger, selection),
    )
    assert cur.lastrowid is not None  # noqa: S101
    return cur.lastrowid


def finish_run(  # noqa: PLR0913
    conn: sqlite3.Connection,
    run_id: int,
    *,
    exit_code: int,
    aborted: str | None,
    summary: str,
    areas: list[AreaResult],
    collections: list[CollectionResult],
) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "UPDATE runs SET finished_at = ?, exit_code = ?, aborted = ?, summary = ? WHERE id = ?",
            (now(), exit_code, aborted, summary, run_id),
        )
        existing = {r[0] for r in conn.execute("SELECT id FROM areas")}
        for a in areas:
            if a.area_id not in existing:
                continue  # Bereich wurde während des Laufs gelöscht
            conn.execute(
                "INSERT OR REPLACE INTO run_areas "
                "(run_id, area_id, status, message, added, modified, deleted) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (run_id, a.area_id, a.status, a.message, a.added, a.modified, a.deleted),
            )
        stamp = now()
        for c in collections:
            if c.area_id not in existing:
                continue
            if c.kb_id:  # umgezogener Ordner: alte Zuordnung derselben Sammlung entfernen
                conn.execute(
                    "DELETE FROM collections WHERE kb_id = ? AND path_key != ?",
                    (c.kb_id, c.path_key),
                )
            conn.execute(
                "INSERT INTO collections (path_key, area_id, subfolder, name, kb_id, model_id, "
                "status, message, added, modified, deleted, unchanged, last_run_id, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (path_key) DO UPDATE SET area_id = excluded.area_id, "
                "subfolder = excluded.subfolder, name = excluded.name, "
                "kb_id = COALESCE(excluded.kb_id, collections.kb_id), "
                "model_id = excluded.model_id, status = excluded.status, "
                "message = excluded.message, added = excluded.added, "
                "modified = excluded.modified, deleted = excluded.deleted, "
                "unchanged = excluded.unchanged, last_run_id = excluded.last_run_id, "
                "updated_at = excluded.updated_at",
                (
                    c.path_key,
                    c.area_id,
                    c.subfolder,
                    c.name,
                    c.kb_id,
                    c.model_id,
                    c.status,
                    c.message,
                    c.added,
                    c.modified,
                    c.deleted,
                    c.unchanged,
                    run_id,
                    stamp,
                ),
            )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def collection_ids(conn: sqlite3.Connection) -> dict[str, tuple[str, str]]:
    """Zuordnung Ordner-Schlüssel → (Sammlungs-ID, Name) der Portal-Bereiche.

    Sicherung für ``state.json``: Fehlt dort ein Eintrag, stellt der Runner ihn hieraus
    wieder her. Verwaiste Sammlungen bleiben außen vor.
    """
    rows = conn.execute(
        "SELECT path_key, kb_id, name FROM collections "
        "WHERE kb_id IS NOT NULL AND COALESCE(status, '') != 'orphaned'"
    ).fetchall()
    return {r["path_key"]: (r["kb_id"], r["name"]) for r in rows}


def mark_orphaned(conn: sqlite3.Connection, kb_ids: list[str], since: str) -> None:
    """Verwaiste Sammlungen auch in der Zuordnung kennzeichnen."""
    for kb_id in kb_ids:
        conn.execute(
            "UPDATE collections SET status = 'orphaned', message = ?, updated_at = ? "
            "WHERE kb_id = ?",
            (f"verwaist seit {since}", now(), kb_id),
        )


# --------------------------------------------------------------------------- #
# Zeitsteuerung (Wächter)
# --------------------------------------------------------------------------- #

HEARTBEAT_KEY = "scheduler_heartbeat"


@dataclass(frozen=True)
class SchedulerState:
    enabled_schedules: int
    heartbeat: datetime | None
    oldest_queued: datetime | None
    """Ältester Auftrag, der noch wartet (``None``, wenn keiner wartet)."""


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def scheduler_state(conn: sqlite3.Connection) -> SchedulerState:
    enabled = conn.execute("SELECT COUNT(*) FROM schedules WHERE enabled = 1").fetchone()[0]
    beat = conn.execute("SELECT value FROM meta WHERE key = ?", (HEARTBEAT_KEY,)).fetchone()
    queued = conn.execute(
        "SELECT MIN(requested_at) FROM jobs WHERE status = ?", (JobStatus.QUEUED,)
    ).fetchone()[0]
    return SchedulerState(enabled, _parse_time(beat[0] if beat else None), _parse_time(queued))


def ensure_full_schedule(conn: sqlite3.Connection, time: str, *, enabled: bool, user: str) -> bool:
    """Zeitplan für den Gesamtlauf anlegen, falls es noch keinen gibt.

    Für den Umzug der täglichen Windows-Aufgabe ins Portal. Gibt ``True`` zurück,
    wenn ein Zeitplan angelegt wurde.
    """
    if not _valid_time(time):
        raise PortalError(f"Uhrzeit {time!r} ungültig, erwartet HH:MM")
    if conn.execute("SELECT 1 FROM schedules WHERE area_id IS NULL").fetchone():
        return False
    stamp = now()
    conn.execute(
        "INSERT INTO schedules (area_id, time, weekdays, enabled, created_at, updated_at, "
        "updated_by) VALUES (NULL, ?, 127, ?, ?, ?, ?)",
        (time, int(enabled), stamp, stamp, user),
    )
    conn.execute(
        "INSERT INTO audit (at, user, area_id, action, details) VALUES (?, ?, NULL, ?, ?)",
        (
            stamp,
            user,
            "schedule.create",
            json.dumps(
                {"target": "Gesamtlauf", "time": time, "enabled": enabled}, ensure_ascii=False
            ),
        ),
    )
    return True


def _valid_time(value: str) -> bool:
    try:
        datetime.strptime(value, "%H:%M")
    except ValueError:
        return False
    return len(value) == 5
