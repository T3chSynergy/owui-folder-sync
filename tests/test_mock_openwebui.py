"""Die Open-WebUI-Attrappe der Windows-Probe-Installation passt zu owui-folder-sync.

Der Windows-Job in GitHub Actions lässt owui-folder-sync gegen
``tests/windows/mock_openwebui.py`` laufen. Dieser Test prüft dasselbe Szenario
(plan, run, zweiter run, Änderung, falscher Key) schon hier unter Linux, damit
ein Fehler in der Attrappe nicht erst auf dem Windows-Runner auffällt.
"""

from __future__ import annotations

import io
import threading
from collections.abc import Iterator
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from owui_folder_sync import cli
from owui_folder_sync.exitcodes import ExitCode
from owui_folder_sync.runtime import API_KEY_ENV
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


def _state(url: str) -> dict[str, Any]:
    data: dict[str, Any] = httpx.get(f"{url}/_mock/state").json()
    return data


def _run(config: Path, *args: str) -> tuple[int, str]:
    out = io.StringIO()
    with redirect_stdout(out):
        code = cli.main(["--config", str(config), *args])
    return code, out.getvalue()


def test_plan_run_rerun_change_and_wrong_key(
    tmp_path: Path, mock_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    share = tmp_path / "share"
    (share / "Handbuch" / "Unterordner").mkdir(parents=True)
    (share / "Handbuch" / "Preise – Übersicht.md").write_text("# Preise\n", encoding="utf-8")
    (share / "Handbuch" / "Unterordner" / "Ablauf.txt").write_text("Schritt 1\n", encoding="utf-8")
    (share / "Handbuch" / "ignoriert.exe").write_bytes(b"MZ")
    for team in ("Netz", "Server"):
        (share / "Technik" / team).mkdir(parents=True)
        (share / "Technik" / team / "Doku.md").write_text(f"# {team}\n", encoding="utf-8")

    config = tmp_path / "config.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "openwebui": {"url": mock_url, "api_key_file": str(tmp_path / "key")},
                "defaults": {"include": ["*.md", "*.txt"]},
                "runtime": {
                    "state_dir": str(tmp_path / "state"),
                    "log_dir": str(tmp_path / "logs"),
                },
                "sources": [
                    {
                        "name": "Vertrieb – Handbuch",
                        "path": str(share / "Handbuch"),
                        "mode": "folder",
                        "read_groups": ["CI-Vertrieb"],
                    },
                    {
                        "name": "Technik – {subfolder}",
                        "path": str(share / "Technik"),
                        "mode": "subfolders",
                        "read_groups": ["CI-Technik"],
                    },
                ],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(API_KEY_ENV, KEY)
    monkeypatch.setenv("OIKB_CONFIG_DIR", str(tmp_path / "oikb"))

    code, out = _run(config, "plan")
    assert code == ExitCode.OK, out
    assert "Vertrieb – Handbuch [neu]" in out
    assert _state(mock_url)["knowledge"] == []

    code, out = _run(config, "run")
    assert code == ExitCode.OK, out
    state = _state(mock_url)
    assert state["rejected"] == 0
    assert sorted(state["groups"]) == ["CI-Technik", "CI-Vertrieb"]
    files = {
        kb["name"]: [(f["path"], f["filename"]) for f in kb["files"]] for kb in state["knowledge"]
    }
    assert files == {
        "Vertrieb – Handbuch": [("", "Preise – Übersicht.md"), ("Unterordner", "Ablauf.txt")],
        "Technik – Netz": [("", "Doku.md")],
        "Technik – Server": [("", "Doku.md")],
    }

    code, out = _run(config, "run")
    assert code == ExitCode.OK, out
    assert out.count("Dateien: +0 ~0 -0, 1 unverändert") == 2
    assert "Dateien: +0 ~0 -0, 2 unverändert" in out

    (share / "Technik" / "Netz" / "Doku.md").write_text("# Netz, neu\n", encoding="utf-8")
    (share / "Handbuch" / "Unterordner" / "Ablauf.txt").unlink()
    code, out = _run(config, "run")
    assert code == ExitCode.OK, out
    assert "Dateien: +0 ~1 -0, 0 unverändert" in out
    assert "Dateien: +0 ~0 -1, 1 unverändert" in out

    monkeypatch.setenv(API_KEY_ENV, "sk-falsch")
    code, out = _run(config, "plan")
    assert code == ExitCode.ABORTED
    assert "API-Key ungültig" in out
    assert _state(mock_url)["rejected"] == 1
