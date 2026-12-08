"""Ende-zu-Ende: owui-folder-sync gegen eine echte Open WebUI (siehe conftest.py)."""

from __future__ import annotations

from typing import Any

import pytest

from owui_folder_sync.exitcodes import ExitCode
from tests.integration.conftest import Api, Env

pytestmark = pytest.mark.integration

VERTRIEB = {
    "name": "IT Vertrieb",
    "path": "Vertrieb",
    "mode": "folder",
    "read_groups": ["IT-KB-Vertrieb"],
}
TECHNIK = {
    "name": "IT Technik – {subfolder}",
    "path": "Technik",
    "mode": "subfolders",
    "exclude": ["_Archiv"],
    "read_groups": ["IT-KB-Technik", "IT-KB-Alle"],
}


def read_group_ids(kb: dict[str, Any]) -> set[str]:
    grants = kb["access_grants"]
    assert all(g["principal_type"] == "group" and g["permission"] == "read" for g in grants)
    return {g["principal_id"] for g in grants}


def test_lifecycle_create_rights_orphan(env: Env, api: Api) -> None:
    env.put("Vertrieb/preise.txt")
    env.put("Vertrieb/Unterordner/angebot.md")
    env.put("Technik/Anlage-A/handbuch.txt")
    env.put("Technik/Anlage-B/wartung.txt")
    env.put("Technik/_Archiv/alt.txt")
    env.write_config([VERTRIEB, TECHNIK])

    # plan ändert nichts
    plan = env.run("plan")
    assert plan.code == ExitCode.OK, plan.out
    assert "Würde Gruppen anlegen: IT-KB-Alle, IT-KB-Technik, IT-KB-Vertrieb" in plan.out
    assert api.managed() == {}
    assert not any(n.startswith("IT-") for n in api.groups())

    # 1. Lauf: Gruppen und Sammlungen anlegen, Rechte setzen, Dateien übertragen
    first = env.run("run")
    assert first.code == ExitCode.OK, first.out
    groups = api.groups()
    assert {"IT-KB-Vertrieb", "IT-KB-Technik", "IT-KB-Alle"} <= set(groups)
    kbs = api.managed()
    assert set(kbs) == {"IT Vertrieb", "IT Technik – Anlage-A", "IT Technik – Anlage-B"}
    assert read_group_ids(kbs["IT Vertrieb"]) == {groups["IT-KB-Vertrieb"]["id"]}
    assert read_group_ids(kbs["IT Technik – Anlage-A"]) == {
        groups["IT-KB-Technik"]["id"],
        groups["IT-KB-Alle"]["id"],
    }
    api.wait_processed()
    assert api.files(kbs["IT Vertrieb"]["id"]) == ["angebot.md", "preise.txt"]

    # 2. Lauf: nichts zu tun
    second = env.run("run")
    assert second.code == ExitCode.OK, second.out
    assert second.out.count("+0 ~0 -0") == 3, second.out

    # Von Hand ergänzte Rechte werden zurückgesetzt, Änderungen übertragen
    kb_a = kbs["IT Technik – Anlage-A"]
    api.post(
        f"/api/v1/knowledge/{kb_a['id']}/access/update",
        {
            "access_grants": [
                {"principal_type": "user", "principal_id": "*", "permission": "read"},
            ]
        },
    )
    env.put("Technik/Anlage-A/handbuch.txt", "neue Fassung")
    third = env.run("run")
    assert third.code == ExitCode.OK, third.out
    assert "IT Technik – Anlage-A [Rechte]" in third.out
    assert "+0 ~1 -0" in third.out
    assert read_group_ids(api.managed()["IT Technik – Anlage-A"]) == {
        groups["IT-KB-Technik"]["id"],
        groups["IT-KB-Alle"]["id"],
    }
    api.wait_processed()

    # Unterordner umbenannt: neue Sammlung, alte gilt als verwaist (nur im Zustand und
    # in der Ausgabe; in Open WebUI bleibt sie unverändert)
    env.share("Technik", "Anlage-B").rename(env.share("Technik", "Anlage-C"))
    fourth = env.run("run")
    assert fourth.code == ExitCode.WARNINGS, fourth.out
    assert "IT Technik – Anlage-B: VERWAIST seit " in fourth.out
    kbs = api.managed()
    assert "IT Technik – Anlage-C" in kbs
    assert all(kb["description"] == "" for kb in kbs.values())
    assert api.files(kbs["IT Technik – Anlage-B"]["id"]) == ["wartung.txt"]  # nicht gelöscht
    api.wait_processed()

    # Ordner wieder da: Sammlung weiter genutzt, die andere ist jetzt verwaist
    env.share("Technik", "Anlage-C").rename(env.share("Technik", "Anlage-B"))
    fifth = env.run("run")
    assert "IT Technik – Anlage-B [wieder da]" in fifth.out
    assert "IT Technik – Anlage-C: VERWAIST seit " in fifth.out
    assert "IT Technik – Anlage-B: VERWAIST" not in fifth.out


def test_write_groups_get_write_access(env: Env, api: Api) -> None:
    env.put("Vertrieb/preise.txt")
    env.write_config([{**VERTRIEB, "write_groups": ["IT-KB-Vertrieb-Pflege"]}])
    first = env.run("run")
    assert first.code == ExitCode.OK, first.out
    groups = api.groups()
    reader, writer = groups["IT-KB-Vertrieb"]["id"], groups["IT-KB-Vertrieb-Pflege"]["id"]
    grants = {
        (g["principal_id"], g["permission"]) for g in api.managed()["IT Vertrieb"]["access_grants"]
    }
    assert grants == {(reader, "read"), (writer, "read"), (writer, "write")}
    # Open WebUI speichert die Rechte so, wie gesetzt: der nächste Lauf ändert nichts
    second = env.run("run")
    assert second.code == ExitCode.OK, second.out
    assert "[Rechte]" not in second.out


def test_orphan_is_deleted_only_on_request(env: Env, api: Api) -> None:
    env.put("Vertrieb/a.txt")
    env.put("Technik/Anlage-A/handbuch.txt")
    env.write_config([VERTRIEB, TECHNIK])
    assert env.run("run").code == ExitCode.OK
    api.wait_processed()
    kbs = api.managed()

    env.write_config([TECHNIK])
    assert "IT Vertrieb: VERWAIST seit " in env.run("run").out
    assert "IT Vertrieb" in api.managed()  # nicht von sich aus gelöscht
    listed = env.run("orphans")
    assert kbs["IT Vertrieb"]["id"] in listed.out, listed.out

    refused = env.run("orphans", "--delete", kbs["IT Technik – Anlage-A"]["id"])
    assert refused.code == ExitCode.PARTIAL_FAILURE
    deleted = env.run("orphans", "--delete", kbs["IT Vertrieb"]["id"])
    assert deleted.code == ExitCode.OK, deleted.out
    assert set(api.managed()) == {"IT Technik – Anlage-A"}
    again = env.run("run")
    assert again.code == ExitCode.OK, again.out
    assert "VERWAIST" not in again.out


def test_model_from_template(env: Env, api: Api) -> None:
    api.post(
        "/api/v1/models/create",
        {
            "id": "it-vorlage",
            "base_model_id": "it-grundmodell",
            "name": "IT Vorlage",
            "meta": {"description": "Fragen zu {name}"},
            "params": {"system": "Antworte nur mit Wissen aus {name}."},
            "access_grants": [],
        },
    )
    env.put("Vertrieb/a.txt")
    env.write_config([{**VERTRIEB, "model_template": "it-vorlage"}])
    first = env.run("run")
    assert first.code == ExitCode.OK, first.out
    kb = api.managed()["IT Vertrieb"]
    model = api.models()["IT Vertrieb"]
    assert model["base_model_id"] == "it-grundmodell"
    assert model["params"]["system"] == "Antworte nur mit Wissen aus IT Vertrieb."
    assert model["meta"]["description"] == "Fragen zu IT Vertrieb"
    assert [k["id"] for k in model["meta"]["knowledge"]] == [kb["id"]]
    assert read_group_ids(model) == read_group_ids(kb)

    # Wissen von Hand entfernt: wird wieder angehängt, der Rest bleibt
    api.post(
        "/api/v1/models/model/update",
        {**model, "meta": {"knowledge": []}, "params": {"system": "eigener Prompt"}},
    )
    second = env.run("run")
    assert second.code == ExitCode.OK, second.out
    model = api.models()["IT Vertrieb"]
    assert [k["id"] for k in model["meta"]["knowledge"]] == [kb["id"]]
    assert model["params"]["system"] == "eigener Prompt"

    # Verwaist und gelöscht: Modell verschwindet mit der Sammlung
    env.put("Technik/Anlage-A/handbuch.txt")
    env.write_config([TECHNIK])
    assert env.run("run").code == ExitCode.WARNINGS
    deleted = env.run("orphans", "--delete", kb["id"])
    assert deleted.code == ExitCode.OK, deleted.out
    assert "IT Vertrieb" not in api.models()


def test_delete_guard_blocks_and_can_be_released(env: Env, api: Api) -> None:
    for i in range(10):
        env.put(f"Vertrieb/datei-{i}.txt")
    env.write_config([VERTRIEB])
    assert env.run("run").code == ExitCode.OK
    api.wait_processed()
    kb_id = api.managed()["IT Vertrieb"]["id"]

    for i in range(6):  # 60 % > 30 %
        env.share("Vertrieb", f"datei-{i}.txt").unlink()
    blocked = env.run("run")
    assert blocked.code == ExitCode.PARTIAL_FAILURE, blocked.out
    assert "GESPERRT (Löschschutz): 6 von 10 Dateien (60%)" in blocked.out
    assert len(api.files(kb_id)) == 10

    plan = env.run("plan", "--source", "IT Vertrieb")
    assert plan.code == ExitCode.PARTIAL_FAILURE

    released = env.run("run", "--source", "it vertrieb", "--allow-mass-delete")
    assert released.code == ExitCode.OK, released.out
    assert "+0 ~0 -6" in released.out
    assert len(api.files(kb_id)) == 4


def test_empty_source_is_blocked(env: Env, api: Api) -> None:
    env.put("Vertrieb/a.txt")
    env.write_config([VERTRIEB])
    assert env.run("run").code == ExitCode.OK
    api.wait_processed()

    env.share("Vertrieb", "a.txt").unlink()
    result = env.run("run")
    assert result.code == ExitCode.PARTIAL_FAILURE
    assert "Quellordner ist leer" in result.out
    assert api.files(api.managed()["IT Vertrieb"]["id"]) == ["a.txt"]


def test_unreachable_share_skips_without_orphaning(env: Env, api: Api) -> None:
    env.put("Technik/Anlage-A/a.txt")
    env.write_config([TECHNIK])
    assert env.run("run").code == ExitCode.OK

    env.share("Technik").rename(env.share("Technik-weg"))
    result = env.run("run")
    assert result.code == ExitCode.PARTIAL_FAILURE, result.out
    assert "ÜBERSPRUNGEN" in result.out
    assert "VERWAIST" not in result.out


def test_whitelist_and_size_limit_global_and_per_entry(env: Env, api: Api) -> None:
    env.put("Vertrieb/a.txt")
    env.put("Vertrieb/b.MD")
    env.put("Vertrieb/c.exe")
    env.put("Vertrieb/gross.txt", b"x" * 5000)
    env.put("Technik/Anlage-A/a.txt")
    env.put("Technik/Anlage-A/b.md")
    env.write_config(
        [
            {**VERTRIEB, "max_file_size": "1kb"},
            {**TECHNIK, "include": ["*.md"]},
        ],
        defaults={"include": ["*.txt", "*.md"]},
    )
    result = env.run("run")
    assert result.code == ExitCode.WARNINGS, result.out  # Größenlimit = Warnung
    assert "1 Datei(en) über dem Größenlimit" in result.out
    api.wait_processed()
    kbs = api.managed()
    assert api.files(kbs["IT Vertrieb"]["id"]) == ["a.txt", "b.MD"]
    assert api.files(kbs["IT Technik – Anlage-A"]["id"]) == ["b.md"]


def test_group_with_different_case_is_an_error(env: Env, api: Api) -> None:
    api.post("/api/v1/groups/create", {"name": "it-kb-vertrieb", "description": "OIDC"})
    env.put("Vertrieb/a.txt")
    env.write_config([VERTRIEB])
    result = env.run("run")
    assert result.code == ExitCode.PARTIAL_FAILURE, result.out
    assert "Groß-/Kleinschreibung" in result.out
    assert api.managed() == {}
    assert "IT-KB-Vertrieb" not in api.groups()


def test_existing_oidc_group_is_used(env: Env, api: Api) -> None:
    group = api.post("/api/v1/groups/create", {"name": "IT-KB-Vertrieb", "description": "OIDC"})
    env.put("Vertrieb/a.txt")
    env.write_config([VERTRIEB], create_missing_groups=False)
    result = env.run("run")
    assert result.code == ExitCode.OK, result.out
    assert read_group_ids(api.managed()["IT Vertrieb"]) == {group["id"]}
    assert [n for n in api.groups() if n.lower() == "it-kb-vertrieb"] == ["IT-KB-Vertrieb"]


def test_missing_group_without_creation_is_an_error(env: Env, api: Api) -> None:
    env.put("Vertrieb/a.txt")
    env.write_config([VERTRIEB], create_missing_groups=False)
    result = env.run("run")
    assert result.code == ExitCode.PARTIAL_FAILURE
    assert "create_missing_groups" in result.out
    assert api.managed() == {}


def test_lost_state_is_recovered_with_adopt(env: Env, api: Api) -> None:
    env.put("Vertrieb/a.txt")
    env.write_config([VERTRIEB])
    assert env.run("run").code == ExitCode.OK
    api.wait_processed()
    kb_id = api.managed()["IT Vertrieb"]["id"]
    (env.root / "state" / "state.json").unlink()

    # Ohne Zuordnung würde eine neue Sammlung angelegt; mit adopt wird die alte weiter genutzt
    assert "IT Vertrieb [neu]" in env.run("plan").out
    env.write_config([{**VERTRIEB, "adopt": kb_id}])
    result = env.run("run")
    assert result.code == ExitCode.OK, result.out
    assert "+0 ~0 -0" in result.out
    assert list(api.managed()) == ["IT Vertrieb"]
    assert api.managed()["IT Vertrieb"]["id"] == kb_id


def test_invalid_api_key_aborts(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OWUI_FOLDER_SYNC_API_KEY", "sk-falsch")
    env.put("Vertrieb/a.txt")
    env.write_config([VERTRIEB])
    result = env.run("run")
    assert result.code == ExitCode.ABORTED
    assert "API-Key ungültig" in result.out
