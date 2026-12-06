r"""Datenbank des Self-Service-Portals (``portal.db``, SQLite).

Das Portal (ASP.NET Core im IIS, siehe ``portal/``) und dieses Werkzeug teilen sich
eine SQLite-Datei. Die Aufteilung ist fest:

| Tabelle | schreibt | Inhalt |
| --- | --- | --- |
| ``areas`` | Portal | Bereiche: Ordner, Modus, Gruppen, Einstellungen, Befehle |
| ``jobs`` | Portal legt an, Sync setzt Status | Sofort-Replikationen (Warteschlange) |
| ``audit`` | Portal | wer hat wann was geändert oder ausgelöst |
| ``runs``, ``run_areas`` | Sync | Verlauf der Läufe je Bereich |
| ``collections`` | Sync | Zuordnung Bereich → Wissenssammlung in Open WebUI |

Das Schema legt ``owui-folder-sync portal init-db`` an bzw. hebt es an
(``PRAGMA user_version``). Das Portal prüft die Version beim Start.
"""

from __future__ import annotations

import json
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

SCHEMA_VERSION = 1

_SCHEMA = files("owui_folder_sync").joinpath("portal_schema.sql").read_text(encoding="utf-8")


class JobStatus:
    QUEUED = "queued"
    RUNNING = "running"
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
        conn.executescript(_SCHEMA)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return SCHEMA_VERSION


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
        "exclude": _json(row["exclude"]) or [],
        "disabled_subfolders": _json(row["disabled_subfolders"]) or [],
    }
    optional = {
        "description": row["description"],
        "include": _json(row["include"]),
        "ignore": _json(row["ignore"]),
        "adopt": _json(row["adopt"]),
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
    area_id: int
    requested_by: str


def reset_stale_jobs(conn: sqlite3.Connection) -> int:
    """Aufträge, die noch als „läuft“ stehen, obwohl kein Lauf aktiv ist (Absturz).

    Nur aufrufen, während die Sperre gehalten wird.
    """
    cur = conn.execute(
        "UPDATE jobs SET status = ?, finished_at = ?, message = ? WHERE status = ?",
        (JobStatus.ABORTED, now(), "Lauf wurde unterbrochen", JobStatus.RUNNING),
    )
    return cur.rowcount


def claim_next_job(conn: sqlite3.Connection) -> Job | None:
    """Ältesten offenen Auftrag nehmen und auf „läuft“ setzen.

    Weitere offene Aufträge für denselben Bereich werden mit erledigt, sie würden
    nur dasselbe noch einmal tun.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT id, area_id, requested_by FROM jobs WHERE status = ? ORDER BY id LIMIT 1",
            (JobStatus.QUEUED,),
        ).fetchone()
        if row is None:
            conn.execute("COMMIT")
            return None
        conn.execute(
            "UPDATE jobs SET status = ?, started_at = ? WHERE status = ? AND area_id = ?",
            (JobStatus.RUNNING, now(), JobStatus.QUEUED, row["area_id"]),
        )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return Job(row["id"], row["area_id"], row["requested_by"])


def finish_job(
    conn: sqlite3.Connection, job: Job, status: str, run_id: int | None, message: str | None
) -> None:
    conn.execute(
        "UPDATE jobs SET status = ?, finished_at = ?, run_id = ?, message = ? "
        "WHERE status = ? AND area_id = ?",
        (status, now(), run_id, message, JobStatus.RUNNING, job.area_id),
    )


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
            conn.execute(
                "INSERT INTO collections (path_key, area_id, subfolder, name, kb_id, status, "
                "message, added, modified, deleted, unchanged, last_run_id, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (path_key) DO UPDATE SET area_id = excluded.area_id, "
                "subfolder = excluded.subfolder, name = excluded.name, "
                "kb_id = COALESCE(excluded.kb_id, collections.kb_id), status = excluded.status, "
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


def mark_orphaned(conn: sqlite3.Connection, kb_ids: list[str], since: str) -> None:
    """Verwaiste Sammlungen auch in der Zuordnung kennzeichnen."""
    for kb_id in kb_ids:
        conn.execute(
            "UPDATE collections SET status = 'orphaned', message = ?, updated_at = ? "
            "WHERE kb_id = ?",
            (f"verwaist seit {since}", now(), kb_id),
        )
