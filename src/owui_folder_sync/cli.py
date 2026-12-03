"""Einstiegspunkt ``owui-folder-sync`` mit den Befehlen ``validate``, ``plan``, ``run``
und ``store-api-key``."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from owui_folder_sync import __version__, runtime
from owui_folder_sync.alerts import default_alerter
from owui_folder_sync.config import Config, ConfigError, Mode, load_config
from owui_folder_sync.exitcodes import ExitCode
from owui_folder_sync.logs import setup_logging
from owui_folder_sync.runner import Options, Runner, print_report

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
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Ausführlichere Ausgabe auf der Konsole"
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="BEFEHL")

    sub.add_parser("validate", help="Konfiguration prüfen, ohne Open WebUI anzufassen")
    plan = sub.add_parser("plan", help="Zeigen, was ein Lauf ändern würde (ändert nichts)")
    run = sub.add_parser("run", help="Synchronisation ausführen")
    for p in (plan, run):
        p.add_argument(
            "--source",
            metavar="NAME",
            help="Nur die Sammlung mit diesem Namen bearbeiten",
        )
    sub.add_parser(
        "store-api-key",
        help="API-Key von der Standardeingabe lesen und in api_key_file speichern "
        "(unter Windows mit DPAPI für das ausführende Konto verschlüsselt)",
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
        size = _human_size(settings.max_file_size)
        print(f"    Dateien:     {include}; max. Größe {size}", file=out)
        print(
            f"    Löschschutz: über {settings.max_delete_ratio:.0%} Löschungen "
            f"(mindestens {settings.delete_guard_min_files} Dateien)",
            file=out,
        )


def _human_size(n: int) -> str:
    for unit, factor in (("GB", 1024**3), ("MB", 1024**2), ("KB", 1024)):
        if n >= factor and n % factor == 0:
            return f"{n // factor} {unit}"
    return f"{n} Bytes"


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

    if args.command == "store-api-key":
        key = sys.stdin.readline().strip()
        if not key:
            print("Kein API-Key auf der Standardeingabe.", file=sys.stderr)
            return ExitCode.ABORTED
        file = runtime.store_api_key(config, key)
        print(f"API-Key gespeichert: {file}")
        return ExitCode.OK

    dry_run = args.command == "plan"
    setup_logging(None if dry_run else runtime.log_dir(config), verbose=args.verbose)
    options = Options(
        dry_run=dry_run,
        source=args.source,
        allow_mass_delete=getattr(args, "allow_mass_delete", False),
    )
    report = Runner(config, default_alerter()).run(options)
    print_report(report, sys.stdout)
    return report.exit_code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
