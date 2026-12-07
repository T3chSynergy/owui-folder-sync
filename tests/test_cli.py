from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import truststore

from owui_folder_sync import cli
from owui_folder_sync.exitcodes import ExitCode
from tests.conftest import REPO_ROOT

EXAMPLE = str(REPO_ROOT / "config.example.yaml")


def test_validate_ok(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--config", EXAMPLE, "validate"]) == ExitCode.OK
    out = capsys.readouterr().out
    assert "Konfiguration gültig: 2 Eintrag/Einträge" in out
    assert "Technik – {subfolder} [Unterordner]" in out
    assert "Ausgenommen: _Archiv, Vorlagen" in out
    assert "Löschschutz: über 30% Löschungen (mindestens 5 Dateien)" in out


def test_main_uses_system_trust_store(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bool] = []
    monkeypatch.setattr(truststore, "inject_into_ssl", lambda: calls.append(True))
    assert cli.main(["--config", EXAMPLE, "validate"]) == ExitCode.OK
    assert calls == [True]


def test_validate_invalid_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("openwebui:\n  url: https://x.local\nsources: []\n", encoding="utf-8")

    assert cli.main(["--config", str(config), "validate"]) == ExitCode.ABORTED
    err = capsys.readouterr().err
    assert "Konfiguration ungültig" in err
    assert "openwebui.api_key_file: Pflichtfeld fehlt" in err
    assert "sources: Darf nicht leer sein" in err


def test_config_from_environment(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(cli.CONFIG_ENV, EXAMPLE)
    assert cli.main(["validate"]) == ExitCode.OK
    assert "Konfiguration gültig" in capsys.readouterr().out


def test_default_config_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(cli.CONFIG_ENV, raising=False)
    monkeypatch.setattr(os, "name", "nt")
    assert cli.default_config_path() == cli.WINDOWS_DEFAULT_CONFIG
    monkeypatch.setattr(os, "name", "posix")
    assert cli.default_config_path() == "config.yaml"


def test_plan_checks_config_first(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--config", str(tmp_path / "fehlt.yaml"), "plan"]) == ExitCode.ABORTED
    assert "nicht gefunden" in capsys.readouterr().err


def test_allow_mass_delete_requires_source() -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["--config", EXAMPLE, "run", "--allow-mass-delete"])
    assert exc_info.value.code == 2  # argparse-Fehler


def test_command_is_required() -> None:
    with pytest.raises(SystemExit):
        cli.main([])


def test_module_entry_point() -> None:
    result = subprocess.run(  # noqa: S603 - fester Aufruf ohne Benutzereingaben
        [sys.executable, "-m", "owui_folder_sync", "--config", EXAMPLE, "validate"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "Konfiguration gültig" in result.stdout
