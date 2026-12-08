"""Einstiegspunkt ``owui-folder-sync`` mit den Befehlen ``validate``, ``plan``, ``run``,
``store-api-key``, ``orphans`` und ``portal`` (``init-db``, ``check-scheduler``,
``ensure-schedule``)."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

import truststore

from owui_folder_sync import __version__, portal, runtime
from owui_folder_sync.alerts import default_alerter
from owui_folder_sync.config import Config, ConfigError, Mode, load_config, merge_sources
from owui_folder_sync.exitcodes import ExitCode
from owui_folder_sync.jobqueue import process_queue
from owui_folder_sync.logs import setup_logging
from owui_folder_sync.orphans import OrphanError, delete_orphan, list_orphans
from owui_folder_sync.owui import OpenWebUI, OpenWebUIError
from owui_folder_sync.runner import Options, Runner, print_report
from owui_folder_sync.watchdog import check_scheduler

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
        description="Fileserver-Ordner zeitgesteuert in Open-WebUI-Wissenssammlungen replizieren.",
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
        which = p.add_mutually_exclusive_group()
        which.add_argument(
            "--source",
            metavar="NAME",
            help="Nur die Sammlung mit diesem Namen bearbeiten",
        )
        which.add_argument(
            "--entry",
            metavar="NAME",
            help="Nur den Eintrag/Bereich mit diesem Namen bearbeiten (alle seine Sammlungen)",
        )
        if p is run:
            which.add_argument(
                "--queued",
                action="store_true",
                help="Aufträge aus dem Portal abarbeiten (Zeitpläne, Sofort-Replikation)",
            )
    run.add_argument(
        "--wait",
        type=int,
        default=60,
        metavar="MINUTEN",
        help="Mit --queued: so lange auf einen laufenden Lauf warten (Standard: 60)",
    )
    sub.add_parser(
        "store-api-key",
        help="API-Key von der Standardeingabe lesen und in api_key_file speichern "
        "(unter Windows mit DPAPI für das ausführende Konto verschlüsselt)",
    )
    orphans = sub.add_parser(
        "orphans",
        help="Verwaiste Sammlungen auflisten oder (nur ausdrücklich) in Open WebUI löschen",
    )
    orphans.add_argument("--json", action="store_true", help="Liste als JSON ausgeben")
    orphans.add_argument(
        "--delete",
        metavar="ID",
        action="append",
        default=[],
        help="Diese verwaiste Sammlung samt Dateien in Open WebUI löschen (mehrfach möglich)",
    )
    portal_cmd = sub.add_parser("portal", help="Datenbank des Self-Service-Portals")
    portal_sub = portal_cmd.add_subparsers(dest="portal_command", required=True, metavar="AKTION")
    portal_sub.add_parser("init-db", help="portal.db anlegen oder auf die aktuelle Version heben")
    check = portal_sub.add_parser(
        "check-scheduler",
        help="Wächter: meldet, wenn die Zeitsteuerung des Portals steht oder Aufträge hängen",
    )
    check.add_argument(
        "--max-age",
        type=float,
        default=15.0,
        metavar="MINUTEN",
        help="Lebenszeichen der Zeitsteuerung höchstens so alt (Standard: 15)",
    )
    check.add_argument(
        "--max-wait",
        type=float,
        default=30.0,
        metavar="MINUTEN",
        help="Aufträge warten höchstens so lange (Standard: 30)",
    )
    ensure = portal_sub.add_parser(
        "ensure-schedule",
        help="Zeitplan für den Gesamtlauf anlegen, falls es keinen gibt (Umzug ins Portal)",
    )
    ensure.add_argument("--time", required=True, metavar="HH:MM", help="Uhrzeit (Ortszeit)")
    ensure.add_argument("--disabled", action="store_true", help="Zeitplan ausgeschaltet anlegen")
    run.add_argument(
        "--allow-mass-delete",
        action="store_true",
        help="Löschschutz für diesen Lauf aufheben (nur zusammen mit --source)",
    )
    return parser


def _print_summary(config: Config, out: TextIO, areas: int = 0) -> None:
    print(f"Konfiguration gültig: {len(config.sources)} Eintrag/Einträge", file=out)
    if config.portal is not None:
        print(f"davon {areas} Bereich(e) aus dem Portal ({config.portal.database})", file=out)
    print(f"Open WebUI: {config.openwebui.url}", file=out)
    for src in config.sources:
        settings = config.settings_for(src)
        mode = "Einzelordner" if src.mode is Mode.FOLDER else "Unterordner"
        print(f"- {src.name} [{mode}]", file=out)
        print(f"    Pfad:        {src.path}", file=out)
        print(f"    Lesegruppen: {', '.join(src.read_groups)}", file=out)
        if src.write_groups:
            print(f"    Schreiben:   {', '.join(src.write_groups)}", file=out)
        if src.exclude:
            print(f"    Ausgenommen: {', '.join(src.exclude)}", file=out)
        if src.disabled_subfolders:
            print(f"    Ausgeschaltet: {', '.join(src.disabled_subfolders)}", file=out)
        if settings.ignore:
            print(f"    Ausschluss:  {', '.join(settings.ignore)}", file=out)
        if src.hooks and src.hooks.before:
            print(f"    Davor:       {src.hooks.before}", file=out)
        if src.hooks and src.hooks.after:
            print(f"    Danach:      {src.hooks.after}", file=out)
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


def main(argv: Sequence[str] | None = None) -> int:  # noqa: PLR0911
    # HTTPS-Zertifikate gegen den Zertifikatspeicher des Systems prüfen (unter Windows
    # also auch gegen eine interne CA, die per GPO verteilt ist), nicht nur gegen
    # die mitgelieferte Liste öffentlicher CAs. Gilt auch für die Bibliothek oikb.
    truststore.inject_into_ssl()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "run" and args.allow_mass_delete and not (args.source or args.entry):
        parser.error("--allow-mass-delete ist nur zusammen mit --source oder --entry erlaubt")

    config_path = args.config or Path(default_config_path())
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"Konfiguration ungültig ({config_path}):", file=sys.stderr)
        for line in exc.errors:
            print(f"  - {line}", file=sys.stderr)
        return ExitCode.ABORTED

    if args.command == "portal":
        return _portal_command(config, args)

    if args.command == "validate":
        return _validate(config)

    if args.command == "orphans":
        return _orphans_command(config, args)

    if args.command == "store-api-key":
        key = sys.stdin.readline().strip()
        if not key:
            print("Kein API-Key auf der Standardeingabe.", file=sys.stderr)
            return ExitCode.ABORTED
        runtime.store_api_key(config, key)
        # nur der Pfad aus der Konfiguration, nichts vom Key selbst
        print(f"API-Key gespeichert: {config.openwebui.api_key_file}")
        return ExitCode.OK

    dry_run = args.command == "plan"
    setup_logging(None if dry_run else runtime.log_dir(config), verbose=args.verbose)
    alerter = default_alerter()
    if getattr(args, "queued", False):
        return process_queue(config, lambda: Runner(config, alerter), wait=args.wait * 60.0)
    options = Options(
        dry_run=dry_run,
        source=args.source,
        entry=args.entry,
        allow_mass_delete=getattr(args, "allow_mass_delete", False),
        trigger="cli" if (args.source or args.entry) else "scheduled",
    )
    report = Runner(config, alerter).run(options)
    print_report(report, sys.stdout)
    return report.exit_code


def _orphans_command(config: Config, args: argparse.Namespace) -> int:
    if args.delete:
        setup_logging(runtime.log_dir(config), verbose=args.verbose)
    try:
        api_key = runtime.load_api_key(config)
        with OpenWebUI(str(config.openwebui.url), api_key, config.openwebui.timeout) as owui:
            if not args.delete:
                found = list_orphans(config, owui)
                if args.json:
                    print(json.dumps([o.to_dict() for o in found], ensure_ascii=False))
                elif not found:
                    print("Keine verwaisten Sammlungen.")
                for o in [] if args.json else found:
                    files = "?" if o.files is None else str(o.files)
                    name = o.name or "(in Open WebUI nicht mehr vorhanden)"
                    print(f"{o.kb_id}  seit {o.since}  {name}  [{files} Dateien]  {o.path}")
                return ExitCode.OK
            failed = False
            for kb_id in args.delete:
                try:
                    print(delete_orphan(config, owui, kb_id))
                except (OrphanError, OpenWebUIError) as exc:
                    print(str(exc), file=sys.stderr)
                    failed = True
            return ExitCode.PARTIAL_FAILURE if failed else ExitCode.OK
    except (runtime.ApiKeyError, runtime.LockError, OpenWebUIError) as exc:
        print(str(exc), file=sys.stderr)
        return ExitCode.ABORTED


def _validate(config: Config) -> int:
    areas = 0
    errors: list[str] = []
    if config.portal is not None and not Path(config.portal.database).is_file():
        # Vor der Installation des Portals: Grundkonfiguration prüfen, Bereiche noch nicht.
        _print_summary(config, sys.stdout, 0)
        print(
            f"Hinweis: Die Portal-Datenbank {config.portal.database} gibt es noch nicht; "
            "Install-OwuiPortal.ps1 bzw. 'portal init-db' legt sie an. "
            "Bereiche wurden nicht geprüft.",
            file=sys.stderr,
        )
        return ExitCode.WARNINGS
    if config.portal is not None:
        try:
            with portal.connect(config.portal.database) as conn:
                loaded = portal.load_areas(conn)
        except portal.PortalError as exc:
            print(f"Portal: {exc}", file=sys.stderr)
            return ExitCode.ABORTED
        config, merge_errors = merge_sources(config, loaded.sources)
        errors = loaded.errors + merge_errors
        areas = len(loaded.sources) - len(merge_errors)
    _print_summary(config, sys.stdout, areas)
    if errors:
        print("Bereiche mit Fehlern (werden übersprungen):", file=sys.stderr)
        for line in errors:
            print(f"  - {line}", file=sys.stderr)
        return ExitCode.PARTIAL_FAILURE
    return ExitCode.OK


def _portal_command(config: Config, args: argparse.Namespace) -> int:
    if config.portal is None:
        print("In der Konfiguration fehlt der Abschnitt 'portal'.", file=sys.stderr)
        return ExitCode.ABORTED
    db = config.portal.database
    if args.portal_command == "check-scheduler":
        setup_logging(runtime.log_dir(config), verbose=args.verbose)
        code, problems = check_scheduler(
            config, default_alerter(), max_age=args.max_age, max_wait=args.max_wait
        )
        for line in problems:
            print(line, file=sys.stderr)
        if not problems:
            print("Zeitsteuerung und Warteschlange in Ordnung.")
        return code
    try:
        if args.portal_command == "ensure-schedule":
            with portal.connect(db) as conn:
                created = portal.ensure_full_schedule(
                    conn, args.time, enabled=not args.disabled, user=getpass.getuser()
                )
            state = "ausgeschaltet" if args.disabled else "eingeschaltet"
            print(
                f"Zeitplan für den Gesamtlauf angelegt: täglich {args.time} ({state})"
                if created
                else "Es gibt schon einen Zeitplan für den Gesamtlauf; nichts geändert."
            )
            return ExitCode.OK
        version = portal.init_db(db)
    except portal.PortalError as exc:
        print(str(exc), file=sys.stderr)
        return ExitCode.ABORTED
    print(f"Portal-Datenbank bereit (Schema-Version {version}): {db}")
    return ExitCode.OK


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
