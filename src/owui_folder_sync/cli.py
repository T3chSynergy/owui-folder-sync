"""Einstiegspunkt ``owui-folder-sync`` mit den Befehlen ``validate``, ``plan`` und ``run``.

Bisher ist nur ``validate`` umgesetzt. ``plan`` und ``run`` prüfen die
Konfiguration und enden dann mit Exit-Code 3, bis Abgleich und Sync gebaut sind.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from owui_folder_sync import __version__
from owui_folder_sync.config import Config, ConfigError, Mode, load_config
from owui_folder_sync.exitcodes import ExitCode

CONFIG_ENV = "OWUI_FOLDER_SYNC_CONFIG"
WINDOWS_DEFAULT_CONFIG = r"C:\ProgramData\owui-folder-sync\config.yaml"


def default_config_path() -> str:
    """Pfad der Konfiguration: Umgebungsvariable, sonst Standardort je Betriebssystem."""
    if env := os.environ.get(CONFIG_ENV):
        return env
    return WINDOWS_DEFAULT_CONFIG if os.name == "nt" else "config.yaml"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="owui-folder-sync",
        description="Fileserver-Ordner einmal täglich in Open-WebUI-Wissenssammlungen replizieren.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "-c",
        "--config",
        type=Path,
        default=None,
        help=f"Pfad zur config.yaml (Standard: ${CONFIG_ENV} oder {WINDOWS_DEFAULT_CONFIG})",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="BEFEHL")

    sub.add_parser("validate", help="Konfiguration prüfen, ohne Open WebUI anzufassen")
    sub.add_parser("plan", help="Zeigen, was ein Lauf ändern würde (noch nicht umgesetzt)")
    run = sub.add_parser("run", help="Synchronisation ausführen (noch nicht umgesetzt)")
    run.add_argument(
        "--source",
        metavar="NAME",
        help="Nur die Sammlung mit diesem Namen synchronisieren",
    )
    run.add_argument(
        "--allow-mass-delete",
        action="store_true",
        help="Löschschutz für diesen Lauf aufheben (nur zusammen mit --source)",
    )
    return parser


def _print_summary(config: Config, out: TextIO) -> None:
    print(f"Konfiguration gültig: {len(config.sources)} Eintrag/Einträge", file=out)
    print(f"Open WebUI: {config.openwebui.url}", file=out)
    for src in config.sources:
        settings = config.settings_for(src)
        mode = "Einzelordner" if src.mode is Mode.FOLDER else "Unterordner"
        print(f"- {src.name} [{mode}]", file=out)
        print(f"    Pfad:        {src.path}", file=out)
        print(f"    Lesegruppen: {', '.join(src.read_groups)}", file=out)
        if src.exclude:
            print(f"    Ausgenommen: {', '.join(src.exclude)}", file=out)
        include = ", ".join(settings.include) if settings.include else "alle Dateitypen"
        size = f"{settings.max_file_size} Bytes" if settings.max_file_size else "ohne Grenze"
        print(f"    Dateien:     {include}; max. Größe {size}", file=out)
        print(f"    Löschschutz: ab {settings.max_delete_ratio:.0%} Löschungen", file=out)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "run" and args.allow_mass_delete and not args.source:
        parser.error("--allow-mass-delete ist nur zusammen mit --source erlaubt")

    config_path = args.config or Path(default_config_path())
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"Konfiguration ungültig ({config_path}):", file=sys.stderr)
        for line in exc.errors:
            print(f"  - {line}", file=sys.stderr)
        return ExitCode.ABORTED

    if args.command == "validate":
        _print_summary(config, sys.stdout)
        return ExitCode.OK

    print(f"'{args.command}' ist noch nicht umgesetzt.", file=sys.stderr)
    return ExitCode.ABORTED


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
