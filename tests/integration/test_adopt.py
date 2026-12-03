"""Vorhandene, von Hand angelegte Sammlungen übernehmen (``adopt``)."""

from __future__ import annotations

import pytest

from owui_folder_sync.exitcodes import ExitCode
from owui_folder_sync.reconcile import marker_of
from tests.integration.conftest import Api, Env

pytestmark = pytest.mark.integration

PUBLIC_READ = {"principal_type": "user", "principal_id": "*", "permission": "read"}


def test_adopt_folder_keeps_known_files(env: Env, api: Api) -> None:
    kb_id = api.hand_made(
        "IT Hand Vertrieb",
        {"preise.txt": b"Preisliste 2026\n", "alt.txt": b"nicht mehr im Ordner\n"},
        grants=[PUBLIC_READ],
    )
    before = api.file_ids(kb_id)
    env.put("Vertrieb/preise.txt", b"Preisliste 2026\n")
    env.put("Vertrieb/neu.txt")
    env.write_config(
        [
            {
                "name": "IT Vertrieb",
                "path": "Vertrieb",
                "mode": "folder",
                "read_groups": ["IT-KB-Vertrieb"],
                "adopt": kb_id,
            }
        ]
    )

    plan = env.run("plan")
    assert plan.code == ExitCode.OK, plan.out
    assert "IT Vertrieb [übernehmen, Rechte]" in plan.out
    assert "Name: 'IT Hand Vertrieb' → 'IT Vertrieb'" in plan.out
    assert "Rechte entfallen: alle Benutzer lesen" in plan.out
    assert "Rechte neu: Gruppe 'IT-KB-Vertrieb' lesen" in plan.out
    assert "Dateien: +1 ~0 -1, 1 unverändert" in plan.out
    assert "Entfernt: alt.txt" in plan.out
    assert api.managed() == {}  # plan ändert nichts

    run = env.run("run")
    assert run.code == ExitCode.OK, run.out
    assert "IT Vertrieb [übernommen, Rechte]" in run.out
    kb = api.managed()["IT Vertrieb"]
    assert kb["id"] == kb_id
    assert marker_of(kb["description"])
    group_id = api.groups()["IT-KB-Vertrieb"]["id"]
    assert [
        (g["principal_type"], g["principal_id"], g["permission"]) for g in kb["access_grants"]
    ] == [("group", group_id, "read")]
    api.wait_processed()
    after = api.file_ids(kb_id)
    assert sorted(after) == ["neu.txt", "preise.txt"]
    assert after["preise.txt"] == before["preise.txt"]  # nicht neu hochgeladen

    again = env.run("run")  # adopt bleibt in der Konfiguration stehen: kein Problem
    assert again.code == ExitCode.OK, again.out
    assert "+0 ~0 -0, 2 unverändert" in again.out


def test_adopt_subfolders_moved_files_and_delete_guard(env: Env, api: Api) -> None:
    flat = {f"teil-{i}.txt": f"Teil {i}\n".encode() for i in range(6)}
    kb_a = api.hand_made("IT Hand Anlage A", flat)
    kb_b = api.hand_made("IT Hand Anlage B", {f"x-{i}.txt": f"x {i}\n".encode() for i in range(6)})
    for name, content in flat.items():  # gleiche Dateien, jetzt in einem Unterordner
        env.put(f"Technik/Anlage-A/Kapitel/{name}", content)
    env.put("Technik/Anlage-B/ganz-anders.txt")
    env.write_config(
        [
            {
                "name": "IT Technik – {subfolder}",
                "path": "Technik",
                "mode": "subfolders",
                "read_groups": ["IT-KB-Technik"],
                "adopt": {"anlage-a": kb_a, "Anlage-B": kb_b, "Anlage-Z": "gibt-es-nicht"},
            }
        ]
    )

    plan = env.run("plan")
    assert plan.code == ExitCode.PARTIAL_FAILURE, plan.out
    assert "davon 6 Datei(en) an anderer Stelle (Unterordner) neu hochgeladen" in plan.out
    assert "'adopt' nennt unbekannten Unterordner 'Anlage-Z'" in plan.out
    assert "GESPERRT (Löschschutz): 6 von 6 Dateien (100%)" in plan.out

    run = env.run("run")
    assert run.code == ExitCode.PARTIAL_FAILURE, run.out
    api.wait_processed()
    kbs = api.managed()
    assert kbs["IT Technik – Anlage-A"]["id"] == kb_a
    assert api.files(kb_a) == sorted(flat)  # verschoben, nicht verloren
    # Anlage B: übernommen (Name, Rechte), Dateien aber durch den Löschschutz geschützt
    assert kbs["IT Technik – Anlage-B"]["id"] == kb_b
    assert len(api.files(kb_b)) == 6

    released = env.run("run", "--source", "IT Technik – Anlage-B", "--allow-mass-delete")
    assert released.code == ExitCode.WARNINGS, released.out  # Anlage-Z bleibt Warnung
    api.wait_processed()
    assert api.files(kb_b) == ["ganz-anders.txt"]


def test_adopt_errors(env: Env, api: Api) -> None:
    env.put("Vertrieb/a.txt")
    env.put("Einkauf/b.txt")
    base = {"mode": "folder", "read_groups": ["IT-KB-Vertrieb"]}
    env.write_config([{**base, "name": "IT Vertrieb", "path": "Vertrieb"}])
    assert env.run("run").code == ExitCode.OK
    managed_id = api.managed()["IT Vertrieb"]["id"]

    env.write_config(
        [
            {**base, "name": "IT Vertrieb", "path": "Vertrieb"},
            {**base, "name": "IT Einkauf", "path": "Einkauf", "adopt": managed_id},
        ]
    )
    taken = env.run("run")
    assert taken.code == ExitCode.PARTIAL_FAILURE
    assert "gehört schon zu einem anderen Quellordner" in taken.out

    env.write_config([{**base, "name": "IT Einkauf", "path": "Einkauf", "adopt": "falsche-id"}])
    missing = env.run("plan")
    assert missing.code == ExitCode.PARTIAL_FAILURE
    assert "Zu übernehmende Sammlung 'falsche-id' gibt es in Open WebUI nicht" in missing.out
