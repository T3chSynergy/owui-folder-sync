-- Schema der Portal-Datenbank (portal.db), Version 4.
-- Gemeinsame Quelle für owui-folder-sync (portal init-db) und die Tests des Portals.
-- Jede Änderung braucht eine neue Version (SCHEMA_VERSION in portal.py) und eine Migration.
CREATE TABLE IF NOT EXISTS areas (
    id                      INTEGER PRIMARY KEY,
    name                    TEXT NOT NULL UNIQUE COLLATE NOCASE,
    path                    TEXT NOT NULL,
    mode                    TEXT NOT NULL CHECK (mode IN ('folder', 'subfolders')),
    description             TEXT,
    read_groups             TEXT NOT NULL DEFAULT '[]',
    write_groups            TEXT NOT NULL DEFAULT '[]',
    edit_groups             TEXT NOT NULL DEFAULT '[]',
    include                 TEXT,
    ignore                  TEXT,
    exclude                 TEXT NOT NULL DEFAULT '[]',
    disabled_subfolders     TEXT NOT NULL DEFAULT '[]',
    adopt                   TEXT,
    max_file_size           INTEGER,
    max_delete_ratio        REAL,
    delete_guard_min_files  INTEGER,
    hook_before             TEXT,
    hook_after              TEXT,
    hook_timeout            INTEGER,
    model_template          TEXT,
    enabled                 INTEGER NOT NULL DEFAULT 1,
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL,
    updated_by              TEXT
);

CREATE TABLE IF NOT EXISTS runs (
    id           INTEGER PRIMARY KEY,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    trigger      TEXT NOT NULL,
    selection    TEXT,
    exit_code    INTEGER,
    aborted      TEXT,
    summary      TEXT
);

CREATE TABLE IF NOT EXISTS run_areas (
    run_id   INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    area_id  INTEGER NOT NULL REFERENCES areas(id) ON DELETE CASCADE,
    status   TEXT NOT NULL,
    message  TEXT,
    added    INTEGER NOT NULL DEFAULT 0,
    modified INTEGER NOT NULL DEFAULT 0,
    deleted  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (run_id, area_id)
);

-- Zeitpläne: area_id NULL = Gesamtlauf (alle Einträge und Bereiche, mit Verwaist-Prüfung).
-- time ist die Ortszeit des Servers (HH:MM), weekdays eine Bitmaske (Mo = 1 … So = 64).
-- last_slot ist der zuletzt ausgelöste Termin (Ortszeit, yyyy-MM-ddTHH:mm); die
-- Zeitsteuerung des Portals setzt ihn per Vergleich-und-Tausch (Schutz vor Doppelstart).
CREATE TABLE IF NOT EXISTS schedules (
    id          INTEGER PRIMARY KEY,
    area_id     INTEGER REFERENCES areas(id) ON DELETE CASCADE,
    time        TEXT NOT NULL,
    weekdays    INTEGER NOT NULL DEFAULT 127,
    enabled     INTEGER NOT NULL DEFAULT 1,
    last_slot   TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    updated_by  TEXT
);

-- Aufträge: area_id NULL = Gesamtlauf. trigger: manual (Klick im Portal) oder scheduled.
-- status: queued, running, cancelling (Abbruch angefordert), dann done, warnings, failed,
-- blocked, aborted oder cancelled. pid: Prozess des Syncs, der den Auftrag ausführt
-- (zum harten Beenden, wenn ein Abbruch nicht rechtzeitig greift).
CREATE TABLE IF NOT EXISTS jobs (
    id            INTEGER PRIMARY KEY,
    area_id       INTEGER REFERENCES areas(id) ON DELETE CASCADE,
    trigger       TEXT NOT NULL DEFAULT 'manual',
    schedule_id   INTEGER REFERENCES schedules(id) ON DELETE SET NULL,
    requested_by  TEXT NOT NULL,
    requested_at  TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'queued',
    started_at    TEXT,
    finished_at   TEXT,
    run_id        INTEGER REFERENCES runs(id) ON DELETE SET NULL,
    message       TEXT,
    pid           INTEGER,
    cancel_requested_at  TEXT,
    cancel_requested_by  TEXT
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs (status, id);

CREATE TABLE IF NOT EXISTS collections (
    path_key     TEXT PRIMARY KEY,
    area_id      INTEGER NOT NULL REFERENCES areas(id) ON DELETE CASCADE,
    subfolder    TEXT,
    name         TEXT NOT NULL,
    kb_id        TEXT,
    model_id     TEXT,
    status       TEXT,
    message      TEXT,
    added        INTEGER NOT NULL DEFAULT 0,
    modified     INTEGER NOT NULL DEFAULT 0,
    deleted      INTEGER NOT NULL DEFAULT 0,
    unchanged    INTEGER NOT NULL DEFAULT 0,
    last_run_id  INTEGER REFERENCES runs(id) ON DELETE SET NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit (
    id       INTEGER PRIMARY KEY,
    at       TEXT NOT NULL,
    user     TEXT NOT NULL,
    area_id  INTEGER REFERENCES areas(id) ON DELETE SET NULL,
    action   TEXT NOT NULL,
    details  TEXT
);
CREATE INDEX IF NOT EXISTS audit_area ON audit (area_id, id);

-- Kleine Statuswerte, z. B. scheduler_heartbeat (letztes Lebenszeichen der Zeitsteuerung, UTC).
CREATE TABLE IF NOT EXISTS meta (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);
