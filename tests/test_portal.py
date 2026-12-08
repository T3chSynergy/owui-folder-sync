"""Bereiche aus dem Portal, Ausschlussliste, Befehle vor/nach und Sofort-Replikation.

Läuft wie ``test_mock_openwebui.py`` gegen die Open-WebUI-Attrappe.
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import threading
from collections.abc import Iterator
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from owui_folder_sync import cli, portal
from owui_folder_sync import runner as runner_mod
from owui_folder_sync.alerts import EventId, RecordingAlerter
from owui_folder_sync.config import (
    Mode,
    Source,
    SyncSettings,
    load_config,
    merge_sources,
    parse_config,
    source_key,
)
from owui_folder_sync.exitcodes import ExitCode
from owui_folder_sync.jobqueue import process_queue
from owui_folder_sync.runner import Options, RunControl, Runner, Status
from owui_folder_sync.runtime import API_KEY_ENV, RunLock
from owui_folder_sync.watchdog import check_scheduler
from tests.windows.mock_openwebui import serve

KEY = "sk-mock-test"


@pytest.fixture
def mock_url() -> Iterator[str]:
    server = serve(0, KEY)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def _files(url: str) -> dict[str, list[str]]:
    state: dict[str, Any] = httpx.get(f"{url}/_mock/state").json()
    return {
        kb["name"]: sorted(f"{f['path']}/{f['filename']}".lstrip("/") for f in kb["files"])
        for kb in state["knowledge"]
    }


def _run(config: Path, *args: str) -> tuple[int, str]:
    out = io.StringIO()
    with redirect_stdout(out):
        code = cli.main(["--config", str(config), *args])
    return code, out.getvalue()


class Env:
    def __init__(self, tmp_path: Path, url: str) -> None:
        self.share = tmp_path / "share"
        self.db = tmp_path / "state" / "portal.db"
        self.config = tmp_path / "config.yaml"
        self.state_dir = tmp_path / "state"
        self.config.write_text(
            yaml.safe_dump(
                {
                    "openwebui": {"url": url, "api_key_file": str(tmp_path / "key")},
                    "defaults": {"include": ["*.md", "*.txt"]},
                    "runtime": {
                        "state_dir": str(self.state_dir),
                        "log_dir": str(tmp_path / "logs"),
                    },
                    "portal": {"database": str(self.db)},
                },
                allow_unicode=True,
            ),
            encoding="utf-8",
        )

    def write(self, rel: str, text: str = "x") -> None:
        file = self.share / rel
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")

    def conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    def add_area(self, **values: Any) -> int:
        data: dict[str, Any] = {
            "created_at": portal.now(),
            "updated_at": portal.now(),
            "read_groups": ["CI-Gruppe"],
            "edit_groups": ["DOMAIN\\CI-Bearbeiter"],
            **values,
        }
        for k, v in list(data.items()):
            if isinstance(v, (list, dict)):
                data[k] = json.dumps(v)
        cols = ", ".join(data)
        marks = ", ".join("?" for _ in data)
        with self.conn() as conn:
            cur = conn.execute(f"INSERT INTO areas ({cols}) VALUES ({marks})", list(data.values()))  # noqa: S608
            assert cur.lastrowid is not None
            return cur.lastrowid

    def update_area(self, area_id: int, **values: Any) -> None:
        for k, v in list(values.items()):
            if isinstance(v, (list, dict)):
                values[k] = json.dumps(v)
        sets = ", ".join(f"{k} = ?" for k in values)
        with self.conn() as conn:
            conn.execute(f"UPDATE areas SET {sets} WHERE id = ?", [*values.values(), area_id])  # noqa: S608

    def queue(self, area_id: int, user: str = "DOMAIN\\mark") -> None:
        with self.conn() as conn:
            conn.execute(
                "INSERT INTO jobs (area_id, requested_by, requested_at) VALUES (?, ?, ?)",
                (area_id, user, portal.now()),
            )


@pytest.fixture
def env(tmp_path: Path, mock_url: str, monkeypatch: pytest.MonkeyPatch) -> Env:
    monkeypatch.setenv(API_KEY_ENV, KEY)
    monkeypatch.setenv("OIKB_CONFIG_DIR", str(tmp_path / "oikb"))
    e = Env(tmp_path, mock_url)
    code, out = _run(e.config, "portal", "init-db")
    assert code == ExitCode.OK, out
    return e


# --------------------------------------------------------------------------- #
# Ende-zu-Ende gegen die Attrappe
# --------------------------------------------------------------------------- #


def test_areas_sync_history_and_collection_mapping(env: Env, mock_url: str) -> None:
    env.write("Technik/Netz/Doku.md")
    env.write("Technik/Netz/_Archiv/alt.md")
    env.write("Technik/Netz/Entwurf.tmp.md")
    env.write("Technik/Server/Doku.md")
    env.write("Technik/Alt/Doku.md")
    env.write("Handbuch/Preise.md")
    env.write("Handbuch/Intern/Geheim.md")
    tech = env.add_area(
        name="Technik – {subfolder}",
        path=str(env.share / "Technik"),
        mode="subfolders",
        ignore=["_Archiv", "*.tmp.md"],
        disabled_subfolders=["Alt"],
    )
    hand = env.add_area(
        name="Handbuch",
        path=str(env.share / "Handbuch"),
        mode="folder",
        disabled_subfolders=["intern"],
    )

    code, out = _run(env.config, "validate")
    assert code == ExitCode.OK
    assert "davon 2 Bereich(e) aus dem Portal" in out
    assert "Ausgeschaltet: Alt" in out

    code, out = _run(env.config, "run")
    assert code == ExitCode.OK, out
    assert _files(mock_url) == {
        "Technik – Netz": ["Doku.md"],
        "Technik – Server": ["Doku.md"],
        "Handbuch": ["Preise.md"],
    }
    assert "2 Datei(en) über die Ausschlussliste ausgelassen" not in out  # _Archiv nie eingelesen
    assert "1 Datei(en) über die Ausschlussliste ausgelassen" in out
    assert "1 Ordner nicht eingelesen (Ausschlussliste oder ausgeschaltet): Intern" in out

    with env.conn() as conn:
        run = conn.execute("SELECT * FROM runs").fetchone()
        assert run["trigger"] == "scheduled"
        assert run["exit_code"] == 0
        assert "Zusammenfassung" in run["summary"]
        status = {r["area_id"]: r["status"] for r in conn.execute("SELECT * FROM run_areas")}
        assert status == {tech: "ok", hand: "ok"}
        cols = {
            r["name"]: (r["area_id"], r["subfolder"], r["kb_id"] is not None)
            for r in conn.execute("SELECT * FROM collections")
        }
    assert cols == {
        "Technik – Netz": (tech, "Netz", True),
        "Technik – Server": (tech, "Server", True),
        "Handbuch": (hand, None, True),
    }

    # Unterordner ausschalten → Sammlung wird verwaist (nicht gelöscht)
    env.update_area(tech, disabled_subfolders=["Alt", "Server"])
    code, out = _run(env.config, "run")
    assert code == ExitCode.WARNINGS, out
    assert "Technik – Server: VERWAIST" in out
    with env.conn() as conn:
        row = conn.execute(
            "SELECT status FROM collections WHERE name = 'Technik – Server'"
        ).fetchone()
    assert row["status"] == "orphaned"


def test_lost_state_is_restored_from_portal_db(env: Env, mock_url: str) -> None:
    env.write("A/x.md")
    env.add_area(name="A", path=str(env.share / "A"), mode="folder", description="Text A")
    code, out = _run(env.config, "run")
    assert code == ExitCode.OK, out
    before = httpx.get(f"{mock_url}/_mock/state").json()["knowledge"]
    assert [(k["name"], k["description"]) for k in before] == [("A", "Text A")]

    (env.state_dir / "state.json").unlink()
    code, out = _run(env.config, "run")
    assert code == ExitCode.OK, out
    after = httpx.get(f"{mock_url}/_mock/state").json()["knowledge"]
    assert [k["id"] for k in after] == [before[0]["id"]]  # keine zweite Sammlung


def _orphans(config: Path) -> list[dict[str, Any]]:
    code, out = _run(config, "orphans", "--json")
    assert code == ExitCode.OK, out
    # Die Attrappe protokolliert Anfragen ebenfalls auf stdout
    [line] = [x for x in out.splitlines() if x.startswith("[")]
    result: list[dict[str, Any]] = json.loads(line)
    return result


def test_orphans_are_listed_and_deleted_only_on_request(env: Env, mock_url: str) -> None:
    env.write("A/x.md")
    env.write("B/y.md")
    env.add_area(name="A", path=str(env.share / "A"), mode="folder")
    b = env.add_area(name="B", path=str(env.share / "B"), mode="folder")
    assert _run(env.config, "run")[0] == ExitCode.OK
    ids = {k["name"]: k["id"] for k in httpx.get(f"{mock_url}/_mock/state").json()["knowledge"]}

    assert _orphans(env.config) == []

    with env.conn() as conn:
        conn.execute("DELETE FROM areas WHERE id = ?", (b,))
    code, out = _run(env.config, "run")
    assert code == ExitCode.WARNINGS, out
    [orphan] = _orphans(env.config)
    assert (orphan["kb_id"], orphan["name"], orphan["files"]) == (ids["B"], "B", 1)
    assert orphan["exists"] and orphan["since"]

    # Nur verwaiste Sammlungen lassen sich löschen
    code, _ = _run(env.config, "orphans", "--delete", ids["A"])
    assert code == ExitCode.PARTIAL_FAILURE
    code, out = _run(env.config, "orphans", "--delete", ids["B"])
    assert code == ExitCode.OK, out
    assert "gelöscht" in out
    names = [k["name"] for k in httpx.get(f"{mock_url}/_mock/state").json()["knowledge"]]
    assert names == ["A"]
    assert _orphans(env.config) == []
    assert _run(env.config, "run")[0] == ExitCode.OK


def _models(url: str) -> dict[str, dict[str, Any]]:
    models: list[dict[str, Any]] = httpx.get(f"{url}/_mock/state").json()["models"]
    return {m["name"]: m for m in models}


def test_model_per_collection_from_template(env: Env, mock_url: str) -> None:
    api = httpx.Client(base_url=mock_url, headers={"Authorization": f"Bearer {KEY}"})
    template = {
        "id": "vorlage",
        "base_model_id": "gpt-x",
        "name": "Vorlage",
        "meta": {
            "description": "Hilft {name}",
            "knowledge": [{"id": "glossar", "type": "collection", "name": "Glossar"}],
            "capabilities": {"citations": True},
        },
        "params": {"system": "Du beantwortest Fragen zu {subfolder}: {description}"},
    }
    api.post("/api/v1/models/create", json=template).raise_for_status()
    env.write("T/Anlage-A/a.md")
    env.write("T/Anlage-B/b.md")
    area = env.add_area(
        name="T – {subfolder}",
        path=str(env.share / "T"),
        mode="subfolders",
        description="Technik",
        model_template="vorlage",
    )

    code, out = _run(env.config, "plan")
    assert code == ExitCode.OK, out
    assert "wird angelegt" in out
    assert set(_models(mock_url)) == {"Vorlage"}

    code, out = _run(env.config, "run")
    assert code == ExitCode.OK, out
    kbs = {k["name"]: k for k in httpx.get(f"{mock_url}/_mock/state").json()["knowledge"]}
    models = _models(mock_url)
    a = models["T – Anlage-A"]
    assert a["id"].startswith("owui-folder-sync-")
    assert a["base_model_id"] == "gpt-x"
    assert a["params"]["system"] == "Du beantwortest Fragen zu Anlage-A: Technik"
    assert a["meta"]["description"] == "Hilft T – Anlage-A"
    assert a["meta"]["capabilities"] == {"citations": True}
    assert [k["id"] for k in a["meta"]["knowledge"]] == ["glossar", kbs["T – Anlage-A"]["id"]]
    assert a["access_grants"] == kbs["T – Anlage-A"]["access_grants"]
    with env.conn() as conn:
        rows = conn.execute("SELECT model_id FROM collections ORDER BY name").fetchall()
    assert [r["model_id"] for r in rows] == [a["id"], models["T – Anlage-B"]["id"]]

    # Von Hand geändert: Prompt bleibt, Wissen und Rechte werden wiederhergestellt
    api.post(
        "/api/v1/models/model/update",
        json={**a, "name": "Eigener Name", "meta": {"knowledge": []}, "params": {"system": "X"}},
    ).raise_for_status()
    api.post(
        "/api/v1/models/model/access/update", json={"id": a["id"], "access_grants": []}
    ).raise_for_status()
    code, out = _run(env.config, "run")
    assert code == ExitCode.OK, out
    a = _models(mock_url)["Eigener Name"]
    assert a["params"]["system"] == "X"
    assert [k["id"] for k in a["meta"]["knowledge"]] == [kbs["T – Anlage-A"]["id"]]
    assert a["access_grants"] == kbs["T – Anlage-A"]["access_grants"]

    # Von Hand gelöscht: wird neu angelegt
    api.post("/api/v1/models/model/delete", json={"id": a["id"]}).raise_for_status()
    assert _run(env.config, "run")[0] == ExitCode.OK
    assert "T – Anlage-A" in _models(mock_url)

    # Unterordner ausgeschaltet: Sammlung verwaist, Löschen entfernt auch das Modell
    env.update_area(area, disabled_subfolders=["Anlage-B"])
    assert _run(env.config, "run")[0] == ExitCode.WARNINGS
    [orphan] = _orphans(env.config)
    assert orphan["model_id"] == models["T – Anlage-B"]["id"]
    code, out = _run(env.config, "orphans", "--delete", orphan["kb_id"])
    assert code == ExitCode.OK, out
    assert set(_models(mock_url)) == {"Vorlage", "T – Anlage-A"}

    # Vorlage entfernt: Modell bleibt, wird aber nicht mehr gepflegt
    env.update_area(area, model_template=None)
    code, out = _run(env.config, "run")
    assert code == ExitCode.WARNINGS, out
    assert "nicht mehr gepflegt" in out
    assert set(_models(mock_url)) == {"Vorlage", "T – Anlage-A"}
    assert _run(env.config, "run")[0] == ExitCode.OK


def test_missing_model_template_only_warns(env: Env, mock_url: str) -> None:
    env.write("A/x.md")
    env.add_area(name="A", path=str(env.share / "A"), mode="folder", model_template="fehlt")
    code, out = _run(env.config, "run")
    assert code == ExitCode.WARNINGS, out
    assert "Modellvorlage 'fehlt' gibt es in Open WebUI nicht" in out
    assert _files(mock_url) == {"A": ["x.md"]}


def test_invalid_area_is_skipped_and_blocks_orphan_marking(env: Env, mock_url: str) -> None:
    env.write("A/x.md")
    env.write("B/y.md")
    a = env.add_area(name="A", path=str(env.share / "A"), mode="folder")
    env.add_area(name="B", path=str(env.share / "B"), mode="folder")
    assert _run(env.config, "run")[0] == ExitCode.OK

    # A wird ungültig (keine Lesegruppe): übersprungen, aber nicht als verwaist markiert
    env.update_area(a, read_groups=[])
    code, out = _run(env.config, "run")
    assert code == ExitCode.PARTIAL_FAILURE, out
    assert "VERWAIST" not in out  # A wird nicht als verwaist markiert

    code, _ = _run(env.config, "validate")
    assert code == ExitCode.PARTIAL_FAILURE


def test_overlapping_area_is_rejected(
    env: Env, mock_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    env.write("A/Sub/x.md")
    env.add_area(name="A", path=str(env.share / "A"), mode="folder")
    env.add_area(name="A-Sub", path=str(env.share / "A" / "Sub"), mode="folder")
    code, _ = _run(env.config, "run")
    assert code == ExitCode.PARTIAL_FAILURE
    assert _files(mock_url) == {"A": ["Sub/x.md"]}
    capsys.readouterr()
    code, _ = _run(env.config, "validate")
    assert code == ExitCode.PARTIAL_FAILURE
    assert "Bereich 'A-Sub'" in capsys.readouterr().err


def _py(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


def test_hooks_before_and_after(env: Env, mock_url: str, tmp_path: Path) -> None:
    marker = tmp_path / "after.txt"
    env.write("Export/.keep")
    env.add_area(
        name="Export",
        path=str(env.share / "Export"),
        mode="folder",
        hook_before=_py(
            "import os,pathlib;pathlib.Path(os.environ['OWUI_SYNC_PATH'],'neu.md').write_text('x')"
        ),
        hook_after=_py(
            "import os,pathlib;"
            f"pathlib.Path(r'{marker}').write_text(os.environ['OWUI_SYNC_STATUS'])"
        ),
    )
    code, out = _run(env.config, "run")
    assert code == ExitCode.OK, out
    assert _files(mock_url) == {"Export": ["neu.md"]}
    assert marker.read_text() == "ok"


def test_failing_hook_before_skips_area(env: Env, mock_url: str, tmp_path: Path) -> None:
    marker = tmp_path / "after.txt"
    env.write("Export/a.md")
    env.add_area(
        name="Export",
        path=str(env.share / "Export"),
        mode="folder",
        hook_before=_py("raise SystemExit(3)"),
        hook_after=_py(
            f"open(r'{marker}','w').write(__import__('os').environ['OWUI_SYNC_STATUS'])"
        ),
    )
    code, out = _run(env.config, "run")
    assert code == ExitCode.PARTIAL_FAILURE, out
    assert "Exit-Code 3" in out
    assert _files(mock_url) == {}
    assert marker.read_text() == "failed"


def test_plan_does_not_run_hooks(env: Env, tmp_path: Path) -> None:
    marker = tmp_path / "before.txt"
    env.write("Export/a.md")
    env.add_area(
        name="Export",
        path=str(env.share / "Export"),
        mode="folder",
        hook_before=_py(f"open(r'{marker}','w')"),
    )
    assert _run(env.config, "plan")[0] == ExitCode.OK
    assert not marker.exists()


def test_queue_runs_only_requested_area(env: Env, mock_url: str) -> None:
    env.write("A/x.md")
    env.write("B/y.md")
    a = env.add_area(name="A", path=str(env.share / "A"), mode="folder")
    env.add_area(name="B", path=str(env.share / "B"), mode="folder")
    env.queue(a)
    env.queue(a)  # doppelter Klick: wird mit erledigt

    code, out = _run(env.config, "run", "--queued", "--wait", "0")
    assert code == ExitCode.OK, out
    assert _files(mock_url) == {"A": ["x.md"]}
    with env.conn() as conn:
        jobs = conn.execute("SELECT status, run_id FROM jobs ORDER BY id").fetchall()
        assert [j["status"] for j in jobs] == ["done", "done"]
        run = conn.execute("SELECT * FROM runs WHERE id = ?", (jobs[0]["run_id"],)).fetchone()
    assert run["trigger"] == "manual"
    assert run["selection"] == "A"


def test_claim_clears_note_of_a_failed_start(env: Env) -> None:
    a = env.add_area(name="A", path=str(env.share / "A"), mode="folder")
    env.queue(a)
    with env.conn() as conn:
        conn.execute("UPDATE jobs SET message = 'beim letzten Start nicht übernommen'")
    with portal.connect(env.db) as conn:
        assert portal.claim_next_job(conn) is not None
    with env.conn() as conn:
        row = conn.execute("SELECT status, message FROM jobs").fetchone()
    assert (row["status"], row["message"]) == ("running", None)


def test_queue_waits_for_lock_and_resets_stale_jobs(env: Env) -> None:
    env.write("A/x.md")
    a = env.add_area(name="A", path=str(env.share / "A"), mode="folder")
    env.queue(a)
    with env.conn() as conn:
        conn.execute(
            "INSERT INTO jobs (area_id, requested_by, requested_at, status) "
            "VALUES (?, 'x', ?, 'running')",
            (a, portal.now()),
        )
    with RunLock(env.state_dir / "owui-folder-sync.lock"):
        code, _ = _run(env.config, "run", "--queued", "--wait", "0")
    assert code == ExitCode.WARNINGS
    with env.conn() as conn:
        assert [r[0] for r in conn.execute("SELECT status FROM jobs ORDER BY id")] == [
            "queued",
            "running",
        ]
    code, _ = _run(env.config, "run", "--queued", "--wait", "0")
    assert code == ExitCode.OK
    with env.conn() as conn:
        assert [r[0] for r in conn.execute("SELECT status FROM jobs ORDER BY id")] == [
            "done",
            "aborted",
        ]


def test_queue_for_deleted_or_disabled_area(env: Env) -> None:
    env.write("A/x.md")
    a = env.add_area(name="A", path=str(env.share / "A"), mode="folder", enabled=0)
    env.queue(a)
    code, _ = _run(env.config, "run", "--queued", "--wait", "0")
    assert code == ExitCode.ABORTED
    with env.conn() as conn:
        row = conn.execute("SELECT status, message FROM jobs").fetchone()
    assert row["status"] == "aborted"
    assert "Kein Eintrag/Bereich" in row["message"]


def test_run_entry_selects_all_collections_of_area(env: Env, mock_url: str) -> None:
    env.write("T/Netz/a.md")
    env.write("T/Server/b.md")
    env.write("B/y.md")
    env.add_area(name="T – {subfolder}", path=str(env.share / "T"), mode="subfolders")
    env.add_area(name="B", path=str(env.share / "B"), mode="folder")
    # ein anderer, gerade nicht erreichbarer Bereich stört den Lauf für T nicht
    env.add_area(name="Weg", path=str(env.share / "fehlt"), mode="folder")
    code, out = _run(env.config, "run", "--entry", "t – {SUBFOLDER}")
    assert code == ExitCode.OK, out
    assert "Weg" not in out
    assert sorted(_files(mock_url)) == ["T – Netz", "T – Server"]


def test_changed_path_keeps_collections(env: Env, mock_url: str) -> None:
    env.write("alt/T/Netz/a.md")
    env.add_area(name="T – {subfolder}", path=str(env.share / "alt" / "T"), mode="subfolders")
    code, out = _run(env.config, "run")
    assert code == ExitCode.OK, out
    # Umzug auf einen anderen Ordner (z. B. neuer Fileserver), Inhalt gleich
    (env.share / "neu").mkdir()
    (env.share / "alt" / "T").rename(env.share / "neu" / "T")
    env.update_area(1, path=str(env.share / "neu" / "T"))
    code, out = _run(env.config, "run")
    assert code == ExitCode.OK, out
    assert "T – Netz [Ordner umgezogen]" in out
    assert "+0 ~0 -0" in out
    assert _files(mock_url) == {"T – Netz": ["a.md"]}
    with env.conn() as conn:
        rows = conn.execute("SELECT path_key FROM collections").fetchall()
    assert [r[0] for r in rows] == [source_key(str(env.share / "neu" / "T" / "Netz"))]


def test_missing_database(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "openwebui": {"url": "http://x.local", "api_key_file": "k"},
                "portal": {"database": str(tmp_path / "fehlt.db")},
            }
        ),
        encoding="utf-8",
    )
    code, _ = _run(config, "validate")
    assert code == ExitCode.WARNINGS
    assert "gibt es noch nicht" in capsys.readouterr().err


def test_init_db_rejects_newer_schema(env: Env) -> None:
    with env.conn() as conn:
        conn.execute("PRAGMA user_version = 99")
    code, _ = _run(env.config, "portal", "init-db")
    assert code == ExitCode.ABORTED


def test_queue_full_run_from_schedule(env: Env, mock_url: str) -> None:
    env.write("A/x.md")
    env.write("B/y.md")
    a = env.add_area(name="A", path=str(env.share / "A"), mode="folder")
    env.add_area(name="B", path=str(env.share / "B"), mode="folder")
    with env.conn() as conn:
        for _ in range(2):  # zweiter Gesamtlauf wird mit erledigt
            conn.execute(
                "INSERT INTO jobs (area_id, trigger, requested_by, requested_at) "
                "VALUES (NULL, 'scheduled', 'Zeitplan', ?)",
                (portal.now(),),
            )
    env.queue(a)

    code, out = _run(env.config, "run", "--queued", "--wait", "0")
    assert code == ExitCode.OK, out
    assert _files(mock_url) == {"A": ["x.md"], "B": ["y.md"]}
    with env.conn() as conn:
        jobs = conn.execute("SELECT area_id, status, run_id FROM jobs ORDER BY id").fetchall()
        assert [j["status"] for j in jobs] == ["done", "done", "done"]
        full = conn.execute("SELECT * FROM runs WHERE id = ?", (jobs[0]["run_id"],)).fetchone()
        manual = conn.execute("SELECT * FROM runs WHERE id = ?", (jobs[2]["run_id"],)).fetchone()
    assert (full["trigger"], full["selection"]) == ("scheduled", None)
    assert (manual["trigger"], manual["selection"]) == ("manual", "A")


def test_cancel_running_job(env: Env, mock_url: str, tmp_path: Path) -> None:
    env.write("T/Netz/a.md")
    env.write("T/Server/b.md")
    marker = tmp_path / "after.txt"
    a = env.add_area(
        name="T – {subfolder}",
        path=str(env.share / "T"),
        mode="subfolders",
        hook_after=_py(
            f"import os; open({str(marker)!r}, 'w').write(os.environ['OWUI_SYNC_STATUS'])"
        ),
    )
    env.queue(a)
    config = load_config(env.config)

    def make_runner() -> Runner:
        # Abbruch kommt, während der Auftrag läuft (Klick im Portal)
        with env.conn() as conn:
            conn.execute("UPDATE jobs SET status = 'cancelling' WHERE status = 'running'")
        return Runner(config, RecordingAlerter())

    assert process_queue(config, make_runner, wait=0) == ExitCode.ABORTED
    # Sammlungen sind angelegt, aber keine Datei hochgeladen
    assert _files(mock_url) == {"T – Netz": [], "T – Server": []}
    assert marker.read_text() == "cancelled"
    with env.conn() as conn:
        job = conn.execute("SELECT status, pid, run_id FROM jobs").fetchone()
        run = conn.execute("SELECT aborted FROM runs WHERE id = ?", (job["run_id"],)).fetchone()
    assert job["status"] == "cancelled"
    assert job["pid"] == os.getpid()
    assert "Abgebrochen" in run["aborted"]


def test_cancel_within_collection(env: Env, mock_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    for i in range(5):
        env.write(f"A/f{i}.md", f"Datei {i}")
    env.add_area(name="A", path=str(env.share / "A"), mode="folder")
    config = load_config(env.config)
    monkeypatch.setattr(runner_mod, "CANCEL_CHECK_SECONDS", 0.0)
    monkeypatch.setattr(runner_mod, "PROGRESS_SECONDS", 0.0)
    texts: list[str] = []

    report = Runner(config, RecordingAlerter()).run(
        Options(dry_run=False, entry="A", trigger="manual"),
        cancel=lambda: len(texts) >= 3,  # Klick im Portal nach der zweiten Datei
        progress=texts.append,
    )

    assert report.cancelled
    assert report.exit_code == ExitCode.ABORTED
    assert texts[0] == "Sammlung 1 von 1: A"
    assert texts[1:] == [
        "Sammlung 1 von 1: A, 1 von 5 Datei(en) hochgeladen",
        "Sammlung 1 von 1: A, 2 von 5 Datei(en) hochgeladen",
    ]
    assert len(_files(mock_url)["A"]) == 2
    (c,) = report.collections
    assert c.status is Status.CANCELLED
    assert c.message is not None and "nach 2 von 5" in c.message
    assert report.entries[0].status == "cancelled"

    # Der nächste Lauf holt den Rest nach
    texts.clear()
    report = Runner(config, RecordingAlerter()).run(Options(dry_run=False, entry="A"))
    assert report.exit_code == ExitCode.OK
    assert len(_files(mock_url)["A"]) == 5


def test_run_control_throttles() -> None:
    t = [0.0]
    asked: list[float] = []
    written: list[str] = []

    def cancel() -> bool:
        asked.append(t[0])
        return t[0] >= 12

    ctl = RunControl(cancel, written.append, cancel_every=5, progress_every=60, clock=lambda: t[0])
    for step in range(0, 130):
        t[0] = float(step)
        ctl.report(f"Stand {step}")
        if ctl.cancelled():
            break
    assert asked == [0.0, 5.0, 10.0, 15.0]
    assert written == ["Stand 0"]  # nach 15 s abgebrochen, nur die erste Meldung
    assert ctl.cancelled(now=True)  # bleibt abgebrochen, ohne erneut zu fragen
    assert asked == [0.0, 5.0, 10.0, 15.0]

    ctl = RunControl(None, written.append, progress_every=60, clock=lambda: t[0])
    for step in (0, 30, 59, 60, 100, 121):
        t[0] = float(step)
        ctl.report(f"T{step}")
    assert written[1:] == ["T0", "T60", "T121"]
    assert not ctl.cancelled(now=True)


def test_job_progress_in_portal(env: Env) -> None:
    a = env.add_area(name="A", path=str(env.share / "A"), mode="folder")
    env.queue(a)
    with portal.connect(env.db) as conn:
        job = portal.claim_next_job(conn)
    assert job is not None
    portal.set_job_progress(env.db, job, "Sammlung 1 von 1: A, 3 von 9 Datei(en) hochgeladen")
    with env.conn() as conn:
        row = conn.execute("SELECT status, message FROM jobs").fetchone()
    assert row["status"] == "running"
    assert row["message"].startswith("Sammlung 1 von 1: A, 3 von 9")
    with portal.connect(env.db) as conn:
        portal.finish_job(conn, job, portal.JobStatus.DONE, None, None)
    portal.set_job_progress(env.db, job, "zu spät")  # fertiger Auftrag bleibt unverändert
    with env.conn() as conn:
        assert conn.execute("SELECT message FROM jobs").fetchone()["message"] is None


def test_migration_from_schema_1_keeps_jobs(env: Env) -> None:
    a = env.add_area(name="A", path=str(env.share / "A"), mode="folder")
    with env.conn() as conn:
        conn.executescript(
            """
            DROP TABLE jobs; DROP TABLE schedules; DROP TABLE meta;
            CREATE TABLE jobs (
                id INTEGER PRIMARY KEY,
                area_id INTEGER NOT NULL REFERENCES areas(id) ON DELETE CASCADE,
                requested_by TEXT NOT NULL, requested_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued', started_at TEXT, finished_at TEXT,
                run_id INTEGER REFERENCES runs(id) ON DELETE SET NULL, message TEXT);
            CREATE INDEX jobs_status ON jobs (status, id);
            PRAGMA user_version = 1;
            """
        )
        conn.execute(
            "INSERT INTO jobs (area_id, requested_by, requested_at, status) "
            "VALUES (?, 'x', '2026-01-01T00:00:00+00:00', 'done')",
            (a,),
        )
    code, out = _run(env.config, "portal", "init-db")
    assert code == ExitCode.OK, out
    assert f"Schema-Version {portal.SCHEMA_VERSION}" in out
    with env.conn() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == portal.SCHEMA_VERSION
        row = conn.execute("SELECT area_id, trigger, status FROM jobs").fetchone()
        assert tuple(row) == (a, "manual", "done")
        conn.execute(
            "INSERT INTO jobs (area_id, requested_by, requested_at) VALUES (NULL, 'z', ?)",
            (portal.now(),),
        )
        assert conn.execute("SELECT COUNT(*) FROM schedules").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_migration_from_schema_2_adds_model_columns(env: Env) -> None:
    env.add_area(name="A", path=str(env.share / "A"), mode="folder")
    with env.conn() as conn:
        conn.executescript(
            """
            ALTER TABLE areas DROP COLUMN model_template;
            ALTER TABLE collections DROP COLUMN model_id;
            PRAGMA user_version = 2;
            """
        )
    code, out = _run(env.config, "portal", "init-db")
    assert code == ExitCode.OK, out
    with env.conn() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == portal.SCHEMA_VERSION
        env.update_area(1, model_template="vorlage")
        loaded = portal.load_areas(conn)
    assert [src.model_template for _, src in loaded.sources] == ["vorlage"]


def test_migration_from_schema_3_adds_write_groups(env: Env) -> None:
    env.add_area(name="A", path=str(env.share / "A"), mode="folder", model_template="vorlage")
    with env.conn() as conn:
        conn.executescript(
            """
            ALTER TABLE areas DROP COLUMN write_groups;
            PRAGMA user_version = 3;
            """
        )
    code, out = _run(env.config, "portal", "init-db")
    assert code == ExitCode.OK, out
    with env.conn() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == portal.SCHEMA_VERSION
        loaded = portal.load_areas(conn)
        (src,) = [s for _, s in loaded.sources]
        assert (src.name, src.read_groups, src.write_groups) == ("A", ["CI-Gruppe"], [])
        assert src.model_template == "vorlage"
        env.update_area(1, write_groups=["CI-Schreiber"])
        loaded = portal.load_areas(conn)
    assert [s.write_groups for _, s in loaded.sources] == [["CI-Schreiber"]]


def test_ensure_schedule_and_watchdog(env: Env) -> None:
    alerts = RecordingAlerter()
    config = load_config(env.config)
    assert check_scheduler(config, alerts) == (ExitCode.OK, [])

    code, out = _run(env.config, "portal", "ensure-schedule", "--time", "02:30")
    assert code == ExitCode.OK, out
    assert "angelegt" in out
    code, out = _run(env.config, "portal", "ensure-schedule", "--time", "05:00")
    assert "nichts geändert" in out
    code, _ = _run(env.config, "portal", "ensure-schedule", "--time", "25:00")
    assert code == ExitCode.ABORTED
    with env.conn() as conn:
        rows = conn.execute("SELECT area_id, time, enabled FROM schedules").fetchall()
        assert [tuple(r) for r in rows] == [(None, "02:30", 1)]
        assert conn.execute("SELECT action FROM audit").fetchone()[0] == "schedule.create"

    # Zeitplan aktiv, aber die Zeitsteuerung hat sich nie gemeldet
    code, problems = check_scheduler(config, alerts)
    assert code == ExitCode.PARTIAL_FAILURE
    assert "noch nie gemeldet" in problems[0]
    assert alerts.alerts[-1].event_id == EventId.SCHEDULER_PROBLEM

    now = datetime.now(UTC)
    with env.conn() as conn:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?)",
            (portal.HEARTBEAT_KEY, (now - timedelta(minutes=5)).isoformat()),
        )
    assert check_scheduler(config, alerts, now=now) == (ExitCode.OK, [])
    code, problems = check_scheduler(config, alerts, now=now + timedelta(minutes=20))
    assert "nicht gemeldet" in problems[0]

    # Auftrag hängt
    env.add_area(name="A", path=str(env.share / "A"), mode="folder")
    with env.conn() as conn:
        conn.execute(
            "INSERT INTO jobs (area_id, requested_by, requested_at) VALUES (NULL, 'z', ?)",
            ((now - timedelta(minutes=45)).isoformat(),),
        )
    code, problems = check_scheduler(config, alerts, now=now)
    assert code == ExitCode.PARTIAL_FAILURE
    assert "startet den Sync" in problems[0]


# --------------------------------------------------------------------------- #
# Einheiten
# --------------------------------------------------------------------------- #


def _settings(**kw: Any) -> SyncSettings:
    return SyncSettings(
        include=None, max_file_size=1, max_delete_ratio=0.3, delete_guard_min_files=5, **kw
    )


@pytest.mark.parametrize(
    ("path", "ignored"),
    [
        ("_Archiv/a.pdf", True),
        ("Ordner/_archiv/b/c.pdf", True),
        ("Ordner/x.TMP", True),
        ("Entwurf Preise.docx", True),
        ("Handbuch/Kapitel 1.docx", False),
        ("Handbuch/alt/x.md", True),
        ("Anderes/alt/x.md", False),
        ("Intern/x.md", True),
        ("Intern", False),  # Datei namens "Intern" im Hauptordner
    ],
)
def test_is_ignored(path: str, ignored: bool) -> None:
    s = _settings(
        ignore=["_Archiv", "*.tmp", "Entwurf*", "handbuch/alt"],
        disabled_subfolders=["intern"],
    )
    assert s.is_ignored(path) is ignored


def test_is_dir_ignored() -> None:
    s = _settings(ignore=["_Archiv", "a/b"], disabled_subfolders=["Intern"])
    assert s.is_dir_ignored("Intern")
    assert s.is_dir_ignored("x/_archiv")
    assert s.is_dir_ignored("A/B")
    assert not s.is_dir_ignored("x/y")


def test_ignore_trailing_slash_only_folders() -> None:
    s = _settings(ignore=["*_flat/", "Handbuch/alt/"])
    assert s.is_dir_ignored("Vertrieb_flat")
    assert s.is_ignored("Vertrieb_flat/a.md")
    assert s.is_ignored("x/Vertrieb_flat/a.md")
    assert not s.is_ignored("datei_flat")  # Datei, kein Ordner
    assert not s.is_ignored("x/datei_flat")
    assert s.is_ignored("handbuch/alt/x.md")
    assert s.is_dir_ignored("Handbuch/Alt")


def test_config_ignore_and_hooks(valid_data: dict[str, Any]) -> None:
    valid_data["defaults"]["ignore"] = ["_Archiv"]
    valid_data["sources"][0]["hooks"] = {"before": "echo x", "timeout": 30}
    valid_data["sources"][0]["disabled_subfolders"] = ["Alt"]
    valid_data["sources"][1]["ignore"] = ["*.tmp"]
    valid_data["sources"][1]["disabled_subfolders"] = ["Netz"]
    config = parse_config(valid_data)
    folder, sub = config.sources
    assert config.settings_for(folder).ignore == ["_Archiv"]
    assert config.settings_for(folder).disabled_subfolders == ["Alt"]
    assert config.settings_for(sub).ignore == ["*.tmp"]
    assert config.settings_for(sub).disabled_subfolders == []  # dort über is_excluded
    assert sub.is_excluded("netz")
    assert folder.hooks is not None
    assert folder.hooks.timeout == 30


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("ignore", ["*"], "würde alle Dateien ausschließen"),
        ("disabled_subfolders", ["a/b"], "nur der Name eines Unterordners"),
        ("disabled_subfolders", ["A", "a"], "doppelt"),
    ],
)
def test_config_rejects(valid_data: dict[str, Any], field: str, value: Any, message: str) -> None:
    valid_data["sources"][0][field] = value
    with pytest.raises(Exception, match=message):
        parse_config(valid_data)


def test_config_without_sources_needs_portal(valid_data: dict[str, Any]) -> None:
    valid_data["sources"] = []
    valid_data["portal"] = {"database": "portal.db"}
    assert parse_config(valid_data).sources == []


def test_merge_sources(valid_data: dict[str, Any]) -> None:
    config = parse_config(valid_data)

    def src(name: str, path: str) -> tuple[str, Source]:
        return name, Source(name=name, path=path, mode=Mode.FOLDER, read_groups=["G"])

    merged, errors = merge_sources(
        config,
        [
            src("neu", r"\\fs01\Neu"),
            src("Vertrieb – Handbuch", r"\\fs01\Anders"),
            src("drin", r"\\fs01\Technik\Doku\Netz"),
            src("doppelt", r"\\FS01\neu\\"),
        ],
    )
    assert [s.name for s in merged.sources][-1] == "neu"
    assert len(merged.sources) == 3
    assert len(errors) == 3
    assert "bereits vergeben" in errors[0]
    assert "überschneidet" in errors[1]
    assert "bereits in 'neu'" in errors[2]
