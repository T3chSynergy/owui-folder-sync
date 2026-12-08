"""Unit-Tests für Ordnerermittlung, Abgleich, Löschschutz, Zustand und Betrieb.

Open WebUI und oikb werden hier nicht gebraucht; das Zusammenspiel prüft
tests/integration gegen eine echte Open WebUI.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from owui_folder_sync import runtime, sync
from owui_folder_sync.alerts import (
    Alert,
    EventId,
    LogAlerter,
    MultiAlerter,
    RecordingAlerter,
    Severity,
)
from owui_folder_sync.config import Config, ConfigError, RuntimeSettings, SyncSettings, parse_config
from owui_folder_sync.discovery import Target, Unreachable, discover, root_problem, short_hash
from owui_folder_sync.logs import JsonFormatter, setup_logging
from owui_folder_sync.owui import Group, Knowledge, read_grants
from owui_folder_sync.reconcile import (
    LEGACY_DESCRIPTION,
    apply_plan,
    build_plan,
    clean_legacy_description,
    describe,
    describe_grants,
    marker_of,
    resolve_groups,
)
from owui_folder_sync.state import Entry, State
from owui_folder_sync.sync import Preview, check_delete_guard, scan

SETTINGS = SyncSettings(
    include=None, max_file_size=1024**3, max_delete_ratio=0.3, delete_guard_min_files=5
)


def make_config(tmp_path: Path, sources: list[dict[str, Any]], **extra: Any) -> Config:
    return parse_config(
        {
            "openwebui": {"url": "http://owui.local", "api_key_file": str(tmp_path / "key")},
            "runtime": {"state_dir": str(tmp_path / "state"), "log_dir": str(tmp_path / "logs")},
            "sources": sources,
            **extra,
        }
    )


# --------------------------------------------------------------------------- #
# Ordnerermittlung
# --------------------------------------------------------------------------- #


def test_discover_folder_and_subfolders(tmp_path: Path) -> None:
    (tmp_path / "Doku" / "Anlage-A").mkdir(parents=True)
    (tmp_path / "Doku" / "anlage-b").mkdir()
    (tmp_path / "Doku" / "_Archiv").mkdir()
    (tmp_path / "Doku" / ".versteckt").mkdir()
    (tmp_path / "Doku" / "datei.txt").write_text("x")
    (tmp_path / "Handbuch").mkdir()
    config = make_config(
        tmp_path,
        [
            {
                "name": "Hb",
                "path": str(tmp_path / "Handbuch"),
                "mode": "folder",
                "read_groups": ["G"],
            },
            {
                "name": "T – {subfolder}",
                "path": str(tmp_path / "Doku"),
                "mode": "subfolders",
                "exclude": ["_archiv"],
                "read_groups": ["G"],
            },
        ],
    )
    result = discover(config)
    assert [t.name for t in result.targets] == ["Hb", "T – Anlage-A", "T – anlage-b"]
    assert result.targets[1].path == str(tmp_path / "Doku" / "Anlage-A")
    assert result.unreachable == []


def test_discover_subfolders_honours_ignore(tmp_path: Path) -> None:
    for name in ("Vertrieb", "Vertrieb_flat", "Technik_flat", "Alt"):
        (tmp_path / "Doku" / name).mkdir(parents=True)
    config = make_config(
        tmp_path,
        [
            {
                "name": "T – {subfolder}",
                "path": str(tmp_path / "Doku"),
                "mode": "subfolders",
                "ignore": ["*_flat/", "alt"],
                "read_groups": ["G"],
            },
        ],
    )
    assert [t.name for t in discover(config).targets] == ["T – Vertrieb"]


def test_discover_unreachable_root(tmp_path: Path) -> None:
    config = make_config(
        tmp_path,
        [
            {
                "name": "X – {subfolder}",
                "path": str(tmp_path / "fehlt"),
                "mode": "subfolders",
                "read_groups": ["G"],
            }
        ],
    )
    result = discover(config)
    assert result.targets == []
    reason = result.unreachable[0].reason
    assert "nicht erreichbar" in reason and "nicht gefunden" in reason


def test_root_problem_names_the_cause(tmp_path: Path) -> None:
    file = tmp_path / "datei.txt"
    file.write_text("x", encoding="utf-8")
    assert root_problem(tmp_path) is None
    assert "kein Ordner" in (root_problem(file) or "")
    denied = OSError(13, "Permission denied")
    denied.winerror = 5  # type: ignore[attr-defined]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(Path, "stat", lambda *_a, **_k: (_ for _ in ()).throw(denied))
        problem = root_problem(tmp_path) or ""
    assert "Windows-Fehler 5" in problem and "Leserechte" in problem


def test_short_hash_is_stable() -> None:
    assert short_hash(r"\\fs01\a") == short_hash(r"\\fs01\a")
    assert len(short_hash("x")) == 12


# --------------------------------------------------------------------------- #
# Gruppen
# --------------------------------------------------------------------------- #


def test_resolve_groups_exact_match_create_and_errors() -> None:
    groups = [
        Group("1", "OWUI-KB-Vertrieb", 3),
        Group("2", "owui-kb-technik", 0),
        Group("3", "Doppelt", 1),
        Group("4", "Doppelt", 1),
        Group("5", "Leer", 0),
    ]
    res = resolve_groups(
        ["OWUI-KB-Vertrieb", "OWUI-KB-Technik", "Doppelt", "Neu", "Leer"], groups, True
    )
    assert res.ids == {"OWUI-KB-Vertrieb": "1", "Leer": "5"}
    assert res.to_create == ["Neu"]
    assert "Groß-/Kleinschreibung" in res.errors["OWUI-KB-Technik"]
    assert "2-mal" in res.errors["Doppelt"]
    assert res.without_members == ["Leer"]


def test_resolve_groups_without_creation() -> None:
    res = resolve_groups(["Neu"], [], create_missing=False)
    assert res.to_create == []
    assert "create_missing_groups" in res.errors["Neu"]


# --------------------------------------------------------------------------- #
# Markierungen und Plan
# --------------------------------------------------------------------------- #


def _target(config: Config, index: int = 0, path: str | None = None) -> Target:
    src = config.sources[index]
    return Target(src, path or src.path, src.collection_name(), config.settings_for(src))


def _legacy(target: Target, text: str = LEGACY_DESCRIPTION, since: str | None = None) -> str:
    """Beschreibung, wie ältere Versionen sie geschrieben haben."""
    desc = f"{text}\n\n[owui-folder-sync:{target.hash}]"
    return f"VERWAIST seit {since}. {desc}" if since else desc


class FakeClient:
    """Zeichnet Aufrufe auf, ohne Open WebUI."""

    def __init__(self) -> None:
        self.updates: list[tuple[str, str, str]] = []
        self.created: list[tuple[str, str]] = []

    def update_knowledge(self, kb_id: str, name: str, description: str) -> None:
        self.updates.append((kb_id, name, description))

    def create_knowledge(self, name: str, description: str, grants: frozenset[Any]) -> Knowledge:
        self.created.append((name, description))
        return Knowledge(f"neu-{len(self.created)}", name, description, grants)

    def set_access(self, kb_id: str, grants: frozenset[Any]) -> None:
        pass

    def create_group(self, name: str, description: str) -> Group:  # pragma: no cover
        return Group(f"g-{name}", name)


def test_description_has_only_own_text(tmp_path: Path) -> None:
    config = make_config(
        tmp_path,
        [
            {
                "name": "A",
                "path": "/x/a",
                "mode": "folder",
                "read_groups": ["G"],
                "description": "Handbuch des Vertriebs",
            },
            {"name": "B", "path": "/x/b", "mode": "folder", "read_groups": ["G"]},
        ],
    )
    a, b = _target(config, 0), _target(config, 1)
    assert describe(a) == "Handbuch des Vertriebs"
    assert describe(b) == ""
    assert marker_of(describe(a)) is None
    old = _legacy(a, "Handbuch des Vertriebs", since="2026-12-03")
    assert marker_of(old) == a.hash
    assert clean_legacy_description(old) == "Handbuch des Vertriebs"
    assert clean_legacy_description(_legacy(b)) == ""
    assert marker_of("von Hand angelegt") is None


def test_plan_uses_state_and_never_writes_identity(tmp_path: Path) -> None:
    config = make_config(
        tmp_path,
        [
            {"name": "Neu", "path": "/x/neu", "mode": "folder", "read_groups": ["G"]},
            {"name": "Umbenannt", "path": "/x/alt", "mode": "folder", "read_groups": ["G"]},
            {"name": "Rechte", "path": "/x/rechte", "mode": "folder", "read_groups": ["G"]},
        ],
    )
    t_new, t_renamed, t_rights = (_target(config, i) for i in range(3))
    grants = read_grants(["g1"])
    state = State(
        {
            t_renamed.key: Entry("k2", t_renamed.path, "Umbenannt"),
            t_rights.key: Entry("k3", t_rights.path, "Rechte"),
            "/x/weg": Entry("k4", "/x/weg", "Weg"),
            "/x/geloescht": Entry("k9", "/x/geloescht", "Gelöscht"),
        }
    )
    knowledge = [
        Knowledge("k2", "Alter Name", "", grants),
        Knowledge("k3", "Rechte", "", read_grants(["andere"])),
        Knowledge("k4", "Weg", "", grants),
        Knowledge("k5", "Neu", "von Hand, gleicher Name", frozenset()),
    ]
    targets = [t_new, t_renamed, t_rights]
    plan = build_plan(
        config,
        state,
        targets=targets,
        all_targets=targets,
        unreachable=[],
        groups=[Group("g1", "G", 2)],
        knowledge=knowledge,
        handle_orphans=True,
    )
    new, renamed, rights = plan.collections
    # Gleicher Name reicht nicht: eine von Hand angelegte Sammlung wird nicht übernommen
    assert new.create and new.grants == grants
    # … aber es gibt eine Warnung wegen des doppelten Namens
    assert new.name_taken == ["k5"]
    assert renamed.name_taken == [] and rights.name_taken == []
    assert renamed.kb is not None and renamed.kb.id == "k2"
    assert renamed.update_meta and not renamed.grants_change
    assert rights.grants_change and not rights.update_meta
    assert [o.kb.id for o in plan.orphans] == ["k4"]
    assert plan.orphans[0].since is None
    assert plan.stale_keys == ["/x/geloescht"]

    client = FakeClient()
    apply_plan(plan, client, state, "2026-12-07")  # type: ignore[arg-type]
    assert client.created == [("Neu", "")]
    assert client.updates == [("k2", "Umbenannt", "")]  # nichts an der verwaisten k4
    assert state.entries["/x/weg"].orphaned_since == "2026-12-07"
    assert "/x/geloescht" not in state.entries
    assert state.entries[t_new.key].kb_id == "neu-1"


def test_orphan_keeps_date_and_reappears(tmp_path: Path) -> None:
    config = make_config(
        tmp_path, [{"name": "A", "path": "/x/a", "mode": "folder", "read_groups": ["G"]}]
    )
    a = _target(config)
    state = State({a.key: Entry("k1", a.path, "A", orphaned_since="2026-12-01")})
    knowledge = [Knowledge("k1", "A", "")]
    plan = build_plan(
        config,
        state,
        targets=[],
        all_targets=[],
        unreachable=[],
        groups=[],
        knowledge=knowledge,
        handle_orphans=True,
    )
    assert [(o.kb.id, o.since) for o in plan.orphans] == [("k1", "2026-12-01")]

    plan = build_plan(
        config,
        state,
        targets=[a],
        all_targets=[a],
        unreachable=[],
        groups=[Group("g", "G", 1)],
        knowledge=knowledge,
        handle_orphans=True,
    )
    assert plan.collections[0].kb is not None and plan.collections[0].reappeared
    apply_plan(plan, FakeClient(), state, "2026-12-07")  # type: ignore[arg-type]
    assert state.entries[a.key].orphaned_since is None


def test_legacy_markers_are_migrated_and_removed(tmp_path: Path) -> None:
    config = make_config(
        tmp_path,
        [
            {
                "name": "A",
                "path": "/x/a",
                "mode": "folder",
                "read_groups": ["G"],
                "description": "Text A",
            },
            {"name": "B", "path": "/x/b", "mode": "folder", "read_groups": ["G"]},
        ],
    )
    a, b = _target(config, 0), _target(config, 1)
    gone = Target(config.sources[0], "/x/weg", "Weg", SETTINGS)
    knowledge = [
        Knowledge("k1", "A", _legacy(a, "Text A")),
        Knowledge("k2", "B", _legacy(b, since="2026-11-30")),
        Knowledge("k3", "Weg", _legacy(gone, "Alt", since="2026-11-01")),
    ]
    state = State()
    plan = build_plan(
        config,
        state,
        targets=[a, b],
        all_targets=[a, b],
        unreachable=[],
        groups=[Group("g", "G", 1)],
        knowledge=knowledge,
        handle_orphans=True,
    )
    ca, cb = plan.collections
    assert ca.kb is not None and ca.kb.id == "k1" and ca.update_meta
    assert cb.kb is not None and cb.kb.id == "k2" and cb.reappeared
    assert [(o.kb.id, o.since) for o in plan.orphans] == [("k3", "2026-11-01")]

    client = FakeClient()
    apply_plan(plan, client, state, "2026-12-07")  # type: ignore[arg-type]
    assert sorted(client.updates) == [("k1", "A", "Text A"), ("k2", "B", ""), ("k3", "Weg", "Alt")]
    assert state.entries[a.key].kb_id == "k1"
    assert state.entries["legacy:k3"].orphaned_since == "2026-11-01"


def test_plan_orphans_skipped_when_share_unreachable(tmp_path: Path) -> None:
    config = make_config(
        tmp_path,
        [
            {
                "name": "T – {subfolder}",
                "path": "/x/doku",
                "mode": "subfolders",
                "read_groups": ["G"],
            }
        ],
    )
    src = config.sources[0]
    old = Target(src, "/x/doku/A", "T – A", SETTINGS)
    state = State({old.key: Entry("k1", old.path, src.name)})
    plan = build_plan(
        config,
        state,
        targets=[],
        all_targets=[],
        unreachable=[Unreachable(src, "weg")],
        groups=[],
        knowledge=[Knowledge("k1", "T – A", "")],
        handle_orphans=True,
    )
    assert plan.orphans == []


def test_plan_errors_for_duplicate_legacy_markers_and_taken_adopt(tmp_path: Path) -> None:
    config = make_config(
        tmp_path,
        [
            {"name": "A", "path": "/x/a", "mode": "folder", "read_groups": ["G"], "adopt": "k1"},
            {"name": "B", "path": "/x/b", "mode": "folder", "read_groups": ["G"]},
            {"name": "C", "path": "/x/c", "mode": "folder", "read_groups": ["G"]},
        ],
    )
    a, b, c = (_target(config, i) for i in range(3))
    a = Target(a.source, a.path, a.name, a.settings, "k1")
    state = State({c.key: Entry("k1", c.path, "C")})
    knowledge = [
        Knowledge("k1", "C", ""),
        Knowledge("k2", "B", _legacy(b)),
        Knowledge("k3", "B", _legacy(b)),
    ]
    plan = build_plan(
        config,
        state,
        targets=[a, b, c],
        all_targets=[a, b, c],
        unreachable=[],
        groups=[Group("g", "G")],
        knowledge=knowledge,
        handle_orphans=True,
    )
    assert "gehört schon" in (plan.collections[0].error or "")
    assert "Mehrere Sammlungen" in (plan.collections[1].error or "")
    assert plan.collections[2].kb is not None and plan.collections[2].kb.id == "k1"


def test_plan_group_error_blocks_collection(tmp_path: Path) -> None:
    config = make_config(
        tmp_path, [{"name": "A", "path": "/x/a", "mode": "folder", "read_groups": ["Kb-A"]}]
    )
    a = _target(config)
    plan = build_plan(
        config,
        State(),
        targets=[a],
        all_targets=[a],
        unreachable=[],
        groups=[Group("g", "KB-A")],
        knowledge=[],
        handle_orphans=True,
    )
    assert plan.collections[0].error is not None
    assert not plan.collections[0].create


# --------------------------------------------------------------------------- #
# Einlesen, Filter und Löschschutz
# --------------------------------------------------------------------------- #


def test_scan_filters_by_type_and_size(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    (tmp_path / "a.PDF").write_bytes(b"x" * 10)
    (tmp_path / "sub" / "b.pdf").write_bytes(b"x" * 2000)
    (tmp_path / "c.exe").write_bytes(b"x")
    (tmp_path / "~$sperre.pdf").write_bytes(b"x")
    settings = SyncSettings(
        include=["*.pdf"], max_file_size=1024, max_delete_ratio=0.3, delete_guard_min_files=5
    )
    result = scan(str(tmp_path), settings)
    assert [e.display_path for e in result.manifest] == ["a.PDF"]
    assert result.found == 3
    assert result.skipped_type == 1
    assert result.skipped_size[0].startswith("sub/b.pdf (2.0 KB > 1.0 KB)")


@pytest.mark.parametrize(
    ("preview", "in_source", "blocked"),
    [
        (Preview(0, 0, 0, 0), 0, None),  # neue, leere Sammlung
        (Preview(0, 0, 3, 0), 0, "leer"),  # Quelle leer, Sammlung nicht
        (Preview(0, 0, 3, 7), 7, None),  # 30 % sind erlaubt
        (Preview(0, 0, 7, 13), 13, "7 von 20"),  # 30 % überschritten
        (Preview(0, 0, 4, 1), 1, None),  # unter der Mindestanzahl (5)
        (Preview(5, 0, 0, 0), 5, None),
    ],
)
def test_delete_guard(preview: Preview, in_source: int, blocked: str | None) -> None:
    reason = check_delete_guard(preview, in_source, SETTINGS)
    if blocked is None:
        assert reason is None
    else:
        assert reason is not None
        assert blocked in reason


def test_delete_guard_ratio_zero_blocks_every_deletion() -> None:
    strict = SETTINGS.model_copy(update={"max_delete_ratio": 0.0, "delete_guard_min_files": 1})
    assert check_delete_guard(Preview(0, 0, 1, 99), 99, strict) is not None


# --------------------------------------------------------------------------- #
# Zustand, Sperre, API-Key, Logging, Alarme
# --------------------------------------------------------------------------- #


def test_state_roundtrip_and_broken_file(tmp_path: Path) -> None:
    file = tmp_path / "s" / "state.json"
    State({"k": Entry("id1", "/x", "Quelle")}).save(file)
    assert State.load(file).entries["k"].kb_id == "id1"
    file.write_text("{kaputt", encoding="utf-8")
    assert State.load(file).entries == {}
    assert State.load(tmp_path / "fehlt.json").entries == {}


def test_run_lock_blocks_second_run(tmp_path: Path) -> None:
    lock = tmp_path / "lock"
    with runtime.RunLock(lock), pytest.raises(runtime.LockError), runtime.RunLock(lock):
        pass
    with runtime.RunLock(lock):  # nach Freigabe wieder möglich
        pass


def test_api_key_from_env_and_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = make_config(
        tmp_path, [{"name": "A", "path": "/a", "mode": "folder", "read_groups": ["G"]}]
    )
    monkeypatch.delenv(runtime.API_KEY_ENV, raising=False)
    with pytest.raises(runtime.ApiKeyError, match=r"API-Key fehlt: .*Set-OwuiApiKey\.ps1"):
        runtime.load_api_key(config)
    Path(config.openwebui.api_key_file).write_bytes(b" \n")
    with pytest.raises(runtime.ApiKeyError, match=r"leer.*Set-OwuiApiKey\.ps1"):
        runtime.load_api_key(config)
    runtime.store_api_key(config, " sk-123 \n")
    assert runtime.load_api_key(config) == "sk-123"
    monkeypatch.setenv(runtime.API_KEY_ENV, "sk-env")
    assert runtime.load_api_key(config) == "sk-env"


def test_runtime_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = make_config(
        tmp_path, [{"name": "A", "path": "/a", "mode": "folder", "read_groups": ["G"]}]
    )
    assert runtime.state_dir(config) == tmp_path / "state"
    bare = config.model_copy(update={"runtime": RuntimeSettings()})
    monkeypatch.setattr(os, "name", "posix")
    assert runtime.state_dir(bare) == Path("state")
    assert runtime.log_dir(bare) == Path("logs")


def test_json_log_file(tmp_path: Path) -> None:
    setup_logging(tmp_path)
    LogAlerter().send(Alert(Severity.ERROR, EventId.DELETE_GUARD, "gesperrt", "Sammlung X"))
    for handler in logging.getLogger("owui_folder_sync").handlers:
        handler.flush()
    line = (tmp_path / "owui-folder-sync.log").read_text(encoding="utf-8").strip().splitlines()[-1]
    entry = json.loads(line)
    assert entry["level"] == "ERROR"
    assert entry["event_id"] == 2001
    assert entry["collection"] == "Sammlung X"
    assert entry["message"] == "gesperrt"
    setup_logging(None)


def test_json_formatter_with_exception() -> None:
    try:
        raise ValueError("kaputt")
    except ValueError:
        import sys  # noqa: PLC0415

        record = logging.LogRecord("x", logging.ERROR, "f", 1, "msg", None, sys.exc_info())
    assert "kaputt" in json.loads(JsonFormatter().format(record))["exception"]


def test_multi_alerter_survives_broken_channel() -> None:
    class Broken:
        def send(self, alert: Alert) -> None:
            raise RuntimeError("Kanal weg")

    recorder = RecordingAlerter()
    MultiAlerter(Broken(), recorder).send(Alert(Severity.INFO, EventId.RUN_OK, "ok"))
    assert len(recorder.alerts) == 1


# --------------------------------------------------------------------------- #
# Übernahme vorhandener Sammlungen (adopt)
# --------------------------------------------------------------------------- #


def test_adopt_config_rules(tmp_path: Path) -> None:
    from owui_folder_sync.config import ConfigError  # noqa: PLC0415

    folder = {"name": "A", "path": "/x/a", "mode": "folder", "read_groups": ["G"]}
    sub = {"name": "S – {subfolder}", "path": "/x/s", "mode": "subfolders", "read_groups": ["G"]}
    config = make_config(tmp_path, [{**folder, "adopt": "id1"}, {**sub, "adopt": {"Eins": "id2"}}])
    assert config.sources[0].adopt_for() == "id1"
    assert config.sources[1].adopt_for("eins") == "id2"
    assert config.sources[1].adopt_for("zwei") is None
    cases: list[tuple[list[dict[str, Any]], str]] = [
        ([{**folder, "adopt": {"x": "id"}}], "keine Zuordnung"),
        ([{**sub, "adopt": "id"}], "Zuordnung Unterordner"),
        ([{**sub, "adopt": {"a": "id", "A": "id2"}}], "mehrfach"),
        ([{**folder, "adopt": "id"}, {**sub, "adopt": {"a": "id"}}], "mehrfach übernommen"),
    ]
    for bad, text in cases:
        with pytest.raises(ConfigError) as exc:
            make_config(tmp_path, bad)
        assert text in "\n".join(exc.value.errors)


def test_plan_adopts_unmarked_collection(tmp_path: Path) -> None:
    config = make_config(
        tmp_path,
        [{"name": "A", "path": "/x/a", "mode": "folder", "read_groups": ["G"], "adopt": "hand"}],
    )
    target = Target(config.sources[0], "/x/a", "A", SETTINGS, "hand")
    hand = Knowledge("hand", "Alt", "von Hand", frozenset())
    plan = build_plan(
        config,
        State(),
        targets=[target],
        all_targets=[target],
        unreachable=[],
        groups=[Group("g", "G")],
        knowledge=[hand],
        handle_orphans=True,
    )
    action = plan.collections[0]
    assert action.adopt and not action.create
    assert action.update_meta and action.grants_change


def test_delete_guard_ignores_moved_files() -> None:
    moved = Preview(added=6, modified=0, deleted=6, unchanged=0, moved=6)
    assert moved.removed == 0
    assert check_delete_guard(moved, 6, SETTINGS) is None


# --------------------------------------------------------------------------- #
# Abgleich wiederholen, Hinweise zu Fehlern
# --------------------------------------------------------------------------- #


def _diff_client(statuses: list[int]) -> tuple[sync.RetryingOikbClient, list[int]]:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        status = statuses[min(len(calls), len(statuses) - 1)]
        calls.append(status)
        if status != 200:
            return httpx.Response(status, request=request)
        return httpx.Response(200, json={"added": [], "unmodified_count": 3})

    client = sync.RetryingOikbClient("http://owui.test", "k")
    client._http = httpx.Client(
        base_url="http://owui.test/api/v1", transport=httpx.MockTransport(handler)
    )
    return client, calls


def test_diff_retried_on_bad_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    monkeypatch.setattr("time.sleep", waits.append)
    client, calls = _diff_client([502, 504, 200])
    assert client.sync_diff("kb", [])["unmodified_count"] == 3
    assert calls == [502, 504, 200]
    assert waits == list(sync.DIFF_RETRY_DELAYS)


def test_diff_gives_up_after_two_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda _s: None)
    client, calls = _diff_client([502])
    with pytest.raises(httpx.HTTPStatusError):
        client.sync_diff("kb", [])
    assert len(calls) == 3


def test_diff_not_retried_on_client_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda _s: None)
    client, calls = _diff_client([404])
    with pytest.raises(httpx.HTTPStatusError):
        client.sync_diff("kb", [])
    assert calls == [404]


def test_error_hints() -> None:
    too_large = "a/b.pdf: Client error '413 Request Entity Too Large' for url 'x'"
    hints = sync.error_hints([too_large, too_large, "c.pdf: The read operation timed out"])
    assert len(hints) == 2
    assert "uploadReadAheadSize" in hints[0]
    assert "openwebui.timeout" in hints[1]
    assert "Proxy" in sync.error_hints(["Server error '502 Bad Gateway' for url 'x'"])[0]
    assert sync.error_hints(["Datei gesperrt"]) == []


def test_write_groups_get_read_and_write(tmp_path: Path) -> None:
    config = make_config(
        tmp_path,
        [
            {
                "name": "A",
                "path": "/x/a",
                "mode": "folder",
                "read_groups": ["G"],
                "write_groups": ["W", "g"],
            }
        ],
    )
    a = _target(config)
    assert a.source.all_groups == ["G", "W"]
    state = State({a.key: Entry("k1", a.path, "A")})
    knowledge = [Knowledge("k1", "A", "", read_grants(["g1"]))]
    plan = build_plan(
        config,
        state,
        targets=[a],
        all_targets=[a],
        unreachable=[],
        groups=[Group("g1", "G", 2), Group("w1", "W", 1)],
        knowledge=knowledge,
        handle_orphans=True,
    )
    (action,) = plan.collections
    assert action.grants_change
    assert action.grants == read_grants(["g1"], ["g1", "w1"])
    assert describe_grants(action.grants - knowledge[0].grants, plan.group_names) == [
        "Gruppe 'G' schreiben",
        "Gruppe 'W' lesen",
        "Gruppe 'W' schreiben",
    ]


def test_write_groups_must_be_unique(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="doppelt"):
        make_config(
            tmp_path,
            [
                {
                    "name": "A",
                    "path": "/x/a",
                    "mode": "folder",
                    "read_groups": ["G"],
                    "write_groups": ["W", "w"],
                }
            ],
        )


def _plan(config: Config, state: State, targets: list[Target], knowledge: list[Knowledge]) -> Any:
    return build_plan(
        config,
        state,
        targets=targets,
        all_targets=targets,
        unreachable=[],
        groups=[Group("g", "G", 1)],
        knowledge=knowledge,
        handle_orphans=True,
    )


def test_moved_folder_keeps_collection(tmp_path: Path) -> None:
    config = make_config(
        tmp_path, [{"name": "A", "path": r"\\neu\share\A", "mode": "folder", "read_groups": ["G"]}]
    )
    a = _target(config)
    old = r"\\alt\share\a"
    state = State({old: Entry("k1", r"\\alt\share\A", "A", model_id="m1")})
    knowledge = [Knowledge("k1", "A", "", read_grants(["g"]))]
    plan = _plan(config, state, [a], knowledge)
    (action,) = plan.collections
    assert action.kb is not None and action.kb.id == "k1"
    assert not action.create and action.moved_from == r"\\alt\share\A"
    assert plan.orphans == []
    apply_plan(plan, FakeClient(), state, "2026-12-08")  # type: ignore[arg-type]
    assert list(state.entries) == [a.key]
    assert state.entries[a.key].kb_id == "k1" and state.entries[a.key].model_id == "m1"


def test_moved_subfolders_keep_collections_by_name(tmp_path: Path) -> None:
    config = make_config(
        tmp_path,
        [
            {
                "name": "T – {subfolder}",
                "path": "/neu/T",
                "mode": "subfolders",
                "read_groups": ["G"],
            },
            {"name": "B", "path": "/neu/B", "mode": "folder", "read_groups": ["G"]},
        ],
    )
    src = config.sources[0]
    netz = Target(src, "/neu/T/Netz", "T – Netz", config.settings_for(src))
    neu = Target(src, "/neu/T/Neu", "T – Neu", config.settings_for(src))
    b = _target(config, 1)
    state = State(
        {
            r"\alt\t\netz": Entry("k1", "/alt/T/Netz", "T – {subfolder}"),
            r"\alt\t\server": Entry("k2", "/alt/T/Server", "T – {subfolder}"),
            # anderer Eintrag mit gleichem Ordnernamen: bleibt unberührt
            r"\alt\x\neu": Entry("k3", "/alt/X/Neu", "X – {subfolder}"),
            # Einzelordner: Ordnername geändert, aber eindeutig derselbe Eintrag
            r"\alt\vertrieb": Entry("k4", "/alt/Vertrieb", "B"),
        }
    )
    knowledge = [Knowledge(k, k, "", read_grants(["g"])) for k in ("k1", "k2", "k3", "k4")]
    plan = _plan(config, state, [netz, neu, b], knowledge)
    by_name = {a.target.name: a for a in plan.collections}
    assert by_name["T – Netz"].kb_id == "k1" and by_name["T – Netz"].moved_from
    assert by_name["T – Neu"].create
    assert by_name["B"].kb_id == "k4"
    assert sorted(o.kb.id for o in plan.orphans) == ["k2", "k3"]
